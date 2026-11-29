"""A dataset's rules, as a run meets them in its fixture: what fails the load, under `fail` and under `drop`, what is
dropped and saved, and the failures a scheduler tells apart. Also `per`, `check` and timezone-aware times."""

import json
from datetime import UTC, date, datetime
from pathlib import Path

import pandas as pd
import pytest
from builders import Rows, loader
from toys.strict import ITEMS, Item

import trellis
from trellis import models
from trellis.contract import declared
from trellis.data.layers import FolderLayer
from trellis.data.loader import Loader, load_data
from trellis.runs import Run, run_model
from trellis.sources import Columns
from trellis.sources.file import FileSource
from trellis.storage import Root
from trellis.testing import AS_OF, frame

GOOD = "item_id,score,seen_at\nA,1,\nB,2,\nC,3,\nD,4,\n"


def run(tmp_path: Path, model: str, items: str) -> Run:
    """A run of the model on a fixture whose `items.csv` is `items`."""
    (data := tmp_path / "data").mkdir(exist_ok=True)
    (data / "items.csv").write_text(items)
    (params := tmp_path / "params.json").write_text("{}")
    return run_model(loader(Rows({})), Root.at(tmp_path / "snapshots"), models.load(model), params, as_of_date=AS_OF, portfolio_ids=["P1"], layers=[FolderLayer(Root.at(data))])


def dropped(ran: Run, tmp_path: Path) -> pd.DataFrame:
    file = tmp_path / "snapshots" / str(ran.run_id) / "dropped" / "items.parquet"
    return pd.read_parquet(file) if file.exists() else pd.DataFrame()


@pytest.mark.parametrize("model", ["toys.strict", "toys.lenient"])
def test_a_column_the_row_model_lacks_is_ignored(tmp_path: Path, model: str) -> None:
    ran = run(tmp_path, model, "item_id,score,seen_at,colour\nA,1,,red\nB,2,,blue\n")

    assert ran.ok
    assert list(ran.data.frames["items"].columns) == ["item_id", "score", "seen_at"]


def test_under_fail_a_bad_value_fails_the_load_listing_the_row(tmp_path: Path) -> None:
    with pytest.raises(trellis.InvalidData, match=r"items: 1 of 4 rows fail validation\nitems.score at item_id 'B': Input should be a valid number") as failed:
        run(tmp_path, "toys.strict", GOOD.replace("B,2,", "B,two,"))

    assert failed.value.failures.to_dict("records") == [{"item_id": "B", "score": "two", "seen_at": None, "reason": failed.value.failures["reason"][0]}]


def test_under_drop_a_bad_value_drops_its_row_into_the_snapshot(tmp_path: Path) -> None:
    ran = run(tmp_path, "toys.lenient", GOOD.replace("B,2,", "B,two,"))

    assert ran.all.seen["item_id"].tolist() == ["A", "C", "D"]
    assert dropped(ran, tmp_path)[["item_id", "score"]].to_dict("records") == [{"item_id": "B", "score": "two"}]
    assert dropped(ran, tmp_path)["reason"][0].startswith("items.score at item_id 'B': Input should be a valid number")


def test_under_fail_a_duplicated_key_fails_the_load(tmp_path: Path) -> None:
    with pytest.raises(trellis.InvalidData, match=r"items at item_id 'A': 2 rows share its key \(item_id\)"):
        run(tmp_path, "toys.strict", GOOD + "A,9,\n")


def test_under_drop_every_row_of_a_duplicated_key_is_dropped_and_none_wins(tmp_path: Path) -> None:
    ran = run(tmp_path, "toys.lenient", "item_id,score,seen_at\nA,1,\nB,2,\nC,3,\nD,4,\nE,5,\nF,6,\nG,7,\nA,9,\n")

    assert sorted(ran.all.seen["item_id"]) == ["B", "C", "D", "E", "F", "G"]
    assert dropped(ran, tmp_path)[["item_id", "score"]].to_dict("records") == [{"item_id": "A", "score": "1"}, {"item_id": "A", "score": "9"}]


@pytest.mark.parametrize("model", ["toys.strict", "toys.lenient"])
def test_a_missing_column_fails_the_load_whatever_on_invalid_says(tmp_path: Path, model: str) -> None:
    with pytest.raises(trellis.InvalidData, match=r"\['score'\] missing, which Item needs"):
        run(tmp_path, model, "item_id,seen_at\nA,\nB,\n")


@pytest.mark.parametrize("model", ["toys.strict", "toys.lenient"])
def test_no_rows_where_none_is_not_acceptable_is_not_ready(tmp_path: Path, model: str) -> None:
    with pytest.raises(trellis.NotReady, match=r"items: no rows for 2026-10-16: has its data landed\?"):
        run(tmp_path, model, "item_id,score,seen_at\n")


def test_under_fail_more_than_max_invalid_bad_fails_the_load(tmp_path: Path) -> None:
    with pytest.raises(trellis.InvalidData, match="2 of 4 rows fail validation"):
        run(tmp_path, "toys.strict", GOOD.replace("B,2,", "B,two,").replace("C,3,", "C,three,"))


def test_under_drop_more_than_max_invalid_bad_fails_the_load(tmp_path: Path) -> None:
    with pytest.raises(trellis.InvalidData, match=r"items: 2 of 4 rows fail validation, more than its max_invalid of 25.00%"):
        run(tmp_path, "toys.lenient", GOOD.replace("B,2,", "B,two,").replace("C,3,", "C,three,"))


def test_a_failure_lists_the_first_twenty_rows_with_the_count_and_carries_every_one() -> None:
    columns: Columns = {"item_id": [f"I{n}" for n in range(30)], "score": ["bad"] * 30, "seen_at": [None] * 30}

    with pytest.raises(trellis.InvalidData) as failed:
        ITEMS.validate(columns)

    lines = str(failed.value).splitlines()
    assert lines[0] == "items: 30 of 30 rows fail validation"
    assert len(lines) == 1 + 20 + 1
    assert lines[-1] == "and 10 more rows: InvalidData.failures holds them all"
    assert len(failed.value.failures) == 30


def test_under_drop_a_null_in_the_key_drops_its_row() -> None:
    lenient = declared(models.load("toys.lenient").data)["items"]

    kept, out = lenient.validate({"item_id": ["A", None], "score": [1.0, 2.0], "seen_at": [None, None]})

    assert kept["item_id"].tolist() == ["A"]
    assert out["reason"].tolist() == ["items at item_id None: item_id is null, and the key may have no null"]


def test_a_time_is_kept_in_utc_and_one_without_a_timezone_is_refused() -> None:
    kept = frame(ITEMS, {"item_id": "A", "score": 1.0, "seen_at": "2026-10-16T09:30:00-04:00"})

    assert kept["seen_at"].dtype == "datetime64[ms, UTC]"
    assert kept["seen_at"][0] == pd.Timestamp("2026-10-16T13:30:00Z")
    with pytest.raises(trellis.InvalidData, match="Input should have timezone info"):
        frame(ITEMS, {"item_id": "A", "score": 1.0, "seen_at": datetime(2026, 10, 16, 9, 30)})  # noqa: DTZ001 -- the naive time it refuses


def test_a_check_is_given_the_frame_and_the_as_of_date_and_its_value_error_is_invalid_data() -> None:
    seen: list[tuple[int, date]] = []

    def fresh(frame: pd.DataFrame, as_of_date: date) -> None:
        seen.append((len(frame), as_of_date))
        if (frame["seen_at"].dt.date < as_of_date).any():
            msg = "an item was not seen on the as-of date"
            raise ValueError(msg)

    checked = trellis.Dataset("items", Item, source="file", query="items.csv", key=("item_id",), check=fresh)
    rows: Columns = {"item_id": ["A"], "score": [1.0], "seen_at": [datetime(2026, 10, 15, tzinfo=UTC)]}

    with pytest.raises(trellis.InvalidData, match="items: its check failed: an item was not seen on the as-of date"):
        checked.finish([checked.validate(rows)], AS_OF)
    assert seen == [(1, AS_OF)]


def test_a_check_that_raises_not_ready_stays_not_ready() -> None:
    def landed(frame: pd.DataFrame, as_of_date: date) -> None:  # noqa: ARG001
        msg = "the feed has not landed"
        raise trellis.NotReady(msg)

    checked = trellis.Dataset("items", Item, source="file", query="items.csv", key=("item_id",), check=landed)

    with pytest.raises(trellis.NotReady, match="the feed has not landed"):
        checked.finish([checked.validate({"item_id": ["A"], "score": [1.0], "seen_at": [None]})], AS_OF)


def test_only_a_dataset_with_per_is_read_in_batches_and_sliced_by_its_column(tmp_path: Path) -> None:
    """Both files have a `portfolio_id`; only the dataset that names it as `per` is sliced to each portfolio."""

    class Holding(trellis.Row):
        portfolio_id: str
        item_id: str

    rows = "portfolio_id,item_id\nP1,A\nP2,B\n"
    (tmp_path / "held.csv").write_text(rows)
    (tmp_path / "all.csv").write_text(rows)
    datasets = {
        "held": trellis.Dataset("held", Holding, source="file", query=tmp_path / "held.csv", key=("portfolio_id", "item_id"), per="portfolio_id"),
        "all": trellis.Dataset("all", Holding, source="file", query=tmp_path / "all.csv", key=("portfolio_id", "item_id")),
    }

    loaded = load_data(Loader({"file": FileSource()}), datasets, AS_OF, ["P1"])

    assert loaded.frames["held"]["item_id"].tolist() == ["A"]
    assert loaded.frames["all"]["item_id"].tolist() == ["A", "B"]


@pytest.mark.parametrize(
    ("fields", "error"),
    [({"per": "account"}, r"per='account' is not a field of Item"), ({"key": ("id",)}, r"its key names \['id'\]"), ({"max_invalid": 2.0}, "from 0 to 1")],
    ids=["per", "key", "max-invalid"],
)
def test_a_dataset_whose_rules_name_what_its_rows_lack_is_refused(fields: dict[str, object], error: str) -> None:
    with pytest.raises((TypeError, ValueError), match=error):
        trellis.Dataset("items", Item, **{"source": "file", "query": "items.csv", "key": ("item_id",)} | fields)  # ty: ignore[invalid-argument-type] -- each case's field


def test_a_run_records_nothing_dropped_when_nothing_was(tmp_path: Path) -> None:
    ran = run(tmp_path, "toys.lenient", GOOD)

    assert not (tmp_path / "snapshots" / str(ran.run_id) / "dropped").exists()
    assert json.loads((tmp_path / "snapshots" / str(ran.run_id) / "run.json").read_text())["portfolios"] == ["P1"]


def test_a_row_field_of_a_type_no_frame_holds_is_refused_when_its_dataset_is_defined_naming_what_to_use() -> None:
    from pydantic import AwareDatetime  # noqa: PLC0415

    class Price(trellis.Row):
        item_id: str
        priced_at: AwareDatetime

    with pytest.raises(TypeError, match=r"Price.priced_at: a row's field is str, float, int, bool, date, datetime .*: use datetime, which trellis already requires"):
        trellis.Dataset("prices", Price, source="file", query="prices.csv", key=("item_id",))
