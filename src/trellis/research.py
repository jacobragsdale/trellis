"""Research on saved runs, which reads only snapshots, so an agent can try a hundred variants without touching
production data: `sweep` decides a snapshot once per params file into one comparison table, `regress` replays a
model's recent runs with today's code and lists every result that changed, and `describe` says what a model reads,
takes and reports, as JSON. To step through one portfolio of a saved run, run it on that run's data from Python, with
one worker, and a breakpoint: `trellis.run(model, data=RUN_ID, portfolios=["P1"], workers=1)`."""

import json
import math
from collections.abc import Iterator, Sequence
from pathlib import Path

import pandas as pd
from fi_core.storage import Root
from pydantic import JsonValue

import trellis
from trellis.contract import declared, load_order
from trellis.deciding import GroupOutcome, Outcome, decide_all
from trellis.meta import COMPUTE_PROFILE, PARTITIONING, derived_asset_refs
from trellis.models import HOOKS, LoadedModel
from trellis.runs import GivenParams, Run, Snapshot, open_snapshot, read_params, saved_runs
from trellis.snapshots import read_results

REGRESS_COLUMNS = ["run_id", "portfolio_id", "status_before", "status_after", "table", "key", "column", "before", "after"]


def sweep(snapshot: Snapshot, variants: Sequence[Path | tuple[str, GivenParams]], *, workers: int = 1) -> pd.DataFrame:
    """One row per variant and portfolio: `variant`, `portfolio_id`, `accepted`, `seconds`, a column per metric, and
    `reasons`. A variant is a params file, named by its stem, or a name and params, a path, a mapping or an instance.
    Every variant is validated before any decides, so a misspelled key in the hundredth fails the sweep at once.

    For a model with `decide_group`, each row has its `group_id` after `portfolio_id`, empty for a portfolio decided
    alone, and its group's metrics, each named `group.NAME`. A `plan` that reads the params may plan the portfolios
    otherwise in each variant, which `group_id` shows."""
    named = [(variant.stem, variant) if isinstance(variant, Path) else variant for variant in variants]
    params = [(name, read_params(snapshot.model, given)[0]) for name, given in named]
    together = snapshot.model.decide_group is not None
    rows = []
    for variant, values in params:
        decided = decide_all(snapshot.model, values, snapshot.data, snapshot.portfolios(), workers=workers)
        grouped = {portfolio_id: group for group in decided.group_outcomes for portfolio_id in group.portfolio_ids}
        rows += [{"variant": variant, **_row(outcome, grouped.get(outcome.portfolio_id), together=together)} for outcome in decided.outcomes]
    fixed = ["variant", "portfolio_id", *(["group_id"] if together else []), "accepted", "seconds"]
    metrics = list(dict.fromkeys(name for row in rows for name in row if name not in (*fixed, "reasons")))
    return pd.DataFrame(rows, columns=pd.Index([*fixed, *metrics, "reasons"]))


def _row(outcome: Outcome, group: GroupOutcome | None = None, *, together: bool = False) -> dict[str, object]:
    metrics = outcome.metrics
    grouped: dict[str, object] = {"group_id": group.group_id if group else None} if together else {}
    group_metrics = {f"group.{name}": value for name, value in group.metrics.items()} if group else {}
    return {"portfolio_id": outcome.portfolio_id, **grouped, "accepted": outcome.accepted, "seconds": outcome.seconds, **metrics, **group_metrics, "reasons": "; ".join(outcome.reasons)}


def regress(model: LoadedModel, snapshots: Root, *, last: int = 20, labels: dict[str, str] | None = None, workers: int = 1, tolerance: float = 0.0, samples: int | None = None) -> pd.DataFrame:
    """Replay the model's `last` most recent runs under `snapshots`, replays and what-ifs (runs with patches) aside, with the code you have now and each
    run's own params, and list every change: `run_id`, `portfolio_id`, `status_before`, `status_after`, `table`, `key`
    (the row's key, as JSON), `column`, and `before` and `after` (each value as JSON). A changed value is a row; a row
    added or removed is a row with no `column`, whose `before` or `after` holds its other columns; a portfolio whose status alone changed is a row with no `table`. Every
    result table is compared by `("portfolio_id", *key)`, over every decided portfolio, accepted or not, and so is each
    portfolio's metrics: a metric that changed is a row with no `table` and no `key`, its `column` the metric's name.
    Two floats within `tolerance` of each other, absolutely or relative to the larger, are the same; by default only
    equal ones are. `labels` keeps only the runs labelled so, such as `purpose=production`. For a model that decides
    together, each group's metrics are compared too: a change is a row with no `portfolio_id`, its `table`
    `group_metrics`, its `key` the group's id. `samples` keeps at most that many changes per run and table."""
    rows: list[dict[str, object]] = []
    recent = [folder for folder, info in saved_runs(snapshots, model) if info.original and (labels or {}).items() <= info.labels.items()][:last]
    for root in recent:
        saved, before = open_snapshot(root), read_results(root)
        status = dict(zip(before.portfolios["portfolio_id"], before.portfolios["status"], strict=True))
        result = decide_all(saved.model, saved.params, saved.data, saved.info.portfolios, workers=workers)
        decided = result.outcomes
        after = Run(None, None, saved.data, saved.model.results, decided)
        changes: dict[str, list[dict[str, object]]] = {}
        for name, table in saved.model.results.declared().items():
            was = before.tables.tables.get(name, after.all[name].iloc[0:0])
            for change in _changed(was, after.all[name], ("portfolio_id", *table.key), tolerance):
                changes.setdefault(str(change.pop("portfolio_id")), []).append({"table": name, **change})
        metrics_before = {(str(row.portfolio_id), str(row.metric)): row.value for row in before.metrics.itertuples()}
        metrics_after = {(outcome.portfolio_id, metric): value for outcome in decided if outcome.stacked is not None for metric, value in outcome.metrics.items()}
        for portfolio_id, metric in sorted(metrics_before.keys() | metrics_after.keys()):
            old, new = metrics_before.get((portfolio_id, metric)), metrics_after.get((portfolio_id, metric))
            if not _same(old, new, tolerance):
                changes.setdefault(portfolio_id, []).append({"table": None, "key": None, "column": metric, "before": _json(old), "after": _json(new)})
        for outcome in decided:
            was, now = status.get(outcome.portfolio_id), "accepted" if outcome.accepted else "rejected"
            common = {"run_id": saved.info.run_id, "portfolio_id": outcome.portfolio_id, "status_before": was, "status_after": now}
            found = changes.get(outcome.portfolio_id, [])
            rows += [common | change for change in found] if found else [common | dict.fromkeys(REGRESS_COLUMNS[4:])] if was != now else []
        groups_before = {} if before.group_metrics is None else {(str(row.group_id), str(row.metric)): row.value for row in before.group_metrics.itertuples()}
        groups_after = {(group.group_id, metric): value for group in result.group_outcomes for metric, value in group.metrics.items()}
        for group_id, metric in sorted(groups_before.keys() | groups_after.keys()):
            old, new = groups_before.get((group_id, metric)), groups_after.get((group_id, metric))
            if not _same(old, new, tolerance):
                rows.append(
                    {
                        "run_id": saved.info.run_id,
                        "portfolio_id": None,
                        "status_before": None,
                        "status_after": None,
                        "table": "group_metrics",
                        "key": _json({"group_id": group_id}),
                        "column": metric,
                        "before": _json(old),
                        "after": _json(new),
                    }
                )
    found = pd.DataFrame(rows, columns=pd.Index(REGRESS_COLUMNS), dtype=object)  # object, so a null stays None
    if samples is None or found.empty:
        return found
    return found.groupby([found["run_id"], found["table"].fillna("")], sort=False, group_keys=False).head(samples).reset_index(drop=True)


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


def describe(model: LoadedModel) -> dict[str, JsonValue]:
    """What an agent needs to drive research without reading the model's code: its params' JSON schema, the datasets
    it reads with their columns, rules, needs and what fills them, the order they load in, the tables its decisions
    return, the metrics it reports, for each portfolio and for a group, which of `decide` and `decide_group` it decides
    with, whether its `decide` takes `earlier`, and which other hooks it defines."""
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
            "empty": dataset.empty_rule,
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
        "decide": [hook for hook in ("decide", "decide_group") if getattr(model, hook) is not None],
        "takes_earlier": model.takes_earlier,
        "hooks": [hook for hook in HOOKS if getattr(model, hook) is not None],
        "params": model.params.model_json_schema(),
        "datasets": datasets,
        "load_order": list[JsonValue](load_order(declared(model.data))),
        "results": tables,
        "metrics": model.metrics.model_json_schema() if model.metrics else None,
        "group_metrics": model.group_metrics.model_json_schema() if model.group_metrics else None,
        "outputs": {
            name: {"to": output.to, "when": output.when, "render": getattr(output.render, "__qualname__", repr(output.render))}
            for name, output in (model.outputs.declared() if model.outputs else {}).items()
        },
        "meta": _meta(model),
    }


def _meta(model: LoadedModel) -> JsonValue:
    """Who owns the model and when it runs, as its `Meta` says, with what `trellis` derives where it says nothing."""
    if model.meta is None:
        return None
    meta = model.meta
    return {
        "owner": meta.owner.model_dump(mode="json"),
        "tier": meta.tier,
        "retry_safe": meta.retry_safe,
        "compute_profile": meta.compute_profile or COMPUTE_PROFILE,
        "partitioning": meta.partitioning or PARTITIONING,
        "produces": [ref.name for ref in derived_asset_refs(model.name, model.outputs, meta)],
        "consumes": list(meta.consumes),
        "schedule": meta.schedule,
        "schedules": [schedule.model_dump(mode="json") for schedule in meta.schedules],
    }


def _type_name(annotation: object) -> str:
    """A need's type as written: `list[str]`, `date`."""
    return annotation.__name__ if isinstance(annotation, type) else str(annotation).replace("datetime.", "")
