"""What the model contract accepts and refuses: strict params, typed datasets, results as declared tables, and how a
model is found."""

import json
import types
from datetime import date

import pandas as pd
import pytest
from pydantic import BaseModel, Field, ValidationError

import trellis
from trellis.contract import declared
from trellis.data.dataset import Dataset
from trellis.models import load, read
from trellis.schema import Id, Row


class Signal(Row):
    item_id: Id
    expected_return: float


class Position(Row):
    portfolio_id: Id
    item_id: Id
    amount: float


SIGNALS = Dataset("signals", Signal, source="file", query="signals.csv", key=("item_id",))
POSITIONS = Dataset("positions", Position, source="file", query="positions.csv", key=("portfolio_id", "item_id"), per="portfolio_id")


class Limits(trellis.Params):
    time_limit_s: float = 30.0


class Params(trellis.Params):
    max_weight: float = 0.05
    """The most of the portfolio's value in any one item."""
    names: list[str] = Field(default_factory=list)
    limits: Limits = Limits()


class Data(trellis.Datasets):
    signals = SIGNALS


class More(Data):
    positions = POSITIONS


class Target(Row):
    item_id: Id
    amount: float
    note: str = "none"


class Results(trellis.Results):
    targets = trellis.Table(Target, key=("item_id",))


@pytest.mark.parametrize(
    "values",
    [{"max_wieght": 0.1}, {"max_weight": "0.05"}, {"names": "ABC"}, {"limits": {"time_limit_s": "30"}}, {"limits": {"time_limt_s": 30}}],
    ids=["misspelled", "string-for-number", "string-for-list", "nested-coercion", "nested-misspelled"],
)
def test_params_refuse_unknown_keys_and_coercion_nested_ones_included(values: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        Params.model_validate_json(json.dumps(values))


def test_params_take_json_numbers_as_floats_and_document_their_fields() -> None:
    params = Params.model_validate_json('{"max_weight": 1, "limits": {"time_limit_s": 10}}')

    assert (params.max_weight, params.limits.time_limit_s) == (1.0, 10.0)
    assert "most of the portfolio" in Params.model_json_schema()["properties"]["max_weight"]["description"]


def test_a_dataset_is_its_frame_on_an_instance_and_itself_on_the_class() -> None:
    signals = pd.DataFrame({"item_id": ["A"], "expected_return": [0.05]})

    data = More({"signals": signals, "positions": pd.DataFrame()}, as_of_date=date(2026, 10, 16))

    assert data.signals is signals
    assert More.signals is SIGNALS
    assert declared(More) == {"signals": SIGNALS, "positions": POSITIONS}  # a model declares every dataset it reads
    assert declared(trellis.Datasets) == {}
    assert (SIGNALS.per, POSITIONS.per) == (None, "portfolio_id")


def test_two_datasets_with_one_name_are_refused_when_the_class_is_defined() -> None:
    with pytest.raises(TypeError, match=r"two datasets named \['signals'\]"):

        class Twice(trellis.Datasets):
            one = SIGNALS
            other = Dataset("signals", Signal, source="file", query="other.csv", key=("item_id",))


def test_results_hold_each_table_given_an_empty_one_for_each_not_given_and_their_metrics_and_reasons() -> None:
    class Metrics(trellis.Metrics):
        income: float

    class Two(Results):
        others = trellis.Table(Signal, key=("item_id",))

    results = Two(targets=pd.DataFrame({"item_id": ["A"], "amount": [1.0]}), metrics=Metrics(income=50.0), reasons=["too small"])

    assert results.targets["item_id"].tolist() == ["A"]
    assert list(results.others.columns) == ["item_id", "expected_return"]
    assert results.others.empty
    assert (results.metrics, results.reasons) == ({"income": 50.0}, ["too small"])
    assert list(Two.declared()) == ["targets", "others"]


def test_results_refuse_a_table_they_do_not_declare_naming_those_they_do() -> None:
    with pytest.raises(TypeError, match=r"has no table named \['target'\]: it declares \['targets'\]"):
        Results(target=pd.DataFrame())


def test_a_table_is_checked_against_its_row_model_with_defaults_filled() -> None:
    validated = Results(targets=pd.DataFrame({"item_id": ["A", "B"], "amount": [1, 2.5]})).validated()

    assert validated.targets.to_dict("records") == [{"item_id": "A", "amount": 1.0, "note": "none"}, {"item_id": "B", "amount": 2.5, "note": "none"}]
    assert validated.targets["amount"].dtype == "float64"


@pytest.mark.parametrize(
    ("frame", "error"),
    [
        (pd.DataFrame({"item_id": ["A"], "amount": [1.0], "extra": [1]}), r"table targets has columns \['extra'\], which Target has no fields for"),
        (pd.DataFrame({"item_id": ["A"]}), "table targets has no amount column, and Target.amount has no default"),
        (pd.DataFrame({"item_id": ["A", "A"], "amount": [1.0, 2.0]}), r"table targets at item_id 'A': 2 rows share its key \(item_id\)"),
        (pd.DataFrame({"item_id": ["A"], "amount": ["x"]}), r"table targets\.amount at item_id 'A': Input should be a valid number"),
    ],
    ids=["extra-column", "missing-column", "duplicate-key", "bad-value"],
)
def test_a_table_that_breaks_its_row_model_or_key_fails_naming_the_table_and_the_column(frame: pd.DataFrame, error: str) -> None:
    with pytest.raises(ValueError, match=error):
        Results(targets=frame).validated()


def test_a_result_row_with_a_portfolio_id_or_a_key_that_is_not_a_field_is_refused() -> None:
    with pytest.raises(TypeError, match="has a portfolio_id field: a result row never does"):
        trellis.Table(Position, key=("item_id",))
    with pytest.raises(TypeError, match=r"names \['id'\], which are not its fields"):
        trellis.Table(Target, key=("id",))


def module(**exports: object) -> types.ModuleType:
    model = types.ModuleType("toy")
    vars(model).update(exports)
    return model


def decide(portfolio: Data, shared: Data, params: Params) -> Results:  # noqa: ARG001
    return Results()


def test_a_model_is_read_with_whichever_hooks_it_defines() -> None:
    model = read("toy", module(Params=Params, Data=Data, Results=Results, decide=decide, prepare_shared=lambda *_: None))

    assert (model.params, model.data, model.results, model.decide) == (Params, Data, Results, decide)
    assert model.prepare_shared is not None
    assert model.prepare_portfolio is model.plan is model.decide_group is None
    assert not model.takes_earlier


class Lax(BaseModel):
    max_weight: float = 0.05


@pytest.mark.parametrize(
    ("exports", "error"),
    [
        ({"Params": Lax, "Data": Data, "Results": Results, "decide": decide}, "must subclass trellis.Params"),
        ({"Params": Params, "Data": Data, "decide": decide}, "Results must subclass trellis.Results"),
        ({"Params": Params, "Data": Data, "Results": Results}, "has no decide"),
    ],
    ids=["lax-params", "no-results", "no-decide"],
)
def test_a_model_that_breaks_the_contract_is_refused_when_loaded(exports: dict[str, object], error: str) -> None:
    with pytest.raises(TypeError, match=error):
        read("toy", module(**exports))


def test_an_unknown_model_names_what_is_installed() -> None:
    with pytest.raises(LookupError, match=r"no model 'nowhere\.model'"):
        load("nowhere.model")
