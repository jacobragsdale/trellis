"""The cache seam: a `Loader` given a `Cache` answers a `cacheable` dataset from it, by `Dataset.cache_key`, before its
source, records the cache as what answered it, and keeps only loads that passed validation and `check`."""

from collections.abc import Mapping
from contextlib import nullcontext
from datetime import date

import pandas as pd
import pytest
from pandas.testing import assert_frame_equal

from trellis import Dataset, Provider, Row
from trellis.data.dataset import Check
from trellis.data.loader import Cache, Loader, Reads, load_data
from trellis.errors import InvalidData, NotReady
from trellis.sources import Bind, Columns

AS_OF = date(2026, 12, 4)


class Item(Row):
    item_id: str
    score: float


class Wider(Row):
    item_id: str
    score: float
    weight: float = 0.0


class Listed(Row):
    portfolio_id: str


class Holding(Row):
    portfolio_id: str
    item_id: str


class Tables:
    """A source answering each query with its columns, a batch of portfolios with their rows alone, recording each call."""

    def __init__(self, tables: Mapping[str, Columns]) -> None:
        self.tables = dict(tables)
        self.calls: list[tuple[str, dict[str, Bind]]] = []

    def fetch(self, query: str, binds: Mapping[str, Bind]) -> Columns:
        self.calls.append((query, dict(binds)))
        columns = self.tables[query]
        if isinstance(ids := binds.get("portfolios"), tuple) and "portfolio_id" in columns:
            keep = [i for i, value in enumerate(columns["portfolio_id"]) if value in ids]
            return {column: [values[i] for i in keep] for column, values in columns.items()}
        return {column: list(values) for column, values in columns.items()}

    def read_only(self) -> nullcontext[Tables]:
        return nullcontext(self)


class MemoryCache:
    """A cache in a dict, recording each key it was asked for and each key it kept."""

    name = "memory"

    def __init__(self) -> None:
        self.frames: dict[str, pd.DataFrame] = {}
        self.gets: list[str] = []
        self.puts: list[str] = []

    def get(self, key: str, dataset: Dataset) -> pd.DataFrame | None:  # noqa: ARG002 -- the protocol's: a backend may key by dataset
        self.gets.append(key)
        return self.frames.get(key)

    def put(self, key: str, dataset: Dataset, frame: pd.DataFrame) -> None:  # noqa: ARG002 -- the protocol's
        self.puts.append(key)
        self.frames[key] = frame


ITEMS: dict[str, Columns] = {"items.sql": {"item_id": ["A", "B"], "score": [1.0, 2.0]}}


def items(*, cacheable: bool = False, check: Check | None = None) -> Dataset:
    return Dataset("items", Item, source="db", query="items.sql", key=("item_id",), cacheable=cacheable, check=check)


def test_the_fake_cache_meets_the_protocol() -> None:
    cache: Cache = MemoryCache()  # ty checks the fake against the protocol here
    assert cache.name == "memory"


def test_a_dataset_that_is_not_cacheable_never_touches_the_cache() -> None:
    source, cache = Tables(ITEMS), MemoryCache()
    loader = Loader({"db": source}, cache=cache)

    loader.load(items(), as_of_date=AS_OF)
    loader.load(items(), as_of_date=AS_OF)

    assert len(source.calls) == 2
    assert (cache.gets, cache.puts) == ([], [])


def test_a_cache_hit_skips_the_source_and_records_the_cache_as_what_answered() -> None:
    source, cache, reads = Tables(ITEMS), MemoryCache(), Reads()
    dataset = items(cacheable=True)
    loader = Loader({"db": source}, cache=cache, reads=reads)

    first = loader.load(dataset, as_of_date=AS_OF)
    assert len(source.calls) == 1
    assert (read := reads.get("items")) is not None
    assert read.layer == "source"

    second = Loader({"db": source}, cache=cache, reads=(hit := Reads())).load(dataset, as_of_date=AS_OF)

    assert len(source.calls) == 1
    assert_frame_equal(second, first)
    assert (cached := hit.get("items")) is not None
    assert cached.model_dump(include={"layer", "rows", "source", "fetched_at"}) == {"layer": "cache:memory", "rows": 2, "source": None, "fetched_at": None}


def test_fresh_reads_the_source_and_neither_consults_nor_populates_the_cache() -> None:
    source, cache = Tables(ITEMS), MemoryCache()
    dataset = items(cacheable=True)
    loader = Loader({"db": source}, cache=cache)
    loader.load(dataset, as_of_date=AS_OF)
    assert (len(cache.gets), len(cache.puts)) == (1, 1)

    loader.load(dataset, fresh=True, as_of_date=AS_OF)

    assert len(source.calls) == 2
    assert (len(cache.gets), len(cache.puts)) == (1, 1)


@pytest.mark.parametrize(
    ("case", "rows", "check", "error"),
    [
        ("no rows", {"item_id": [], "score": []}, None, NotReady),
        ("an invalid row", {"item_id": ["A"], "score": ["not a number"]}, None, InvalidData),
        ("a failed check", {"item_id": ["A"], "score": [-1.0]}, "negative", InvalidData),
        ("a check that says not ready", {"item_id": ["A"], "score": [1.0]}, "stale", NotReady),
    ],
)
def test_a_load_that_is_not_ready_or_invalid_is_never_kept(case: str, rows: Columns, check: str | None, error: type[Exception]) -> None:
    def rule(frame: pd.DataFrame) -> None:
        if check == "negative" and (frame["score"] < 0).any():
            raise ValueError(case)
        if check == "stale":
            raise NotReady(case)

    cache = MemoryCache()
    loader = Loader({"db": Tables({"items.sql": rows})}, cache=cache)

    with pytest.raises(error):
        loader.load(items(cacheable=True, check=rule), as_of_date=AS_OF)

    assert len(cache.gets) == 1
    assert cache.puts == []


def test_cache_key_is_deterministic_and_ignores_bind_order_and_list_or_tuple() -> None:
    one = items().cache_key("legacy", {"as_of_date": AS_OF, "ids": ("A", "B")})
    other = items().cache_key("legacy", {"ids": ["A", "B"], "as_of_date": AS_OF})

    assert one == other
    assert len(one) == 64
    assert int(one, 16) >= 0


BASE = ("legacy", {"as_of_date": AS_OF, "ids": ("A", "B")})


@pytest.mark.parametrize(
    ("dataset", "provider", "binds"),
    [
        (Dataset("items", Wider, source="db", query="items.sql", key=("item_id",)), *BASE),
        (Dataset("scores", Item, source="db", query="items.sql", key=("item_id",)), *BASE),
        (items(), "v2", BASE[1]),
        (items(), None, BASE[1]),
        (items(), "legacy", {"as_of_date": date(2026, 12, 3), "ids": ("A", "B")}),
        (items(), "legacy", {"as_of_date": AS_OF.isoformat(), "ids": ("A", "B")}),
        (items(), "legacy", {"as_of_date": AS_OF, "ids": ("A",)}),
        (items(), "legacy", {"as_of_date": AS_OF, "ids": ("B", "A")}),
        (items(), "legacy", {"as_of_date": AS_OF}),
    ],
    ids=["schema", "name", "provider", "no-provider", "as-of", "date-as-text", "fewer-ids", "id-order", "fewer-binds"],
)
def test_cache_key_changes_with_schema_name_provider_and_binds(dataset: Dataset, provider: str | None, binds: Mapping[str, object]) -> None:
    assert dataset.cache_key(provider, binds) != items().cache_key(*BASE)


def test_cache_key_refuses_a_bind_no_key_can_hold() -> None:
    with pytest.raises(TypeError, match="bind ids="):
        items().cache_key(None, {"ids": {"A"}})


def test_a_loads_provider_is_part_of_its_key() -> None:
    multi = Dataset("items", Item, key=("item_id",), cacheable=True, providers={"legacy": Provider(source="db", query="items.sql"), "v2": Provider(source="db", query="items.sql")})
    source, cache = Tables(ITEMS), MemoryCache()

    Loader({"db": source}, cache=cache).load(multi, as_of_date=AS_OF)
    Loader({"db": source}, cache=cache, default_provider="v2").load(multi, as_of_date=AS_OF)

    assert len(source.calls) == 2
    assert len(set(cache.puts)) == 2


def test_a_runs_load_answers_cacheable_datasets_from_the_cache_and_records_it() -> None:
    listing = Dataset("portfolios", Listed, source="db", query="portfolios.sql", key=("portfolio_id",))
    holdings = Dataset("holdings", Holding, source="db", query="holdings.sql", key=("portfolio_id", "item_id"), per="portfolio_id", cacheable=True)
    datasets = {"portfolios": listing, "holdings": holdings}
    source = Tables({"portfolios.sql": {"portfolio_id": ["P1", "P2"]}, "holdings.sql": {"portfolio_id": ["P1", "P2", "P3"], "item_id": ["A", "B", "C"]}})
    cache = MemoryCache()
    loader = Loader({"db": source}, cache=cache)

    first = load_data(loader, datasets, AS_OF)
    calls = len(source.calls)
    second = load_data(loader, datasets, AS_OF)

    assert [query for query, _ in source.calls[calls:]] == ["portfolios.sql"]
    assert_frame_equal(second.frames["holdings"], first.frames["holdings"])
    assert second.frames["holdings"]["portfolio_id"].tolist() == ["P1", "P2"]
    assert (first.reads["holdings"].layer, second.reads["holdings"].layer) == ("source", "cache:memory")
    assert second.reads["portfolios"].layer == "source"

    third = load_data(loader, datasets, AS_OF, fresh=True)
    assert [query for query, _ in source.calls[calls + 1 :]] == ["portfolios.sql", "holdings.sql"]
    assert third.reads["holdings"].layer == "source"
