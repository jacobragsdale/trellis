"""The command line, for Airflow, Docker, CI and agents; an analyst runs a model's `main.py` instead, which calls the
same code (`trellis.api`). Settings come from environment variables; choose the settings file explicitly:

uv run trellis run income --fixture
uv run --env-file .env trellis run income
uv run --env-file .env trellis run income --params models/income/params/default.json --portfolios P1 P2 --as-of 2026-10-16
uv run --env-file .env trellis run income --param limits.cap=0.1 --no-deliver
uv run --env-file .env trellis run income --data latest --patches whatif/
uv run --env-file .env trellis load income --portfolios P1 P2
uv run --env-file .env trellis runs income
uv run --env-file .env trellis show latest
uv run --env-file .env trellis diff prev latest
uv run --env-file .env trellis publish RUN_ID --again orders
uv run --env-file .env trellis replay RUN_ID --params models/income/params/wider.json
uv run --env-file .env trellis plan income --fixture
uv run --env-file .env trellis sweep RUN_ID models/income/params/sweep --out sweep.csv
uv run --env-file .env trellis regress income --snapshots //share/trellis/snapshots --label purpose=production
uv run --env-file .env trellis doctor income
uv run trellis describe income
uvx --index INDEX_URL trellis new repo sma-optimizer income --index INDEX_URL
uv run trellis new model ladder
uv run trellis new repo sma-optimizer income --index INDEX_URL --template https://git.contoso.com/quant/fixed-income-starter.git
uv run trellis docs agent-guide
"""

import argparse
import io
import json
import logging
import os
import signal
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import date
from pathlib import Path

import pandas as pd
from fi_core import logs
from fi_core.data.layers import FolderLayer, Layer, Patches, SnapshotLayer, first_date
from fi_core.diff import diff_frames
from fi_core.environments import Environment, preflight
from fi_core.errors import RunError
from fi_core.storage import Root
from fi_job_contract.exit_codes import EXIT_CODE_TO_OUTCOME, EXIT_ERROR, EXIT_INVALID_DATA, EXIT_OK, EXIT_PARTIAL_PUBLISH, EXIT_PARTIAL_REJECTED, EXIT_USAGE
from fi_job_contract.status import SideEffects, TerminationTracker

from trellis import engine, manifest, models, new, publish, research
from trellis.context import LOCAL_SNAPSHOTS, open_context, read_environment, snapshot_root
from trellis.models import LoadedModel
from trellis.outputs import Output
from trellis.publish import OutputStatus
from trellis.runs import ALIASES, GivenParams, Run, latest, load_run, open_snapshot, plan_run, plan_summary, read_params, replay_run, run_model, saved_runs, today, with_overrides
from trellis.settings import Settings
from trellis.snapshots import is_snapshot, read_info, read_results

log = logging.getLogger(__name__)


EXIT_CODES = """exit codes (unified fi-job-contract):
  0   every portfolio accepted and every output delivered or skipped
  1   unexpected, configuration, or worker error
  2   wrong usage
  3   not ready: a dataset was empty and may not be, or its check says its data has not landed
  4   unavailable: a source failed after its retries, or the load passed its deadline
  5   invalid data: rows failed validation, a dataset's check disagreed, or zero portfolios were accepted; for regress
      and diff, a result changed
  6   an output failed to render or to deliver, or may not have been delivered
  7   the run finished and delivered accepted portfolios, and some portfolios were rejected
"""
TRACKED = frozenset({"run", "load", "replay", "publish"})
"""The commands that write their phases to the termination log; the rest only read, or make files."""
UNRESOLVED_HINTS = {"failed": "trellis publish RUN sends it again", "delivering": "it may have arrived: check its destination, then trellis publish RUN --again NAME if it did not"}
"""What to do about an output not known to be delivered, by its state."""


def main(argv: Sequence[str] | None = None) -> int:
    """Exit 0 only when every portfolio was accepted, and with a unified code per kind of failure otherwise, as
    `EXIT_CODES` lists them, so any scheduler can wait on data that is not ready and alert on the rest. An error is
    logged once, with its root cause; a command that runs a job writes its phases to the termination log."""
    args = _parser().parse_args(argv)
    handler: Callable[[argparse.Namespace], int] = args.handler  # each command's, set by `_command`
    signal.signal(signal.SIGTERM, _stopped)
    args.tracker = None
    if args.command in TRACKED:
        job = str(getattr(args, "model", None) or args.command)
        partition = args.as_of.isoformat() if isinstance(getattr(args, "as_of", None), date) else None
        args.tracker = TerminationTracker("trellis", job, partition)
    try:
        engine.setup_logs()
        if args.command == "docs":  # prints a page, often into a pipe: no record of it
            return handler(args)
        with logs.timed(log, f"finished {args.command}") as fields:
            fields["exit_code"] = code = handler(args)
    except (Exception, KeyboardInterrupt) as error:  # noqa: BLE001 -- every failure and stop ends with its exit code, logged once
        code = error.exit_code if isinstance(error, RunError) else EXIT_ERROR
        logs.failure(log, f"{args.command} failed", error)
        if args.tracker is not None:
            args.tracker.fail(code, summary=f"{type(error).__name__}: {error}")
        return code
    return code


def _stopped(signum: int, _frame: object) -> None:
    """A scheduler stops a run with SIGTERM, on a deadline or a cancellation: unwind as for Ctrl-C, so the termination
    log records the stop, the publish lock, open transactions and worker processes are released, and it exits 1."""
    signal.signal(signum, signal.SIG_IGN)  # once: a second SIGTERM does not interrupt the unwinding
    msg = f"stopped by {signal.Signals(signum).name} before finishing"
    raise KeyboardInterrupt(msg)


def _run(args: argparse.Namespace) -> int:
    """The one command that delivers outputs, to the destinations its environment defines, after it renders them. A
    run with `--no-deliver` or `--fixture`, or a what-if, a run with patches or on a saved run's data, renders them and
    delivers none, so `trellis publish` must send it on purpose. A run that would deliver fails before it loads when
    its environment does not define an output's destination."""
    settings, model = Settings(), models.load(args.model)
    tracker: TerminationTracker = args.tracker
    environment = read_environment(settings)
    layers, patches = _layers(model, _data(args, model), settings, environment), _patches(args.patches)
    what_if = patches is not None or any(isinstance(layer, SnapshotLayer) for layer in layers)
    delivering = not (args.no_deliver or args.fixture or what_if)
    if delivering:
        _check_destinations(model, environment)
    given = _given(args, model)  # before anything loads, so a misspelled --param fails at once
    as_of_date = args.as_of or first_date(layers) or today(settings.timezone)
    tracker.partition = as_of_date.isoformat()
    tracker.start()
    root = _root(settings, environment, local=not delivering)
    with open_context(settings) as ctx:
        ran = run_model(
            ctx.loader,
            root,
            model,
            given,
            as_of_date=as_of_date,
            portfolio_ids=args.portfolios,
            layers=layers,
            patches=patches,
            workers=args.workers or settings.workers,
            labels=dict(args.labels),
            environment=settings.environment,
            on_loaded=tracker.mark_loaded,
        )
        delivered: dict[str, OutputStatus] = {}
        auto_outputs = {name for name, status in ran.outputs.items() if not status.reviewed}
        reviewed_outputs = {name for name, status in ran.outputs.items() if status.reviewed}
        if auto_outputs and delivering:
            tracker.recover_cmd = f"trellis publish {ran.run_id}"  # left in the log by a process that dies publishing
            tracker.mark_publishing()
            delivered = publish.deliver(root / str(ran.run_id), ctx.environment, only=auto_outputs)
    code = _report(ran, delivered)
    statuses = {**ran.outputs, **delivered}
    tracker.recover_cmd = _recover_cmd(str(ran.run_id), statuses)
    tracker.finish(EXIT_CODE_TO_OUTCOME[code], side_effects=side_effects(delivered), summary=_summary(ran, statuses))
    if unresolved := _unresolved(str(ran.run_id), delivered):
        sys.stderr.write(f"trellis run: {unresolved}\n")
    if reviewed_outputs:
        sys.stdout.write(f"reviewed outputs ({', '.join(sorted(reviewed_outputs))}) rendered only; assemble an approved blotter to publish\n")
    if auto_outputs and not delivering:
        why = "a what-if, a run with patches or on a saved run's data" if what_if else "a run with --no-deliver or --fixture"
        sys.stdout.write(f"{why}: its outputs are rendered, not delivered; trellis publish {ran.run_id} delivers them\n")
    return code


def side_effects(delivered: Mapping[str, OutputStatus]) -> SideEffects:
    """What the delivery of these outputs did downstream: `unknown` while any may have landed or not, a delivery left
    `delivering` or one that failed part way; `committed` when every one that was sent arrived; `partial` when some
    did; `none` when none was sent, as for a run that delivered nothing or skipped every output."""
    states = {status.state for status in delivered.values()}
    sent = "delivered" in states
    if "delivering" in states:
        return "unknown"
    if "failed" in states:
        return "partial" if sent else "unknown"
    return "committed" if sent else "none"


def _recover_cmd(run_id: str, statuses: Mapping[str, OutputStatus]) -> str | None:
    """The command that finishes the run's delivery: `trellis publish` while an output `failed`, which it sends again;
    none otherwise, as for one left `delivering`, which someone checks first. Assigned to the tracker, never passed to
    `finish`, which keeps an earlier value it is given None for."""
    return f"trellis publish {run_id}" if any(status.state == "failed" for status in statuses.values()) else None


def _summary(ran: Run, statuses: Mapping[str, OutputStatus]) -> str:
    accepted = sum(1 for item in ran.outcomes if item.accepted)
    summary = f"{accepted}/{len(ran.outcomes)} portfolios accepted"
    if rejected := len(ran.outcomes) - accepted:
        summary += f" ({rejected} rejected)"
    if unresolved := _unresolved(str(ran.run_id), statuses):
        summary += f"; {unresolved}"
    return summary


def _unresolved(run_id: str, statuses: Mapping[str, OutputStatus]) -> str:
    """The outputs not known to be delivered, by state, each with what to do about it; empty when there are none."""
    by_state = {state: [name for name in publish.unresolved(statuses) if statuses[name].state == state] for state in UNRESOLVED_HINTS}
    return "; ".join(f"outputs {state}: {', '.join(names)}: {UNRESOLVED_HINTS[state].replace('RUN', run_id)}" for state, names in by_state.items() if names)


def _replay(args: argparse.Namespace) -> int:
    """Reads the snapshot, and a source only for a dataset the saved run lacks, and writes a snapshot."""
    settings = Settings()
    environment = read_environment(settings)
    snapshot = _snapshot(args.run, settings, environment)
    saved = open_snapshot(snapshot)
    tracker: TerminationTracker = args.tracker
    tracker.job, tracker.partition = saved.model.name, saved.info.as_of_date.isoformat()
    tracker.start()
    params = with_overrides(saved.model, args.params if args.params is not None else saved.params, dict(args.param)) if args.param else args.params
    with open_context(settings) as ctx:
        ran = replay_run(
            snapshot,
            _root(settings, environment, local=True),
            ctx.loader,
            params=params,
            layers=_layers(saved.model, args.data, settings, environment),
            patches=_patches(args.patches),
            workers=args.workers or settings.workers,
            labels=dict(args.labels),
            environment=settings.environment,
        )
    code = _report(ran)
    tracker.run_id = ran.run_id
    tracker.finish(EXIT_CODE_TO_OUTCOME[code], side_effects="none", summary=_summary(ran, ran.outputs))
    return code


def _plan(args: argparse.Namespace) -> int:
    """Loads the model's data, saving nothing, runs `prepare_shared` and prints its plan, preparing and deciding nothing."""
    settings, model = Settings(), models.load(args.model)
    environment = read_environment(settings)
    layers = _layers(model, _data(args, model), settings, environment)
    with open_context(settings) as ctx:
        planned = plan_run(
            ctx.loader,
            model,
            _given(args, model),
            as_of_date=args.as_of or first_date(layers) or today(settings.timezone),
            portfolio_ids=args.portfolios,
            layers=layers,
            patches=_patches(args.patches),
            workers=args.workers or settings.workers,
        )
    shown = plan_summary(planned.plan) or "plan: each portfolio alone, at once, with decide\n"
    rejected = "".join(f"{outcome.portfolio_id}: not ready: {reason}\n" for outcome in planned.failed for reason in outcome.reasons)
    sys.stdout.write(shown + rejected)
    return 0


def _load(args: argparse.Namespace) -> int:
    """Loads and saves the inputs, as a run that has not decided, and decides nothing."""
    settings, model = Settings(), models.load(args.model)
    environment = read_environment(settings)
    layers = _layers(model, args.data, settings, environment)
    as_of_date = args.as_of or first_date(layers) or today(settings.timezone)
    tracker: TerminationTracker = args.tracker
    tracker.partition = as_of_date.isoformat()
    tracker.start()
    with open_context(settings) as ctx:
        info = load_run(
            ctx.loader,
            _root(settings, environment),
            model,
            as_of_date=as_of_date,
            portfolio_ids=args.portfolios,
            layers=layers,
            patches=_patches(args.patches),
            params=args.params,
            labels=dict(args.labels),
            environment=settings.environment,
        )
    tracker.mark_loaded(info.run_id)
    datasets = pd.DataFrame([{"dataset": name, **read.model_dump(include={"layer", "source", "rows", "dropped", "seconds", "retries"})} for name, read in (info.datasets or {}).items()])
    sys.stdout.write(f"run {info.run_id}\n{datasets.to_string(index=False)}\n")
    tracker.finish("ok", side_effects="none", summary=f"loaded {len(info.portfolios)} portfolios")
    return 0


def _runs(args: argparse.Namespace) -> int:
    """Lists the runs that decided under the snapshot root, newest first, each with its kind: `run`, `what-if` (given a
    fixture, `--data` or patches) or `replay`."""
    model = models.load(args.model) if args.model else None
    settings = Settings()
    found = saved_runs(snapshot_root(settings, read_environment(settings), explicit=args.snapshots, fallback=LOCAL_SNAPSHOTS), model)
    rows = [
        {
            "run_id": info.run_id,
            "model": info.model.name,
            "as_of_date": info.as_of_date,
            "portfolios": len(info.portfolios),
            "started_at": info.started_at,
            "kind": info.kind,
            "replay_of": info.replay.of if info.replay else None,
            "labels": ",".join(f"{key}={value}" for key, value in info.labels.items()),
        }
        for _, info in found[: args.last]
    ]
    _write(pd.DataFrame(rows, columns=pd.Index(["run_id", "model", "as_of_date", "portfolios", "started_at", "kind", "replay_of", "labels"])), args.out)
    return 0


def _show(args: argparse.Namespace) -> int:
    """A saved run in brief: what it was asked, how each portfolio and output ended, and its metrics' totals."""
    settings = Settings()
    snapshot = _snapshot(args.run, settings, read_environment(settings), model=args.model)
    info = read_info(snapshot)
    statuses = publish.read_statuses(snapshot)
    saved = read_results(snapshot) if info.state == "decided" else None
    shown: dict[str, object] = {
        "run_id": info.run_id,
        "model": info.model.name,
        "as_of_date": info.as_of_date.isoformat(),
        "state": info.state,
        "location": snapshot.location,
        "started_at": info.started_at.isoformat(),
        "finished_at": info.finished_at.isoformat() if info.finished_at else None,
        "replay_of": info.replay.of if info.replay else None,
        "labels": dict(info.labels),
        "environment": info.environment,
        "portfolios": {} if saved is None else {str(status): int(count) for status, count in saved.portfolios["status"].value_counts().sort_index().items()},
        "rejected": {} if saved is None else {str(row.portfolio_id): str(row.reason) for row in saved.reasons.itertuples()},
        "tables": {} if saved is None else {name: len(frame) for name, frame in saved.tables.tables.items()},
        "outputs": {name: {"state": status.state, "destination": status.destination, "error": status.error} for name, status in statuses.items()},
    }
    if args.json:
        sys.stdout.write(json.dumps(shown, indent=2) + "\n")
        return 0
    lines = [f"{key}: {value}" for key, value in shown.items() if not isinstance(value, dict) and value is not None]
    lines += [f"portfolios: {', '.join(f'{count} {status}' for status, count in shown['portfolios'].items()) or 'none decided'}"]
    lines += [f"  {portfolio}: {reason}" for portfolio, reason in shown["rejected"].items()]
    lines += [f"table {name}: {rows} rows" for name, rows in shown["tables"].items()]
    lines += [f"output {name}: {status.state} to {status.destination}{f' ({status.error})' if status.error else ''}" for name, status in statuses.items()]
    sys.stdout.write("\n".join(lines) + "\n")
    return 0


def _diff(args: argparse.Namespace) -> int:
    """How run B's results differ from run A's, table by table, matched by each table's key; exits 5 if any do."""
    settings = Settings()
    environment = read_environment(settings)
    before, after = (_snapshot(run, settings, environment, model=args.model) for run in (args.before, args.after))
    model = open_snapshot(after).model
    was, now = read_results(before), read_results(after)
    keyed = {name: ("portfolio_id", *table.key) for name, table in model.results.declared().items()}
    compared = {
        "portfolios": (was.portfolios[["portfolio_id", "status"]], now.portfolios[["portfolio_id", "status"]], ("portfolio_id",)),
        "metrics": (was.metrics, now.metrics, ("portfolio_id", "metric")),
        **{name: (was.tables.tables.get(name, now.tables.tables[name].iloc[0:0]), now.tables.tables[name], key) for name, key in keyed.items() if name in now.tables.tables},
    }
    if was.group_metrics is not None and now.group_metrics is not None:
        compared["group_metrics"] = (was.group_metrics, now.group_metrics, ("group_id", "metric"))
    changed = False
    for name, (old, new_, key) in compared.items():
        found = diff_frames(old, new_, key=list(key), tolerance=args.tolerance)
        changed |= not found.same
        sys.stdout.write(f"{name}: {found.summary(sample=args.samples)}\n")
    return EXIT_INVALID_DATA if changed else EXIT_OK


def _doctor(args: argparse.Namespace) -> int:
    """Checks what a run of the model needs, without loading anything: its params, its meta, the environment, each
    source its datasets read and each destination its outputs go to, and where its runs are saved. The checks that
    need the environment are skipped when it cannot be read."""
    settings = Settings()
    model = models.load(args.model)
    failed = 0

    def check(name: str, run: Callable[[], str]) -> None:
        nonlocal failed
        try:
            sys.stdout.write(f"ok    {name}: {run()}\n")
        except Exception as error:  # noqa: BLE001 -- a doctor reports every check's failure, and goes on
            failed += 1
            sys.stdout.write(f"FAIL  {name}: {type(error).__name__}: {error}\n")

    check("params", lambda: _check_params(model))
    check("meta", lambda: "valid" if model.meta is not None else "none declared")
    try:
        environment = read_environment(settings)
    except Exception as error:  # noqa: BLE001 -- reported as the environment's check
        failed += 1
        sys.stdout.write(f"FAIL  environment: {type(error).__name__}: {error}\n")
        sys.stdout.writelines(f"skip  {name}: skipped: environment failed\n" for name in ("sources", "destinations", "snapshots"))
    else:
        check("environment", lambda: f"{environment.name} in {environment.file}" if environment is not None else "none set: only files and saved runs answer datasets, and outputs are skipped")
        check("sources", lambda: _check_sources(model, environment))
        check("destinations", lambda: _check_destinations(model, environment))
        check("snapshots", lambda: _check_snapshots(snapshot_root(settings, environment, fallback=LOCAL_SNAPSHOTS if environment is None else None)))
    fixture = model.directory / "tests" / "fixture"
    check("fixture", lambda: str(fixture) if fixture.is_dir() else "none: trellis run --fixture has no data")
    return EXIT_ERROR if failed else EXIT_OK


def _check_params(model: LoadedModel) -> str:
    default = model.directory / "params" / "default.json"
    if default.exists():
        read_params(model, default)
        return f"{default} is valid"
    if model.takes_params:
        msg = f"{default} does not exist, and {model.name} takes params: write it, or pass --params"
        raise FileNotFoundError(msg)
    return "the model takes none"


def _check_sources(model: LoadedModel, environment: Environment | None) -> str:
    """Each source the environment reads the model's datasets from is defined, and every `${VAR}` it names is set."""
    sources = manifest.used_sources(model, environment)
    if environment is None:
        return f"reads {', '.join(sources) or 'files alone'}; with no environment, each must be answered by --data"
    if reasons := preflight(environment, sources=sources):
        raise LookupError("; ".join(reasons))
    return ", ".join(sources) or "files alone"


def _check_snapshots(root: Root) -> str:
    """The snapshot root takes a file: written, then deleted."""
    probe = root / ".trellis-doctor"
    probe.write_bytes(b"")
    probe.delete_file()
    return f"{root.location}, writable"


def _check_destinations(model: LoadedModel, environment: Environment | None) -> str:
    """Each destination the model's outputs go to can open in the environment, as `fi_core.environments.preflight`
    finds without opening one: defined, its `${VAR}`s set, and allowed there. With no environment, nothing is delivered."""
    destinations = sorted({output.to for output in _outputs(model).values()})
    if environment is not None and (reasons := preflight(environment, destinations=destinations)):
        msg = f"{model.name}'s outputs cannot be delivered here: {'; '.join(reasons)}; define each destination, as kind = 'noop' to deliver nothing there, or run with --no-deliver"
        raise LookupError(msg)
    return ", ".join(destinations) or "the model has no outputs"


def _outputs(model: LoadedModel) -> dict[str, Output]:
    return dict(model.outputs.declared()) if model.outputs else {}


def _sweep(args: argparse.Namespace) -> int:
    """Reads a snapshot alone, and writes only the table."""
    if not (variants := sorted(args.variants.glob("*.json"))):
        msg = f"{args.variants} has no params files (*.json) to sweep"
        raise FileNotFoundError(msg)
    settings = Settings()
    _write(research.sweep(open_snapshot(_snapshot(args.run, settings, read_environment(settings))), variants, workers=args.workers or 1), args.out)
    return 0


def _regress(args: argparse.Namespace) -> int:
    """Exits 5 if a result changed, as a check of data that differs from what was saved; a crash exits 1."""
    settings = Settings()
    snapshots = snapshot_root(settings, read_environment(settings), explicit=args.snapshots)
    changes = research.regress(models.load(args.model), snapshots, last=args.last, labels=dict(args.labels), workers=args.workers or 1, tolerance=args.tolerance, samples=args.samples)
    _write(changes, args.out)
    return EXIT_INVALID_DATA if len(changes) else EXIT_OK


def _describe(args: argparse.Namespace) -> int:
    sys.stdout.write(json.dumps(research.describe(models.load(args.model)), indent=2) + "\n")
    return 0


def _new_repo(args: argparse.Namespace) -> int:
    index = args.index or (None if args.trellis_path else os.environ.get("UV_INDEX"))
    repo = new.new_repo(args.name, args.model, directory=args.dir, index=index, trellis_path=args.trellis_path, template=args.template, uv_sync=not args.no_sync)
    sys.stdout.write(f"created {repo}: commit it once you have read it\n")
    return 0


def _new_model(args: argparse.Namespace) -> int:
    sys.stdout.write(f"created {new.new_model(args.name, repo=Path.cwd(), template=args.template, uv_sync=not args.no_sync)}\n")
    return 0


DOCS = Path(__file__).parent / "docs"


def _docs(args: argparse.Namespace) -> int:
    """A page of trellis's docs, or the list of them: the same text whichever repo installs this trellis."""
    pages = {path.relative_to(DOCS).with_suffix("").as_posix(): path for path in sorted(DOCS.rglob("*.md"))}
    if isinstance(sys.stdout, io.TextIOWrapper):  # a redirected Windows console is cp1252
        sys.stdout.reconfigure(encoding="utf-8")
    if args.page is None:
        width = max(map(len, pages)) + 2
        sys.stdout.write("".join(f"{name:{width}}{path.read_text(encoding='utf-8').partition(chr(10))[0].lstrip('# ')}\n" for name, path in pages.items()))
        return 0
    if args.page not in pages:
        msg = f"no page {args.page!r}: the pages are {', '.join(pages)}"
        raise LookupError(msg)
    sys.stdout.write(pages[args.page].read_text(encoding="utf-8"))
    return 0


def _write(table: pd.DataFrame, out: Path | None) -> None:
    """A table as CSV on stdout, or to `out` as Parquet or CSV by its suffix."""
    if out is None:
        sys.stdout.write(table.to_csv(index=False))
    elif out.suffix == ".parquet":
        table.to_parquet(out, index=False)
    else:
        table.to_csv(out, index=False)


def _report(ran: Run, delivered: Mapping[str, OutputStatus] | None = None) -> int:
    """Print the run's summary and its outputs' states; exit 6 if an output failed or may not have been delivered, 5 if
    zero portfolios were accepted, 7 if some portfolios were rejected, and 0 when every portfolio was accepted."""
    sys.stdout.write(ran.summary())
    statuses = {**ran.outputs, **(delivered or {})}
    sys.stdout.write(_states(ran.outputs, statuses))
    if publish.unresolved(statuses):
        return EXIT_PARTIAL_PUBLISH
    if ran.outcomes and not any(outcome.accepted for outcome in ran.outcomes):
        return EXIT_INVALID_DATA
    return EXIT_OK if ran.ok else EXIT_PARTIAL_REJECTED


def _manifest(args: argparse.Namespace) -> int:
    data = manifest.export_manifest(args.models or None, environments_path=args.environments, environment=args.environment, image=args.image, repo=args.repo, output=args.output)
    if args.output is None:
        sys.stdout.write(json.dumps(data, indent=2) + "\n")
    return 0


def _states(before: Mapping[str, OutputStatus], after: Mapping[str, OutputStatus]) -> str:
    """A line per output: what this command did with it, `delivered now`, or what an earlier one did, which it left."""
    lines = []
    for name, status in after.items():
        line = f"output {name}: {status.state}"
        if before.get(name) == status and status.state in ("delivered", "skipped"):
            line += f" before, at {status.at.isoformat(timespec='seconds')}: not sent again"
        elif status.state == "delivered":
            line += " now"
        lines.append(f"{line}{f' ({status.error})' if status.error else ''}\n")
    return "".join(lines)


def _publish(args: argparse.Namespace) -> int:
    """Delivers a saved run's outputs that have not been, and those `--again` names; never sends one twice otherwise,
    nor one a process that died left `delivering`, which exits 6 until someone checks its destination."""
    settings = Settings()
    environment = read_environment(settings)
    snapshot = _snapshot(args.run, settings, environment)
    info = read_info(snapshot)
    if info.state != "decided":
        msg = f"run {info.run_id} loaded and did not decide, so it has nothing to publish: replay it"
        raise ValueError(msg)
    before = publish.read_statuses(snapshot)
    if unknown := sorted((set(args.only or ()) | set(args.again or ())) - set(before)):
        sys.stderr.write(f"trellis publish: the run has no outputs {unknown}: it has {sorted(before) or 'none'}\n")
        return EXIT_USAGE
    tracker: TerminationTracker = args.tracker
    tracker.job, tracker.partition = info.model.name, info.as_of_date.isoformat()
    tracker.start()
    tracker.mark_loaded(info.run_id)
    tracker.recover_cmd = f"trellis publish {info.run_id}"  # left in the log by a process that dies publishing
    tracker.mark_publishing()
    statuses = publish.deliver(snapshot, environment, only=set(args.only) if args.only else None, again=set(args.again or ()))
    sys.stdout.write(_states(before, statuses))
    delivered = {name: status for name, status in statuses.items() if before.get(name) != status}
    tracker.recover_cmd = _recover_cmd(info.run_id, statuses)
    if summary := _unresolved(info.run_id, statuses):
        sys.stderr.write(f"trellis publish: {summary}\n")
        tracker.finish("partial_publish", side_effects="partial" if side_effects(delivered) == "partial" else "unknown", summary=summary)
        return EXIT_PARTIAL_PUBLISH
    tracker.finish("ok", side_effects=side_effects(delivered), summary=f"{sum(status.state == 'delivered' for status in delivered.values())} outputs delivered")
    return EXIT_OK


def _root(settings: Settings, environment: Environment | None, *, local: bool = False) -> Root:
    """Where this command saves its run; for a run that delivers nothing, `./snapshots` when nothing else is set."""
    return snapshot_root(settings, environment, fallback=LOCAL_SNAPSHOTS if local else None)


def _snapshot(run: str, settings: Settings, environment: Environment | None, *, model: str | None = None) -> Root:
    """A run by the path or URL of its snapshot, by its id under the snapshot root, or `latest` or `prev`, the newest
    run that decided, of `model` if given, replays and what-ifs aside, and the one before it."""
    if "/" in run or "\\" in run:
        return Root.at(run)
    root = _root(settings, environment, local=True)
    if run in ALIASES:
        return latest([root], models.load(model) if model else None, back=ALIASES[run])
    return root / run


def _data(args: argparse.Namespace, model: LoadedModel) -> list[str]:
    """`--data`, after the model's fixture with `--fixture`."""
    given: list[str] = list(args.data or [])
    return [str(model.directory / "tests" / "fixture"), *given] if args.fixture else given


def _given(args: argparse.Namespace, model: LoadedModel) -> GivenParams:
    """`--params`, else the model's `params/default.json`, with each `--param` set."""
    given: GivenParams = args.params if args.params is not None else model.directory / "params" / "default.json"
    return with_overrides(model, given, dict(args.param))


def _layers(model: LoadedModel, entries: Sequence[str] | None, settings: Settings, environment: Environment | None) -> list[Layer]:
    """Each `--data` entry as a layer: a folder, a saved run's path, a run's id under the snapshot root, or `latest` or
    `prev`, the model's newest run that decided and the one before it."""
    layers: list[Layer] = []
    for entry in entries or []:
        if entry in ALIASES:
            layers.append(SnapshotLayer(latest([_root(settings, environment, local=True)], model, back=ALIASES[entry])))
            continue
        root = Root.at(entry)
        if root.exists():
            layers.append(SnapshotLayer(root) if is_snapshot(root) else FolderLayer(root))
            continue
        try:
            found = _root(settings, environment) / entry
        except ValueError:
            found = None
        if found is None or not is_snapshot(found):
            msg = f"--data {entry} is neither a folder, a saved run nor a run's id under the snapshot root"
            raise FileNotFoundError(msg)
        layers.append(SnapshotLayer(found))
    return layers


def _patches(entries: Sequence[str] | None) -> Patches | None:
    return Patches([Root.at(entry) for entry in entries]) if entries else None


def _label(text: str) -> tuple[str, str]:
    key, equals, value = text.partition("=")
    if not (key and equals):
        msg = f"expected KEY=VALUE, got {text!r}"
        raise argparse.ArgumentTypeError(msg)
    return key, value


def _command(
    commands: argparse._SubParsersAction[argparse.ArgumentParser], name: str, handler: Callable[[argparse.Namespace], int], help_: str, *parents: argparse.ArgumentParser
) -> argparse.ArgumentParser:
    """A command's parser, which runs `handler` with its arguments."""
    parser = commands.add_parser(name, parents=list(parents), help=help_)
    parser.set_defaults(handler=handler)
    return parser


def _param(text: str) -> tuple[str, str]:
    key, equals, value = text.partition("=")
    if not (key and equals):
        msg = f"expected PATH=VALUE, such as limits.cap=0.1, got {text!r}"
        raise argparse.ArgumentTypeError(msg)
    return key, value


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="trellis", description=__doc__, epilog=EXIT_CODES, formatter_class=argparse.RawDescriptionHelpFormatter, fromfile_prefix_chars="@")
    commands = parser.add_subparsers(dest="command", required=True)

    deciding = argparse.ArgumentParser(add_help=False)
    deciding.add_argument("--label", type=_label, action="append", default=[], dest="labels", metavar="KEY=VALUE", help="recorded in the run's run.json, e.g. purpose=production; repeat for more")
    deciding.add_argument("--workers", type=int, help="worker processes (default: TRELLIS_WORKERS, or 1)")
    tabled = argparse.ArgumentParser(add_help=False)
    tabled.add_argument("--out", type=Path, help="write the table to this .csv or .parquet file (default: CSV on stdout)")
    tabled.add_argument("--workers", type=int, help="worker processes (default: 1)")
    layered = argparse.ArgumentParser(add_help=False)
    layered.add_argument(
        "--data",
        action="append",
        metavar="ENTRY",
        help="a folder of NAME.parquet or NAME.csv files, a saved run's path, a run id, latest or prev; the first that has a dataset answers it; repeat for more",
    )
    layered.add_argument("--patches", action="append", metavar="FOLDER", help="a folder of files that change rows by key as each dataset lands; repeat for more")
    dated = argparse.ArgumentParser(add_help=False)
    dated.add_argument("--as-of", type=date.fromisoformat, help="the as-of date (default: the first --data entry's, a fixture.json or a saved run's, or today in TRELLIS_TIMEZONE)")
    tuned = argparse.ArgumentParser(add_help=False)
    tuned.add_argument("--param", type=_param, action="append", default=[], metavar="PATH=VALUE", help="set one param, by field or a nested group's path, as limits.cap=0.1; repeat for more")
    fixtured = argparse.ArgumentParser(add_help=False)
    fixtured.add_argument("--fixture", action="store_true", help="on the model's tests/fixture, delivering nothing, and saving in ./snapshots when no snapshot root is set")
    fixtured.add_argument("--params", type=Path, help="the params JSON file (default: the model's params/default.json, or none for a model without Params)")
    fixtured.add_argument("--portfolios", nargs="+", help="portfolio ids, or @file with one per line (default: every portfolio the model lists)")
    fixtured.add_argument("model", help="a model's name in the trellis.models entry points, or its module path")

    run_command = _command(commands, "run", _run, "decide portfolios with a model, save the run's snapshot, and deliver its outputs", deciding, dated, layered, tuned, fixtured)
    run_command.add_argument("--no-deliver", "--dry-run", action="store_true", dest="no_deliver", help="render the outputs into the snapshot and deliver none; trellis publish sends them later")

    replay_command = _command(
        commands, "replay", _replay, "decide a saved run again, whole, with today's code, and other params if given; reads a source only for a dataset the run lacks", deciding, layered, tuned
    )
    replay_command.add_argument("run", help="a run id under the snapshot root, latest, prev, or a snapshot's path or URL")
    replay_command.add_argument("--params", type=Path, help="a params JSON file (default: the params the run used)")

    plan_command = _command(commands, "plan", _plan, "load a model's data, saving nothing, prepare its portfolios and print its plan, deciding nothing", dated, layered, tuned, fixtured)
    plan_command.add_argument("--workers", type=int, help="worker processes that prepare the portfolios (default: TRELLIS_WORKERS, or 1)")

    load_command = _command(commands, "load", _load, "load a model's data and save it as a run that has not decided, to check the data or replay it later", dated, layered)
    load_command.add_argument("model", help="a model's name in the trellis.models entry points, or its module path")
    load_command.add_argument("--portfolios", nargs="+", help="portfolio ids, or @file with one per line (default: every portfolio the model lists)")
    load_command.add_argument("--params", type=Path, help="a params JSON file to record, for a later replay (default: none)")
    load_command.add_argument("--label", type=_label, action="append", default=[], dest="labels", metavar="KEY=VALUE", help="recorded in the run's run.json; repeat for more")

    publish_command = _command(commands, "publish", _publish, "deliver a saved run's outputs that have not been delivered, to the destinations the environment defines")
    publish_command.add_argument("run", help="a run id under the snapshot root, latest, prev, or a snapshot's path or URL")
    publish_command.add_argument("--only", nargs="+", metavar="NAME", help="only these outputs")
    publish_command.add_argument("--again", nargs="+", metavar="NAME", help="these outputs too, though delivered, skipped, or left delivering before")

    _inspect_commands(commands)

    _research_commands(commands, tabled)

    describe_command = _command(commands, "describe", _describe, "print a model's params schema, meta, datasets, result tables and metrics as JSON")
    describe_command.add_argument("model", help="a model's name in the trellis.models entry points, or its module path")
    _manifest_command(commands)

    _new_commands(commands)
    docs_command = _command(commands, "docs", _docs, "print a page of trellis's docs, or list them")
    docs_command.add_argument("page", nargs="?", help="such as tutorial, agent-guide, how-to/add-a-dataset, reference or explanation (default: list the pages)")
    return parser


def _inspect_commands(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """The commands that read a saved run or a model and change nothing: `show`, `diff` and `doctor`."""
    show_command = _command(commands, "show", _show, "print a saved run in brief: what it was asked, and how its portfolios and outputs ended")
    show_command.add_argument("run", help="a run id under the snapshot root, latest, prev, or a snapshot's path or URL")
    show_command.add_argument("--model", help="for latest and prev, only this model's runs")
    show_command.add_argument("--json", action="store_true", help="as JSON")

    diff_command = _command(commands, "diff", _diff, "compare two saved runs' results, table by table; exits 5 if they differ")
    diff_command.add_argument("before", help="a run id under the snapshot root, latest, prev, or a snapshot's path or URL")
    diff_command.add_argument("after", help="the same, for the run to compare with it")
    diff_command.add_argument("--model", help="for latest and prev, only this model's runs")
    diff_command.add_argument("--tolerance", type=float, default=0.0, metavar="X", help="floats within X of each other, absolutely or relatively, are the same (default: 0)")
    diff_command.add_argument("--samples", type=int, default=5, metavar="N", help="differences to print per table (default: 5)")

    doctor_command = _command(commands, "doctor", _doctor, "check what a run of a model needs, its params, meta, environment, sources, destinations and snapshot root, loading nothing")
    doctor_command.add_argument("model", help="a model's name in the trellis.models entry points, or its module path")


def _new_commands(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    new_command = commands.add_parser("new", help="make a model repo, or add a model to this one, from trellis's skeleton or a template")
    new_kind = new_command.add_subparsers(dest="what", required=True)
    syncing = argparse.ArgumentParser(add_help=False)
    syncing.add_argument("--no-sync", action="store_true", help="leave out `uv sync`")
    syncing.add_argument("--template", help="a template repo, a path or a git URL, whose [tool.trellis.template] model to copy (default: trellis's skeleton)")
    repo_command = _command(new_kind, "repo", _new_repo, "make a model repo with one model, run git init and uv sync", syncing)
    repo_command.add_argument("name", help="the repo")
    repo_command.add_argument("model", help="its first model, which names its folder in models/ and its entry point")
    repo_command.add_argument("--dir", type=Path, default=Path.cwd(), help="where to make it (default: here)")
    repo_command.add_argument("--index", help="the internal index trellis is published to, written into its pyproject (default: UV_INDEX)")
    repo_command.add_argument("--trellis-path", type=Path, help="take trellis from this checkout of it, editable, instead of an index: to try a change to trellis")
    model_command = _command(new_kind, "model", _new_model, "add a model to the repo this runs in, with its entry point, and models/shared/ with the second", syncing)
    model_command.add_argument("name", help="the model's name, which names its folder in models/ and its entry point")


def _manifest_command(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    manifest_command = _command(commands, "manifest", _manifest, "emit flat orchestrator-agnostic manifest.json (schema v2)")
    manifest_command.add_argument("models", nargs="*", help="models to include (entry point names or module paths); omit for all installed models")
    manifest_command.add_argument("--environments", help="environments.toml path or package:file.toml for static ${VAR} extraction (default: FI_ENVIRONMENTS)")
    manifest_command.add_argument("--environment", help="environment section in environments.toml, such as prod (default: FI_ENVIRONMENT)")
    manifest_command.add_argument("--image", help="container image digest to record in each job entry")
    manifest_command.add_argument("--repo", help="repository name to record at the top level")
    manifest_command.add_argument("--output", type=Path, help="write manifest.json atomically to this path instead of stdout")


def _research_commands(commands: argparse._SubParsersAction[argparse.ArgumentParser], tabled: argparse.ArgumentParser) -> None:
    """The commands that read saved runs: `runs`, `sweep` and `regress`."""
    runs_command = _command(commands, "runs", _runs, "list the runs that decided under the snapshot root, newest first", tabled)
    runs_command.add_argument("model", nargs="?", help="only this model's runs")
    runs_command.add_argument("--snapshots", help="the snapshot root to read (default: TRELLIS_SNAPSHOT_ROOT, or the environment's)")
    runs_command.add_argument("--last", type=int, default=50, help="how many of the most recent runs (default: 50)")

    sweep_command = _command(commands, "sweep", _sweep, "decide a saved run once per params file in a directory, into one comparison table; reads only the snapshot", tabled)
    sweep_command.add_argument("run", help="a run id under the snapshot root, latest, prev, or a snapshot's path or URL")
    sweep_command.add_argument("variants", type=Path, help="a directory of params JSON files, one per variant")

    regress_command = _command(commands, "regress", _regress, "replay a model's recent runs with today's code, and list every result that changed; exits 5 if any did", tabled)
    regress_command.add_argument("model", help="a model's name in the trellis.models entry points, or its module path")
    regress_command.add_argument("--snapshots", help="the snapshot root to read, such as production's (default: TRELLIS_SNAPSHOT_ROOT, or the environment's)")
    regress_command.add_argument("--last", type=int, default=20, help="how many of the most recent runs (default: 20)")
    regress_command.add_argument("--label", type=_label, action="append", default=[], dest="labels", metavar="KEY=VALUE", help="only runs labelled so, e.g. purpose=production")
    regress_command.add_argument("--tolerance", type=float, default=0.0, metavar="X", help="floats within X of each other, absolutely or relatively, are the same (default: 0, only equal ones)")
    regress_command.add_argument("--samples", type=int, metavar="N", help="at most N changes per run and table (default: every one)")
