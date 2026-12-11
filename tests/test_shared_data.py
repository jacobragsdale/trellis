"""What trellis adds to fi-core's datasets: a SQL file's binds checked across every provider, `load_data` on a graph
with no portfolios and with a shadow route, and a standalone dataset loaded with `trellis.load` and `trellis.load_arrow`."""

from collections.abc import Mapping
from contextlib import nullcontext
from pathlib import Path

import pyarrow as pa
import pytest
from builders import Rows
from fi_core.data.layers import FolderLayer
from fi_core.data.loader import Loader
from fi_core.data.source import Bind, Columns
from fi_core.files import FileSource
from fi_core.storage import Root

import trellis
from trellis import Dataset, Provider, Row, ShadowRoute, compute, models
from trellis.contract import Datasets, declared
from trellis.runs import load_data
from trellis.testing import AS_OF, ContractError, check_queries


class Item(Row):
    item_id: str
    """Unique identifier of the item."""
    score: float
    """Numeric score."""


class MemorySource:
    """In-memory source keyed by query string, recording every call's `(query, binds)`."""

    def __init__(self, tables: Mapping[str, Columns], *, fail_on: set[str] | None = None) -> None:
        self.tables = dict(tables)
        self.fail_on = fail_on or set()
        self.calls: list[tuple[str, dict[str, Bind]]] = []

    def fetch(self, given: object, binds: Mapping[str, Bind], /) -> Columns:
        query = str(given)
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
                transform=lambda table: table.set_column(table.schema.get_field_index("score"), "score", pa.array([float(v) / 100.0 for v in table["score"].to_pylist()])),
            ),
        },
    )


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
    mod.Params = type("Params", (trellis.Params,), {})  # ty: ignore[missing-attribute]
    mod.Data = Data  # ty: ignore[missing-attribute]
    mod.Results = type("Results", (trellis.Results,), {})  # ty: ignore[missing-attribute]
    mod.decide = lambda _p, _s, _m: mod.Results()  # ty: ignore[missing-attribute]

    loaded = models.read("fake", mod)
    with pytest.raises(ContractError, match=r"items\[v2\]: v2\.sql never binds \['item_ids'\]"):
        check_queries(loaded)

    from trellis.research import describe  # noqa: PLC0415

    described = describe(loaded)
    assert described["datasets"]["items"]["providers"] == {"legacy": "a", "v2": "b"}  # ty: ignore[invalid-argument-type, not-subscriptable] -- JSON dict
    assert described["datasets"]["items"]["default_provider"] == "legacy"  # ty: ignore[invalid-argument-type, not-subscriptable] -- JSON dict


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

    assert loaded.portfolios == []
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
    monkeypatch.setenv("FI_ENVIRONMENTS", str(env_file))
    monkeypatch.setenv("FI_ENVIRONMENT", "dev")
    monkeypatch.chdir(tmp_path)

    ds = _multi_items()
    assert trellis.load(ds, env_file=None).to_dict("records") == [{"item_id": "A", "score": 1.0}]
    assert trellis.load(ds, env_file=None, provider="v2").to_dict("records") == [{"item_id": "A", "score": 1.5}, {"item_id": "B", "score": 2.5}]

    table = trellis.load_arrow(ds, env_file=None, provider="v2")
    assert table.schema.equals(ds.arrow_schema(), check_metadata=False)
    assert table.to_pydict() == {"item_id": ["A", "B"], "score": [1.5, 2.5]}

    # Folder layer + patch over standalone Dataset
    (layer_dir := tmp_path / "fixture").mkdir()
    (layer_dir / "items.csv").write_text("item_id,score\nX,5.0\n")
    (patch_dir := tmp_path / "patch").mkdir()
    (patch_dir / "items.csv").write_text("item_id,score\nX,9.0\n")

    patched = trellis.load(ds, env_file=None, data=layer_dir, patches=patch_dir)
    assert patched.to_dict("records") == [{"item_id": "X", "score": 9.0}]

    # Loader.load also respects environment data folders
    assert Loader({"legacy_db": Rows({}), "file": FileSource()}, layers=[FolderLayer(Root.at(layer_dir))]).load(ds).to_dict("records") == [{"item_id": "X", "score": 5.0}]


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
