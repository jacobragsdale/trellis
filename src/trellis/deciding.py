"""Deciding portfolios with a model's hooks: `prepare_shared` once, here; `plan`, here, on the listed portfolios; then
`prepare_portfolio` and each step of the plan, `decide` for a portfolio alone and `decide_group` for a group, pipelined
across worker processes, whose results are checked against the model's `Results` where they are made, and come back
stacked. Pure computation, with no I/O, so it runs in worker processes; `trellis.runs` loads the data and saves what
this returns.

A model with `decide` and no `plan`, the common one, prepares and decides each portfolio in one piece of work, all at
once. Otherwise the plan is a series-parallel tree (`trellis.Plan`), planned before per-portfolio preparation begins,
and one walker decides it: the steps of a `parallel` at once, up to `workers` pieces of work in flight, the steps of a
`series` one after another, each given `earlier`, the accepted result rows of every step before it, in the plan's
order. A `Plan.parallel` of solo portfolios, saturated chains, or saturated groups fuses `prepare_portfolio` and decide
into one piece of work; a top-level `series` runs in this process after the run's data has saved while worker processes
prefetch `prepare_portfolio` ahead in plan order; groups prepare their portfolios across workers and decide as soon as
their members are ready.

A portfolio is accepted when its hooks raised nothing and its results carry no reasons. A hook's error rejects its
portfolio, or its group, alone: its reason names the error and the last line of the model's code it passed through,
such as `KeyError: 'score', at models/income/model.py:84 in decide`, and the log holds its whole traceback. A
`trellis.Reject` rejects with its reasons, logged at INFO with no traceback. A portfolio that fails `prepare_portfolio`
is rejected and left out of its group's `decide_group` call; a group with no ready members does not call `decide_group`.

A worker that dies, as one the kernel kills for its memory, takes the work in flight with it: each piece is tried again
alone, a series of steps one step at a time, and a step that kills its process alone fails the run, naming it."""

import logging
import os
import sys
import time
import traceback
from collections import deque
from collections.abc import Callable, Hashable, Iterable, Mapping, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, wait
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Literal, cast, override

import numpy as np
import pandas as pd
from fi_core import logs
from numpy.typing import ArrayLike

from trellis import engine, models
from trellis.contract import LISTING, PORTFOLIO_ID, Datasets, Decisions, Group, Params, Reject, Results, Tables, declared, stack
from trellis.engine import Workers
from trellis.errors import ContractError, InvalidData, WorkerDiedError
from trellis.frames import nonfinite, validate_metrics_frame, validate_stacked_result
from trellis.models import LoadedModel
from trellis.plan import Plan

log = logging.getLogger(__name__)

DEFAULT_GROUP = "all"
"""The group every listed portfolio decides in, for a model with `decide_group` and no `plan`."""
MIN_PREFETCH = 32
"""Floor on the bounded `Prepare` lookahead window so worker pools stay fed without unbounded memory growth."""

type StepKind = Literal["portfolio", "group"]
type StepKey = tuple[StepKind, str]

_TRELLIS_ROOT = Path(__file__).resolve().parent
_EXAMPLE_ROOT = _TRELLIS_ROOT / "example"
_FI_CORE_ROOT = Path(logs.__file__).resolve().parent
_PREFIXES = tuple(dict.fromkeys((Path(sys.prefix).resolve(), Path(sys.base_prefix).resolve())))


# what deciding returns


@dataclass(frozen=True, eq=False)
class Stacked:
    """A step's result tables, each checked against its row model and stacked across the step's portfolios, with
    `portfolio_id` first: what crosses from a worker, once per step, and what a snapshot saves."""

    frames: dict[str, pd.DataFrame]

    @cached_property
    def _rows(self) -> dict[str, Mapping[Hashable, ArrayLike]]:
        return {name: frame.groupby(PORTFOLIO_ID, sort=False, observed=True).indices if len(frame) else {} for name, frame in self.frames.items()}

    def of(self, portfolio_id: str) -> dict[str, pd.DataFrame]:
        """One portfolio's rows of each table, without `portfolio_id`."""
        return {name: frame.take(np.asarray(self._rows[name].get(portfolio_id, ()), dtype=np.intp)).drop(columns=PORTFOLIO_ID).reset_index(drop=True) for name, frame in self.frames.items()}

    def accepted(self, portfolio_ids: Sequence[str], accepted: set[str]) -> dict[str, pd.DataFrame]:
        """The rows of the accepted ones of `portfolio_ids`, for `earlier`."""
        if all(portfolio_id in accepted for portfolio_id in portfolio_ids):
            return self.frames
        kept = [portfolio_id for portfolio_id in portfolio_ids if portfolio_id in accepted]
        return {name: frame[frame[PORTFOLIO_ID].isin(kept)] for name, frame in self.frames.items()}


@dataclass(frozen=True)
class Outcome:
    """One portfolio's result: what it decided, and why it may not be accepted, if it may not."""

    portfolio_id: str
    reasons: list[str]
    """Why it may not be accepted: its results' reasons, its group's, or the error that stopped it. Empty when
    accepted."""
    seconds: float
    """To prepare and decide the portfolio; for a portfolio decided in a group, to prepare it, and its equal share of
    its group's call."""
    metrics: dict[str, float] = field(default_factory=dict)
    """The numbers it reported, by name; empty when it has no results."""
    stacked: Stacked | None = None
    """Its step's checked tables, which hold its rows; None when a hook raised, or its rows failed their check."""
    results_type: type[Results] | None = None
    group_id: str | None = None
    """The group it decided in; None for a portfolio decided alone."""

    @property
    def accepted(self) -> bool:
        return not self.reasons

    @cached_property
    def results(self) -> Results | None:
        """Its tables, each checked against its row model, its metrics and its reasons, cut from its step's when first
        read. None when a hook raised, or a table failed its check."""
        if self.stacked is None or self.results_type is None:
            return None
        return self.results_type._assembled(self.stacked.of(self.portfolio_id), self.metrics, self.reasons)  # noqa: SLF001 -- checked frames


@dataclass(frozen=True)
class GroupOutcome:
    """One group of portfolios decided together: which, what the group reported, and why it was rejected whole."""

    group_id: str
    portfolio_ids: list[str]
    """Its ready portfolios, in the order its `decide_group` was given them."""
    metrics: dict[str, float]
    """Its `GroupMetrics`, those that were None left out; empty for a group whose call failed."""
    reasons: list[str]
    """Why every portfolio of the group was rejected: the group's own reasons, or its call's error; empty otherwise."""
    seconds: float
    """The wall time of its `decide_group` call."""


@dataclass(frozen=True)
class Decided:
    outcomes: list[Outcome]
    """In the run's portfolio order."""
    plan: Plan | None
    """How the ready portfolios decided; None for a model that decides each alone, at once, with no `plan`, or when
    none was ready."""
    group_outcomes: list[GroupOutcome] = field(default_factory=list)
    """Each group's outcome, in the plan's order."""


@dataclass(frozen=True)
class Planned:
    """What `plan_portfolios` found: the plan of the ready portfolios, and the outcome of each that is not ready."""

    plan: Plan | None
    failed: list[Outcome]


# what each worker holds


@dataclass
class State:
    """What every step shares, shipped once to each worker process."""

    module: str
    params: Params
    data: Datasets
    shared: object
    """What `prepare_shared` returned, or the run's data without it."""

    @cached_property
    def model(self) -> LoadedModel:
        return models.load(self.module)

    @override
    def __getstate__(self) -> dict[str, object]:
        """What a worker is sent: not what this process found from it, the model and the rows of each portfolio, which a
        worker finds for itself, importing the model by its module."""
        return {name: value for name, value in self.__dict__.items() if name not in ("model", "_rows")}

    @cached_property
    def _rows(self) -> dict[str, Mapping[Hashable, ArrayLike]]:
        """Each sliced dataset's row positions, by portfolio id: found once per process, not once per portfolio. A dataset
        with `per` is sliced by that column, and the model's listing by its `portfolio_id`."""
        start = time.perf_counter()
        columns = {dataset.name: dataset.per or PORTFOLIO_ID for attribute, dataset in declared(type(self.data)).items() if dataset.per is not None or attribute == LISTING}
        rows: dict[str, Mapping[Hashable, ArrayLike]] = {name: self.data.frames[name].groupby(column, sort=False, observed=True).indices for name, column in columns.items()}
        log.debug("indexed per-portfolio rows", extra={"datasets": len(columns), "ms": logs.ms_since(start), "pid": os.getpid()})
        return rows

    def listed(self) -> set[str] | None:
        """The portfolios the model's listing holds; None for a model that lists none."""
        listing = declared(type(self.data)).get(LISTING)
        return None if listing is None else {str(portfolio_id) for portfolio_id in self._rows[listing.name]}

    def group_data(self, portfolio_ids: Sequence[str]) -> Datasets:
        """A group's slice of the data: its portfolios' rows of each per-portfolio dataset and the listing, in the order
        they loaded, and every other dataset whole, with `portfolio_ids` set to the group's."""
        rows = self._rows
        frames: dict[str, pd.DataFrame] = {}
        for name, frame in self.data.frames.items():
            if name in rows:
                found = [np.asarray(rows[name].get(portfolio_id, ()), dtype=np.intp) for portfolio_id in portfolio_ids]
                indices = np.sort(np.concatenate(found)) if found else np.array([], dtype=np.intp)
                frames[name] = frame.take(indices).reset_index(drop=True)
            else:
                frames[name] = frame.copy(deep=False)
        return type(self.data)(frames, as_of_date=self.data.as_of_date, portfolio_ids=portfolio_ids)

    def portfolio(self, portfolio_id: str) -> Datasets:
        """The portfolio's slice of the data: its rows of each per-portfolio dataset, and every other dataset whole. Each
        unsliced frame is a shallow copy, so a model that adds a column to one changes no other portfolio's."""
        rows = self._rows
        frames = {
            name: frame.take(np.asarray(rows[name].get(portfolio_id, ()), dtype=np.intp)).reset_index(drop=True) if name in rows else frame.copy(deep=False) for name, frame in self.data.frames.items()
        }
        return type(self.data)(frames, as_of_date=self.data.as_of_date, portfolio_id=portfolio_id)


# the pieces of work: each pickles, and `work` does it in whichever process runs it


@dataclass(frozen=True)
class Prepare:
    portfolio_id: str


@dataclass(frozen=True)
class Prepared:
    portfolio_id: str
    prepared: object
    """The portfolio: what `prepare_portfolio` returned, or the portfolio's slice of the data without it."""
    error: str | list[str] | None
    """Why it is not ready: the error that stopped it, or the reasons of the `trellis.Reject` it raised."""
    seconds: float


@dataclass(frozen=True)
class Unit:
    """A step of the plan: a portfolio decided alone, or a group decided together."""

    kind: StepKind
    """`portfolio` or `group`."""
    id: str
    portfolio_ids: tuple[str, ...]
    prepared: dict[str, object] | None = None
    """Each ready portfolio as `prepare_portfolio` returned it; None to slice it from the data, or with `fused`, to
    prepare it in the same piece of work."""
    prep_seconds: dict[str, float] = field(default_factory=dict)
    prep_errors: dict[str, str | list[str]] = field(default_factory=dict)
    """Each portfolio of this step whose `prepare_portfolio` raised or raised `trellis.Reject`."""
    fused: bool = False

    @property
    def name(self) -> str:
        return f"group {self.id}" if self.kind == "group" else f"portfolio {self.id}"


@dataclass(frozen=True)
class Chain:
    """Steps decided one after another in one piece of work, each given what the accepted ones before it decided, on
    top of `earlier`."""

    units: tuple[Unit, ...]
    earlier: Tables | None = None


@dataclass(frozen=True)
class Call:
    """One call of a group's `map_portfolios` or `decide_each`, sent to a worker by a group decided here."""

    fn: Callable[..., object]
    portfolio_id: str
    portfolio: object
    """As the group holds it when `has_portfolio` is True; ignored otherwise (sliced from the data in the worker)."""
    arg: object
    isolate: bool
    has_portfolio: bool = False


@dataclass(frozen=True)
class UnitDecided:
    """What deciding one step returns: each of its portfolios' outcomes, in the step's order, and its group's.
    Strips `unit.prepared` so completed steps neither pin prepared objects in RAM nor pickle them back from workers."""

    unit: Unit
    outcomes: list[Outcome]
    group: GroupOutcome | None = None

    def __post_init__(self) -> None:
        if self.unit.prepared is not None or self.unit.prep_errors or self.unit.prep_seconds:
            object.__setattr__(self, "unit", Unit(self.unit.kind, self.unit.id, self.unit.portfolio_ids))


type Work = Prepare | Chain | Call


def work(state: State, item: Work, runner: PoolRunner | None = None) -> object:
    """A piece of work, in whichever process runs it; `runner` sends a group's calls to the run's workers."""
    match item:
        case Prepare(portfolio_id):
            return prepare_one(state, portfolio_id)
        case Chain():
            return decide_chain(state, item, runner)
        case Call():
            return _call(state, item)


# deciding every portfolio


def decide_all(model: LoadedModel, params: Params, data: Datasets, portfolio_ids: Sequence[str], *, workers: int, guard: Callable[[], None] | None = None) -> Decided:
    """Run `prepare_shared` once here, call `plan` on the listed portfolios, then prepare and decide each portfolio as
    the plan says, pipelined across up to `workers` processes. `guard` is called once before anything decides in this
    process, as a run waits there for its data to save: a solve here that runs out of memory would take an unfinished
    save with it."""
    logs.include(model.module.partition(".")[0])
    with logs.timed(log, "prepared what the portfolios share"), engine.auditing_no_io():
        shared = model.prepare_shared(data, params) if model.prepare_shared else data
    state = State(model.module, params, data, shared)
    state.__dict__["model"] = model  # the model as given, which a test may have changed, not as imported again
    chosen = list(dict.fromkeys(portfolio_ids))
    planned_ids, failed = _listed(state, chosen)
    plan_start = time.perf_counter()
    plan = _plan(state, planned_ids) if planned_ids else None
    plan_ms = logs.ms_since(plan_start)
    pool_size = min(workers, max(len(planned_ids), 1))
    with Workers(work, state, pool_size) as pool, logs.timed(log, "decided portfolios", portfolios=len(chosen), workers=workers) as fields:
        fields["plan_ms"] = plan_ms
        active_pool = pool if pool_size > 1 else None
        walker = _Walker(state, active_pool, guard)
        prefetch = plan is not None and _needs_prefetch(plan, state, active_pool)
        fused = not prefetch and model.prepare_portfolio is not None
        units_start = time.perf_counter()
        units = _units(plan, fused=fused) if plan is not None else {}
        fields["units_ms"] = logs.ms_since(units_start)
        decide_start = time.perf_counter()
        found = walker.decide(plan, units, prefetch=prefetch)
        fields["plan_decide_ms"] = logs.ms_since(decide_start)
        recorded_plan = None if model.plan is None and model.decide is not None else plan
        decided = Decided(found.outcomes_in(chosen, failed), recorded_plan, found.groups)
        rejected = [outcome.portfolio_id for outcome in decided.outcomes if not outcome.accepted]
        fields.update(rejected=len(rejected), rejected_examples=rejected[:20])
        if decided.group_outcomes:
            fields.update(groups=len(decided.group_outcomes))
    return decided


def plan_portfolios(model: LoadedModel, params: Params, data: Datasets, portfolio_ids: Sequence[str]) -> Planned:
    """Run `prepare_shared` and call the model's `plan` on its listed portfolios, preparing and deciding nothing: what
    `trellis plan` shows. The plan is None for a model with no `plan` and `decide`, which decides each portfolio alone,
    at once."""
    with logs.timed(log, "prepared what the portfolios share"), engine.auditing_no_io():
        shared = model.prepare_shared(data, params) if model.prepare_shared else data
    state = State(model.module, params, data, shared)
    state.__dict__["model"] = model
    chosen = list(dict.fromkeys(portfolio_ids))
    planned_ids, failed = _listed(state, chosen)
    if model.plan is None and model.decide is not None:
        return Planned(None, list(failed.values()))
    return Planned(_plan(state, planned_ids) if planned_ids else None, list(failed.values()))


def _listed(state: State, chosen: Sequence[str]) -> tuple[list[str], dict[str, Outcome]]:
    """Every chosen portfolio that the model lists, in the run's order, and the rejected outcome of each that it does
    not."""
    listed = state.listed()
    if listed is None:
        return list(chosen), {}
    why = f"not one of the portfolios the model lists on {state.data.as_of_date}"
    failed = {portfolio_id: _failed(portfolio_id, why) for portfolio_id in chosen if portfolio_id not in listed}
    return [portfolio_id for portfolio_id in chosen if portfolio_id not in failed], failed


def _plan(state: State, planned_ids: Sequence[str]) -> Plan:
    """The model's plan of the listed portfolios, or its default, checked: every portfolio exactly once, alone only
    for a model with `decide`, in a group only for one with `decide_group`, and after another step only for a `decide`
    that takes `earlier`. A wrong plan raises, failing the run."""
    model = state.model
    if model.plan is None:
        plan = Plan.parallel(planned_ids) if model.decide is not None else Plan.group(DEFAULT_GROUP, planned_ids)
    else:
        data = state.group_data(planned_ids)
        with logs.timed(log, "planned the portfolios", portfolios=len(planned_ids)) as fields:
            with engine.auditing_no_io():
                plan = model.plan(data, state.shared, state.params)
            if not isinstance(plan, Plan):
                msg = f"{model.module}.plan returned {type(plan).__name__}, not a trellis.Plan: return Plan.series(ids), Plan.groups(...) or another Plan"
                raise TypeError(msg)
            fields.update(steps=sum(1 for _ in plan.leaves()), groups=sum(leaf.kind == "group" for leaf in plan.leaves()))
    check_plan(model, plan, planned_ids)
    return plan


def check_plan(model: LoadedModel, plan: Plan, portfolios: Sequence[str]) -> None:
    """Raise unless `plan` places every portfolio in `portfolios` exactly once, and each step is one the model can
    decide."""
    where = f"{model.module}.plan" if model.plan is not None else f"{model.module}'s default plan"
    plan.check(portfolios, where=where)
    leaves = list(plan.leaves())
    if model.decide is None and (alone := [leaf.id for leaf in leaves if leaf.kind == "portfolio"]):
        msg = f"{where} decides portfolios {alone[:5]} alone, and the model has no decide: put each in a Plan.group, or export decide(portfolio, shared, params)"
        raise TypeError(msg)
    if model.decide_group is None and (grouped := [leaf.id for leaf in leaves if leaf.kind == "group"]):
        msg = f"{where} decides groups {grouped[:5]}, and the model has no decide_group: export decide_group(group, shared, params), or plan each portfolio alone"
        raise TypeError(msg)
    if not model.takes_earlier and (after := [leaf.id for leaf in plan.after_something() if leaf.kind == "portfolio"]):
        msg = f"{where} decides portfolios {after[:5]} after other steps, and decide does not take earlier: write decide(portfolio, shared, params, *, earlier)"
        raise TypeError(msg)


def _needs_prefetch(plan: Plan, state: State, pool: Workers[State, Work, object] | None) -> bool:
    """Whether `prepare_portfolio` should be pipelined in the worker pool instead of fused into each decide step.
    A single portfolio, solo-only `Plan.parallel`, saturated `Plan.chains`, and saturated `Plan.parallel` of groups
    fuse directly to avoid double-pickling `Prepared`; `series`, narrow `groups`, `waves`, and narrow chains pipeline
    `Prepare` across workers."""
    if pool is None or state.model.prepare_portfolio is None:
        return False
    if plan.kind == "portfolio":
        return False
    if plan.kind == "parallel":
        if all(step.kind == "portfolio" for step in plan.steps):
            return False
        if len(plan.steps) >= pool.size and all(
            step.kind in ("portfolio", "group") or (step.kind == "series" and all(leaf.kind in ("portfolio", "group") for leaf in step.steps)) for step in plan.steps
        ):
            return False
    return True


def _step_key(step: Plan | Unit) -> StepKey:
    """A step's key: `(kind, id)`, so a portfolio id like `'group:S1'` never collides with group `'S1'`."""
    return ("group", step.id) if step.kind == "group" else ("portfolio", step.id)


def _units(plan: Plan, *, fused: bool) -> dict[StepKey, Unit]:
    """Each step of the plan, by key."""
    units: dict[StepKey, Unit] = {}
    for leaf in plan.leaves():
        kind: StepKind = "group" if leaf.kind == "group" else "portfolio"
        ids = leaf.portfolio_ids if kind == "group" else (leaf.id,)
        units[_step_key(leaf)] = Unit(kind, leaf.id, ids, fused=fused)
    return units


def _hydrate(unit: Unit, preps: Mapping[str, Prepared]) -> Unit:
    """`unit` filled with each member's `Prepared` outcome from the prefetch pipeline."""
    prepared: dict[str, object] = {}
    prep_seconds: dict[str, float] = {}
    prep_errors: dict[str, str | list[str]] = {}
    for portfolio_id in unit.portfolio_ids:
        found = preps[portfolio_id]
        prep_seconds[portfolio_id] = found.seconds
        if found.error is not None:
            prep_errors[portfolio_id] = found.error
        else:
            prepared[portfolio_id] = found.prepared
    return Unit(unit.kind, unit.id, unit.portfolio_ids, prepared, prep_seconds, prep_errors, fused=False)


# one piece of work


def prepare_one(state: State, portfolio_id: str) -> Prepared:
    """One portfolio's `prepare_portfolio`, in whichever process runs it. A failure is logged here, where its traceback
    is whole. A model that lists its portfolios rejects one it does not list."""
    start, model = time.perf_counter(), state.model
    with logs.fields(portfolio_id=portfolio_id):
        try:
            slice_start = time.perf_counter()
            data = state.portfolio(portfolio_id)
            slice_ms = logs.ms_since(slice_start)
            if LISTING in declared(model.data) and getattr(data, LISTING).empty:
                return Prepared(portfolio_id, None, f"not one of the portfolios the model lists on {data.as_of_date}", time.perf_counter() - start)
            hook_start = time.perf_counter()
            if model.prepare_portfolio is not None:
                with engine.auditing_no_io():
                    prepared = model.prepare_portfolio(data, state.shared, state.params)
            else:
                prepared = data
            hook_ms = logs.ms_since(hook_start)
        except Reject as rejected:
            log.info("rejected %s as it prepared", portfolio_id, extra={"reasons": list(rejected.reasons)[:20]})
            return Prepared(portfolio_id, None, list(rejected.reasons), time.perf_counter() - start)
        except ContractError:
            raise
        except Exception as error:
            log.exception("could not prepare %s", portfolio_id)
            return Prepared(portfolio_id, None, _reason(error, model), time.perf_counter() - start)
        log.debug("prepared %s", portfolio_id, extra={"slice_ms": slice_ms, "hook_ms": hook_ms, "ms": logs.ms_since(start)})
    return Prepared(portfolio_id, prepared, None, time.perf_counter() - start)


def decide_chain(state: State, chain: Chain, runner: PoolRunner | None = None) -> list[UnitDecided]:
    """Each step of a chain in turn, each given the accepted results of the steps before it, on top of the chain's
    `earlier`."""
    start = time.perf_counter()
    earlier = Earlier(state.model.results, chain.earlier)
    decided = []
    earlier_add_s = 0.0
    for i, unit in enumerate(chain.units):
        found = decide_unit(state, unit, earlier, runner)
        if i + 1 < len(chain.units):
            add_start = time.perf_counter()
            earlier.add(found)
            earlier_add_s += time.perf_counter() - add_start
        decided.append(found)
    log.debug(
        "decided chain",
        extra={
            "steps": len(chain.units),
            "ms": logs.ms_since(start),
            "earlier_add_ms": round(earlier_add_s * 1000, 1),
            "earlier_concat_ms": round(earlier.concat_s * 1000, 1),
            "earlier_concats": earlier.concat_calls,
        },
    )
    return decided


def decide_unit(state: State, unit: Unit, earlier: Earlier, runner: PoolRunner | None = None) -> UnitDecided:
    if unit.kind == "group":
        return _decide_group(state, unit, earlier, runner)
    return _decide_portfolio(state, unit, earlier)


def _decide_portfolio(state: State, unit: Unit, earlier: Earlier) -> UnitDecided:
    """One portfolio, prepared if it is not, and decided alone; its results checked against their row models. A failure
    is logged here, where its traceback is whole, and rejects this portfolio alone."""
    model, portfolio_id = state.model, unit.id
    if portfolio_id in unit.prep_errors:
        return UnitDecided(unit, [_failed(portfolio_id, unit.prep_errors[portfolio_id], unit.prep_seconds.get(portfolio_id, 0.0))])
    step_start = time.perf_counter()
    start = step_start - unit.prep_seconds.get(portfolio_id, 0.0)
    prep_start = time.perf_counter()
    if unit.fused:
        prepared = prepare_one(state, portfolio_id)
        if prepared.error is not None:
            return UnitDecided(unit, [_failed(portfolio_id, prepared.error, prepared.seconds)])
        portfolio = prepared.prepared
    else:
        portfolio = unit.prepared[portfolio_id] if unit.prepared is not None else state.portfolio(portfolio_id)
    prep_ms = logs.ms_since(prep_start)
    with logs.fields(portfolio_id=portfolio_id):
        try:
            earlier_start = time.perf_counter()
            more = {"earlier": earlier.tables()} if model.takes_earlier else {}
            earlier_ms = logs.ms_since(earlier_start)
            hook_start = time.perf_counter()
            with engine.auditing_no_io():
                raw = _hook(model.decide, model, "decide")(portfolio, state.shared, state.params, **more)
            results = _results(model, raw)
            hook_ms = logs.ms_since(hook_start)
        except Reject as rejected:
            log.info("rejected %s", portfolio_id, extra={"reasons": list(rejected.reasons)[:20]})
            return UnitDecided(unit, [_failed(portfolio_id, list(rejected.reasons), time.perf_counter() - start)])
        except ContractError:
            raise
        except Exception as error:
            log.exception("could not decide %s", portfolio_id)
            return UnitDecided(unit, [_failed(portfolio_id, _reason(error, model), time.perf_counter() - start)])
        validate_start = time.perf_counter()
        checked, why = check_results(portfolio_id, results)
        validate_ms = logs.ms_since(validate_start)
        if checked is None:
            return UnitDecided(unit, [_failed(portfolio_id, why, time.perf_counter() - start)])
        stack_start = time.perf_counter()
        stacked = Stacked(stack(model.results, [(portfolio_id, checked)]).tables)
        stack_ms = logs.ms_since(stack_start)
        outcome = Outcome(portfolio_id, list(checked.reasons), time.perf_counter() - start, dict(checked.metrics), stacked, model.results)
        rows = {name: len(frame) for name, frame in checked.tables.items()}
        log.info(
            "decided %s: %s",
            portfolio_id,
            "accepted" if outcome.accepted else "rejected",
            extra={
                "reasons": outcome.reasons[:20],
                "rows": rows,
                "seconds": outcome.seconds,
                "prep_ms": prep_ms,
                "earlier_ms": earlier_ms,
                "hook_ms": hook_ms,
                "validate_ms": validate_ms,
                "stack_ms": stack_ms,
                "ms": logs.ms_since(step_start),
            },
        )
    return UnitDecided(unit, [outcome])


def check_results(portfolio_id: str, results: Results) -> tuple[Results | None, list[str]]:
    """A portfolio's results checked against their row models, and its metrics finite; or None and why not, which
    rejects this portfolio alone."""
    try:
        checked = results.validated()
    except InvalidData as error:
        log.exception("%s returned results that do not match its Results", portfolio_id)
        failures = error.failures
        found = list(dict.fromkeys(failures["reason"])) if failures is not None and len(failures) else [str(error)]
        return None, [brief(found)]
    except (TypeError, ValueError) as error:
        log.exception("%s returned results that do not match its Results", portfolio_id)
        return None, [f"{type(error).__name__}: {error}"]
    if bad := nonfinite(checked.metrics):
        log.error("%s reported metrics that are not finite numbers", portfolio_id, extra={"reasons": bad})
        return None, [brief(bad)]
    return checked, []


def _ready_group(state: State, unit: Unit) -> tuple[Unit | None, dict[str, Outcome]]:
    """The ready members of a group as a `Unit`, and the rejected outcomes of any that failed `prepare_portfolio`."""
    if unit.fused and state.model.prepare_portfolio is not None:
        unit = _hydrate(unit, {portfolio_id: prepare_one(state, portfolio_id) for portfolio_id in unit.portfolio_ids})
    prep_failed = {portfolio_id: _failed(portfolio_id, why, unit.prep_seconds.get(portfolio_id, 0.0)) for portfolio_id, why in unit.prep_errors.items()}
    ready_ids = tuple(portfolio_id for portfolio_id in unit.portfolio_ids if portfolio_id not in prep_failed)
    if not ready_ids:
        return None, prep_failed
    ready_prepared = None if unit.prepared is None else {portfolio_id: unit.prepared[portfolio_id] for portfolio_id in ready_ids}
    ready_seconds = {portfolio_id: unit.prep_seconds[portfolio_id] for portfolio_id in ready_ids if portfolio_id in unit.prep_seconds}
    return Unit("group", unit.id, ready_ids, ready_prepared, ready_seconds), prep_failed


def _combine_group(unit: Unit, found: UnitDecided, prep_failed: Mapping[str, Outcome]) -> UnitDecided:
    """Merge a group's decided outcomes with any members rejected during `prepare_portfolio`, in `unit.portfolio_ids` order."""
    if not prep_failed:
        return found
    by_id = {outcome.portfolio_id: outcome for outcome in found.outcomes}
    combined = [prep_failed[portfolio_id] if portfolio_id in prep_failed else by_id[portfolio_id] for portfolio_id in unit.portfolio_ids]
    return UnitDecided(unit, combined, found.group)


def _decide_group(state: State, unit: Unit, earlier: Earlier, runner: PoolRunner | None) -> UnitDecided:
    """One group, decided together in whichever process runs it, and its return checked: what is wrong with it as a
    whole rejects every portfolio of the group, and what is wrong with one portfolio's rows or metrics that one alone.
    Members that failed `prepare_portfolio` are left out of the group's call; if none is ready, `decide_group` is not
    called."""
    model = state.model
    active, prep_failed = _ready_group(state, unit)
    if active is None:
        return UnitDecided(unit, [prep_failed[portfolio_id] for portfolio_id in unit.portfolio_ids], None)
    start = time.perf_counter()
    with logs.fields(group_id=active.id):
        earlier_start = time.perf_counter()
        group = _group(state, active.id, active.portfolio_ids, active.prepared, earlier=earlier.snapshot(), runner=runner)
        earlier_ms = logs.ms_since(earlier_start)
        hook_start = time.perf_counter()
        try:
            with engine.auditing_no_io():
                returned = _hook(model.decide_group, model, "decide_group")(group, state.shared, state.params)
        except Reject as rejected:
            log.info("rejected group %s", active.id, extra={"reasons": list(rejected.reasons)[:20]})
            return _combine_group(unit, _group_failed(active, list(rejected.reasons), time.perf_counter() - start), prep_failed)
        except BrokenProcessPool, ContractError:
            raise  # a worker died (retry alone) or model code broke the contract
        except Exception as error:
            log.exception("could not decide group %s", active.id)
            return _combine_group(unit, _group_failed(active, [_reason(error, model)], time.perf_counter() - start), prep_failed)
        hook_ms = logs.ms_since(hook_start)
        seconds = time.perf_counter() - start
        assemble_start = time.perf_counter()
        try:
            found = _assembled(model, active, returned, seconds)
        except (TypeError, ValueError) as error:
            log.exception("group %s returned decisions that do not match its Results", active.id)
            return _combine_group(unit, _group_failed(active, [f"{type(error).__name__}: {error}"], seconds), prep_failed)
        assemble_ms = logs.ms_since(assemble_start)
    accepted = sum(outcome.accepted for outcome in found.outcomes)
    rejected = [outcome.portfolio_id for outcome in found.outcomes if not outcome.accepted]
    group_reasons = found.group.reasons if found.group else []
    log.info(
        "decided group %s: %d of %d portfolios accepted",
        active.id,
        accepted,
        len(found.outcomes),
        extra={
            "reasons": group_reasons[:20],
            "rejected_examples": rejected[:20],
            "seconds": seconds,
            "earlier_ms": earlier_ms,
            "hook_ms": hook_ms,
            "assemble_ms": assemble_ms,
            "ms": logs.ms_since(start),
        },
    )
    return _combine_group(unit, found, prep_failed)


def _group(
    state: State, group_id: str, portfolio_ids: Sequence[str], prepared: Mapping[str, object] | None, *, earlier: Tables | Callable[[], Tables], runner: PoolRunner | None
) -> Group[Datasets, object]:
    """A group as its hook is given it: its portfolios prepared, or sliced from the data when first read."""
    model = state.model
    return Group[Datasets, object](
        group_id,
        portfolio_ids,
        portfolios=prepared if prepared is not None else state.portfolio,
        data=lambda: state.group_data(portfolio_ids),
        shared=state.shared,
        params=state.params,
        earlier=earlier,
        runner=None if runner is None else runner.bind(prepared),
        reason=lambda portfolio_id, error: _logged(portfolio_id, error, model),
        context=lambda portfolio_id: logs.fields(portfolio_id=portfolio_id),
    )


def _logged(portfolio_id: str, error: Exception, model: LoadedModel) -> str:
    """The reason of one portfolio's call of a group's `decide_each` that raised, logged with its traceback, in the
    `except` block that caught it."""
    log.error("could not decide %s", portfolio_id, exc_info=error)
    return _reason(error, model)


def _assembled(model: LoadedModel, unit: Unit, returned: object, seconds: float) -> UnitDecided:
    """A group's return as its outcomes; what is wrong with it as a whole raises."""
    where = f"{model.module}.decide_group"
    if not isinstance(returned, Decisions):
        msg = f"{where} returned {type(returned).__name__}, not trellis.Decisions: return Decisions({{portfolio_id: Results(...)}}), Results.stacked(...) or group.decide_each(...)"
        raise TypeError(msg)
    if bad := nonfinite(returned.metrics):
        msg = f"{where} reported group metrics that are not finite numbers: {brief(bad)}"
        raise ValueError(msg)
    group = GroupOutcome(unit.id, list(unit.portfolio_ids), dict(returned.metrics), list(returned.reasons), seconds)
    match returned.kind:
        case "rejected":
            tables, metrics, reasons = None, {}, {portfolio_id: list(returned.reasons) for portfolio_id in unit.portfolio_ids}
        case "stacked":
            tables, metrics, reasons = _from_stacked(model, unit, returned)
        case _:
            tables, metrics, reasons = _from_each(model, unit, returned)
    stacked = Stacked(tables) if tables is not None else None
    share = seconds / len(unit.portfolio_ids)
    outcomes = []
    for portfolio_id in unit.portfolio_ids:
        why = [*reasons.get(portfolio_id, ()), *(returned.reasons if returned.kind != "rejected" else ())]
        has = stacked is not None and portfolio_id in metrics
        own = Outcome(portfolio_id, why, unit.prep_seconds.get(portfolio_id, 0.0) + share, metrics.get(portfolio_id, {}), stacked if has else None, model.results, unit.id)
        log.debug("decided %s in group %s: %s", portfolio_id, unit.id, "accepted" if own.accepted else "rejected", extra={"reasons": why[:20]})
        outcomes.append(own)
    return UnitDecided(unit, outcomes, group)


def _from_each(model: LoadedModel, unit: Unit, decisions: Decisions) -> tuple[dict[str, pd.DataFrame], dict[str, dict[str, float]], dict[str, list[str]]]:
    """A `Results` per portfolio, each checked alone, stacked: the tables, the metrics of each portfolio whose results
    passed, and each one's own reasons."""
    where = f"{model.module}.decide_group"
    given, failed = decisions.portfolios or {}, decisions.failed
    allowed = set(unit.portfolio_ids)
    if missing := [portfolio_id for portfolio_id in unit.portfolio_ids if portfolio_id not in given and portfolio_id not in failed]:
        msg = f"{where} returned no results for portfolios {missing[:5]} of group {unit.id}: return each ready portfolio's"
        raise ValueError(msg)
    if unknown := sorted((set(given) | set(failed)) - allowed):
        msg = f"{where} returned results for portfolios {unknown[:5]}, which are not group {unit.id}'s ready portfolios"
        raise ValueError(msg)
    if wrong := [portfolio_id for portfolio_id in unit.portfolio_ids if portfolio_id in given and not isinstance(given[portfolio_id], model.results)]:
        msg = f"{where} returned {type(given[wrong[0]]).__name__} for portfolio {wrong[0]}, not its {model.results.__name__}"
        raise TypeError(msg)
    passed: list[tuple[str, Results]] = []
    reasons: dict[str, list[str]] = {portfolio_id: list(found) for portfolio_id, found in failed.items()}
    for portfolio_id in unit.portfolio_ids:
        if portfolio_id not in given:
            continue
        checked, why = check_results(portfolio_id, given[portfolio_id])
        if checked is None:
            reasons[portfolio_id] = why
            continue
        passed.append((portfolio_id, checked))
        reasons[portfolio_id] = list(checked.reasons)
    tables = stack(model.results, passed).tables
    return tables, {portfolio_id: dict(results.metrics) for portfolio_id, results in passed}, reasons


def _from_stacked(model: LoadedModel, unit: Unit, decisions: Decisions) -> tuple[dict[str, pd.DataFrame], dict[str, dict[str, float]], dict[str, list[str]]]:
    """Frames stacked across the group, checked once: the tables of the portfolios whose rows and metrics passed, their
    metrics, and each portfolio's reasons."""
    where = f"{model.module}.decide_group"
    if decisions.results is not None and decisions.results is not model.results:
        msg = f"{where} returned {decisions.results.__name__}.stacked(...), not {model.results.__name__}.stacked(...)"
        raise TypeError(msg)
    allowed = set(unit.portfolio_ids)
    if unknown := sorted(set(decisions.portfolio_reasons) - allowed):
        msg = f"{where} returned reasons for portfolios {unknown[:5]}, which are not group {unit.id}'s ready portfolios"
        raise ValueError(msg)
    failed: dict[str, list[str]] = {}
    tables: dict[str, pd.DataFrame] = {}
    given = decisions.tables or {}
    empty_tables: dict[str, pd.DataFrame] | None = None
    for name, table in model.results.declared().items():
        if (frame := given.get(name)) is None:
            if empty_tables is None:
                empty_tables = stack(model.results, ()).tables
            tables[name] = empty_tables[name]
            continue
        tables[name], rejected = validate_stacked_result(table.row, frame, name=name, key=table.key, allowed=allowed)
        for portfolio_id, reasons in rejected.items():
            failed.setdefault(portfolio_id, []).extend(reasons)
    metrics: dict[str, dict[str, float]] = {}
    if decisions.portfolio_metrics is not None:
        metrics, rejected = validate_metrics_frame(decisions.portfolio_metrics, allowed=allowed)
        for portfolio_id, reasons in rejected.items():
            failed.setdefault(portfolio_id, []).extend(reasons)
    if failed:
        for portfolio_id, reasons in failed.items():
            log.error("%s returned rows or metrics that do not match its Results", portfolio_id, extra={"reasons": reasons[:20]})
        tables = {name: frame[~frame[PORTFOLIO_ID].isin(list(failed))].reset_index(drop=True) for name, frame in tables.items()}
    passed = {portfolio_id: metrics.get(portfolio_id, {}) for portfolio_id in unit.portfolio_ids if portfolio_id not in failed}
    reasons = {portfolio_id: [brief(failed[portfolio_id])] if portfolio_id in failed else list(decisions.portfolio_reasons.get(portfolio_id, ())) for portfolio_id in unit.portfolio_ids}
    return tables, passed, reasons


def _call(state: State, call: Call) -> tuple[bool, object]:
    """One call of a group's function on one portfolio, in a worker."""
    portfolio = call.portfolio if call.has_portfolio else state.portfolio(call.portfolio_id)
    with logs.fields(portfolio_id=call.portfolio_id):
        if not call.isolate:
            with engine.auditing_no_io():
                return True, call.fn(portfolio, state.shared, state.params, call.arg)
        try:
            with engine.auditing_no_io():
                return True, call.fn(portfolio, state.shared, state.params, call.arg)
        except Reject as rejected:
            log.info("rejected %s", call.portfolio_id, extra={"reasons": list(rejected.reasons)[:20]})
            return False, list(rejected.reasons)
        except ContractError:
            raise
        except Exception as error:
            log.exception("could not decide %s", call.portfolio_id)
            return False, [_reason(error, state.model)]


# the walker: the plan's steps, at most `workers` pieces of work in flight


@dataclass
class _Task:
    """A piece of work and what to do with its result."""

    item: Prepare | Chain
    name: str
    here: bool
    """Decided in this process: a step with nothing parallel above it, or every step of a run with one worker."""
    done: Callable[[object], None]


def _is_group(item: Prepare | Chain) -> bool:
    return isinstance(item, Chain) and any(unit.kind == "group" for unit in item.units)


class PoolRunner:
    """Sends a group's calls, from a group decided in this process, to the run's workers, at most `workers` at once."""

    def __init__(self, walker: _Walker, prepared: Mapping[str, object] | None = None) -> None:
        self._walker, self._prepared = walker, prepared

    def bind(self, prepared: Mapping[str, object] | None) -> PoolRunner:
        return PoolRunner(self._walker, prepared)

    def __call__(self, fn: Callable[..., object], items: Sequence[tuple[str, object]], *, isolate: bool) -> list[tuple[bool, object]]:
        pool = self._walker.pool
        if pool is None:
            msg = "a group's calls go to the run's workers only when it has some"
            raise RuntimeError(msg)
        start = time.perf_counter()
        submit_s = wait_s = result_s = 0.0
        calls = deque(enumerate(items))
        found: dict[int, tuple[bool, object]] = {}
        flying: dict[Future[object], tuple[int, str]] = {}
        with engine.auditing_no_io(active=False):
            try:
                while calls or flying:
                    while calls and len(flying) < pool.size:
                        i, (portfolio_id, arg) = calls.popleft()
                        if self._prepared is not None and portfolio_id in self._prepared:
                            has_portfolio, portfolio = True, self._prepared[portfolio_id]
                        else:
                            has_portfolio, portfolio = False, None
                        t = time.perf_counter()
                        flying[pool.submit(Call(fn, portfolio_id, portfolio, arg, isolate, has_portfolio=has_portfolio))] = (i, portfolio_id)
                        submit_s += time.perf_counter() - t
                    t = time.perf_counter()
                    finished, _ = wait(flying, return_when=FIRST_COMPLETED)
                    wait_s += time.perf_counter() - t
                    for future in finished:
                        i, portfolio_id = flying.pop(future)
                        t = time.perf_counter()
                        try:
                            found[i] = cast("tuple[bool, object]", future.result())
                        except BrokenProcessPool, ContractError:
                            raise
                        except Exception as error:
                            if not isolate:
                                raise
                            log.exception("could not decide %s", portfolio_id)
                            found[i] = (False, [f"error: {error!r}"])
                        result_s += time.perf_counter() - t
            finally:
                if flying:
                    for future in flying:
                        future.cancel()
                    wait(flying)
        log.info(
            "ran group calls in pool",
            extra={
                "items": len(items),
                "workers": pool.size,
                "submit_ms": round(submit_s * 1000, 1),
                "wait_ms": round(wait_s * 1000, 1),
                "result_ms": round(result_s * 1000, 1),
                "ms": logs.ms_since(start),
            },
        )
        return [found[i] for i in range(len(items))]


@dataclass
class _WalkerTiming:
    """Cumulative timings for one `_Walker` phase."""

    tasks_here: int = 0
    tasks_pool: int = 0
    prep_tasks: int = 0
    guard_wait_s: float = 0.0
    here_s: float = 0.0
    submit_s: float = 0.0
    wait_s: float = 0.0
    result_s: float = 0.0
    callback_s: float = 0.0
    first_submit_at: float | None = None
    first_result_s: float | None = None

    def fields(self, phase: str, start: float) -> dict[str, object]:
        return {
            "phase": phase,
            "tasks_here": self.tasks_here,
            "tasks_pool": self.tasks_pool,
            "prep_tasks": self.prep_tasks,
            "guard_wait_ms": round(self.guard_wait_s * 1000, 1),
            "here_ms": round(self.here_s * 1000, 1),
            "submit_ms": round(self.submit_s * 1000, 1),
            "wait_ms": round(self.wait_s * 1000, 1),
            "result_ms": round(self.result_s * 1000, 1),
            "callback_ms": round(self.callback_s * 1000, 1),
            "first_result_ms": round(self.first_result_s * 1000, 1) if self.first_result_s is not None else None,
            "ms": logs.ms_since(start),
        }


@dataclass
class _WaitingStep:
    """A plan step whose upstream `series` dependency has finished, waiting on its portfolios' `Prepare` tasks."""

    chain: Chain
    name: str
    here: bool
    done: Callable[[object], None]
    needed: tuple[str, ...]
    remaining: int = 0


class _Walker:
    """Decides a plan: each step once every step before it in a series has, at most `workers` pieces of work in flight,
    in this process when there are no workers; pipelining `Prepare` across workers when `prefetch=True`; and retrying
    work lost when a worker died each alone."""

    def __init__(self, state: State, pool: Workers[State, Work, object] | None, guard: Callable[[], None] | None) -> None:
        self.state, self.pool, self._guard = state, pool, guard
        self._queue: deque[_Task] = deque()
        self._flying: dict[Future[object], _Task] = {}
        self._decided: dict[StepKey, UnitDecided] = {}
        self._timing = _WalkerTiming()
        self._prefetch = False
        self._prep_pending: dict[str, None] = {}
        self._prep_urgent: deque[str] = deque()
        self._prep_ready: dict[str, Prepared] = {}
        self._prep_in_flight: set[str] = set()
        self._waiting_by_pid: dict[str, _WaitingStep] = {}

    # what it decides

    def decide(self, plan: Plan | None, units: Mapping[StepKey, Unit], *, prefetch: bool = False) -> _Found:
        """Every step of `plan`, each as `units` holds it, by its key."""
        start = time.perf_counter()
        self._timing = _WalkerTiming()
        self._decided = {}
        self._prefetch = prefetch and self.pool is not None
        self._prep_pending = dict.fromkeys(plan.portfolios()) if self._prefetch and plan is not None else {}
        self._prep_urgent = deque()
        self._prep_ready = {}
        self._prep_in_flight = set()
        self._waiting_by_pid = {}
        if plan is not None:
            self._start(plan, units, Earlier(self.state.model.results, None), lone=True, done=lambda _: None)
            self._run()
        log.info("walker finished", extra=self._timing.fields("decide", start))
        return _Found([self._decided[_step_key(leaf)] for leaf in plan.leaves()] if plan is not None else [])

    def _start(self, node: Plan, units: Mapping[StepKey, Unit], earlier: Earlier, *, lone: bool, done: Callable[[list[UnitDecided]], None]) -> None:
        """Start `node`, given `earlier`, and call `done` with what its steps decided, in the plan's order, once they have.
        `lone`: nothing parallel is above it."""
        if node.kind in ("portfolio", "group") or (not lone and node.kind == "series" and all(step.kind in ("portfolio", "group") for step in node.steps)):
            chain = tuple(units[_step_key(leaf)] for leaf in node.leaves())
            base = earlier.tables() if earlier.any else None
            name = chain[0].name if len(chain) == 1 else f"the series of {chain[0].name} and {len(chain) - 1} more"
            here = lone or self.pool is None

            def on_done(result: object) -> None:
                self._chain_done(cast("list[UnitDecided]", result), done)

            if self._prefetch:
                self._wait_for_prep(Chain(chain, base), name, here=here, done=on_done)
            else:
                self._queue.append(_Task(Chain(chain, base), name, here, on_done))
            return
        if node.kind == "parallel":
            slots: list[list[UnitDecided] | None] = [None] * len(node.steps)

            def collect(i: int, found: list[UnitDecided]) -> None:
                slots[i] = found
                if all(slot is not None for slot in slots):
                    done([decided for slot in slots for decided in slot or ()])

            for i, step in enumerate(node.steps):
                self._start(step, units, earlier, lone=False, done=lambda found, i=i: collect(i, found))
            return
        self._series(node.steps, units, earlier.copy(), lone=lone, done=done)

    def _series(self, steps: Sequence[Plan], units: Mapping[StepKey, Unit], earlier: Earlier, *, lone: bool, done: Callable[[list[UnitDecided]], None]) -> None:
        """Each of `steps` once the one before it has decided, given `earlier` and the accepted rows of those before it."""
        decided: list[UnitDecided] = []

        def after(position: int, found: list[UnitDecided]) -> None:
            decided.extend(found)
            for unit in found:
                earlier.add(unit)
            if position + 1 == len(steps):
                done(decided)
            else:
                self._start(steps[position + 1], units, earlier, lone=lone, done=lambda found: after(position + 1, found))

        self._start(steps[0], units, earlier, lone=lone, done=lambda found: after(0, found))

    def _chain_done(self, found: list[UnitDecided], done: Callable[[list[UnitDecided]], None]) -> None:
        for unit in found:
            self._decided[_step_key(unit.unit)] = unit
        done(found)

    # unified prefetch coordination

    def _wait_for_prep(self, chain: Chain, name: str, *, here: bool, done: Callable[[object], None]) -> None:
        needed = tuple(pid for unit in chain.units for pid in unit.portfolio_ids)
        missing = [pid for pid in needed if pid not in self._prep_ready]
        step = _WaitingStep(chain, name, here, done, needed, remaining=len(missing))
        if not missing:
            self._enqueue_hydrated(step)
            return
        for pid in missing:
            self._waiting_by_pid[pid] = step
            if pid in self._prep_pending:
                self._prep_urgent.append(pid)

    def _on_prepared(self, portfolio_id: str, result: Prepared) -> None:
        self._prep_in_flight.discard(portfolio_id)
        self._prep_ready[portfolio_id] = result
        step = self._waiting_by_pid.pop(portfolio_id, None)
        if step is not None:
            step.remaining -= 1
            if step.remaining == 0:
                self._enqueue_hydrated(step)

    def _enqueue_hydrated(self, step: _WaitingStep) -> None:
        preps = {pid: self._prep_ready.pop(pid) for pid in step.needed}
        hydrated = tuple(_hydrate(unit, preps) for unit in step.chain.units)
        self._queue.append(_Task(Chain(hydrated, step.chain.earlier), step.name, step.here, step.done))

    def _has_here_group(self) -> bool:
        return any(task.here and _is_group(task.item) for task in self._queue) or any(step.here and _is_group(step.chain) for step in self._waiting_by_pid.values())

    def _pop_next_prep(self) -> str | None:
        if not self._prefetch or self.pool is None or len(self._flying) >= self.pool.size:
            return None
        if self._queue and self._queue[0].here and _is_group(self._queue[0].item):
            return None  # draining in-flight work before running a parent `group` step
        while self._prep_urgent:
            pid = self._prep_urgent.popleft()
            if pid in self._prep_pending:
                del self._prep_pending[pid]
                return pid
        if not self._prep_pending or self._has_here_group():
            return None  # do not speculatively prefetch past a parent `group` boundary
        lookahead = max(self.pool.size * 4, MIN_PREFETCH)
        if len(self._prep_ready) + len(self._prep_in_flight) >= lookahead:
            return None
        pid = next(iter(self._prep_pending))
        del self._prep_pending[pid]
        return pid

    def _fill_preps(self) -> None:
        while (pid := self._pop_next_prep()) is not None:
            self._prep_in_flight.add(pid)
            self._submit_pool(_Task(Prepare(pid), f"portfolio {pid}", False, lambda res, p=pid: self._on_prepared(p, cast("Prepared", res))), is_prep=True)

    def _submit_pool(self, task: _Task, *, is_prep: bool = False) -> None:
        if self.pool is None:
            msg = "no worker pool"
            raise RuntimeError(msg)
        submit_start = time.perf_counter()
        if self._timing.first_submit_at is None:
            self._timing.first_submit_at = submit_start
        self._flying[self.pool.submit(task.item)] = task
        self._timing.submit_s += time.perf_counter() - submit_start
        if is_prep:
            self._timing.prep_tasks += 1
        else:
            self._timing.tasks_pool += 1

    # how it runs the work

    def _harvest_done(self) -> None:
        if done := [future for future in self._flying if future.done()]:
            if self._timing.first_result_s is None and self._timing.first_submit_at is not None:
                self._timing.first_result_s = time.perf_counter() - self._timing.first_submit_at
            self._settle(done)

    def _run(self) -> None:
        while self._queue or self._flying or self._waiting_by_pid:
            while self._queue:
                task = self._queue[0]
                if task.here:
                    if _is_group(task.item) and self._flying:
                        break  # drain in-flight work so PoolRunner has the whole pool
                    self._queue.popleft()
                    if not _is_group(task.item):
                        self._harvest_done()
                        self._fill_preps()
                    self._here(task)
                    continue
                if self.pool is None or len(self._flying) >= self.pool.size:
                    break
                self._queue.popleft()
                self._submit_pool(task)
            self._fill_preps()
            if self._queue and self._queue[0].here and not (_is_group(self._queue[0].item) and self._flying):
                continue
            if self._flying:
                wait_start = time.perf_counter()
                finished = wait(self._flying, return_when=FIRST_COMPLETED)[0]
                self._timing.wait_s += time.perf_counter() - wait_start
                if self._timing.first_result_s is None and self._timing.first_submit_at is not None:
                    self._timing.first_result_s = time.perf_counter() - self._timing.first_submit_at
                self._settle(finished)

    def _run_guard(self) -> None:
        if self._guard is not None:
            guard_start = time.perf_counter()
            self._guard()
            self._timing.guard_wait_s += time.perf_counter() - guard_start
            self._guard = None

    def _here(self, task: _Task) -> None:
        self._run_guard()
        self._timing.tasks_here += 1
        here_start = time.perf_counter()
        try:
            result = work(self.state, task.item, PoolRunner(self) if self.pool is not None else None)
        except BrokenProcessPool:
            self._timing.here_s += time.perf_counter() - here_start
            self._retry([task])
            return
        self._timing.here_s += time.perf_counter() - here_start
        cb_start = time.perf_counter()
        task.done(result)
        self._timing.callback_s += time.perf_counter() - cb_start

    def _settle(self, finished: Iterable[Future[object]]) -> None:
        """Hand each finished piece of work its result; if a worker died, wait for the rest in flight, which died with
        it, and try each of those again alone."""
        lost: list[_Task] = []
        for future in self._in_order(finished):
            self._settle_one(future, lost)
        if not lost:
            return
        if self._flying:
            rest, _ = wait(self._flying)
            for future in self._in_order(rest):
                self._settle_one(future, lost)
        self._retry(lost)

    def _settle_one(self, future: Future[object], lost: list[_Task]) -> None:
        task = self._flying.pop(future)
        res_start = time.perf_counter()
        try:
            result = future.result()
        except BrokenProcessPool:
            lost.append(task)
            return
        except ContractError:
            raise
        except Exception as error:  # failed between processes, as a result that does not pickle
            log.exception("could not decide %s", task.name)
            result = _lost(task.item, f"error: {error!r}")
        self._timing.result_s += time.perf_counter() - res_start
        cb_start = time.perf_counter()
        task.done(result)
        self._timing.callback_s += time.perf_counter() - cb_start

    def _in_order(self, futures: Iterable[Future[object]]) -> list[Future[object]]:
        found = set(futures)
        return [future for future in self._flying if future in found]

    def _retry(self, lost: Sequence[_Task]) -> None:
        """Work lost when a worker died, tried again each alone in a process of its own, a chain one step at a time: a
        piece that dies alone fails the run, naming its step."""
        if self.pool is None:
            msg = "work was lost with no worker processes"
            raise RuntimeError(msg)
        self.pool.renew()
        log.warning(
            "a worker process died, as when the kernel kills one that runs out of memory; trying the %d pieces of work it took with it again, each alone",
            len(lost),
            extra={"examples": [task.name for task in lost][:20]},
        )
        for task in lost:
            if isinstance(task.item, Chain) and len(task.item.units) > 1:
                task.done(self._unfused(task.item))
            else:
                task.done(self._alone(task.item, task.name))

    def _unfused(self, chain: Chain) -> list[UnitDecided]:
        earlier = Earlier(self.state.model.results, chain.earlier)
        decided = []
        for unit in chain.units:
            [found] = cast("list[UnitDecided]", self._alone(Chain((unit,), earlier.tables() if earlier.any else None), unit.name))
            earlier.add(found)
            decided.append(found)
        return decided

    def _alone(self, item: Prepare | Chain, name: str) -> object:
        if self.pool is None:
            msg = "work was lost with no worker processes"
            raise RuntimeError(msg)
        try:
            return self.pool.alone(item)
        except BrokenProcessPool:
            log.error("%s killed its worker process again, alone", name)  # noqa: TRY400 -- the death is the story, not a traceback
            msg = (
                f"{name} killed its worker process twice, the second time alone: it runs out of memory, or crashes in native code. "
                "The run's data is saved in its snapshot, if it saves one: replay it, or run it with data=RUN_ID and workers=1, to reproduce it"
            )
            raise WorkerDiedError(msg) from None


@dataclass(frozen=True)
class _Found:
    decided: list[UnitDecided]
    """Each step, in the plan's order."""

    @property
    def groups(self) -> list[GroupOutcome]:
        return [unit.group for unit in self.decided if unit.group is not None]

    def outcomes_in(self, chosen: Sequence[str], failed: Mapping[str, Outcome] | None = None) -> list[Outcome]:
        """Every outcome, in the run's order."""
        found = {outcome.portfolio_id: outcome for unit in self.decided for outcome in unit.outcomes} | dict(failed or {})
        return [found[portfolio_id] for portfolio_id in chosen]


class Earlier:
    """The accepted result rows of the steps before one, in the plan's order, each table stacked with `portfolio_id`
    first: grown a step at a time by appending chunks, and concatenated per table only when read."""

    def __init__(self, results: type[Results], base: Tables | None, *, _chunks: dict[str, list[pd.DataFrame]] | None = None, _empty: dict[str, pd.DataFrame] | None = None) -> None:
        self._results = results
        self._empty: dict[str, pd.DataFrame] = _empty if _empty is not None else stack(results, ()).tables
        if _chunks is not None:
            self._chunks = _chunks
        else:
            self._chunks = {}
            for name in self._empty:
                if base is not None and name in base:
                    frame = base._raw(name)  # noqa: SLF001 -- internal read without an extra copy
                    self._chunks[name] = [frame] if len(frame) else []
                else:
                    self._chunks[name] = []
        self.any = any(bool(chunks) for chunks in self._chunks.values())
        """Some step before has accepted rows."""
        self.concat_s = 0.0
        self.concat_calls = 0

    def copy(self) -> Earlier:
        return Earlier(self._results, None, _chunks={name: list(chunks) for name, chunks in self._chunks.items()}, _empty=self._empty)

    def add(self, decided: UnitDecided) -> None:
        """A step's accepted rows, after those already added."""
        accepted = {outcome.portfolio_id for outcome in decided.outcomes if outcome.accepted and outcome.stacked is not None}
        stacked = next((outcome.stacked for outcome in decided.outcomes if outcome.stacked is not None), None)
        if not accepted or stacked is None:
            return
        for name, frame in stacked.accepted(decided.unit.portfolio_ids, accepted).items():
            if len(frame):
                self._chunks[name].append(frame)
                self.any = True

    def tables(self) -> Tables:
        """A lazy `Tables` view of the rows added so far: each table is concatenated only when read, and returned as a
        shallow copy so in-process mutations cannot leak into later steps or sibling branches."""
        snap = {name: tuple(chunks) for name, chunks in self._chunks.items()}
        return Tables({}, _resolve=lambda name: self._materialize(name, snap[name]), _names=tuple(self._empty))

    def snapshot(self) -> Callable[[], Tables]:
        """A zero-cost factory returning `self.tables()` frozen at the current step, for lazy `Group.earlier`."""
        snap = {name: tuple(chunks) for name, chunks in self._chunks.items()}
        return lambda: Tables({}, _resolve=lambda name: self._materialize(name, snap[name]), _names=tuple(self._empty))

    def _materialize(self, name: str, chunks: tuple[pd.DataFrame, ...]) -> pd.DataFrame:
        if not chunks:
            return self._empty[name]
        if len(chunks) == 1:
            return chunks[0]
        start = time.perf_counter()
        merged = pd.concat(chunks, ignore_index=True)
        elapsed = time.perf_counter() - start
        self.concat_s += elapsed
        self.concat_calls += 1
        current = self._chunks[name]
        if len(current) >= len(chunks) and all(a is b for a, b in zip(current, chunks, strict=False)):
            current[: len(chunks)] = [merged]
        log.debug("concatenated earlier table", extra={"table": name, "pending_chunks": len(chunks), "rows": len(merged), "ms": round(elapsed * 1000, 1)})
        return merged


def brief(reasons: Iterable[str]) -> str:
    """Reasons as one, the first five of them, deduplicated, and how many more there are."""
    found = list(dict.fromkeys(reasons))
    return "; ".join(found[:5]) + (f"; and {len(found) - 5} more" if len(found) > 5 else "")


def _hook(hook: Callable[..., object] | None, model: LoadedModel, name: str) -> Callable[..., object]:
    if hook is None:
        msg = f"{model.module} has no {name}"
        raise TypeError(msg)
    return hook


def _results(model: LoadedModel, returned: object) -> Results:
    if not isinstance(returned, model.results):
        msg = f"{model.module}.decide returned {type(returned).__name__}, not its Results"
        raise TypeError(msg)
    return returned


def _model_frame_path(filename: str, code: Path) -> Path | None:
    if not filename or (filename.startswith("<") and filename.endswith(">")):
        return None
    try:
        path = Path(filename).resolve()
    except OSError:
        return None
    excluded = (
        not path.is_relative_to(code)
        or "site-packages" in path.parts
        or "dist-packages" in path.parts
        or any(path.is_relative_to(prefix) for prefix in _PREFIXES)
        or path.is_relative_to(_FI_CORE_ROOT)
        or (path.is_relative_to(_TRELLIS_ROOT) and not path.is_relative_to(_EXAMPLE_ROOT))
    )
    return None if excluded else path


def _reason(error: Exception, model: LoadedModel) -> str:
    """A hook's error as its portfolio's reason: the error, and the last line of the model's own code it passed through.
    The model's code is what sits beside its folder, as `models/shared/` sits beside `models/income/`."""
    code = model.directory.resolve().parent
    frames = [(path, frame) for frame in traceback.extract_tb(error.__traceback__) if (path := _model_frame_path(frame.filename, code)) is not None]
    if frames:
        last_path, last_frame = frames[-1]
        where = f", at {last_path.relative_to(code.parent).as_posix()}:{last_frame.lineno} in {last_frame.name}"
    else:
        where = ""
    return f"{type(error).__name__}: {error}{where}"


def _failed(portfolio_id: str, why: str | list[str], seconds: float = 0.0) -> Outcome:
    return Outcome(portfolio_id, [why] if isinstance(why, str) else list(why), seconds)


def _group_failed(unit: Unit, why: list[str], seconds: float = 0.0) -> UnitDecided:
    """A group whose call failed, or whose return is wrong as a whole: each of its portfolios rejected with why."""
    share = seconds / max(len(unit.portfolio_ids), 1)
    outcomes = [Outcome(portfolio_id, list(why), unit.prep_seconds.get(portfolio_id, 0.0) + share, group_id=unit.id) for portfolio_id in unit.portfolio_ids]
    return UnitDecided(unit, outcomes, GroupOutcome(unit.id, list(unit.portfolio_ids), {}, list(why), seconds))


def _lost(item: Prepare | Chain, why: str) -> object:
    """The result of a piece of work that failed between processes: each of its portfolios rejected with why."""
    if isinstance(item, Prepare):
        return Prepared(item.portfolio_id, None, why, 0.0)
    return [_group_failed(unit, [why]) if unit.kind == "group" else UnitDecided(unit, [_failed(unit.id, why)]) for unit in item.units]
