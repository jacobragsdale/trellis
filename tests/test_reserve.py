"""Portfolios that compete for a scarce item decide one at a time, in the model's order, each seeing the supply the
earlier ones left; only an accepted portfolio's results reserve, and a replay of one portfolio decides those before it
again."""

import json
from pathlib import Path

import pytest
from builders import Clock, Rows, loader
from toys.scarce import BUDGETS

from trellis import models
from trellis.runs import Run, replay_run, run_model
from trellis.snapshots import read_info
from trellis.storage import Root
from trellis.testing import AS_OF, frame

SCARCE = models.load("toys.scarce")
CASH_HELD = {"P1": 100_000.0, "P2": 60_000.0, "P3": 80_000.0}  # largest first: P1, then P3, then P2
SOURCE = Rows({BUDGETS: frame(BUDGETS, *({"portfolio_id": p, "cash": q} for p, q in CASH_HELD.items()))})


def bought(ran: Run) -> dict[str, float]:
    """What each portfolio bought, 0 where it bought nothing or was rejected."""
    buys = ran.tables.buys
    return {o.portfolio_id: float(buys.loc[buys["portfolio_id"] == o.portfolio_id, "quantity"].sum()) for o in ran.outcomes}


def run(root: Root, tmp_path: Path, *, workers: int = 1, **values: object) -> Run:
    (tmp_path / "params.json").write_text(json.dumps(values))
    return run_model(loader(SOURCE), root, SCARCE, tmp_path / "params.json", as_of_date=AS_OF, portfolio_ids=list(CASH_HELD), workers=workers, clock=Clock())


@pytest.mark.parametrize("workers", [1, 2], ids=["in-process", "prepared-in-workers"])
def test_portfolios_decide_in_turn_in_the_models_order_each_from_what_the_earlier_left(tmp_path: Path, workers: int) -> None:
    root = Root.at(tmp_path / "snapshots")

    ran = run(root, tmp_path, workers=workers)

    assert bought(ran) == {"P1": 100_000.0, "P2": 0.0, "P3": 50_000.0}  # P1 first, then P3 takes the 50,000 left
    assert read_info(root / str(ran.run_id)).order == ["P1", "P3", "P2"]


def test_a_rejected_portfolio_reserves_nothing_so_its_supply_goes_to_the_next(tmp_path: Path) -> None:
    assert bought(run(Root.at(tmp_path), tmp_path, reject=["P1"])) == {"P1": 0.0, "P2": 60_000.0, "P3": 80_000.0}


def test_replaying_one_portfolio_decides_the_portfolios_before_it_again(tmp_path: Path) -> None:
    root = Root.at(tmp_path / "snapshots")
    ran = run(root, tmp_path, order=["P1", "P2", "P3"])

    replayed = replay_run(root / str(ran.run_id), root, portfolio_ids=["P3"])

    assert [o.portfolio_id for o in replayed.outcomes] == ["P3"]
    assert replayed.tables.buys.empty  # P1 and P2 took it all
    assert read_info(root / str(replayed.run_id)).order == ["P1", "P2", "P3"]


def test_an_order_that_drops_a_portfolio_fails_the_run(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="must return every prepared portfolio once"):
        run(Root.at(tmp_path), tmp_path, order=["P1", "P3"])
