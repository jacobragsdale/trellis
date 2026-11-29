"""Portfolios that compete for a scarce item decide one at a time, in the model's order, each given the accepted results
of those before it; a replay of some portfolios gives each what it saw in the saved run, and decides it alone."""

import json
import types
from pathlib import Path

import pytest
from builders import Clock, Rows, loader
from pandas.testing import assert_frame_equal
from toys.scarce import BUDGETS

from trellis import models
from trellis.models import read
from trellis.research import trial
from trellis.runs import Run, open_snapshot, replay_run, run_model
from trellis.snapshots import read_info, read_results
from trellis.storage import Root
from trellis.testing import AS_OF, frame

SCARCE = models.load("toys.scarce")
CASH_HELD = {"P1": 100_000.0, "P2": 60_000.0, "P3": 80_000.0}  # largest first: P1, then P3, then P2
SOURCE = Rows({BUDGETS: frame(BUDGETS, *({"portfolio_id": p, "cash": q} for p, q in CASH_HELD.items()))})


def bought(ran: Run) -> dict[str, float]:
    """What each portfolio bought, 0 where it bought nothing or was rejected."""
    buys = ran.tables.buys
    return {o.portfolio_id: float(buys.loc[buys["portfolio_id"] == o.portfolio_id, "quantity"].sum()) for o in ran.outcomes}


def params(tmp_path: Path, **values: object) -> Path:
    (path := tmp_path / f"params-{len(list(tmp_path.glob('params-*')))}.json").write_text(json.dumps(values))
    return path


def run(root: Root, tmp_path: Path, *, workers: int = 1, **values: object) -> Run:
    return run_model(loader(SOURCE), root, SCARCE, params(tmp_path, **values), as_of_date=AS_OF, portfolio_ids=list(CASH_HELD), workers=workers, clock=Clock())


@pytest.mark.parametrize("workers", [1, 2], ids=["in-process", "prepared-in-workers"])
def test_portfolios_decide_in_turn_in_the_models_order_each_given_what_those_before_it_took(tmp_path: Path, workers: int) -> None:
    root = Root.at(tmp_path / "snapshots")

    ran = run(root, tmp_path, workers=workers)

    assert bought(ran) == {"P1": 100_000.0, "P2": 0.0, "P3": 50_000.0}  # P1 first, then P3 takes the 50,000 left
    assert read_info(root / str(ran.run_id)).order == ["P1", "P3", "P2"]
    summary = ran.summary().splitlines()
    assert summary[1] == "decided in turn: P1, P3, P2"
    assert [line.split()[0] for line in summary[3:6]] == ["P1", "P3", "P2"]  # its rows in that order too


def test_a_rejected_portfolios_results_are_not_given_to_those_after_it(tmp_path: Path) -> None:
    assert bought(run(Root.at(tmp_path), tmp_path, reject=["P1"])) == {"P1": 0.0, "P2": 60_000.0, "P3": 80_000.0}


def test_replaying_the_third_portfolio_alone_gives_it_what_it_saw_and_its_saved_results(tmp_path: Path) -> None:
    """P1 and P2 bought 100,000 and 60,000 of the 170,000; P3 saw 10,000 left. The replay rejects P1, which in a full
    run would leave P3 more, but P3 decides alone, against the saved results of P1 and P2."""
    root = Root.at(tmp_path / "snapshots")
    ran = run(root, tmp_path, supply=170_000.0, order=["P1", "P2", "P3"])

    replayed = replay_run(root / str(ran.run_id), root, params=params(tmp_path, supply=170_000.0, order=["P1", "P2", "P3"], reject=["P1"]), portfolio_ids=["P3"])

    assert [o.portfolio_id for o in replayed.outcomes] == ["P3"]
    assert_frame_equal(replayed.tables.buys, ran.tables.buys[ran.tables.buys["portfolio_id"] == "P3"].reset_index(drop=True))
    assert replayed.tables.buys["quantity"].tolist() == [10_000.0]
    assert read_info(root / str(replayed.run_id)).order == ["P1", "P2", "P3"]


def test_a_full_replay_decides_every_portfolio_again_in_order(tmp_path: Path) -> None:
    root = Root.at(tmp_path / "snapshots")
    ran = run(root, tmp_path)

    replayed = replay_run(root / str(ran.run_id), root, params=params(tmp_path, reject=["P1"]))

    assert bought(replayed) == {"P1": 0.0, "P2": 60_000.0, "P3": 80_000.0}


def test_a_replay_of_a_replay_of_some_portfolios_must_replay_the_run_it_replayed(tmp_path: Path) -> None:
    root = Root.at(tmp_path / "snapshots")
    ran = run(root, tmp_path)
    some = replay_run(root / str(ran.run_id), root, portfolio_ids=["P3"])

    with pytest.raises(ValueError, match=f"replay the run it replayed, {ran.run_id}"):
        replay_run(root / str(some.run_id), root, portfolio_ids=["P3"])


def test_one_portfolio_decided_from_python_is_given_what_it_saw(tmp_path: Path) -> None:
    root = Root.at(tmp_path / "snapshots")
    ran = run(root, tmp_path)

    found = trial(open_snapshot(root / str(ran.run_id)), "P2")

    assert found.earlier is not None
    assert found.earlier.buys[["portfolio_id", "quantity"]].to_numpy().tolist() == [["P1", 100_000.0], ["P3", 50_000.0]]  # in the order decided
    assert found.outcome.accepted
    assert found.outcome.results is not None
    assert found.outcome.results.tables["buys"].empty  # nothing was left


def test_an_order_that_drops_a_portfolio_fails_the_run(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="must return every prepared portfolio once"):
        run(Root.at(tmp_path), tmp_path, order=["P1", "P3"])


def test_a_snapshot_saves_every_portfolios_results_and_the_order(tmp_path: Path) -> None:
    root = Root.at(tmp_path / "snapshots")
    ran = run(root, tmp_path)

    saved = read_results(root / str(ran.run_id))

    assert saved.tables["buys"]["portfolio_id"].tolist() == ["P1", "P3"]  # P2 bought nothing


def at_once(portfolio: object, shared: object, params: object) -> None: ...


def in_turn(portfolio: object, shared: object, params: object, earlier: object) -> None: ...


@pytest.mark.parametrize(
    ("hooks", "error"),
    [
        ({"decide": at_once, "order": list}, r"decide takes 3 arguments; write decide\(portfolio, shared, params, earlier\): it exports order"),
        ({"decide": in_turn}, r"decide takes 4 arguments; write decide\(portfolio, shared, params\): it exports no order"),
        ({"decide": in_turn, "order": list, "reserve": list}, "delete reserve: a model that exports order decides in turn"),
        ({"decide": at_once, "prepare_market": list}, "rename prepare_market to prepare_shared"),
    ],
    ids=["in-turn-with-three", "at-once-with-four", "reserve", "prepare-market"],
)
def test_a_model_whose_decide_does_not_fit_how_its_portfolios_decide_or_that_defines_an_old_hook_is_refused(hooks: dict[str, object], error: str) -> None:
    model = types.ModuleType("toy")
    vars(model).update(Params=SCARCE.params, Data=SCARCE.data, Results=SCARCE.results, **hooks)

    with pytest.raises(TypeError, match=error):
        read("toy", model)
