"""Multi-provider datasets, environment provider routing, shadow-diff reconciliation, canonical PyArrow schemas from
`Row`, and standalone / non-portfolio dataset loading."""

import sys
from collections.abc import Mapping
from contextlib import nullcontext
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Literal

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from builders import Clock, Rows
from pydantic import Field, field_validator

import trellis
from trellis import Dataset, Provider, Row, ShadowReport, ShadowRoute, compute, models
from trellis.context import open_context
from trellis.contract import Datasets, declared
from trellis.data.frames import arrow_schema, empty_arrow, to_arrow
from trellis.data.layers import FolderLayer
from trellis.data.loader import Loader, load_data
from trellis.data.shadow import diff_frames
from trellis.errors import InvalidData, NotReady
from trellis.runs import run_model
from trellis.settings import Settings
from trellis.sources import Bind, Columns, to_columns
from trellis.sources.file import FileSource
from trellis.storage import Root
from trellis.testing import AS_OF, ContractError, check_queries, frame


class Item(Row):
    item_id: str
    """Unique identifier of the item."""
    score: float
    """Numeric score."""


class AllTypes(Row):
    text: str
    """Required string column."""
    text_opt: str | None = None
    number: float
    number_opt: float | None = None
    count: int
    count_opt: int | None = None
    flag: bool
    flag_opt: bool | None = None
    as_of: date
    as_of_opt: date | None = None
    seen_at: datetime
    seen_at_opt: datetime | None = None
    grade: Literal["A", "B", "C"]
    tier: Literal[1, 2, 3] | None = None
    active: Literal[True, False] = True
    positive: Annotated[float, Field(gt=0)] = 1.0


class MemorySource:
    """In-memory source keyed by query string, recording every call's `(query, binds)`."""

    def __init__(self, tables: Mapping[str, Columns], *, fail_on: set[str] | None = None) -> None:
        self.tables = dict(tables)
        self.fail_on = fail_on or set()
        self.calls: list[tuple[str, dict[str, Bind]]] = []

    def fetch(self, query: str, binds: Mapping[str, Bind]) -> Columns:
        self.calls.append((query, dict(binds)))
        if query in self.fail_on:
            msg = f"backend failure on {query}"
            raise RuntimeError(msg)
        columns = self.tables[query]
        if isinstance(ids := binds.get("item_ids"), tuple) and "item_id" in columns:
            wanted = set(ids)
            keep = [i for i, v in enumerate(columns["item_id"]) if v in wanted]
            return {col: [vals[i] for i in keep] for col, vals in columns.items()}
        if isinstance(ids := binds.get("item_ids"), tuple) and "itm_cd" in columns:
            wanted = set(ids)
            keep = [i for i, v in enumerate(columns["itm_cd"]) if v in wanted]
            return {col: [vals[i] for i in keep] for col, vals in columns.items()}
        return {col: list(vals) for col, vals in columns.items()}

    def read_only(self) -> nullcontext[MemorySource]:
        return nullcontext(self)


def _multi_items() -> Dataset:
    return Dataset(
        "items",
        Item,
        key=("item_id",),
        providers={
            "legacy": Provider(source="legacy_db", query="items_legacy.sql"),
            "v2": Provider(
                source="v2_api",
                query="/v2/items",
                rename={"itm_cd": "item_id", "raw_score": "score"},
                transform=lambda cols: {**cols, "score": [float(v) / 100.0 for v in cols["score"]]},  # ty: ignore[invalid-argument-type] -- raw numeric strings/floats
            ),
        },
    )


# ---------------------------------------------------------------------------
# 1. Provider & multi-provider Dataset contract
# ---------------------------------------------------------------------------


def test_multi_provider_dataset_uses_first_provider_by_default_and_supports_replace_and_file(tmp_path: Path) -> None:
    ds = _multi_items()

    assert ds.default_provider == "legacy"
    assert ds.provider() == ds.providers["legacy"]
    assert ds.provider("v2") == ds.providers["v2"]
    assert list(ds.all_providers()) == ["legacy", "v2"]

    retyped = replace(ds, allow_empty=True)
    assert retyped.default_provider == "legacy"
    assert retyped.allow_empty is True

    pinned = ds.using("v2")
    assert pinned.default_provider == "v2"
    assert list(pinned.providers) == ["v2"]

    csv_path = tmp_path / "items.csv"
    csv_path.write_text("item_id,score\nA,1.5\n")
    as_file = ds.file(csv_path)
    assert as_file.source == "file"
    assert as_file.providers == {}
    assert as_file.default_provider is None


@pytest.mark.parametrize(
    ("kwargs", "error"),
    [
        ({"source": "db", "query": "q.sql", "providers": {"a": Provider("db", "q.sql")}}, "either source and query, or providers, not both"),
        ({}, "give both source and query, or providers"),
        ({"source": "db"}, "give both source and query, or providers"),
        ({"source": "db", "query": "q.sql", "default_provider": "a"}, "requires providers"),
        ({"providers": {"a": Provider("db", "q.sql")}, "default_provider": "missing"}, "not one of its providers"),
    ],
    ids=["both", "neither", "missing-query", "default-without-providers", "unknown-default"],
)
def test_dataset_rejects_invalid_provider_combinations(kwargs: dict[str, object], error: str) -> None:
    with pytest.raises((TypeError, ValueError), match=error):
        Dataset("items", Item, key=("item_id",), **kwargs)  # ty: ignore[invalid-argument-type]


def test_provider_validation_and_rename_collision() -> None:
    with pytest.raises(ValueError, match="positive"):
        Provider("db", "q.sql", batch_size=0)
    with pytest.raises(ValueError, match="more than one column to the same target"):
        Provider("db", "q.sql", rename={"a": "item_id", "b": "item_id"})

    p = Provider("db", "q.sql", rename={"itm_cd": "item_id"})
    with pytest.raises(InvalidData, match="more than one column to 'item_id'"):
        p.prepare({"item_id": ["A"], "itm_cd": ["B"]}, name="items")


def test_provider_rename_runs_before_whole_source_portfolio_filtering(tmp_path: Path) -> None:
    class Holding(Row):
        portfolio_id: str
        item_id: str

    (tmp_path / "held.csv").write_text("acct,item_id\nP1,A\nP2,B\n")
    ds = Dataset("held", Holding, key=("portfolio_id", "item_id"), per="portfolio_id", providers={"csv": Provider("file", tmp_path / "held.csv", rename={"acct": "portfolio_id"})})

    got = Loader({"file": FileSource()}).load(ds, portfolios=["P1"])

    assert got.to_dict("records") == [{"portfolio_id": "P1", "item_id": "A"}]


def test_check_queries_validates_sql_binds_across_every_provider(tmp_path: Path) -> None:
    good_sql = tmp_path / "legacy.sql"
    bad_sql = tmp_path / "v2.sql"
    good_sql.write_text("SELECT item_id, score FROM t WHERE as_of = :as_of_date AND item_id IN (:item_ids)")
    bad_sql.write_text("SELECT item_id, score FROM t WHERE as_of = :as_of_date")  # misses item_ids!

    class Data(Datasets):
        items = Dataset("items", Item, key=("item_id",), needs={"item_ids": list[str]}, providers={"legacy": Provider("a", good_sql), "v2": Provider("b", bad_sql)})
        seed = Dataset("seed", Item, source="file", query="seed.csv", key=("item_id",))
        items = items.given(item_ids=seed["item_id"])

    from types import ModuleType  # noqa: PLC0415

    mod = ModuleType("fake_model")
    mod.__file__ = str(tmp_path / "model.py")
    mod.Params = type("Params", (trellis.Params,), {})  # ty: ignore[unresolved-attribute]
    mod.Data = Data  # ty: ignore[unresolved-attribute]
    mod.Results = type("Results", (trellis.Results,), {})  # ty: ignore[unresolved-attribute]
    mod.decide = lambda _p, _s, _m: mod.Results()  # ty: ignore[unresolved-attribute]

    loaded = models.read("fake", mod)
    with pytest.raises(ContractError, match=r"items\[v2\]: v2\.sql never binds \['item_ids'\]"):
        check_queries(loaded)

    from trellis.research import describe  # noqa: PLC0415

    described = describe(loaded)
    assert described["datasets"]["items"]["providers"] == {"legacy": "a", "v2": "b"}  # ty: ignore[invalid-argument-type, not-subscriptable] -- JSON dict
    assert described["datasets"]["items"]["default_provider"] == "legacy"  # ty: ignore[invalid-argument-type, not-subscriptable] -- JSON dict


# ---------------------------------------------------------------------------
# 2. Environment provider routing & Loader resolution
# ---------------------------------------------------------------------------


def test_loader_routes_by_default_provider_override_and_transform() -> None:
    ds = _multi_items()
    single = Dataset("other", Item, source="legacy_db", query="other.sql", key=("item_id",))
    legacy = MemorySource({"items_legacy.sql": {"item_id": ["A"], "score": [1.0]}, "other.sql": {"item_id": ["Z"], "score": [9.0]}})
    v2 = MemorySource({"/v2/items": {"itm_cd": ["A", "B"], "raw_score": [150, 250]}})

    # Environment-wide default_provider="v2" routes `ds` to v2 while `single` stays on legacy_db
    ldr = Loader({"legacy_db": legacy, "v2_api": v2}, default_provider="v2")
    loaded = load_data(ldr, {"items": ds, "other": single}, as_of_date=AS_OF)

    assert loaded.frames["items"].to_dict("records") == [{"item_id": "A", "score": 1.5}, {"item_id": "B", "score": 2.5}]
    assert loaded.frames["other"].to_dict("records") == [{"item_id": "Z", "score": 9.0}]
    assert loaded.reads["items"].provider == "v2"
    assert loaded.reads["items"].source == "v2_api"
    assert loaded.reads["other"].provider is None

    # Explicit per-dataset override to unknown provider fails loudly
    bad = Loader({"legacy_db": legacy, "v2_api": v2}, providers={"items": "nonexistent"})
    with pytest.raises(LookupError, match="no provider 'nonexistent'"):
        bad.load(ds)

    # Pinning with .using("legacy") overrides environment-wide default_provider="v2"
    assert ldr.load(ds.using("legacy")).to_dict("records") == [{"item_id": "A", "score": 1.0}]


def test_environments_toml_parses_provider_and_shadow_routes(tmp_path: Path) -> None:
    toml = """
[environments.qa]
provider = "v2"

[environments.qa.providers]
items = { primary = "legacy", shadow = "v2", tolerance = { score = 0.01 } }
other = "legacy"

[environments.qa.sources.legacy_db]
kind = "toys.adapter:Echo"
rows = { item_id = ["A"], score = [1.0] }

[environments.qa.sources.v2_api]
kind = "toys.adapter:Echo"
rows = { itm_cd = ["A"], raw_score = [100.5] }
"""
    env_file = tmp_path / "environments.toml"
    env_file.write_text(toml)
    reports: list[ShadowReport] = []

    with open_context(Settings.model_validate({"environments": str(env_file), "environment": "qa"})) as ctx:
        assert ctx.environment is not None
        assert ctx.environment.provider == "v2"
        assert ctx.environment.providers["other"] == "legacy"
        route = ctx.environment.providers["items"]
        assert isinstance(route, ShadowRoute)
        assert route.primary == "legacy"
        assert route.shadow == "v2"

        ldr = replace(ctx.loader, on_shadow=reports.append)
        got = ldr.load(_multi_items(), as_of_date=AS_OF)

    assert got.to_dict("records") == [{"item_id": "A", "score": 1.0}]
    assert len(reports) == 1
    assert reports[0].ok  # 1.0 vs 1.005 is within score tolerance 0.01


@pytest.mark.parametrize(
    ("toml", "error"),
    [
        ('[environments.qa]\nprovider = ""\n', r"provider must be a non-empty string"),
        ('[environments.qa.providers]\nitems = ""\n', "must not be empty"),
        ('[environments.qa.providers]\nitems = { primary = "a", shadow = "a" }\n', "must differ"),
        ('[environments.qa.providers]\nitems = { primary = "a", shadow = "b", extra = 1 }\n', "unknown keys"),
        ('[environments.qa.providers]\nitems = { primary = "a", shadow = "b", tolerance = -1 }\n', "finite and >= 0"),
    ],
    ids=["empty-default", "empty-override", "same-shadow", "unknown-key", "negative-tolerance"],
)
def test_environments_toml_refuses_invalid_provider_config(tmp_path: Path, toml: str, error: str) -> None:
    env_file = tmp_path / "environments.toml"
    env_file.write_text(toml)
    with pytest.raises((TypeError, ValueError), match=error), open_context(Settings.model_validate({"environments": str(env_file), "environment": "qa"})):
        pass


# ---------------------------------------------------------------------------
# 3. Shadow-diff reconciliation
# ---------------------------------------------------------------------------


def test_diff_frames_detects_missing_extra_and_value_diffs_with_tolerances() -> None:
    ds = Dataset("items", Item, source="file", query="items.csv", key=("item_id",))
    primary = frame(ds, {"item_id": "A", "score": 1.0}, {"item_id": "B", "score": 2.0}, {"item_id": "C", "score": 3.0})
    shadow = frame(ds, {"item_id": "A", "score": 1.0001}, {"item_id": "B", "score": 2.5}, {"item_id": "D", "score": 4.0})

    strict = diff_frames(primary, shadow, dataset="items", primary="legacy", shadow="v2", key=("item_id",), as_of_date=AS_OF)
    assert not strict.ok
    assert (strict.matched_rows, strict.only_in_primary, strict.only_in_shadow, strict.value_diffs) == (0, 1, 1, 2)

    tolerant = diff_frames(primary, shadow, dataset="items", primary="legacy", shadow="v2", key=("item_id",), as_of_date=AS_OF, tolerance={"score": 1e-3})
    assert (tolerant.matched_rows, tolerant.only_in_primary, tolerant.only_in_shadow, tolerant.value_diffs) == (1, 1, 1, 1)
    assert tolerant.diffs["kind"].tolist() == ["value_diff", "only_in_primary", "only_in_shadow"]


def test_loader_compare_and_shadow_isolation_on_shadow_failure_and_snapshot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ds = _multi_items()
    legacy = MemorySource({"items_legacy.sql": {"item_id": ["A", "B"], "score": [1.0, 2.0]}})
    v2_diff = MemorySource({"/v2/items": {"itm_cd": ["A", "B"], "raw_score": [100, 300]}})
    v2_broken = MemorySource({"/v2/items": {}}, fail_on={"/v2/items"})

    # Explicit compare
    report = Loader({"legacy_db": legacy, "v2_api": v2_diff}).compare(ds, "legacy", "v2")
    assert not report.ok
    assert report.value_diffs == 1

    # Shadow error never fails the primary load
    seen: list[ShadowReport] = []
    ldr_broken = Loader({"legacy_db": legacy, "v2_api": v2_broken}, providers={"items": ShadowRoute("legacy", "v2")}, on_shadow=seen.append)
    got = ldr_broken.load(ds)
    assert got["item_id"].tolist() == ["A", "B"]
    assert len(seen) == 1
    assert seen[0].error is not None
    assert "backend failure" in seen[0].error

    # Full run saves shadow/items.parquet when diffs exist and records shadow_diffs in run.json
    from types import ModuleType  # noqa: PLC0415

    mod = ModuleType("shadow_model")
    mod.__file__ = str(tmp_path / "model.py")

    class Params(trellis.Params):
        pass

    class Data(Datasets):
        items = ds

    class Results(trellis.Results):
        pass

    mod.Params, mod.Data, mod.Results = Params, Data, Results  # ty: ignore[unresolved-attribute]
    mod.decide = lambda _p, _s, _m: Results()  # ty: ignore[unresolved-attribute]
    monkeypatch.setitem(sys.modules, "shadow_model", mod)

    root = Root.at(tmp_path / "snapshots")
    ldr_shadow = Loader({"legacy_db": legacy, "v2_api": v2_diff}, providers={"items": ShadowRoute("legacy", "v2")})
    ran = run_model(ldr_shadow, root, models.read("shadow_model", mod), {}, as_of_date=AS_OF, portfolio_ids=["P1"], clock=Clock())

    assert ran.ok
    assert ran.info is not None
    assert ran.info.datasets is not None
    assert ran.info.datasets["items"].provider == "legacy"
    assert ran.info.datasets["items"].shadow_diffs == 1
    shadow_file = tmp_path / "snapshots" / str(ran.run_id) / "shadow" / "items.parquet"
    assert shadow_file.exists()
    saved_diffs = pq.read_table(shadow_file).to_pandas()
    assert saved_diffs["kind"].tolist() == ["value_diff"]
    assert saved_diffs["column"].tolist() == ["score"]


# ---------------------------------------------------------------------------
# 4. Canonical PyArrow schema from Row
# ---------------------------------------------------------------------------


def test_arrow_schema_maps_every_row_type_nullability_and_description_and_roundtrips_ipc() -> None:
    schema = arrow_schema(AllTypes)

    assert schema.field("text").type == pa.string()
    assert schema.field("text").nullable is False
    assert schema.field("text").metadata == {b"description": b"Required string column."}
    assert schema.field("text_opt").nullable is True
    assert schema.field("number").type == pa.float64()
    assert schema.field("count").type == pa.int64()
    assert schema.field("count_opt").nullable is True
    assert schema.field("flag").type == pa.bool_()
    assert schema.field("as_of").type == pa.date32()
    assert schema.field("seen_at").type == pa.timestamp("ms", tz="UTC")
    assert schema.field("grade").type == pa.dictionary(pa.int32(), pa.string(), ordered=True)
    assert schema.field("tier").type == pa.dictionary(pa.int32(), pa.int64(), ordered=True)
    assert schema.field("tier").nullable is True
    assert schema.field("active").type == pa.dictionary(pa.int32(), pa.bool_(), ordered=True)

    ds = Dataset("all_types", AllTypes, source="file", query="all.csv", key=("text",))
    assert ds.arrow_schema().equals(schema, check_metadata=True)

    raw: Columns = {
        "text": ["r1", "r2"],
        "text_opt": ["opt", None],
        "number": [1.5, 2.5],
        "number_opt": [0.5, None],
        "count": [1, 2],
        "count_opt": [10, None],
        "flag": [True, False],
        "flag_opt": [False, None],
        "as_of": [date(2026, 10, 16), date(2026, 10, 17)],
        "as_of_opt": [date(2026, 10, 16), None],
        "seen_at": [datetime(2026, 10, 16, 12, 0, tzinfo=UTC), datetime(2026, 10, 17, 12, 0, tzinfo=UTC)],
        "seen_at_opt": [datetime(2026, 10, 16, 12, 0, tzinfo=UTC), None],
        "grade": ["A", "A"],
        "tier": [1, None],
        "active": [True, False],
        "positive": [2.0, 3.0],
    }
    expected_df = ds.to_frame(raw)
    table = ds.to_arrow(raw)
    assert table.schema.equals(schema, check_metadata=False)
    assert table["grade"].combine_chunks().dictionary.to_pylist() == ["A", "B", "C"]

    # Arrow IPC stream round-trip back to validated DataFrame
    sink = pa.BufferOutputStream()
    with pa.ipc.new_stream(sink, table.schema) as writer:
        writer.write_table(table)
    roundtripped = pa.ipc.open_stream(sink.getvalue()).read_all()
    restored_df = ds.to_frame(to_columns(roundtripped))
    pd.testing.assert_frame_equal(expected_df, restored_df, check_dtype=True)

    # Empty table keeps the exact schema
    empty = empty_arrow(AllTypes)
    assert empty.num_rows == 0
    assert empty.schema.equals(schema, check_metadata=False)
    assert to_arrow(AllTypes, expected_df).num_rows == 2


def test_arrow_schema_refuses_row_with_field_validator() -> None:
    class Bad(Row):
        item_id: str

        @field_validator("item_id")
        @classmethod
        def _non_empty(cls, v: str) -> str:
            return v

    with pytest.raises(TypeError, match="validated column-wise"):
        arrow_schema(Bad)


# ---------------------------------------------------------------------------
# 5. Standalone & non-portfolio / undated usability
# ---------------------------------------------------------------------------


def test_loader_load_supports_undated_non_portfolio_needs_batching_and_arrow() -> None:
    checked_rows: list[int] = []

    def positive_scores(df: pd.DataFrame) -> None:
        checked_rows.append(len(df))
        if (df["score"] <= 0).any():
            msg = "non-positive score"
            raise ValueError(msg)

    ds = Dataset("items", Item, source="db", query="items.sql", key=("item_id",), needs={"item_ids": list[str]}, batch_size=2, check=positive_scores)
    src = MemorySource({"items.sql": {"item_id": ["A", "B", "C"], "score": [1.0, 2.0, 3.0]}})
    ldr = Loader({"db": src})

    # Python list need is validated, converted, and batched (2 + 1) with no as_of_date or portfolios
    df = ldr.load(ds, item_ids=["A", "B", "C"])
    assert df["item_id"].tolist() == ["A", "B", "C"]
    assert checked_rows == [3]
    assert [call[1]["item_ids"] for call in src.calls] == [("A", "B"), ("C",)]
    assert all("as_of_date" not in call[1] for call in src.calls)

    # Empty list need short-circuits with zero source calls
    src.calls.clear()
    empty = ldr.load(ds, item_ids=[])
    assert empty.empty
    assert src.calls == []

    # Missing required need fails cleanly
    with pytest.raises(TypeError, match="missing required need 'item_ids'"):
        ldr.load(ds)

    # load_arrow returns canonical Arrow Table
    tbl = ldr.load_arrow(ds, item_ids=["A"])
    assert isinstance(tbl, pa.Table)
    assert tbl.schema.equals(ds.arrow_schema(), check_metadata=False)
    assert tbl.to_pydict() == {"item_id": ["A"], "score": [1.0]}


def test_undated_empty_and_two_arg_check_errors_never_fabricate_date_min() -> None:
    undated = Dataset("items", Item, source="db", query="items.sql", key=("item_id",))
    ldr = Loader({"db": MemorySource({"items.sql": {"item_id": [], "score": []}})})

    with pytest.raises(NotReady, match=r"^items: no rows: has its data landed\?"):
        ldr.load(undated)

    dated_check = Dataset("items", Item, source="db", query="items.sql", key=("item_id",), check=lambda _df, _as_of: None)
    ldr_one = Loader({"db": MemorySource({"items.sql": {"item_id": ["A"], "score": [1.0]}})})
    with pytest.raises(TypeError, match="takes as_of_date, which was not given"):
        ldr_one.load(dated_check)


def test_load_data_runs_non_portfolio_undated_dataset_graph() -> None:
    class Seed(Row):
        item_id: str

    seed = Dataset("seed", Seed, source="db", query="seed.sql", key=("item_id",))
    items = Dataset("items", Item, source="db", query="items.sql", key=("item_id",), needs={"item_ids": list[str]})

    class JobData(Datasets):
        universe = seed
        scores = items.given(item_ids=universe["item_id"])

    src = MemorySource({"seed.sql": {"item_id": ["A", "B"]}, "items.sql": {"item_id": ["A", "B", "C"], "score": [1.0, 2.0, 3.0]}})
    loaded = load_data(Loader({"db": src}), declared(JobData))

    assert loaded.portfolio_ids == []
    assert loaded.frames["items"].to_dict("records") == [{"item_id": "A", "score": 1.0}, {"item_id": "B", "score": 2.0}]
    job_data = JobData(loaded.frames)
    assert job_data.as_of_date is None
    assert job_data.scores["item_id"].tolist() == ["A", "B"]

    # Using AS_OF without as_of_date fails loudly
    needs_date = Dataset("dated", Item, source="db", query="items.sql", key=("item_id",), needs={"item_ids": list[str]}).given(item_ids=compute(lambda _df, _d: ["A"], seed, trellis.AS_OF))
    with pytest.raises(TypeError, match="takes AS_OF, which needs an as_of_date"):
        load_data(Loader({"db": src}), {"universe": seed, "dated": needs_date})


def test_standalone_trellis_load_and_load_arrow_with_env_layers_patches_and_provider(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env_file = tmp_path / "environments.toml"
    env_file.write_text(
        """
[environments.dev.sources.legacy_db]
kind = "toys.adapter:Echo"
rows = { item_id = ["A"], score = [1.0] }

[environments.dev.sources.v2_api]
kind = "toys.adapter:Echo"
rows = { itm_cd = ["A", "B"], raw_score = [150, 250] }
"""
    )
    monkeypatch.setenv("TRELLIS_ENVIRONMENTS", str(env_file))
    monkeypatch.setenv("TRELLIS_ENVIRONMENT", "dev")
    monkeypatch.chdir(tmp_path)

    ds = _multi_items()
    assert trellis.load(ds, env=None).to_dict("records") == [{"item_id": "A", "score": 1.0}]
    assert trellis.load(ds, env=None, provider="v2").to_dict("records") == [{"item_id": "A", "score": 1.5}, {"item_id": "B", "score": 2.5}]

    table = trellis.load_arrow(ds, env=None, provider="v2")
    assert table.schema.equals(ds.arrow_schema(), check_metadata=False)
    assert table.to_pydict() == {"item_id": ["A", "B"], "score": [1.5, 2.5]}

    # Folder layer + patch over standalone Dataset
    (layer_dir := tmp_path / "fixture").mkdir()
    (layer_dir / "items.csv").write_text("item_id,score\nX,5.0\n")
    (patch_dir := tmp_path / "patch").mkdir()
    (patch_dir / "items.csv").write_text("item_id,score\nX,9.0\n")

    patched = trellis.load(ds, env=None, data=layer_dir, patches=patch_dir)
    assert patched.to_dict("records") == [{"item_id": "X", "score": 9.0}]

    # Loader.load also respects environment data folders
    assert Loader({"legacy_db": Rows({}), "file": FileSource()}, layers=[FolderLayer(Root.at(layer_dir))]).load(ds).to_dict("records") == [{"item_id": "X", "score": 5.0}]


def test_diff_frames_handles_unkeyed_empty_nulls_and_bool_vs_int() -> None:
    empty_a = pd.DataFrame({"x": pd.Series(dtype="float64")})
    empty_b = pd.DataFrame({"x": pd.Series(dtype="float64")})
    assert diff_frames(empty_a, empty_b, dataset="e", primary="a", shadow="b", key=()).ok

    left = pd.DataFrame({"val": [1.0, None], "flag": [True, False]})
    right = pd.DataFrame({"val": [1.0, None], "flag": [1, False]})
    report = diff_frames(left, right, dataset="u", primary="a", shadow="b", key=())
    assert not report.ok
    assert report.value_diffs == 1
    assert report.diffs.to_dict("records") == [{"key": '{"row": 0}', "kind": "value_diff", "column": "flag", "primary": "true", "shadow": "1"}]


def test_provider_limits_override_dataset_and_source_limits() -> None:
    from trellis.sources import TooManyRowsError  # noqa: PLC0415

    ds = Dataset("items", Item, key=("item_id",), max_rows=10, providers={"tight": Provider("db", "items.sql", max_rows=1, batch_size=1)})
    src = MemorySource({"items.sql": {"item_id": ["A", "B"], "score": [1.0, 2.0]}})
    ldr = Loader({"db": src})

    assert ldr.batch_size(ds) == 1
    with pytest.raises(TooManyRowsError, match="more than 1 rows"):
        ldr.load(ds)


def test_per_portfolio_multi_provider_dataset_runs_shadow_reconciliation_in_load_data() -> None:
    class Holding(Row):
        portfolio_id: str
        item_id: str
        amount: float

    held = Dataset(
        "held",
        Holding,
        key=("portfolio_id", "item_id"),
        per="portfolio_id",
        providers={"legacy": Provider("legacy_db", "held_legacy.sql"), "p1": Provider("p1_db", "held_p1.sql", rename={"acct": "portfolio_id"})},
    )
    legacy = MemorySource({"held_legacy.sql": {"portfolio_id": ["P1", "P2"], "item_id": ["A", "B"], "amount": [10.0, 20.0]}})
    p1 = MemorySource({"held_p1.sql": {"acct": ["P1", "P2"], "item_id": ["A", "B"], "amount": [10.0, 25.0]}})
    ldr = Loader({"legacy_db": legacy, "p1_db": p1}, providers={"held": ShadowRoute("legacy", "p1")})

    loaded = load_data(ldr, {"held": held}, as_of_date=AS_OF, portfolio_ids=["P1", "P2"])

    assert loaded.frames["held"]["amount"].tolist() == [10.0, 20.0]
    assert loaded.reads["held"].provider == "legacy"
    assert loaded.reads["held"].shadow_diffs == 1
    assert loaded.shadow["held"].value_diffs == 1


def test_load_model_rejects_dataset_only_kwargs() -> None:
    from toys import basic  # noqa: PLC0415

    with pytest.raises(TypeError, match="unexpected keyword arguments"):
        trellis.load(basic, provider="v2")  # ty: ignore[invalid-argument-type] -- testing runtime rejection too
