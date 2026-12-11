"""Sources by name, from an environments file: `${VAR}` read when a source is first used, adapter classes named by
their path, transient failures retried and then unavailable, the load's deadline, and the exit code of each kind of
failure."""

import threading
import time
from collections.abc import Mapping
from contextlib import nullcontext
from datetime import date
from pathlib import Path
from typing import override

import pytest
from builders import Rows
from fi_core.data.loader import Loader, Policy
from fi_core.data.source import Bind, Columns, Transient
from toys.basic import ITEMS, POSITIONS

import trellis
from trellis.cli import main
from trellis.context import open_context
from trellis.runs import load_data, today
from trellis.settings import Settings
from trellis.testing import AS_OF, frame

ROWS = {"item_id": ["A"], "score": [1.0]}


class Flaky:
    """A source that fails transiently `failures` times, then answers."""

    def __init__(self, failures: int) -> None:
        self.failures, self.calls = failures, 0

    def fetch(self, query: object, binds: Mapping[str, Bind], /) -> Columns:  # noqa: ARG002
        self.calls += 1
        if self.calls <= self.failures:
            msg = "connection reset"
            raise Transient(msg)
        return {"item_id": ["A"], "score": [1.0]}

    def read_only(self) -> nullcontext[Flaky]:
        return nullcontext(self)


def flaky_loader(source: Flaky, retries: int) -> Loader:
    return Loader({"oracle": source}, policies={"oracle": Policy(retries=retries)}, wait=lambda _: 0.0)


def test_a_transient_failure_is_retried_and_the_retry_is_recorded() -> None:
    source = Flaky(failures=1)

    loaded = load_data(flaky_loader(source, retries=2), {"items": ITEMS}, AS_OF, ["P1"])

    assert loaded.frames["items"]["item_id"].tolist() == ["A"]
    assert (source.calls, loaded.reads["items"].retries) == (2, 1)


def test_retries_that_run_out_fail_the_load_as_unavailable() -> None:
    source = Flaky(failures=10)

    with pytest.raises(trellis.Unavailable, match="oracle failed 3 times, its retries spent, loading items: connection reset"):
        load_data(flaky_loader(source, retries=2), {"items": ITEMS}, AS_OF, ["P1"])

    assert source.calls == 3


def test_an_error_that_is_not_transient_is_not_retried() -> None:
    class Broken(Flaky):
        @override
        def fetch(self, query: object, binds: Mapping[str, Bind], /) -> Columns:
            self.calls += 1
            msg = "ORA-00942: table or view does not exist"
            raise RuntimeError(msg)

    source = Broken(failures=0)

    with pytest.raises(RuntimeError, match="ORA-00942"):
        load_data(flaky_loader(source, retries=2), {"items": ITEMS}, AS_OF, ["P1"])
    assert source.calls == 1


def test_a_load_that_passes_its_deadline_fails_as_unavailable() -> None:
    released = threading.Event()

    class Hung(Flaky):
        @override
        def fetch(self, query: object, binds: Mapping[str, Bind], /) -> Columns:
            released.wait(5)
            return {"item_id": [], "score": []}

    start = time.monotonic()
    try:
        with pytest.raises(trellis.Unavailable, match=r"the load passed its deadline of 0\.2 seconds"):
            load_data(Loader({"oracle": Hung(0)}, deadline_s=0.2), {"items": ITEMS}, AS_OF, ["P1"])
        assert time.monotonic() - start < 2
    finally:
        released.set()


def environments(tmp_path: Path, text: str) -> Path:
    (path := tmp_path / "environments.toml").write_text(text)
    return path


def settings(path: Path | str, environment: str = "test", **values: object) -> Settings:
    return Settings.model_validate({"environments": str(path), "environment": environment} | values)


ECHO = """
[environments.test.sources.oracle]
kind = "toys.adapter:Echo"
rows = { item_id = ["A", "B"], score = [1.0, 2.0] }
"""


def test_a_source_of_an_adapter_class_named_by_its_path_answers_with_an_arrow_table(tmp_path: Path) -> None:
    with open_context(settings(environments(tmp_path, ECHO))) as ctx:
        items = ctx.loader.load(ITEMS, as_of_date=AS_OF)

    assert items.to_dict("records") == [{"item_id": "A", "score": 1.0}, {"item_id": "B", "score": 2.0}]


def test_the_environments_file_may_be_a_file_a_package_ships() -> None:
    with open_context(settings("toys:environments.toml")) as ctx:
        assert ctx.loader.load(ITEMS, as_of_date=AS_OF)["item_id"].tolist() == ["A", "B"]


CREDENTIALS = """
[environments.test.sources.mssql]
kind = "mssql"
connection_string = "${USED_CONNECTION_STRING}"

[environments.test.sources.oracle]
kind = "oracle"
dsn = "oracle-test.contoso.com:1521/X"
user = "trellis"
password = "${UNUSED_PASSWORD}"
"""


def test_an_unset_variable_fails_a_source_that_is_used_naming_it_and_not_one_that_is_not(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("USED_CONNECTION_STRING", raising=False)
    monkeypatch.delenv("UNUSED_PASSWORD", raising=False)
    path = environments(tmp_path, CREDENTIALS)

    with open_context(settings(path)) as ctx, pytest.raises(LookupError, match=r"\[environments.test.sources.mssql\] needs \$\{USED_CONNECTION_STRING\}, which is not set"):
        ctx.loader.load(POSITIONS, as_of_date=AS_OF, portfolios=("P1",))

    with open_context(settings(path)) as ctx:  # opens no source until one is read: oracle's password is never asked for
        assert ctx.loader.load(trellis.Dataset("files", ITEMS.row, source="file", query=str(write_items(tmp_path)), key=("item_id",)), as_of_date=AS_OF)["item_id"].tolist() == ["A"]


def write_items(tmp_path: Path) -> Path:
    frame(ITEMS, {"item_id": "A", "score": 1.0}).to_csv(path := tmp_path / "items.csv", index=False)
    return path


@pytest.mark.parametrize(
    ("text", "error"),
    [
        pytest.param(
            '[environments.test.sources.warehouse]\nkind = "postgres"\n',
            "kind 'postgres' is none of",
            marks=pytest.mark.xfail(strict=True, reason="fi-core 0.2.0 checks a destination's kind as it reads the file, and no longer a source's"),
        ),
        ('[environments.test.sources.file]\nkind = "file"\n', "the source named file always exists"),
        ('[environments.test.sources.warehouse]\nkind = "mssql"\nretries = -1\n', "retries"),
    ],
    ids=["unknown-kind", "file", "bad-limit"],
)
def test_an_environments_file_that_defines_a_source_wrongly_is_refused_naming_it(tmp_path: Path, text: str, error: str) -> None:
    with pytest.raises(ValueError, match=error), open_context(settings(environments(tmp_path, text))):
        pass


def test_an_environment_the_file_lacks_names_those_it_has(tmp_path: Path) -> None:
    with pytest.raises(LookupError, match=r"has no environment 'prod': it has \['test'\]"), open_context(settings(environments(tmp_path, ECHO), "prod")):
        pass


def test_a_setting_of_trellis_0_2_is_refused_saying_where_it_goes_now(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TRELLIS_MSSQL__CONNECTION_STRING", "Server=sql.contoso.com")

    with pytest.raises(ValueError, match=r"TRELLIS_MSSQL__\* are settings of trellis 0.2: define each source in the environments file"), open_context(Settings()):
        pass


def test_today_is_the_date_in_the_timezone_the_settings_name() -> None:
    assert Settings.model_validate({"timezone": "Asia/Tokyo"}).timezone == "Asia/Tokyo"
    assert isinstance(today("Asia/Tokyo"), date)
    with pytest.raises(ValueError, match="is not a timezone"):
        Settings.model_validate({"timezone": "Mars/Olympus"})


@pytest.fixture
def cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """`trellis run` of a toy, with its params and a snapshot root, to which a test adds its data."""
    monkeypatch.setenv("TRELLIS_SNAPSHOT_ROOT", str(tmp_path / "snapshots"))
    (params := tmp_path / "params.json").write_text("{}")
    return ["--params", str(params), "--as-of", "2026-10-16", "--portfolios", "P1"]


def fixture(tmp_path: Path, items: str) -> str:
    (data := tmp_path / "data").mkdir(exist_ok=True)
    (data / "items.csv").write_text(items)
    return str(data)


def test_a_dataset_that_is_not_ready_exits_3(cli: list[str], tmp_path: Path) -> None:
    assert main(["run", "toys.strict", *cli, "--data", fixture(tmp_path, "item_id,score,seen_at\n")]) == 3


def test_a_source_that_is_down_exits_4(cli: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    text = '[environments.test.sources.mssql]\nkind = "toys.adapter:Down"\nretries = 0\n\n[environments.test.sources.oracle]\nkind = "toys.adapter:Down"\nretries = 0\n'
    monkeypatch.setenv("TRELLIS_ENVIRONMENTS", str(environments(tmp_path, text)))
    monkeypatch.setenv("TRELLIS_ENVIRONMENT", "test")

    assert main(["run", "toys.basic", *cli]) == 4


def test_invalid_data_exits_5(cli: list[str], tmp_path: Path) -> None:
    assert main(["run", "toys.strict", *cli, "--data", fixture(tmp_path, "item_id,score,seen_at\nA,one,\n")]) == 5


def test_any_other_failure_exits_1(cli: list[str]) -> None:
    assert main(["run", "toys.basic", *cli]) == 1  # its sources are defined nowhere


def test_the_rows_a_source_returns_may_be_columns_or_an_arrow_table() -> None:
    import pyarrow as pa  # noqa: PLC0415

    class Arrow(Flaky):
        @override
        def fetch(self, query: object, binds: Mapping[str, Bind], /) -> pa.Table:
            return pa.table(ROWS)

    assert Loader({"oracle": Arrow(0)}).load(ITEMS, as_of_date=AS_OF).to_dict("records") == [{"item_id": "A", "score": 1.0}]
    assert Loader({"oracle": Rows({ITEMS: frame(ITEMS, {"item_id": "A", "score": 1.0})})}).load(ITEMS, as_of_date=AS_OF)["score"].tolist() == [1.0]


def test_a_source_of_the_file_kind_is_read_once_whatever_its_batch_size_and_cut_to_the_runs_portfolios(tmp_path: Path) -> None:
    """A file answers every call with every row, so batches of its lists would read the same rows again."""
    (tmp_path / "positions.csv").write_text("portfolio_id,item_id,amount\nP1,A,1\nP2,B,2\nP3,C,3\nP4,D,4\n")
    (tmp_path / "items.csv").write_text("item_id,score\nA,1\nB,2\nC,3\nD,4\n")
    text = f'[environments.test.sources.feeds]\nkind = "file"\nroot = "{tmp_path}"\nbatch_size = 1\n'

    class Data(trellis.Datasets):
        positions = trellis.Dataset("positions", POSITIONS.row, source="feeds", query="positions.csv", key=("portfolio_id", "item_id"), per="portfolio_id")
        items = trellis.Dataset("items", ITEMS.row, source="feeds", query="items.csv", key=("item_id",), needs={"item_ids": list[str]}).given(item_ids=positions["item_id"])

    from trellis.contract import declared  # noqa: PLC0415

    with open_context(settings(environments(tmp_path, text))) as ctx:
        loaded = load_data(ctx.loader, declared(Data), AS_OF, ["P1", "P2", "P3"])

    assert loaded.frames["positions"]["portfolio_id"].tolist() == ["P1", "P2", "P3"]
    assert loaded.frames["items"]["item_id"].tolist() == ["A", "B", "C", "D"]  # a file does not filter on a need


def test_an_environments_data_folders_answer_its_sql_datasets_from_files_with_no_source_defined(tmp_path: Path) -> None:
    """How a laptop's `dev` environment serves datasets whose queries are SQL files: no warehouse is defined at all."""
    (mock := tmp_path / "mock" / "warehouse").mkdir(parents=True)
    frame(POSITIONS, {"portfolio_id": "P1", "item_id": "A", "amount": 1.0}, {"portfolio_id": "P2", "item_id": "B", "amount": 2.0}).to_csv(mock / "positions.csv", index=False)
    frame(ITEMS, {"item_id": "A", "score": 1.0}).to_csv(mock / "items.csv", index=False)
    path = environments(tmp_path, '[environments.test]\ndata = ["mock/warehouse"]\n')

    with open_context(settings(path)) as ctx:
        loaded = load_data(ctx.loader, {"positions": POSITIONS, "items": ITEMS}, AS_OF, ["P1"])

    assert loaded.frames["positions"]["portfolio_id"].tolist() == ["P1"]  # cut to the run's portfolios, as any layer is
    assert {name: read.layer for name, read in loaded.reads.items()} == {"items": f"folder:{mock}", "positions": f"folder:{mock}"}
    with pytest.raises(FileNotFoundError, match=r"data folder mock/missing is not a folder"), open_context(settings(environments(tmp_path, '[environments.test]\ndata = ["mock/missing"]\n'))):
        pass
