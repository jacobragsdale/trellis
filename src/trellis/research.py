"""Research on saved runs, which reads only snapshots, so an agent can try a hundred variants without touching
production data: `sweep` solves a snapshot once per params file into one comparison table, `regress` replays a
model's recent runs with today's code and lists every result that changed, and `describe` says what a model reads,
takes and reports, as JSON. To step through one portfolio of a saved run, run it on that run's data from Python, with
one worker, and a breakpoint: `trellis.run(model, data=RUN_ID, portfolios=["P1"], workers=1)`."""

import itertools
import json
import logging
import math
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq
from fi_core.data.row import schema_key
from fi_core.diff import diff_frames
from fi_core.storage import Root
from pydantic import JsonValue

import trellis
from trellis import models
from trellis.contract import PORTFOLIO_ID, Datasets, Params, declared, load_order
from trellis.engine import Workers
from trellis.frames import typed
from trellis.meta import COMPUTE_PROFILE, PARTITIONING, produced_assets
from trellis.models import HOOKS, LoadedModel
from trellis.plan import Plan
from trellis.runs import GivenParams, Run, Snapshot, _unshared, align_columns, iter_saved_runs, read_params, resolve_workers
from trellis.snapshots import STATE_CONTRACT_VERSION, Code, GroupMetricRow, group_frames, read_info, read_results
from trellis.solving import GroupOutcome, Outcome, Solved, Stacked, WorkerContext, advance, check_plan, prepare_context, solve_all, start_state

log = logging.getLogger(__name__)

REGRESS_COLUMNS = ["run_id", "portfolio_id", "status_before", "status_after", "table", "key", "column", "before", "after"]


def state_before(saved: Snapshot, *, portfolio_id: str | None, group_id: str | None) -> object:
    """Inspect a saved decision with current hooks. No planning, solving, or model state in the snapshot."""
    info, model = saved.info, saved.model
    if info.state != "solved" or info.blotter is not None:
        msg = "state_before needs a completed solve and cannot inspect a blotter"
        raise ValueError(msg)
    if info.state_contract_version != STATE_CONTRACT_VERSION or not model.uses_state:
        msg = f"state_before needs a stateful model and a run with state contract version {STATE_CONTRACT_VERSION}"
        raise ValueError(msg)
    if (plan := info.plan) is None:
        msg = "No saved plan for state_before"
        raise ValueError(msg)
    if portfolio_id is not None:
        target = next((leaf for leaf in plan.leaves() if portfolio_id in leaf.portfolios()), None)
    else:
        target = next((leaf for leaf in plan.leaves() if leaf.kind == "group" and leaf.id == group_id), None)
    if target is None:
        msg = f"Target {portfolio_id or group_id!r} is outside the saved plan"
        raise ValueError(msg)
    current = Code.of(model.directory)
    unverified = current.git_sha is None or current != info.code or current.dirty is True or info.trellis_version != trellis.__version__
    log.log(
        logging.WARNING if unverified else logging.INFO,
        "state_before%s: saved %s (trellis %s), current %s (trellis %s)",
        " unverified" if unverified else "",
        info.code,
        info.trellis_version,
        current,
        trellis.__version__,
    )
    _, state = reconstruct(saved, plan, target)
    return state


def _same_params(saved: object, restored: object, native: object) -> bool:
    """Only a set's JSON array can change order when read under a different hash seed."""
    if saved == restored:
        return True
    if isinstance(native, set | frozenset) and isinstance(saved, list) and isinstance(restored, list):
        return sorted(json.dumps(item, sort_keys=True) for item in saved) == sorted(json.dumps(item, sort_keys=True) for item in restored)
    if isinstance(native, dict) and isinstance(saved, dict) and isinstance(restored, dict):
        return saved.keys() == restored.keys() and all(_same_params(value, restored.get(key), native.get(key)) for key, value in saved.items())
    if isinstance(native, list | tuple) and isinstance(saved, list) and isinstance(restored, list):
        return len(saved) == len(restored) == len(native) and all(_same_params(a, b, value) for a, b, value in zip(saved, restored, native, strict=True))
    return False


def reconstruct(saved: Snapshot, plan: Plan, target: Plan) -> tuple[WorkerContext, object]:
    """A fresh context and the incoming state, also used to test steps in isolation."""
    params = saved.params
    if not _same_params(saved.info.params, params.model_dump(mode="json"), params.model_dump()):
        msg = "Saved params changed when restored. Check for missing fields or a validator that converts units twice"
        raise ValueError(msg)
    context = prepare_context(saved.model, params, saved.data)
    listed = context.listed()
    ids = saved.info.portfolios
    check_plan(saved.model, plan, [pid for pid in ids if listed is None or pid in listed])
    decisions = _saved_decisions(saved, plan)
    outcomes = (decisions[pid] for leaf in plan.predecessors(target) for pid in leaf.portfolios() if pid in decisions)
    return context, advance(context, start_state(context), outcomes)


def _saved_decisions(saved: Snapshot, plan: Plan) -> dict[str, Outcome]:
    """Use status, including accepted decisions with zero rows. Never infer acceptance from table contents."""
    found = read_results(saved.root)
    ids = set(saved.info.portfolios)
    status = found.portfolios.set_index(PORTFOLIO_ID)["status"]
    if not status.index.is_unique or set(status.index) != ids or not status.isin(["accepted", "rejected"]).all():
        msg = "Invalid or missing saved portfolio status"
        raise ValueError(msg)
    accepted = set(status[status == "accepted"].index)
    if accepted - set(plan.portfolios()) or ids - accepted != set(found.reasons[PORTFOLIO_ID]):
        msg = "Saved status disagrees with the plan or rejection reasons"
        raise ValueError(msg)
    metrics: dict[str, dict[str, float]] = {pid: {} for pid in accepted}
    for pid, name, value in found.metrics[[PORTFOLIO_ID, "metric", "value"]].itertuples(index=False, name=None):
        if pid not in ids or (pid in accepted and (name in metrics[pid] or not math.isfinite(value))):
            msg = f"Invalid saved metric {name} for {pid}"
            raise ValueError(msg)
        if pid in accepted:
            metrics[pid][name] = float(value)
    tables = {}
    for name, table in saved.model.results.declared().items():
        if name not in found.tables:
            msg = f"Missing saved result table {name}"
            raise ValueError(msg)
        raw = found.tables[name]
        if missing := [key for key, field in table.row.model_fields.items() if field.is_required() and key not in raw]:
            msg = f"Missing required columns {missing} in saved result table {name}"
            raise ValueError(msg)
        frame = table.read_saved(raw)
        if not frame[PORTFOLIO_ID].isin(ids).all() or (table.key and (frame[list(table.key)].isna().any().any() or frame.duplicated([PORTFOLIO_ID, *table.key]).any())):
            msg = f"Invalid saved keys in result table {name}"
            raise ValueError(msg)
        tables[name] = frame
    stacked = Stacked(tables)
    return {pid: Outcome(pid, [], 0.0, metrics[pid], stacked, saved.model.results, leaf.id if leaf.kind == "group" else None) for leaf in plan.leaves() for pid in leaf.portfolios() if pid in accepted}


def copy_data(data: Datasets) -> Datasets:
    """Shallow-copy each dataset frame so `prepare_run` mutations cannot bleed across sweep variants."""
    return type(data)(_unshared(data.frames), as_of_date=data.as_of_date, portfolio_id=data.portfolio_id, portfolio_ids=data.portfolio_ids)


@dataclass
class _SweepState:
    """Shipped once per worker process for multi-variant parallel sweeps."""

    module: str
    data: Datasets
    portfolios: list[str]

    @cached_property
    def model(self) -> LoadedModel:
        return models.load(self.module)


def _run_sweep_variant(state: _SweepState, item: tuple[str, Params]) -> tuple[str, Solved]:
    variant, values = item
    return variant, solve_all(state.model, values, copy_data(state.data), state.portfolios, workers=1)


def sweep(snapshot: Snapshot, variants: Sequence[Path | tuple[str, GivenParams]], *, workers: int = 1) -> pd.DataFrame:
    """One row per variant and portfolio: `variant`, `portfolio_id`, `accepted`, `seconds`, a column per metric, and
    `reasons`. A variant is a params file, named by its stem, or a name and params, a path, a mapping or an instance.
    Every variant is validated before any solves, so a misspelled key in the hundredth fails the sweep at once.

    For a model with `solve_group`, each row has its `group_id` after `portfolio_id`, empty for a portfolio solved
    alone, and its group's metrics, each named `group.NAME`. A `plan` that reads the params may plan the portfolios
    otherwise in each variant, which `group_id` shows."""
    worker_count = resolve_workers(workers, 1)
    named = [(variant.stem, variant) if isinstance(variant, Path) else variant for variant in variants]
    params = [(name, read_params(snapshot.model, given)[0]) for name, given in named]
    together = snapshot.model.solve_group is not None
    solved_variants: list[tuple[str, Solved]]
    if worker_count > 1 and len(params) > 1:
        state = _SweepState(module=snapshot.model.module, data=snapshot.data, portfolios=snapshot.portfolios())
        with Workers(_run_sweep_variant, state, min(worker_count, len(params))) as pool:
            futures = [pool.submit(item) for item in params]
            solved_variants = [future.result() for future in futures]
    else:
        solved_variants = [(variant, solve_all(snapshot.model, values, copy_data(snapshot.data), snapshot.portfolios(), workers=worker_count)) for variant, values in params]
    rows = []
    for variant, solved in solved_variants:
        grouped = {portfolio_id: group for group in solved.group_outcomes for portfolio_id in group.portfolio_ids}
        rows += [{"variant": variant, **_row(outcome, grouped.get(outcome.portfolio_id), together=together)} for outcome in solved.outcomes]
    fixed = ["variant", "portfolio_id", *(["group_id"] if together else []), "accepted", "seconds"]
    metrics = list(dict.fromkeys(name for row in rows for name in row if name not in (*fixed, "reasons")))
    return pd.DataFrame(rows, columns=pd.Index([*fixed, *metrics, "reasons"]))


def _row(outcome: Outcome, group: GroupOutcome | None = None, *, together: bool = False) -> dict[str, object]:
    metrics = outcome.metrics
    grouped: dict[str, object] = {"group_id": group.group_id if group else None} if together else {}
    group_metrics = {f"group.{name}": value for name, value in group.metrics.items()} if group else {}
    return {"portfolio_id": outcome.portfolio_id, **grouped, "accepted": outcome.accepted, "seconds": outcome.seconds, **metrics, **group_metrics, "reasons": "; ".join(outcome.reasons)}


def saved_table_key(folder: Root, name: str) -> tuple[str, ...] | None:
    """Read `fi.key` metadata from `folder/results/NAME.parquet`, returning None when metadata is absent."""
    file = folder / "results" / f"{name}.parquet"
    if not file.exists():
        return None
    return schema_key(pq.read_schema(file.path, filesystem=file.fs))


def comparable_key(name: str, key: tuple[str, ...], before: pd.DataFrame, after: pd.DataFrame, *, atol: float, rtol: float) -> tuple[str, ...]:
    """Missing key columns must be detected before alignment pads them with nulls."""
    if key and all(col in before and col in after for col in key):
        return key
    if atol or rtol:
        log.warning("%s has no key common to both schemas. Comparing rows exactly without tolerances.", name)
    return ()


def _table_changes(name: str, before: pd.DataFrame, after: pd.DataFrame, full_key: tuple[str, ...], *, atol: float, rtol: float) -> list[tuple[str, dict[str, object]]]:
    left, right = align_columns(before, after)
    usable_key = comparable_key(name, full_key, before, after, atol=atol, rtol=rtol)
    diff = diff_frames(left, right, key=list(usable_key), atol=atol, rtol=rtol) if usable_key else diff_frames(left, right, key=())
    changes: list[tuple[str, dict[str, object]]] = []
    for row in diff.diffs.to_dict("records"):
        kind = str(row["kind"])
        raw_key = row["key"]
        col = None if pd.isna(row["column"]) else str(row["column"])
        val_before = None if pd.isna(row["before"]) else str(row["before"])
        val_after = None if pd.isna(row["after"]) else str(row["after"])
        if not pd.isna(raw_key):
            key_dict = json.loads(str(raw_key))
            pid = str(key_dict.pop(PORTFOLIO_ID)) if isinstance(key_dict, dict) and PORTFOLIO_ID in key_dict else ""
            key_json: str | None = json.dumps(key_dict, default=str) if isinstance(key_dict, dict) else str(raw_key)
            changes.append((pid, {"table": name, "key": key_json, "column": col, "before": val_before, "after": val_after}))
        else:
            payload_raw = val_after if kind == "added" else val_before
            parsed: object = json.loads(payload_raw) if payload_raw is not None else {}
            if isinstance(parsed, dict):
                payload_dict: dict[str, object] = {str(k): v for k, v in parsed.items()}
                pid = str(payload_dict.pop(PORTFOLIO_ID)) if PORTFOLIO_ID in payload_dict else ""
                payload_json = _json(payload_dict)
            else:
                pid = ""
                payload_json = _json(parsed)
            changes.append((pid, {"table": name, "key": None, "column": None, "before": payload_json if kind == "removed" else None, "after": payload_json if kind == "added" else None}))
    return changes


def _metric_value_json(raw: object) -> str | None:
    if raw is None or (isinstance(raw, float) and math.isnan(raw)):
        return None
    text = str(raw)
    if text in ("nan", "NaN", "<NA>", "None"):
        return None
    parsed: object = json.loads(text)
    if isinstance(parsed, dict):
        parsed_map: dict[str, object] = {str(k): v for k, v in parsed.items()}
        if "value" in parsed_map:
            return _json(parsed_map["value"])
    return text


def _metric_diffs(before: pd.DataFrame, after: pd.DataFrame, *, id_col: str, atol: float, rtol: float) -> list[tuple[str, str, str | None, str | None]]:
    diff = diff_frames(before, after, key=[id_col, "metric"], atol=atol, rtol=rtol)
    out: list[tuple[str, str, str | None, str | None]] = []
    for row in diff.diffs.to_dict("records"):
        key_dict = json.loads(str(row["key"]))
        entity = str(key_dict[id_col])
        metric = str(key_dict["metric"])
        kind = str(row["kind"])
        if kind == "changed":
            out.append((entity, metric, None if pd.isna(row["before"]) else str(row["before"]), None if pd.isna(row["after"]) else str(row["after"])))
        elif kind == "removed":
            out.append((entity, metric, _metric_value_json(row["before"]), None))
        else:
            out.append((entity, metric, None, _metric_value_json(row["after"])))
    return out


def pair_frames(was_df: pd.DataFrame | None, now_df: pd.DataFrame | None) -> tuple[pd.DataFrame, pd.DataFrame] | None:
    if was_df is None:
        return None if now_df is None else (now_df.iloc[0:0], now_df)
    if now_df is None:
        return was_df, was_df.iloc[0:0]
    return was_df, now_df


def _regress_one(model: LoadedModel, root: Root, *, worker_count: int, atol: float, rtol: float) -> list[dict[str, object]]:
    info = read_info(root)
    saved = Snapshot(root, info, model)
    before = read_results(root)
    status = dict(zip(before.portfolios["portfolio_id"], before.portfolios["status"], strict=True))
    result = solve_all(model, saved.params, saved.data, saved.info.portfolios, workers=worker_count)
    solved = result.outcomes
    after = Run(None, None, saved.data, model.results, solved, group_outcomes=result.group_outcomes)
    declared_tables = model.results.declared()
    changes: dict[str, list[dict[str, object]]] = {}
    previous, current = before.tables.tables, after.all.tables
    for name in dict.fromkeys([*declared_tables, *sorted(previous)]):
        paired = pair_frames(previous.get(name), current.get(name))
        if paired is None:
            continue
        left_df, right_df = paired
        full_key: tuple[str, ...] = ((PORTFOLIO_ID, *declared_tables[name].key) if declared_tables[name].key else ()) if name in declared_tables else saved_table_key(root, name) or ()
        for pid, change in _table_changes(name, left_df, right_df, full_key, atol=atol, rtol=rtol):
            changes.setdefault(pid, []).append(change)
    for pid, change in _table_changes("reasons", before.reasons, after.reasons, (), atol=0, rtol=0):
        changes.setdefault(pid, []).append(change)
    for pid, metric, old_val, new_val in _metric_diffs(before.metrics, after.metrics, id_col=PORTFOLIO_ID, atol=atol, rtol=rtol):
        changes.setdefault(pid, []).append({"table": None, "key": None, "column": metric, "before": old_val, "after": new_val})
    rows: list[dict[str, object]] = []
    for outcome in solved:
        was, now = status.get(outcome.portfolio_id), "accepted" if outcome.accepted else "rejected"
        common: dict[str, object] = {"run_id": saved.info.run_id, "portfolio_id": outcome.portfolio_id, "status_before": was, "status_after": now}
        found = changes.get(outcome.portfolio_id, [])
        rows += [common | change for change in found] if found else [common | dict.fromkeys(REGRESS_COLUMNS[4:])] if was != now else []
    if before.group_metrics is not None or result.group_outcomes:
        empty_gm = typed(GroupMetricRow, [pd.DataFrame()], name="group_metrics")
        before_gm = before.group_metrics if before.group_metrics is not None else empty_gm
        after_gm = group_frames(result.group_outcomes)["group_metrics"] if result.group_outcomes else empty_gm
        for group_id, metric, old_val, new_val in _metric_diffs(before_gm, after_gm, id_col="group_id", atol=atol, rtol=rtol):
            rows.append(
                {
                    "run_id": saved.info.run_id,
                    "portfolio_id": None,
                    "status_before": None,
                    "status_after": None,
                    "table": "group_metrics",
                    "key": _json({"group_id": group_id}),
                    "column": metric,
                    "before": old_val,
                    "after": new_val,
                }
            )
    return rows


def regress(
    model: LoadedModel, snapshots: Root, *, last: int = 20, labels: dict[str, str] | None = None, workers: int = 1, atol: float = 0.0, rtol: float = 0.0, samples: int | None = None
) -> pd.DataFrame:
    """Replay the model's `last` most recent runs under `snapshots`, replays, blotters and what-ifs aside, with `model`
    and each run's own params, and list every change: `run_id`, `portfolio_id`, `status_before`, `status_after`,
    `table`, `key` (the row's key, as JSON), `column`, and `before` and `after` (each value as JSON). A changed value
    is a row; a row added or removed is a row with no `column`, whose `before` or `after` holds its other columns; a
    portfolio whose status alone changed is a row with no `table`. Reasons compare as a multiset per portfolio. Every result table (union of before and after) is
    compared via `fi_core.diff.diff_frames` using `("portfolio_id", *key)` (or exact multiset comparison when keyless),
    over every solved portfolio, accepted or not, and so is each portfolio's metrics: a metric that changed is a row
    with no `table` and no `key`, its `column` the metric's name. Two floats or decimals within `atol + rtol * max(|a|, |b|)`
    are the same; by default only equal ones are. `labels` keeps only the runs labelled so, such as
    `purpose=production`. For a model that solves together, each group's metrics are compared too: a change is a row
    with no `portfolio_id`, its `table` `group_metrics`, its `key` the group's id. `samples` keeps at most that many
    changes per run and table."""
    worker_count = resolve_workers(workers, 1)
    matching = (folder for folder, info in iter_saved_runs(snapshots, model) if info.original and (labels or {}).items() <= info.labels.items())
    rows: list[dict[str, object]] = []
    for root in itertools.islice(matching, last):
        rows.extend(_regress_one(model, root, worker_count=worker_count, atol=atol, rtol=rtol))
    found_df = pd.DataFrame(rows, columns=pd.Index(REGRESS_COLUMNS), dtype=object)  # object, so a null stays None
    if samples is None or found_df.empty:
        return found_df
    return found_df.groupby([found_df["run_id"], found_df["table"].fillna("")], sort=False, group_keys=False).head(samples).reset_index(drop=True)


def _json(value: object) -> str | None:
    return None if value is None else json.dumps(value, default=str)


def describe(model: LoadedModel) -> dict[str, JsonValue]:
    """What an agent needs to drive research without reading the model's code: its params' JSON schema, the datasets
    it reads with their columns, rules, needs and what fills them, the order they load in, the tables its decisions
    return, the metrics it reports, for each portfolio and for a group, which of `solve` and `solve_group` it solves
    with, whether it uses state, and which other hooks it defines."""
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
        "solve": [hook for hook in ("solve", "solve_group") if getattr(model, hook) is not None],
        "uses_state": model.uses_state,
        "hooks": [hook for hook in HOOKS if getattr(model, hook) is not None],
        "params": model.params.model_json_schema(),
        "datasets": datasets,
        "load_order": list[JsonValue](load_order(declared(model.data))),
        "results": tables,
        "metrics": model.metrics.model_json_schema() if model.metrics else None,
        "group_metrics": model.group_metrics.model_json_schema() if model.group_metrics else None,
        "outputs": {
            name: {"to": output.to, "when": output.when, "reviewed": output.reviewed, "render": getattr(output.render, "__qualname__", repr(output.render))}
            for name, output in (model.outputs.declared() if model.outputs else {}).items()
        },
        "meta": _meta(model),
    }


def _meta(model: LoadedModel) -> JsonValue:
    """Who owns the model and when it runs, as its `Meta` says, with what `trellis` derives where it says nothing."""
    if model.meta is None:
        return None
    meta = model.meta
    produces = produced_assets(model.name, model.outputs, meta)
    return {
        "owner": meta.owner.model_dump(mode="json"),
        "tier": meta.tier,
        "runbook": meta.runbook.model_dump(mode="json"),
        "sla": meta.sla.model_dump(mode="json") if meta.sla is not None else None,
        "retry_safe": meta.retry_safe,
        "compute_profile": meta.compute_profile or COMPUTE_PROFILE,
        "timeout_minutes": meta.timeout_minutes,
        "partitioning": meta.partitioning or PARTITIONING,
        "produces": [ref.name for ref in produces],
        "consumes": list(meta.consumes),
        "blast_radius": list(meta.blast_radius or tuple(ref.name for ref in produces)),
        "schedule": meta.schedule,
        "schedule_timezone": meta.schedule_timezone,
        "schedules": [schedule.model_dump(mode="json") for schedule in meta.schedules],
    }


def _type_name(annotation: object) -> str:
    """A need's type as written: `list[str]`, `date`."""
    return annotation.__name__ if isinstance(annotation, type) else str(annotation).replace("datetime.", "")
