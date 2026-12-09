"""A toy model for the core's tests of portfolios decided together, in groups, as a joint solve decides them: each
sleeve's portfolios share its supply of a new item, `NEW`, in proportion to their cash, in one call per sleeve. Its
params make a sleeve's solve infeasible or raise, a portfolio fail to prepare or return a bad row, and so on."""

import multiprocessing
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

import pandas as pd
from pydantic import Field

import trellis
from trellis.schema import Id


class Listed(trellis.Row):
    portfolio_id: Id
    sleeve: Id
    """The sleeve the portfolio's supply is shared in."""
    cash: float


PORTFOLIOS = trellis.Dataset("portfolios", Listed, source="mssql", query="sleeves.sql", key=("portfolio_id",))


class Params(trellis.Params):
    supply: float = 100_000.0
    """What each sleeve has to share."""
    solo: bool = False
    """Each portfolio its own group, rather than one per sleeve: a `plan` that reads the params."""
    infeasible: list[str] = Field(default_factory=list)
    """Sleeves whose solve finds no solution, which reject the sleeve whole."""
    fail: list[str] = Field(default_factory=list)
    """Sleeves whose `decide_group` raises."""
    refuse: list[str] = Field(default_factory=list)
    """Sleeves whose `decide_group` raises `trellis.Reject`."""
    unready: list[str] = Field(default_factory=list)
    """Portfolios whose `prepare_portfolio` raises `trellis.Reject`."""
    unprepared: list[str] = Field(default_factory=list)
    """Portfolios whose `prepare_portfolio` raises."""
    reject: list[str] = Field(default_factory=list)
    """Portfolios whose results carry a reason."""
    negative: list[str] = Field(default_factory=list)
    """Portfolios given a negative quantity, which their row model refuses."""
    nan: list[str] = Field(default_factory=list)
    """Portfolios whose `allocated` metric is not a number."""
    group_nan: list[str] = Field(default_factory=list)
    """Sleeves whose utilization is not a number."""
    stranger: list[str] = Field(default_factory=list)
    """Sleeves that return results for a portfolio not in them."""
    die: list[str] = Field(default_factory=list)
    """Sleeves whose worker process dies, as one the kernel kills for its memory."""
    die_once: str | None = None
    """A file: the first sleeve to decide dies unless it exists, and makes it, so a retry decides."""


class Data(trellis.Datasets):
    portfolios = PORTFOLIOS


class Buy(trellis.Row):
    item_id: Id
    quantity: Annotated[float, Field(ge=0)]


class Results(trellis.Results):
    buys = trellis.Table(Buy, key=("item_id",))


class Metrics(trellis.Metrics):
    allocated: float
    """What the portfolio was allocated."""


class GroupMetrics(trellis.Metrics):
    objective: float | None = None
    """The joint objective; null when the solve is infeasible."""
    utilization: float
    """The share of the sleeve's supply allocated."""


@dataclass(frozen=True)
class Supply:
    total: float


@dataclass(frozen=True)
class Portfolio:
    portfolio_id: str
    sleeve: str
    cash: float


def prepare_shared(data: Data, params: Params) -> Supply:  # noqa: ARG001
    return Supply(params.supply)


def prepare_portfolio(data: Data, shared: Supply, params: Params) -> Portfolio:  # noqa: ARG001
    if data.portfolio_id in params.unprepared:
        msg = f"cannot prepare {data.portfolio_id}"
        raise ValueError(msg)
    if data.portfolio_id in params.unready:
        raise trellis.Reject(["no cash to invest", "no sleeve to share"])
    row = data.portfolios.iloc[0]
    return Portfolio(str(data.portfolio_id), str(row["sleeve"]), float(row["cash"]))


def plan(ready: trellis.Group[Data, Portfolio], shared: Supply, params: Params) -> trellis.Plan:  # noqa: ARG001
    """One joint solve per sleeve."""
    if params.solo:
        return trellis.Plan.groups({portfolio_id: [portfolio_id] for portfolio_id in ready.portfolio_ids})
    by_sleeve: dict[str, list[str]] = {}
    for portfolio_id, portfolio in ready.portfolios.items():
        by_sleeve.setdefault(portfolio.sleeve, []).append(portfolio_id)
    return trellis.Plan.groups(by_sleeve)


def decide_group(group: trellis.Group[Data, Portfolio], shared: Supply, params: Params) -> trellis.Decisions:
    if group.id in params.die or (params.die_once is not None and not Path(params.die_once).exists()):
        if multiprocessing.parent_process() is None:
            msg = "a toy may only kill a worker process, not the tests'"
            raise RuntimeError(msg)
        if params.die_once is not None:
            Path(params.die_once).touch()
        os._exit(1)
    if group.id in params.fail:
        msg = f"the solver crashed on {group.id}"
        raise RuntimeError(msg)
    if group.id in params.refuse:
        reason = f"group {group.id}: the desk holds it back"
        raise trellis.Reject(reason)
    portfolios = group.portfolios
    if group.id in params.infeasible:
        return trellis.Decisions(reasons=[f"group {group.id}: solver infeasible"], metrics=GroupMetrics(objective=None, utilization=0.0))
    cash = sum(portfolio.cash for portfolio in portfolios.values())
    scale = min(1.0, shared.total / cash) if cash else 0.0
    allocated = {portfolio_id: portfolio.cash * scale // 1000 * 1000 for portfolio_id, portfolio in portfolios.items()}
    results = {
        portfolio_id: Results(
            buys=pd.DataFrame({"item_id": ["NEW"], "quantity": [-1.0 if portfolio_id in params.negative else quantity]}),
            metrics={"allocated": float("nan")} if portfolio_id in params.nan else Metrics(allocated=quantity),
            reasons=["the params reject it"] if portfolio_id in params.reject else [],
        )
        for portfolio_id, quantity in allocated.items()
    }
    if group.id in params.stranger:
        results["STRANGER"] = Results()
    metrics = GroupMetrics(objective=-sum(allocated.values()), utilization=sum(allocated.values()) / shared.total)
    return trellis.Decisions(results, metrics={"utilization": float("nan")} if group.id in params.group_nan else metrics)
