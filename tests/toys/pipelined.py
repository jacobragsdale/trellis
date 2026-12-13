"""A toy model for testing pre-prepare `plan` and pipelined `prepare_portfolio` + `solve`: records timestamps to a log
file (passed via params, only in tests) so tests can assert that `solve` starts before later portfolios finish
`prepare_portfolio`, and simulates `prepare_portfolio` failures, `trellis.Reject`, and worker deaths."""

import multiprocessing
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import pandas as pd
from pydantic import Field

import trellis
from trellis.schema import Id


class Listed(trellis.Row):
    portfolio_id: Id
    group_id: Id = "G1"


PORTFOLIOS = trellis.Dataset("portfolios", Listed, source="mssql", query="pipelined.sql", key=("portfolio_id",))


class Params(trellis.Params):
    shape: Literal["series", "groups", "group_solve_each", "parallel"] = "series"
    prep_sleep_s: float = 0.0
    solve_sleep_s: float = 0.0
    events_dir: str | None = None
    """Optional folder where each hook writes a timestamp file `<phase>-<portfolio_id>.txt`."""
    fail_prep: list[str] = Field(default_factory=list)
    reject_prep: list[str] = Field(default_factory=list)
    die_prep: list[str] = Field(default_factory=list)
    die_prep_once: str | None = None


class Data(trellis.Datasets):
    portfolios = PORTFOLIOS


class Out(trellis.Row):
    item_id: Id
    value: float


class Results(trellis.Results):
    out = trellis.Table(Out, key=("item_id",))


@dataclass(frozen=True)
class PreparedPortfolio:
    portfolio_id: str
    group_id: str


def _stamp(events_dir: str | None, tag: str) -> None:
    if events_dir is not None:
        (Path(events_dir) / f"{tag}.txt").write_text(f"{time.monotonic():.6f}\n", encoding="utf-8")


def prepare_portfolio(data: Data, inputs: Data, params: Params) -> PreparedPortfolio:  # noqa: ARG001
    pid = str(data.portfolio_id)
    _stamp(params.events_dir, f"prep-start-{pid}")
    if pid in params.die_prep and not (params.die_prep_once is not None and Path(params.die_prep_once).exists()):
        if multiprocessing.parent_process() is None:
            msg = "a toy may only kill a worker process, not the tests'"
            raise RuntimeError(msg)
        if params.die_prep_once is not None:
            Path(params.die_prep_once).touch()
        os._exit(1)
    if params.prep_sleep_s > 0:
        time.sleep(params.prep_sleep_s)
    _stamp(params.events_dir, f"prep-end-{pid}")
    if pid in params.fail_prep:
        msg = f"prepare failed on {pid}"
        raise RuntimeError(msg)
    if pid in params.reject_prep:
        reason = f"{pid} rejected in prepare"
        raise trellis.Reject(reason)
    row = data.portfolios.iloc[0]
    return PreparedPortfolio(pid, str(row["group_id"]))


def plan(data: Data, inputs: Data, params: Params) -> trellis.Plan:  # noqa: ARG001
    ids = list(data.portfolio_ids or [])
    if params.shape == "parallel":
        return trellis.Plan.parallel(ids)
    if params.shape == "group_solve_each":
        return trellis.Plan.group("all", ids)
    if params.shape == "groups":
        by_group: dict[str, list[str]] = {}
        for row in data.portfolios.itertuples(index=False):
            by_group.setdefault(str(row.group_id), []).append(str(row.portfolio_id))
        return trellis.Plan.groups(by_group)
    return trellis.Plan.series(ids)


def initial_state(inputs: Data, params: Params) -> float:  # noqa: ARG001
    return 0.0


def next_state(results: Results, inputs: Data, params: Params, *, state: float, portfolio_id: str) -> float:  # noqa: ARG001
    return state + float(results.out["value"].sum())


def solve(portfolio: PreparedPortfolio, inputs: Data, params: Params, *, state: float) -> Results:  # noqa: ARG001
    _stamp(params.events_dir, f"solve-start-{portfolio.portfolio_id}")
    if params.solve_sleep_s > 0:
        time.sleep(params.solve_sleep_s)
    _stamp(params.events_dir, f"solve-end-{portfolio.portfolio_id}")
    return Results(out=pd.DataFrame({"item_id": ["X"], "value": [state + 1.0]}))


def _solve_each(portfolio: PreparedPortfolio, inputs: Data, params: Params, bonus: float) -> Results:  # noqa: ARG001
    return Results(out=pd.DataFrame({"item_id": ["X"], "value": [bonus]}))


def solve_group(group: trellis.Group[Data, PreparedPortfolio], inputs: Data, params: Params, *, state: float) -> trellis.Decisions:  # noqa: ARG001
    if params.shape == "group_solve_each":
        return group.solve_each(_solve_each, common=float(len(group.portfolio_ids)))
    return trellis.Decisions({pid: Results(out=pd.DataFrame({"item_id": ["X"], "value": [float(len(group.portfolio_ids))]})) for pid in group.portfolio_ids})
