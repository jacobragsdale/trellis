"""Deciding portfolios with a model's hooks: `prepare_shared` once, then for each portfolio `prepare_portfolio` and
`decide`, whose `Results` are checked against their row models as soon as it returns. A portfolio is accepted when its
hooks raised nothing and its results carry no reasons. Pure computation, with no I/O, so it runs in worker processes;
`trellis.runs` loads the data and saves what it returns.

A model that defines `order` decides in turn: its portfolios are prepared in parallel, then decided one at a time, in
the order it returns, each given `earlier`, the accepted results of the portfolios before it.

A hook's error rejects its portfolio alone. Its reason names the error and the last line of the model's code it passed
through, such as `KeyError: 'score', at models/income/model.py:84 in decide`, and the log holds its whole traceback."""

import logging
import time
import traceback
from collections.abc import Hashable, Mapping, Sequence
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

import numpy as np
from numpy.typing import ArrayLike

from trellis import engine, logs, models
from trellis.contract import LISTING, PORTFOLIO_ID, Datasets, Params, Results, Tables, declared, stack
from trellis.errors import InvalidData
from trellis.models import LoadedModel

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Outcome:
    """One portfolio's result: what it decided, and why it may not be accepted, if it may not."""

    portfolio_id: str
    results: Results | None
    """Its tables, each checked against its row model, and its metrics. None when a hook raised, or a table failed its
    check."""
    reasons: list[str]
    """Why it may not be accepted: its results' reasons, or the error that stopped it. Empty when accepted."""
    seconds: float
    """To prepare and decide the portfolio."""

    @property
    def accepted(self) -> bool:
        return not self.reasons


@dataclass(frozen=True)
class Decided:
    outcomes: list[Outcome]
    """In the run's portfolio order."""
    order: list[str] | None
    """The order the portfolios decided in, one at a time, for a model that decides in turn; None when they decided at
    once."""


@dataclass(frozen=True)
class Turns:
    """A saved run of a model that decides in turn, for deciding some of its portfolios alone: the order its portfolios
    decided in, and the accepted portfolios' result tables, from which each one's `earlier` is built."""

    order: list[str]
    accepted: Tables
    """Each result table's rows of the run's accepted portfolios, typed by the model's row models as they are now."""

    def earlier(self, portfolio_id: str) -> Tables:
        """What `portfolio_id` saw: the accepted rows of the portfolios before it in the order, in that order. A
        portfolio the order lacks, as one that failed to prepare, comes after all of them."""
        position = {portfolio_id: i for i, portfolio_id in enumerate(self.order)}
        before = position.get(portfolio_id, len(self.order))
        tables = {}
        for name, frame in self.accepted.tables.items():
            rank = frame[PORTFOLIO_ID].map(position)
            kept = frame[rank < before].assign(_rank=rank[rank < before]).sort_values("_rank", kind="stable").drop(columns="_rank")
            tables[name] = kept.reset_index(drop=True)
        return Tables(tables)


def decide_all(model: LoadedModel, params: Params, data: Datasets, portfolio_ids: Sequence[str], *, workers: int, only: Sequence[str] | None = None, turns: Turns | None = None) -> Decided:
    """Run `prepare_shared` once here, then prepare and decide each portfolio in up to `workers` processes. A model that
    defines `order` prepares its portfolios in parallel, then decides them one at a time, here, in its order. `only`
    decides and returns those portfolios alone: for a model that decides in turn, given `turns`, each decides alone
    against what it saw in that saved run; without them, the portfolios before them in its order decide too."""
    logs.include(model.module.partition(".")[0])
    with logs.timed(log, "prepared what the portfolios share"):
        shared = model.prepare_shared(data, params) if model.prepare_shared else data
    state = State(model.module, params, data, shared, turns)
    chosen = [portfolio_id for portfolio_id in portfolio_ids if only is None or portfolio_id in only]
    with logs.timed(log, "decided portfolios", portfolios=len(chosen), workers=workers) as fields:
        if model.order is None:
            decided = Decided(engine.each_portfolio(_decide, state, chosen, workers=workers, failed=_failed), None)
        elif turns is not None and only is not None:
            decided = Decided(engine.each_portfolio(_decide_saved_turn, state, chosen, workers=workers, failed=_failed), turns.order)
        else:
            decided = in_turn(model, state, portfolio_ids, workers=workers, only=only)
        rejected = [outcome.portfolio_id for outcome in decided.outcomes if not outcome.accepted]
        fields.update(rejected=len(rejected), rejected_examples=rejected[:20], in_turn=decided.order is not None)
    return decided


def in_turn(model: LoadedModel, state: State, portfolio_ids: Sequence[str], *, workers: int, only: Sequence[str] | None) -> Decided:
    """Decide one portfolio at a time, in the model's order, each given the accepted results of those before it: a
    rejected portfolio's results are not among them, so it leaves what it would have taken to the next. With `only`,
    the order stops at the last of them."""
    prepared, order = _in_order(model, state, portfolio_ids, workers=workers)
    last = max((order.index(portfolio_id) for portfolio_id in only if portfolio_id in order), default=-1) if only is not None else len(order) - 1
    accepted: list[tuple[str, Results]] = []
    outcomes: dict[str, Outcome] = {}
    for portfolio_id in order[: last + 1]:
        outcome = outcomes[portfolio_id] = finish(model, state, prepared[portfolio_id], stack(model.results, accepted))
        if outcome.accepted and outcome.results is not None:
            accepted.append((portfolio_id, outcome.results))
    failed = {portfolio_id: _failed(portfolio_id, result.error) for portfolio_id, result in prepared.items() if result.error is not None}
    reported = [portfolio_id for portfolio_id in portfolio_ids if only is None or portfolio_id in only]
    return Decided([(outcomes | failed)[portfolio_id] for portfolio_id in reported], order)


def _in_order(model: LoadedModel, state: State, portfolio_ids: Sequence[str], *, workers: int) -> tuple[dict[str, Prepared], list[str]]:
    """Every portfolio prepared, in parallel, and the order the prepared ones decide in."""
    prepared = {result.portfolio_id: result for result in engine.each_portfolio(prepare_one, state, portfolio_ids, workers=workers, failed=_unprepared)}
    ready = {portfolio_id: result.prepared for portfolio_id, result in prepared.items() if result.error is None}
    order = list(model.order(ready, state.shared, state.params)) if model.order else list(ready)
    if sorted(order) != sorted(ready):
        msg = f"{model.module}.order must return every prepared portfolio once, in the order they decide: got {logs.brief({'order': order})['order']} for {len(ready)} portfolios"
        raise ValueError(msg)
    return prepared, order


@dataclass
class State:
    """What every portfolio's decision shares, shipped once to each worker process."""

    module: str
    params: Params
    data: Datasets
    shared: object
    """What `prepare_shared` returned, or the run's data without it."""
    turns: Turns | None = None
    """For a model that decides in turn, deciding some portfolios of a saved run alone: what each saw in it."""

    @cached_property
    def _rows(self) -> dict[str, Mapping[Hashable, ArrayLike]]:
        """Each sliced dataset's row positions, by portfolio id: found once per process, not once per portfolio. A dataset
        with `per` is sliced by that column, and the model's listing by its `portfolio_id`."""
        columns = {dataset.name: dataset.per or PORTFOLIO_ID for attribute, dataset in declared(type(self.data)).items() if dataset.per is not None or attribute == LISTING}
        return {name: self.data.frames[name].groupby(column).indices for name, column in columns.items()}

    def portfolio(self, portfolio_id: str) -> Datasets:
        """The portfolio's slice of the data: its rows of each per-portfolio dataset, and every other dataset whole. Each
        frame is a shallow copy, so a model that adds a column to one changes no other portfolio's."""
        frames = {name: frame.copy(deep=False) for name, frame in self.data.frames.items()}
        for name, rows in self._rows.items():
            frames[name] = frames[name].take(np.asarray(rows.get(portfolio_id, ()), dtype=np.intp)).reset_index(drop=True)
        return type(self.data)(frames, as_of_date=self.data.as_of_date, portfolio_id=portfolio_id)


@dataclass(frozen=True)
class Prepared:
    portfolio_id: str
    prepared: object
    """The portfolio: what `prepare_portfolio` returned, or the portfolio's slice of the data without it."""
    error: str | None
    seconds: float


def prepare_one(state: State, portfolio_id: str) -> Prepared:
    """One portfolio's `prepare_portfolio`, in whichever process runs it. A failure is logged here, where its traceback
    is whole. A model that lists its portfolios rejects one it does not list."""
    start, model = time.perf_counter(), models.load(state.module)
    with logs.fields(portfolio_id=portfolio_id):
        try:
            data = state.portfolio(portfolio_id)
            if LISTING in declared(model.data) and getattr(data, LISTING).empty:
                return Prepared(portfolio_id, None, f"not one of the portfolios the model lists on {data.as_of_date}", time.perf_counter() - start)
            prepared = model.prepare_portfolio(data, state.shared, state.params) if model.prepare_portfolio else data
        except Exception as error:
            log.exception("could not prepare %s", portfolio_id)
            return Prepared(portfolio_id, None, _reason(error, model), time.perf_counter() - start)
    return Prepared(portfolio_id, prepared, None, time.perf_counter() - start)


def _decide(state: State, portfolio_id: str) -> Outcome:
    """One portfolio, prepared and decided, in whichever process runs it."""
    prepared = prepare_one(state, portfolio_id)
    if prepared.error is not None:
        return _failed(portfolio_id, prepared.error, prepared.seconds)
    return finish(models.load(state.module), state, prepared)


def _decide_saved_turn(state: State, portfolio_id: str) -> Outcome:
    """One portfolio of a saved run of a model that decides in turn, prepared and decided alone, with what it saw in
    that run as its `earlier`."""
    prepared = prepare_one(state, portfolio_id)
    if prepared.error is not None or state.turns is None:
        return _failed(portfolio_id, prepared.error or "error: no saved run to decide it against", prepared.seconds)
    return finish(models.load(state.module), state, prepared, state.turns.earlier(portfolio_id))


def finish(model: LoadedModel, state: State, prepared: Prepared, earlier: Tables | None = None) -> Outcome:
    """Decide a prepared portfolio, given `earlier` for a model that decides in turn, and check its results against
    their row models. A failure is logged here, where its traceback is whole, and rejects this portfolio alone."""
    start, portfolio_id = time.perf_counter() - prepared.seconds, prepared.portfolio_id
    with logs.fields(portfolio_id=portfolio_id):
        try:
            arguments = (prepared.prepared, state.shared, state.params) if model.order is None else (prepared.prepared, state.shared, state.params, earlier or stack(model.results, ()))
            results = _results(model, model.decide(*arguments))
        except Exception as error:
            log.exception("could not decide %s", portfolio_id)
            return _failed(portfolio_id, _reason(error, model), time.perf_counter() - start)
        try:
            results = results.validated()
        except InvalidData as error:
            log.exception("%s returned results that do not match its Results", portfolio_id)
            found = list(dict.fromkeys(error.failures["reason"])) if len(error.failures) else [str(error)]
            return _failed(portfolio_id, "; ".join(found[:5]) + (f"; and {len(found) - 5} more" if len(found) > 5 else ""), time.perf_counter() - start)
        except (TypeError, ValueError) as error:
            log.exception("%s returned results that do not match its Results", portfolio_id)
            return _failed(portfolio_id, f"{type(error).__name__}: {error}", time.perf_counter() - start)
        outcome = Outcome(portfolio_id, results, list(results.reasons), time.perf_counter() - start)
        rows = {name: len(frame) for name, frame in results.tables.items()}
        log.info("decided %s: %s", portfolio_id, "accepted" if outcome.accepted else "rejected", extra={"reasons": outcome.reasons[:20], "rows": rows, "seconds": outcome.seconds})
        return outcome


def _results(model: LoadedModel, returned: object) -> Results:
    if not isinstance(returned, model.results):
        msg = f"{model.module}.decide returned {type(returned).__name__}, not its Results"
        raise TypeError(msg)
    return returned


def _reason(error: Exception, model: LoadedModel) -> str:
    """A hook's error as its portfolio's reason: the error, and the last line of the model's own code it passed through.
    The model's code is what sits beside its folder, as `models/shared/` sits beside `models/income/`."""
    code = model.directory.parent
    frames = [frame for frame in traceback.extract_tb(error.__traceback__) if Path(frame.filename).is_relative_to(code)]
    where = f", at {Path(frames[-1].filename).relative_to(code.parent).as_posix()}:{frames[-1].lineno} in {frames[-1].name}" if frames else ""
    return f"{type(error).__name__}: {error}{where}"


def _failed(portfolio_id: str, why: str, seconds: float = 0.0) -> Outcome:
    return Outcome(portfolio_id, None, [why], seconds)


def _unprepared(portfolio_id: str, why: str) -> Prepared:
    return Prepared(portfolio_id, None, why, 0.0)
