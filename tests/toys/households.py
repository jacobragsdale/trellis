"""A toy model for the core's tests of plans that mix portfolios solved alone with groups, in series and in parallel:
every step takes what it can of a scarce new item, `NEW`, from the supply the accepted steps before it left. A
household's portfolios share what is left in one call, in proportion to their cash; a portfolio of no household takes
what its cash allows. `shape` picks the plan; other params reject or kill a step."""

import multiprocessing
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import pandas as pd
from pydantic import Field

import trellis
from trellis.schema import Id


class Listed(trellis.Row):
    portfolio_id: Id
    household: str | None = None
    """The household whose portfolios solve together; null for a portfolio that solves alone."""
    tier: int = 1
    """The wave it solves in, the lower first."""
    sleeve: Id = "S1"
    """The chain it solves in, one at a time, beside the other sleeves' chains."""
    cash: float


PORTFOLIOS = trellis.Dataset("portfolios", Listed, source="mssql", query="households.sql", key=("portfolio_id",))


class Params(trellis.Params):
    supply: float = 100_000.0
    shape: Literal["mixed", "waves", "chains", "series"] = "mixed"
    """`mixed`: households and lone portfolios at once. `waves`: each tier's households and lone portfolios at once,
    the tiers one after another. `chains`: each sleeve's portfolios one at a time, the sleeves at once. `series`: every
    household and portfolio one at a time, households first."""
    unready: list[str] = Field(default_factory=list)
    """Portfolios whose `prepare_portfolio` raises `trellis.Reject`."""
    refuse: list[str] = Field(default_factory=list)
    """Portfolios and households whose `solve` or `solve_group` raises `trellis.Reject`."""
    die: list[str] = Field(default_factory=list)
    """Portfolios and households whose worker process dies as they solve, as one the kernel kills for its memory."""
    die_once: str | None = None
    """A file: those of `die` die only until it exists, and make it, so a retry solves."""


class Data(trellis.Datasets):
    portfolios = PORTFOLIOS


class Buy(trellis.Row):
    item_id: Id
    quantity: float


class Results(trellis.Results):
    buys = trellis.Table(Buy, key=("item_id",))


@dataclass(frozen=True)
class RunInputs:
    total: float


@dataclass(frozen=True)
class Portfolio:
    portfolio_id: str
    household: str | None
    tier: int
    sleeve: str
    cash: float


def prepare_run(data: Data, params: Params) -> RunInputs:  # noqa: ARG001
    return RunInputs(params.supply)


def prepare_portfolio(data: Data, inputs: RunInputs, params: Params) -> Portfolio:  # noqa: ARG001
    if data.portfolio_id in params.unready:
        reason = "no cash to invest"
        raise trellis.Reject(reason)
    row = data.portfolios.iloc[0]
    household = row["household"] if isinstance(row["household"], str) else None
    return Portfolio(str(data.portfolio_id), household, int(row["tier"]), str(row["sleeve"]), float(row["cash"]))


def plan(data: Data, inputs: RunInputs, params: Params) -> trellis.Plan:  # noqa: ARG001
    """By `shape`, each household together and every other portfolio alone."""
    rows = data.portfolios
    if params.shape == "chains":
        sleeves: dict[str, list[str]] = {}
        for row in rows.itertuples(index=False):
            sleeves.setdefault(str(row.sleeve), []).append(str(row.portfolio_id))
        return trellis.Plan.chains(sleeves)
    if params.shape == "waves":
        tiers = sorted({int(tier) for tier in rows["tier"]})
        return trellis.Plan.waves([_tier(rows, tier) for tier in tiers])
    households, alone = _split(rows)
    if params.shape == "series":
        return trellis.Plan.series([*(trellis.Plan.group(household, members) for household, members in households.items()), *alone])
    return trellis.Plan.groups(households, solo=alone)


def _tier(rows: pd.DataFrame, tier: int) -> trellis.Plan:
    households, alone = _split(rows[rows["tier"] == tier])
    return trellis.Plan.groups(households, solo=alone)


def _split(rows: pd.DataFrame) -> tuple[dict[str, list[str]], list[str]]:
    households: dict[str, list[str]] = {}
    alone = []
    for row in rows.itertuples(index=False):
        household = row.household if isinstance(row.household, str) else None
        if household is None:
            alone.append(str(row.portfolio_id))
        else:
            households.setdefault(household, []).append(str(row.portfolio_id))
    return households, alone


def initial_state(inputs: RunInputs, params: Params) -> float:  # noqa: ARG001
    return inputs.total


def next_state(results: Results, inputs: RunInputs, params: Params, *, state: float, portfolio_id: str) -> float:  # noqa: ARG001
    return state - float(results.buys["quantity"].sum())


def solve(portfolio: Portfolio, inputs: RunInputs, params: Params, *, state: float) -> Results:  # noqa: ARG001
    _maybe_die(portfolio.portfolio_id, params)
    if portfolio.portfolio_id in params.refuse:
        reason = f"{portfolio.portfolio_id} is held back"
        raise trellis.Reject(reason)
    return Results(buys=_buys(min(portfolio.cash, state)))


def solve_group(group: trellis.Group[Data, Portfolio], inputs: RunInputs, params: Params, *, state: float) -> trellis.Decisions:  # noqa: ARG001
    _maybe_die(group.id, params)
    if group.id in params.refuse:
        reason = f"household {group.id} is held back"
        raise trellis.Reject(reason)
    cash = sum(portfolio.cash for portfolio in group.portfolios.values())
    scale = min(1.0, state / cash) if cash else 0.0
    return trellis.Decisions({portfolio_id: Results(buys=_buys(portfolio.cash * scale)) for portfolio_id, portfolio in group.portfolios.items()})


def _buys(quantity: float) -> pd.DataFrame:
    quantity = quantity // 1000 * 1000
    return pd.DataFrame({"item_id": ["NEW"], "quantity": [quantity]}) if quantity > 0 else pd.DataFrame({"item_id": [], "quantity": []})


def _maybe_die(step: str, params: Params) -> None:
    if step not in params.die or (params.die_once is not None and Path(params.die_once).exists()):
        return
    if multiprocessing.parent_process() is None:
        msg = "a toy may only kill a worker process, not the tests'"
        raise RuntimeError(msg)
    if params.die_once is not None:
        Path(params.die_once).touch()
    os._exit(1)
