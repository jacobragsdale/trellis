"""What the model contract accepts and refuses: strict params, typed datasets, results as declared tables, and how a
model is found."""

import json
import types
from datetime import date

import fi_core.meta as core_meta
import pandas as pd
import pytest
from fi_core.errors import ExitCode
from pydantic import BaseModel, Field, ValidationError

import trellis
from trellis import Dataset
from trellis.contract import Decisions, Tables, declared
from trellis.engine import Workers
from trellis.errors import InvalidData, PartialPublishError, RunError, SchemaError, WorkerDiedError
from trellis.frames import nonfinite, validate_metrics_frame, validate_stacked_result
from trellis.models import load, read
from trellis.schema import Id, Row, ScopeBind, decimal, empty, scope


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
        (pd.DataFrame({"item_id": ["A"], "amount": ["x"]}), r"table targets\.amount at item_id 'A': Failed to parse string: 'x'"),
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


def solve(portfolio: Data, shared: Data, params: Params) -> Results:  # noqa: ARG001
    return Results()


def test_a_model_is_read_with_whichever_hooks_it_defines() -> None:
    model = read("toy", module(Params=Params, Data=Data, Results=Results, solve=solve, prepare_run=lambda *_: None))

    assert (model.params, model.data, model.results, model.solve) == (Params, Data, Results, solve)
    assert model.prepare_run is not None
    assert model.prepare_portfolio is model.plan is model.solve_group is None
    assert not model.takes_earlier


class Lax(BaseModel):
    max_weight: float = 0.05


@pytest.mark.parametrize(
    ("exports", "error"),
    [
        ({"Params": Lax, "Data": Data, "Results": Results, "solve": solve}, "must subclass trellis.Params"),
        ({"Params": Params, "Data": Data, "solve": solve}, "Results must subclass trellis.Results"),
        ({"Params": Params, "Data": Data, "Results": Results}, "has no solve"),
    ],
    ids=["lax-params", "no-results", "no-solve"],
)
def test_a_model_that_breaks_the_contract_is_refused_when_loaded(exports: dict[str, object], error: str) -> None:
    with pytest.raises(TypeError, match=error):
        read("toy", module(**exports))


@pytest.mark.parametrize(("old", "new"), [("decide", "solve"), ("decide_group", "solve_group"), ("prepare_shared", "prepare_run")])
def test_obsolete_hook_names_point_to_their_replacements(old: str, new: str) -> None:
    with pytest.raises(TypeError, match=f"rename {old} to {new}"):
        read("toy", module(Params=Params, Data=Data, Results=Results, **{old: list}))


def test_an_unknown_model_names_what_is_installed() -> None:
    with pytest.raises(LookupError, match=r"no model 'nowhere\.model'"):
        load("nowhere.model")


def test_public_exports_error_hierarchy_and_labels_reuse_fi_core() -> None:
    assert issubclass(WorkerDiedError, RunError)
    assert issubclass(WorkerDiedError, RuntimeError)
    assert WorkerDiedError.exit_code is ExitCode.ERROR
    for symbol in (RunError, SchemaError, PartialPublishError, WorkerDiedError, decimal, empty, ScopeBind, scope):
        assert getattr(trellis, symbol.__name__) is symbol
    assert trellis.STANDARD_LABELS is core_meta.STANDARD_LABELS
    assert trellis.RUN_KIND_LABEL is core_meta.RUN_KIND_LABEL
    assert "describe" in trellis.__all__


def test_table_rejects_bare_string_key_and_duplicate_key_columns() -> None:
    with pytest.raises(TypeError, match=r"not str 'item_id': write key=\('item_id',\)"):
        trellis.Table(Target, key="item_id")  # ty: ignore[invalid-argument-type] -- bare str mistake
    with pytest.raises(ValueError, match=r"repeats columns \['item_id'\]"):
        trellis.Table(Target, key=("item_id", "item_id"))


def test_table_read_saved_keeps_string_dtype_on_empty_frame_and_requires_portfolio_id() -> None:
    table = Results.targets
    empty_saved = pd.DataFrame({"portfolio_id": pd.Series([], dtype="str"), "item_id": pd.Series([], dtype="str"), "amount": pd.Series([], dtype="float64")})

    restored = table.read_saved(empty_saved)

    assert restored.empty
    assert list(restored.columns) == ["portfolio_id", "item_id", "amount", "note"]
    assert isinstance(restored["portfolio_id"].dtype, pd.StringDtype)
    with pytest.raises(InvalidData, match="has no portfolio_id column"):
        table.read_saved(pd.DataFrame({"item_id": ["A"], "amount": [1.0]}))


def test_datasets_listing_validation_abstract_subclass_and_repr() -> None:
    class BadListingRow(Row):
        item_id: Id

    with pytest.raises(TypeError, match="must declare a 'portfolio_id' field"):

        class MissingPid(trellis.Datasets):
            portfolios = Dataset("portfolios", BadListingRow, source="file", query="p.csv", key=("item_id",))

    with pytest.raises(TypeError, match="must not set per='portfolio_id'"):

        class PerListing(trellis.Datasets):
            portfolios = POSITIONS

    needs_items = Dataset("scores", Signal, source="file", query="scores.csv", key=("item_id",), needs={"item_ids": list[str]})

    class BaseData(trellis.Datasets, abstract=True):
        scores = needs_items

    class ConcreteData(BaseData):
        positions = POSITIONS
        scores = needs_items.given(item_ids=positions["item_id"])

    instance = ConcreteData({"positions": pd.DataFrame({"portfolio_id": ["P1"], "item_id": ["A"], "amount": [1.0]}), "scores": pd.DataFrame()}, as_of_date=date(2026, 10, 16), portfolio_id="P1")
    assert "ConcreteData(" in repr(instance)
    assert "portfolio_id='P1'" in repr(instance)


def test_results_omit_none_metrics_accept_str_reason_and_reject_bool_or_str_metrics() -> None:
    class OptMetrics(trellis.Metrics):
        filled: float
        optional: float | None = None

    res = Results(metrics=OptMetrics(filled=2.0), reasons="one reason")
    assert res.metrics == {"filled": 2.0}
    assert res.reasons == ["one reason"]
    assert Results(metrics={"a": 1.0, "b": None}).metrics == {"a": 1.0}

    for bad in (True, "1.5"):
        with pytest.raises(TypeError, match="must be a number"):
            Results(metrics={"x": bad})  # ty: ignore[invalid-argument-type] -- testing runtime rejection
        with pytest.raises(TypeError, match="must be a number"):
            Decisions(reasons="bad", metrics={"x": bad})  # ty: ignore[invalid-argument-type] -- testing runtime rejection
    assert nonfinite({"flag": True}) == ["metric flag is True, not a finite number"]
    assert nonfinite({"text": "1.0"}) == ["metric text is '1.0', not a finite number"]  # ty: ignore[invalid-argument-type]


def test_reject_refuses_blank_reasons() -> None:
    for blank in ("", "   ", ["ok", "  "]):
        with pytest.raises(ValueError, match="must not be blank"):
            trellis.Reject(blank)


def test_tables_len_contains_and_neutral_key_error() -> None:
    frame = pd.DataFrame({"portfolio_id": ["P1"], "item_id": ["A"], "amount": [1.0]})
    tables = Tables({"targets": frame})

    assert len(tables) == 1
    assert "targets" in tables
    assert Results.targets in tables
    assert "other" not in tables
    with pytest.raises(KeyError, match="no result table 'other'") as exc_info:
        _ = tables["other"]
    assert "earlier[" not in str(exc_info.value)


def test_duplicate_columns_and_bad_metric_types_are_rejected() -> None:
    dup_result = pd.DataFrame([[1.0, 2.0, "A"]], columns=["amount", "amount", "item_id"])
    with pytest.raises(ValueError, match=r"table targets has duplicate columns \['amount'\]"):
        Results(targets=dup_result).validated()

    dup_stacked = pd.DataFrame([["P1", "P1", "A", 1.0]], columns=["portfolio_id", "portfolio_id", "item_id", "amount"])
    with pytest.raises(ValueError, match=r"table targets has duplicate columns \['portfolio_id'\]"):
        validate_stacked_result(Target, dup_stacked, name="targets", key=("item_id",), allowed={"P1"})

    dup_metrics = pd.DataFrame([["P1", 1.0, 2.0]], columns=["portfolio_id", "score", "score"])
    with pytest.raises(ValueError, match=r"metrics has duplicate columns \['score'\]"):
        validate_metrics_frame(dup_metrics, allowed={"P1"})

    bad_metrics = pd.DataFrame({"portfolio_id": ["P1", "P2", "P3"], "flag": [True, False, True], "text": ["1.0", "2.0", "3.0"], "mixed": pd.Series([1.0, True, "2.5"], dtype=object), "ok": [1, 2, 3]})
    vals, failed = validate_metrics_frame(bad_metrics, allowed={"P1", "P2", "P3"})
    assert vals == {"P1": {"ok": 1.0, "mixed": 1.0}, "P2": {"ok": 2.0}, "P3": {"ok": 3.0}}
    assert any("metric flag is True, not a number" in r for r in failed["P1"])
    assert any("metric text is '1.0', not a number" in r for r in failed["P1"])
    assert any("metric mixed is True, not a number" in r for r in failed["P2"])
    assert any("metric mixed is '2.5', not a number" in r for r in failed["P3"])


def test_hook_signature_validation_renamed_constants_and_invalid_load(monkeypatch: pytest.MonkeyPatch) -> None:
    def good_shared(d: object, p: object) -> object:
        return d, p

    def bad_shared(d: object, s: object, p: object) -> object:
        return d, s, p

    def bad_prep(d: object, p: object) -> object:
        return d, p

    def prep_with_earlier(d: object, s: object, p: object, *, earlier: object) -> object:
        return d, s, p, earlier

    def solve_var_too_many(a: object, b: object, c: object, d: object, *args: object) -> Results:  # noqa: ARG001
        return Results()

    def solve_with_default(p: object, s: object, par: object, opts: object = None) -> Results:  # noqa: ARG001
        return Results()

    def solve_req_kw(p: object, s: object, par: object, *, flag: bool) -> Results:  # noqa: ARG001
        return Results()

    def solve_opt_kw(p: object, s: object, par: object, *, flag: bool = False) -> Results:  # noqa: ARG001
        return Results()

    # Valid: optional trailing default, optional kw-only, and non-callable RENAMED module constants
    ok_mod = module(Params=Params, Data=Data, Results=Results, prepare_run=good_shared, solve=solve_with_default, order=["P1"], groups={"G": ["P1"]}, check=True, reserve=0)
    loaded = read("ok", ok_mod)
    assert loaded.prepare_run is good_shared
    assert read("optkw", module(Params=Params, Data=Data, Results=Results, solve=solve_opt_kw)).solve is solve_opt_kw

    for hooks, pattern in (
        ({"solve": solve, "prepare_run": bad_shared}, r"prepare_run takes 3 positional arguments; write prepare_run\(data, params\)"),
        ({"solve": solve, "prepare_portfolio": bad_prep}, r"prepare_portfolio takes 2 positional arguments; write prepare_portfolio\(data, shared, params\)"),
        ({"solve": solve, "prepare_portfolio": prep_with_earlier}, r"prepare_portfolio takes earlier, which only solve takes"),
        ({"solve": solve_var_too_many}, r"solve requires at least 4 positional arguments"),
        ({"solve": solve_req_kw}, r"solve requires keyword-only arguments \['flag'\]"),
    ):
        with pytest.raises(TypeError, match=pattern):
            read("bad", module(Params=Params, Data=Data, Results=Results, **hooks))

    for invalid in ("", "   ", ".relative", "a..b"):
        with pytest.raises(LookupError, match="no model"):
            load(invalid)

    monkeypatch.setattr("trellis.models.installed", lambda: {"broken": "nonexistent_contoso_pkg.model"})
    with pytest.raises(LookupError, match=r"model entry point 'broken' points to missing module 'nonexistent_contoso_pkg\.model'"):
        load("broken")


def test_workers_rejects_non_positive_or_bool_size() -> None:
    for bad in (0, -1, True):
        with pytest.raises(ValueError, match="Workers size must be an int >= 1"):
            Workers(lambda _s, x: x, None, bad)
