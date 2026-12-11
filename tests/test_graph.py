"""The loading graph: a dataset's needs filled from the datasets loaded before it, by a column, a union of columns or a
function, each dataset starting as soon as what it reads has loaded, its list sent in batches, and the graph checked
when the `Data` class is defined."""

import threading
from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
from datetime import date
from pathlib import Path
from types import ModuleType

import pandas as pd
import pytest
from fi_core.data.dataset import Dataset as CoreDataset
from fi_core.data.loader import Loader, Policy
from fi_core.data.source import Bind, Columns
from fi_core.files import FileSource

import trellis
from trellis import models
from trellis.runs import load_data
from trellis.schema import Id, Row
from trellis.testing import AS_OF, ContractError, check_queries


class Holding(Row):
    portfolio_id: Id
    item_id: Id


class Item(Row):
    item_id: Id
    issuer: str


class Issuer(Row):
    issuer: str
    score: float


class Count(Row):
    day: date
    items: int


class Answers:
    """A source that answers each query with a function of its binds, and records every call, in the order made."""

    def __init__(self, answers: Mapping[str, Callable[[Mapping[str, Bind]], Answer]]) -> None:
        self.answers, self.calls, self.lock = answers, list[tuple[str, dict[str, Bind]]](), threading.Lock()

    def fetch(self, query: object, binds: Mapping[str, Bind], /) -> Columns:
        with self.lock:
            self.calls.append((str(query), dict(binds)))
        return {name: list(values) for name, values in self.answers[str(query)](binds).items()}

    def read_only(self) -> nullcontext[Answers]:
        return nullcontext(self)

    def binds(self, query: str) -> list[dict[str, Bind]]:
        return [binds for called, binds in self.calls if called == query]


HOLDINGS = trellis.Dataset("holdings", Holding, source="db", query="holdings", key=("portfolio_id", "item_id"), per="portfolio_id")
ITEMS = trellis.Dataset("items", Item, source="db", query="items", key=("item_id",), needs={"item_ids": list[str]})
ISSUERS = trellis.Dataset("issuers", Issuer, source="db", query="issuers", key=("issuer",), needs={"issuers": list[str]})
WATCHED = trellis.Dataset("watched", Item, source="db", query="watched", key=("item_id",))
COUNTS = trellis.Dataset("counts", Count, source="db", query="counts", key=("day",), needs={"days": list[date]})

HELD = {"P1": ["A", "B"], "P2": ["B", "C"]}
type Answer = Mapping[str, Sequence[object]]
"""What a query answers: a list of values by column."""
ISSUER_OF = {"A": "X", "B": "Y", "C": "X", "D": "Z"}


def holdings(binds: Mapping[str, Bind]) -> Answer:
    rows = [(p, item) for p in binds["portfolios"] for item in HELD.get(str(p), [])]  # ty: ignore[not-iterable] -- a batch of ids
    return {"portfolio_id": [p for p, _ in rows], "item_id": [item for _, item in rows]}


def items(binds: Mapping[str, Bind]) -> Answer:
    wanted = list(binds["item_ids"])  # ty: ignore[invalid-argument-type] -- a list need
    return {"item_id": wanted, "issuer": [ISSUER_OF[str(item)] for item in wanted]}


def issuers(binds: Mapping[str, Bind]) -> Answer:
    wanted = list(binds["issuers"])  # ty: ignore[invalid-argument-type] -- a list need
    return {"issuer": wanted, "score": [1.0] * len(wanted)}


def source(**more: Callable[[Mapping[str, Bind]], Answer]) -> Answers:
    return Answers({"holdings": holdings, "items": items, "issuers": issuers, "watched": lambda _: {"item_id": ["D"], "issuer": ["Z"]}} | more)


def load(data: type[trellis.Datasets], answers: Answers, *, batch_size: int = 1000) -> dict[str, pd.DataFrame]:
    from trellis.contract import declared  # noqa: PLC0415

    return load_data(Loader({"db": answers, "file": FileSource()}, policies={"db": Policy(batch_size=batch_size)}), declared(data), AS_OF, ["P1", "P2"]).frames


def test_a_chain_of_three_datasets_each_takes_what_the_one_before_it_loaded() -> None:
    class Data(trellis.Datasets):
        holdings = HOLDINGS
        items = ITEMS.given(item_ids=holdings["item_id"])
        issuers = ISSUERS.given(issuers=items["issuer"])

    answers = source()

    frames = load(Data, answers)

    assert answers.binds("items") == [{"as_of_date": AS_OF, "item_ids": ("A", "B", "C")}]  # distinct, first seen first
    assert answers.binds("issuers") == [{"as_of_date": AS_OF, "issuers": ("X", "Y")}]
    assert frames["issuers"]["issuer"].tolist() == ["X", "Y"]
    assert [query for query, _ in answers.calls] == ["holdings", "items", "issuers"]


def test_a_union_of_columns_fills_a_need_with_the_distinct_values_of_all_of_them() -> None:
    class Data(trellis.Datasets):
        holdings = HOLDINGS
        watched = WATCHED
        items = ITEMS.given(item_ids=holdings["item_id"] | watched["item_id"])

    answers = source()

    load(Data, answers)

    assert answers.binds("items") == [{"as_of_date": AS_OF, "item_ids": ("A", "B", "C", "D")}]


def issuers_held(holdings: pd.DataFrame, items: pd.DataFrame) -> list[str]:
    """The issuers of the items held, but not issuer Y's."""
    joined = holdings.merge(items, on="item_id", validate="many_to_one")
    return [issuer for issuer in joined["issuer"] if issuer != "Y"]


def test_a_function_of_frames_fills_a_need() -> None:
    class Data(trellis.Datasets):
        holdings = HOLDINGS
        items = ITEMS.given(item_ids=holdings["item_id"])
        issuers = ISSUERS.given(issuers=trellis.compute(issuers_held, holdings, items))

    answers = source()

    load(Data, answers)

    assert answers.binds("issuers") == [{"as_of_date": AS_OF, "issuers": ("X",)}]


def week_before(as_of_date: date, holdings: pd.DataFrame) -> list[date]:
    return [as_of_date - pd.Timedelta(days=n) for n in range(len(holdings))]


def test_a_function_that_takes_the_as_of_date_is_given_it_where_it_sits_among_its_inputs() -> None:
    class Data(trellis.Datasets):
        holdings = HOLDINGS
        counts = COUNTS.given(days=trellis.compute(week_before, trellis.AS_OF, holdings))

    answers = source(counts=lambda binds: {"day": list(binds["days"]), "items": [1] * len(binds["days"])})  # ty: ignore[invalid-argument-type] -- a list need

    frames = load(Data, answers)

    assert answers.binds("counts")[0]["days"] == (date(2026, 10, 16), date(2026, 10, 15), date(2026, 10, 14), date(2026, 10, 13))
    assert len(frames["counts"]) == 4


def test_an_empty_list_makes_no_call_and_an_empty_frame_whatever_empty_says() -> None:
    def nothing_held(binds: Mapping[str, Bind]) -> Answer:  # noqa: ARG001
        return {"portfolio_id": [], "item_id": []}

    class Data(trellis.Datasets):
        holdings = HOLDINGS
        items = ITEMS.given(item_ids=holdings["item_id"])

    answers = source(holdings=nothing_held)

    frames = load(Data, answers)

    assert answers.binds("items") == []
    assert frames["items"].empty
    assert list(frames["items"].columns) == ["item_id", "issuer"]
    assert ITEMS.empty is None  # not "allow", and still no failure


def test_a_list_is_sent_in_batches_of_one_where_the_source_takes_one_id_a_call() -> None:
    class Data(trellis.Datasets):
        holdings = HOLDINGS
        items = ITEMS.given(item_ids=holdings["item_id"])

    answers = source()

    frames = load(Data, answers, batch_size=1)

    assert sorted(str(binds["item_ids"]) for binds in answers.binds("items")) == ["('A',)", "('B',)", "('C',)"]
    assert [binds["portfolios"] for binds in answers.binds("holdings")] == [("P1",), ("P2",)]
    assert frames["items"]["item_id"].tolist() == ["A", "B", "C"]  # joined, in batch order, and keyed across batches


def test_two_datasets_that_need_nothing_of_each_other_load_at_once() -> None:
    """Each answer waits at a barrier for the other: neither can return unless both are in flight together."""
    barrier = threading.Barrier(2, timeout=5)

    def together(columns: Answer) -> Callable[[Mapping[str, Bind]], Answer]:
        def answer(binds: Mapping[str, Bind]) -> Answer:  # noqa: ARG001
            barrier.wait()
            return columns

        return answer

    class Data(trellis.Datasets):
        watched = WATCHED
        listed = trellis.Dataset("listed", Item, source="db", query="listed", key=("item_id",))

    answers = source(watched=together({"item_id": ["D"], "issuer": ["Z"]}), listed=together({"item_id": ["A"], "issuer": ["X"]}))

    frames = load(Data, answers)

    assert {query for query, _ in answers.calls} == {"watched", "listed"}
    assert (len(frames["watched"]), len(frames["listed"])) == (1, 1)


def test_a_failed_function_fails_the_load_naming_the_need() -> None:
    def broken(holdings: pd.DataFrame) -> list[str]:  # noqa: ARG001 -- fails before it reads them
        msg = "no issuer column"
        raise KeyError(msg)

    class Data(trellis.Datasets):
        holdings = HOLDINGS
        issuers = ISSUERS.given(issuers=trellis.compute(broken, holdings))

    with pytest.raises(KeyError, match="no issuer column") as failed:
        load(Data, source())

    assert any("while filling need issuers of dataset issuers" in note for note in failed.value.__notes__)


def test_a_function_whose_value_is_not_the_needs_type_fails_naming_both() -> None:
    class Data(trellis.Datasets):
        holdings = HOLDINGS
        counts = COUNTS.given(days=trellis.compute(lambda _: ["not a date"], holdings))

    with pytest.raises(TypeError, match=r"dataset counts: need days is list\[datetime.date\], and what fills it gave \['not a date'\]"):
        load(Data, source())


def define(**datasets: CoreDataset) -> type[trellis.Datasets]:
    return type("Data", (trellis.Datasets,), dict(datasets))


@pytest.mark.parametrize(
    ("build", "error"),
    [
        (lambda: define(holdings=HOLDINGS, items=ITEMS), r"Data.items: dataset items needs \['item_ids'\]: fill each with items = ITEMS.given\(item_ids=...\)"),
        (lambda: define(items=ITEMS.given(item_ids=HOLDINGS["item_id"])), "need item_ids is filled from dataset holdings, which Data does not read: add it"),
        (lambda: HOLDINGS["security_id"], r"dataset holdings has no column 'security_id': its columns are \['portfolio_id', 'item_id'\]"),
        (lambda: ITEMS.given(item_ids=COUNTS["items"]), r"need item_ids is list\[str\], which counts\[\"items\"\] cannot fill"),
        (lambda: COUNTS.given(days=HOLDINGS["item_id"]), r"need days is list\[datetime.date\], which holdings\[\"item_id\"\] cannot fill"),
        (lambda: ITEMS.given(ids=HOLDINGS["item_id"]), r"dataset items: it has no need named \['ids'\]; its needs are \['item_ids'\]"),
        (
            lambda: define(items=ITEMS.given(item_ids=ISSUERS["issuer"]), issuers=ISSUERS.given(issuers=ITEMS["issuer"])),
            "Data: its datasets' needs form a cycle, items -> issuers -> items: no dataset can load first",
        ),
        (lambda: trellis.Dataset("two", Item, source="db", query="q", key=("item_id",), needs={"a": list[str], "b": list[str]}), r"two list needs, \['a', 'b'\], and no per: say which"),
        (lambda: trellis.Dataset("dated", Item, source="db", query="q", key=("item_id",), needs={"portfolios": list[str]}), r"\['portfolios'\] are binds the run's scope gives, not needs"),
        (lambda: trellis.Dataset("odd", Item, source="db", query="q", key=("item_id",), needs={"ids": set[str]}), "a need is one of str, int, float, date and datetime, or list"),
        (
            lambda: define(portfolios=trellis.Dataset("portfolios", Holding, source="db", query="q", key=("portfolio_id",), needs={"day": date}).given(day=trellis.compute(date.today))),
            "the listing of the model's portfolios takes only the as-of date, and needs nothing",
        ),
    ],
    ids=["unfilled", "not-read", "no-column", "wrong-element-type", "scalar-from-column", "unknown-need", "cycle", "two-lists", "reserved", "bad-type", "listing"],
)
def test_a_graph_that_cannot_load_is_refused_when_it_is_defined(build: Callable[[], object], error: str) -> None:
    with pytest.raises((TypeError, KeyError), match=error):
        build()


def test_a_dataset_replaced_by_a_file_still_resolves_by_name(tmp_path: Path) -> None:
    (tmp_path / "holdings.csv").write_text("portfolio_id,item_id\nP1,A\n")

    class Data(trellis.Datasets):
        holdings = HOLDINGS.file(tmp_path / "holdings.csv")
        items = ITEMS.given(item_ids=holdings["item_id"])

    answers = source()

    frames = load(Data, answers)

    assert answers.binds("items") == [{"as_of_date": AS_OF, "item_ids": ("A",)}]
    assert frames["items"]["issuer"].tolist() == ["X"]


def model_with_sql(tmp_path: Path, sql: str) -> ModuleType:
    (query := tmp_path / "items.sql").write_text(sql)
    module = ModuleType("sqltoy")

    class Data(trellis.Datasets):
        holdings = HOLDINGS
        items = trellis.Dataset("items", Item, source="db", query=query, key=("item_id",), needs={"item_ids": list[str]}).given(item_ids=holdings["item_id"])

    class Results(trellis.Results):
        pass

    vars(module).update(Params=trellis.Params, Data=Data, Results=Results, decide=lambda portfolio, shared, params: Results())  # noqa: ARG005
    return module


def test_the_contract_tests_pass_a_sql_file_that_binds_what_its_dataset_takes(tmp_path: Path) -> None:
    check_queries(models.read("sqltoy", model_with_sql(tmp_path, "SELECT item_id, issuer FROM items WHERE item_id IN (SELECT id FROM OPENJSON(%(item_ids)s) WITH (id VARCHAR(64) '$'))")))


@pytest.mark.parametrize(
    ("sql", "error"),
    [
        ("SELECT item_id, issuer FROM items -- %(item_ids)s is in a comment\n", r"items.sql never binds \['item_ids'\], which it takes"),
        ("SELECT item_id, issuer FROM items WHERE item_id IN (:item_ids) AND region = :region", r"items.sql binds \['region'\], which it is not given"),
    ],
    ids=["never-binds-a-need", "binds-what-is-not-given"],
)
def test_the_contract_tests_fail_a_sql_file_that_does_not_bind_what_its_dataset_takes(tmp_path: Path, sql: str, error: str) -> None:
    with pytest.raises(ContractError, match=error):
        check_queries(models.read("sqltoy", model_with_sql(tmp_path, sql)))
