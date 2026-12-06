"""Research on saved runs, which reads only snapshots, so an agent can try a hundred variants without touching
production data: `sweep` decides a snapshot once per params file into one comparison table, `regress` replays a
model's recent runs with today's code and lists every result that changed, `trial` decides one portfolio from Python
and hands back what it saw, and `describe` says what a model reads, takes and reports, as JSON."""

import json
import math
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
from pydantic import JsonValue

import trellis
from trellis.contract import Params, Tables, declared, load_order
from trellis.deciding import Outcome, State, decide_all, finish, prepare_one
from trellis.models import HOOKS, LoadedModel
from trellis.runs import GivenParams, Run, Snapshot, open_snapshot, read_params, saved_runs
from trellis.snapshots import read_results
from trellis.storage import Root

REGRESS_COLUMNS = ["run_id", "portfolio_id", "status_before", "status_after", "table", "key", "column", "before", "after"]


def sweep(snapshot: Snapshot, variants: Sequence[Path | tuple[str, GivenParams]], *, workers: int = 1) -> pd.DataFrame:
    """One row per variant and portfolio: `variant`, `portfolio_id`, `accepted`, `seconds`, a column per metric, and
    `reasons`. A variant is a params file, named by its stem, or a name and params, a path, a mapping or an instance.
    Every variant is validated before any decides, so a misspelled key in the hundredth fails the sweep at once."""
    named = [(variant.stem, variant) if isinstance(variant, Path) else variant for variant in variants]
    params = [(name, read_params(snapshot.model, given)[0]) for name, given in named]
    rows = []
    for variant, values in params:
        decided = decide_all(snapshot.model, values, snapshot.data, snapshot.info.portfolios, workers=workers, only=snapshot.portfolios())
        rows += [{"variant": variant, **_row(outcome)} for outcome in decided.outcomes]
    metrics = list(dict.fromkeys(name for row in rows for name in row if name not in ("variant", "portfolio_id", "accepted", "seconds", "reasons")))
    return pd.DataFrame(rows, columns=pd.Index(["variant", "portfolio_id", "accepted", "seconds", *metrics, "reasons"]))


def _row(outcome: Outcome) -> dict[str, object]:
    metrics = outcome.results.metrics if outcome.results else {}
    return {"portfolio_id": outcome.portfolio_id, "accepted": outcome.accepted, "seconds": outcome.seconds, **metrics, "reasons": "; ".join(outcome.reasons)}


def regress(model: LoadedModel, snapshots: Root, *, last: int = 20, labels: dict[str, str] | None = None, workers: int = 1, tolerance: float = 0.0) -> pd.DataFrame:
    """Replay the model's `last` most recent runs under `snapshots`, replays and what-ifs (runs with patches) aside, with the code you have now and each
    run's own params, and list every change: `run_id`, `portfolio_id`, `status_before`, `status_after`, `table`, `key`
    (the row's key, as JSON), `column`, and `before` and `after` (each value as JSON). A changed value is a row; a row
    added or removed is a row with no `column`, whose `before` or `after` holds its other columns; a portfolio whose status alone changed is a row with no `table`. Every
    result table is compared by `("portfolio_id", *key)`, over every decided portfolio, accepted or not, and so is each
    portfolio's metrics: a metric that changed is a row with no `table` and no `key`, its `column` the metric's name.
    Two floats within `tolerance` of each other, absolutely or relative to the larger, are the same; by default only
    equal ones are. `labels` keeps only the runs labelled so, such as `purpose=production`."""
    rows: list[dict[str, object]] = []
    recent = [folder for folder, info in saved_runs(snapshots, model) if info.original and (labels or {}).items() <= info.labels.items()][:last]
    for root in recent:
        saved, before = open_snapshot(root), read_results(root)
        status = dict(zip(before.portfolios["portfolio_id"], before.portfolios["status"], strict=True))
        decided = decide_all(saved.model, saved.params, saved.data, saved.info.portfolios, workers=workers).outcomes
        after = Run(None, None, saved.data, saved.model.results, decided)
        changes: dict[str, list[dict[str, object]]] = {}
        for name, table in saved.model.results.declared().items():
            was = before.tables.tables.get(name, after.all[name].iloc[0:0])
            for change in _changed(was, after.all[name], ("portfolio_id", *table.key), tolerance):
                changes.setdefault(str(change.pop("portfolio_id")), []).append({"table": name, **change})
        metrics_before = {(str(row.portfolio_id), str(row.metric)): row.value for row in before.metrics.itertuples()}
        metrics_after = {(outcome.portfolio_id, metric): value for outcome in decided if outcome.results for metric, value in outcome.results.metrics.items()}
        for portfolio_id, metric in sorted(metrics_before.keys() | metrics_after.keys()):
            old, new = metrics_before.get((portfolio_id, metric)), metrics_after.get((portfolio_id, metric))
            if not _same(old, new, tolerance):
                changes.setdefault(portfolio_id, []).append({"table": None, "key": None, "column": metric, "before": _json(old), "after": _json(new)})
        for outcome in decided:
            was, now = status.get(outcome.portfolio_id), "accepted" if outcome.accepted else "rejected"
            common = {"run_id": saved.info.run_id, "portfolio_id": outcome.portfolio_id, "status_before": was, "status_after": now}
            found = changes.get(outcome.portfolio_id, [])
            rows += [common | change for change in found] if found else [common | dict.fromkeys(REGRESS_COLUMNS[4:])] if was != now else []
    return pd.DataFrame(rows, columns=pd.Index(REGRESS_COLUMNS), dtype=object)  # object, so a null stays None


def _changed(before: pd.DataFrame, after: pd.DataFrame, key: tuple[str, ...], tolerance: float) -> Iterator[dict[str, object]]:
    """Each value that differs between two frames of one table, matched by `key`, and each row only one of them has."""
    was, now = _by_key(before, key), _by_key(after, key)
    columns = [column for column in after.columns if column not in key]
    for found in sorted(was.keys() | now.keys(), key=lambda k: json.dumps(k, default=str)):
        identity = dict(zip(key, found, strict=True))
        common = {"portfolio_id": identity["portfolio_id"], "key": _json({k: v for k, v in identity.items() if k != "portfolio_id"})}
        if found not in now or found not in was:
            row = {side: None if record is None else {k: v for k, v in record.items() if k not in key} for side, record in (("before", was.get(found)), ("after", now.get(found)))}
            yield common | {"column": None, "before": _json(row["before"]), "after": _json(row["after"])}
            continue
        for column in columns:
            old, new = was[found].get(column), now[found].get(column)
            if not _same(old, new, tolerance):
                yield common | {"column": column, "before": _json(old), "after": _json(new)}


def _by_key(frame: pd.DataFrame, key: tuple[str, ...]) -> dict[tuple[object, ...], dict[str, object]]:
    records = frame.astype(object).where(frame.notna(), None).to_dict("records")
    return {tuple(record[k] for k in key): {str(column): value for column, value in record.items()} for record in records}


def _same(old: object, new: object, tolerance: float = 0.0) -> bool:
    if isinstance(old, float) and isinstance(new, float):
        if math.isnan(old) or math.isnan(new):
            return math.isnan(old) and math.isnan(new)
        return math.isclose(old, new, rel_tol=tolerance, abs_tol=tolerance) if tolerance else old == new
    return old == new


def _json(value: object) -> str | None:
    return None if value is None else json.dumps(value, default=str)


@dataclass(frozen=True)
class Trial:
    """One portfolio of a saved run, decided again from Python: what it saw and what it decided."""

    portfolio_id: str
    portfolio: object
    """What the model's `prepare_portfolio` returned, or the portfolio's slice of the data."""
    shared: object
    """What every portfolio shares: `prepare_shared`'s result, or the run's data."""
    earlier: Tables | None
    """For a model that decides in turn, the saved run's accepted results of the portfolios before it; None for one
    that does not."""
    outcome: Outcome
    """Its results, and why it may not be accepted, if it may not."""


def trial(snapshot: Snapshot, portfolio_id: str, params: Params | None = None) -> Trial:
    """Decide one portfolio of a saved run, with the run's params or others, in this process, as a run would: for a
    model that decides in turn, given what it saw in the saved run, the accepted results of the portfolios before it."""
    model, values = snapshot.model, params or snapshot.params
    shared = model.prepare_shared(snapshot.data, values) if model.prepare_shared else snapshot.data
    state = State(model.module, values, snapshot.data, shared)
    earlier = snapshot.turns().earlier(portfolio_id) if model.order is not None else None
    prepared = prepare_one(state, portfolio_id)
    outcome = finish(model, state, prepared, earlier) if prepared.error is None else Outcome(portfolio_id, None, [prepared.error], prepared.seconds)
    return Trial(portfolio_id, prepared.prepared, shared, earlier, outcome)


def describe(model: LoadedModel) -> dict[str, JsonValue]:
    """What an agent needs to drive research without reading the model's code: its params' JSON schema, the datasets
    it reads with their columns, rules, needs and what fills them, the order they load in, the tables its decisions
    return, the metrics it reports, and which hooks it defines."""
    datasets: dict[str, JsonValue] = {
        attribute: {
            "name": dataset.name,
            "source": dataset.provider().source,
            "providers": {name: provider.source for name, provider in dataset.providers.items()},
            "default_provider": dataset.default_provider,
            "per": dataset.per,
            "key": list(dataset.key),
            "needs": {need: _type_name(annotation) for need, annotation in dataset.needs.items()},
            "filled_by": {need: repr(fill) for need, fill in dataset.fills.items()},
            "batch_on": dataset.batch_on,
            "loads_after": list(dataset.depends_on()),
            "on_invalid": dataset.on_invalid,
            "max_invalid": dataset.max_invalid,
            "allow_empty": dataset.empty_ok,
            "check": getattr(dataset.check, "__qualname__", repr(dataset.check)) if dataset.check else None,
            "columns": dataset.row.model_json_schema()["properties"],
        }
        for attribute, dataset in declared(model.data).items()
    }
    tables: dict[str, JsonValue] = {name: {"key": list(table.key), "columns": table.row.model_json_schema()["properties"]} for name, table in model.results.declared().items()}
    return {
        "model": model.name,
        "module": model.module,
        "trellis_version": trellis.__version__,
        "hooks": [hook for hook in HOOKS if getattr(model, hook) is not None],
        "params": model.params.model_json_schema(),
        "datasets": datasets,
        "load_order": list[JsonValue](load_order(declared(model.data))),
        "results": tables,
        "metrics": model.metrics.model_json_schema() if model.metrics else None,
        "outputs": {name: {"to": output.to, "render": getattr(output.render, "__qualname__", repr(output.render))} for name, output in (model.outputs.declared() if model.outputs else {}).items()},
    }


def _type_name(annotation: object) -> str:
    """A need's type as written: `list[str]`, `date`."""
    return annotation.__name__ if isinstance(annotation, type) else str(annotation).replace("datetime.", "")
