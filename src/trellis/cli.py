"""The command line, for Airflow, Docker, CI and agents; an analyst runs a model's `main.py` instead, which calls the
same code (`trellis.api`). Settings come from environment variables and `<repo_root>/.env` (auto-loaded when present;
`os.environ` always wins), or an explicit `--env-file`:

uv run trellis run income --fixture
uv run trellis run income
uv run trellis run income --publish --params models/income/params/default.json --portfolios P1 P2 --as-of 2026-10-16
uv run trellis run income --param limits.cap=0.1
uv run trellis run income --data latest --patches whatif/
uv run trellis load income --portfolios P1 P2
uv run trellis list
uv run trellis runs income
uv run trellis show latest
uv run trellis diff prev latest --atol 1e-6
uv run trellis publish RUN_ID --again orders
uv run trellis replay RUN_ID --params models/income/params/wider.json
uv run trellis plan income --fixture
uv run trellis sweep RUN_ID models/income/params/sweep --out sweep.csv
uv run trellis regress income --snapshot-root //share/trellis/snapshots --label purpose=production
uv run trellis doctor income
uv run trellis describe income
uvx --index INDEX_URL trellis new repo sma-optimizer income --index INDEX_URL
uv run trellis new model ladder
uv run trellis new repo sma-optimizer income --index INDEX_URL --template https://git.contoso.com/quant/fixed-income-starter.git
uv run trellis docs agent-guide
"""

import argparse
import io
import itertools
import json
import logging
import os
import signal
import sys
import threading
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import assert_never, cast

import pandas as pd
import pyarrow.parquet as pq
from fi_core import logs
from fi_core.data.layers import Layer, Patches, SnapshotLayer, first_date
from fi_core.diff import diff_frames
from fi_core.environments import FI_ENVIRONMENTS_ENV, Environment, load_env_file, preflight
from fi_core.errors import ExitCode
from fi_core.manifest import repo_root
from fi_core.status import SideEffects, Tracker
from fi_core.storage import Root

import trellis
from trellis import engine, manifest, models, new, publish, research
from trellis.context import LOCAL_SNAPSHOTS, open_context, read_environment, snapshot_root
from trellis.contract import PORTFOLIO_ID
from trellis.destinations import preflight_destinations
from trellis.models import LoadedModel
from trellis.outputs import Output
from trellis.publish import OutputStatus
from trellis.runs import (
    GivenParams,
    Run,
    align_columns,
    iter_saved_runs,
    load_run,
    open_snapshot,
    plan_run,
    plan_summary,
    read_params,
    replay_run,
    resolve_layers,
    resolve_snapshot,
    resolve_workers,
    run_model,
    today,
    with_overrides,
)
from trellis.settings import Settings
from trellis.snapshots import read_info, read_results

log = logging.getLogger(__name__)


EXIT_CODES = """exit codes (fi_core.errors.ExitCode):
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
UNRESOLVED_HINTS = {
    "render_failed": "replay the run to render again",
    "failed": "trellis publish RUN sends it again",
    "delivering": "it may have arrived: check its destination, then trellis publish RUN --again NAME if it did not",
}
"""What to do about an output not known to be delivered, by its state."""


@dataclass(frozen=True)
class _Runtime:
    environ: Mapping[str, str]
    relative_to: Path
    tracker: Tracker | None


@dataclass(frozen=True)
class _RunArgs:
    model: str
    fixture: bool
    publish: bool
    params: Path | None
    param: tuple[tuple[str, str], ...]
    as_of: date | None
    portfolios: tuple[str, ...] | None
    data: tuple[str, ...]
    patches: tuple[str, ...]
    labels: tuple[tuple[str, str], ...]
    workers: int | None
    snapshot_root: str | None


@dataclass(frozen=True)
class _ReplayArgs:
    run: str
    params: Path | None
    param: tuple[tuple[str, str], ...]
    data: tuple[str, ...]
    patches: tuple[str, ...]
    labels: tuple[tuple[str, str], ...]
    workers: int | None
    snapshot_root: str | None


@dataclass(frozen=True)
class _PlanArgs:
    model: str
    fixture: bool
    params: Path | None
    param: tuple[tuple[str, str], ...]
    as_of: date | None
    portfolios: tuple[str, ...] | None
    data: tuple[str, ...]
    patches: tuple[str, ...]
    snapshot_root: str | None


@dataclass(frozen=True)
class _LoadArgs:
    model: str
    as_of: date | None
    portfolios: tuple[str, ...] | None
    params: Path | None
    data: tuple[str, ...]
    patches: tuple[str, ...]
    labels: tuple[tuple[str, str], ...]
    snapshot_root: str | None


@dataclass(frozen=True)
class _PublishArgs:
    run: str
    only: tuple[str, ...] | None
    again: tuple[str, ...] | None
    snapshot_root: str | None


@dataclass(frozen=True)
class _RunsArgs:
    model: str | None
    snapshot_root: str | None
    last: int
    out: Path | None


@dataclass(frozen=True)
class _ShowArgs:
    run: str
    model: str | None
    as_json: bool
    snapshot_root: str | None


@dataclass(frozen=True)
class _DiffArgs:
    before: str
    after: str
    model: str | None
    atol: float
    rtol: float
    samples: int
    snapshot_root: str | None


@dataclass(frozen=True)
class _DoctorArgs:
    model: str
    snapshot_root: str | None


@dataclass(frozen=True)
class _SweepArgs:
    run: str
    variants: Path
    out: Path | None
    workers: int | None
    snapshot_root: str | None


@dataclass(frozen=True)
class _RegressArgs:
    model: str
    snapshot_root: str | None
    last: int
    labels: tuple[tuple[str, str], ...]
    atol: float
    rtol: float
    samples: int | None
    out: Path | None
    workers: int | None


@dataclass(frozen=True)
class _DescribeArgs:
    model: str


@dataclass(frozen=True)
class _ListArgs:
    pass


@dataclass(frozen=True)
class _ManifestArgs:
    models: tuple[str, ...]
    environments: str | None
    environment: str | None
    image: str | None
    repo: str | None
    output: Path | None


@dataclass(frozen=True)
class _NewRepoArgs:
    name: str
    model: str
    directory: Path
    index: str | None
    trellis_path: Path | None
    template: str | None
    no_sync: bool


@dataclass(frozen=True)
class _NewModelArgs:
    name: str
    template: str | None
    no_sync: bool


@dataclass(frozen=True)
class _DocsArgs:
    page: str | None


type _CommandArgs = (
    _RunArgs
    | _ReplayArgs
    | _PlanArgs
    | _LoadArgs
    | _PublishArgs
    | _RunsArgs
    | _ShowArgs
    | _DiffArgs
    | _DoctorArgs
    | _SweepArgs
    | _RegressArgs
    | _DescribeArgs
    | _ListArgs
    | _ManifestArgs
    | _NewRepoArgs
    | _NewModelArgs
    | _DocsArgs
)


def _str_tuple(value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    return tuple(str(item) for item in cast("Sequence[object]", value))


def _opt_str_tuple(value: object) -> tuple[str, ...] | None:
    if value is None:
        return None
    return tuple(str(item) for item in cast("Sequence[object]", value))


def _pair_tuple(value: object) -> tuple[tuple[str, str], ...]:
    if value is None:
        return ()
    return tuple((str(k), str(v)) for k, v in cast("Sequence[tuple[object, object]]", value))


def _parse_command(ns: argparse.Namespace) -> tuple[str, str | None, _CommandArgs]:  # noqa: PLR0911, PLR0912, C901 -- one branch per CLI subcommand
    command = str(ns.command)
    env_file = str(ns.env_file) if getattr(ns, "env_file", None) is not None else None
    if command == "run":
        return (
            command,
            env_file,
            _RunArgs(
                model=str(ns.model),
                fixture=bool(ns.fixture),
                publish=bool(ns.publish),
                params=cast("Path | None", ns.params),
                param=_pair_tuple(ns.param),
                as_of=cast("date | None", ns.as_of),
                portfolios=_opt_str_tuple(ns.portfolios),
                data=_str_tuple(ns.data),
                patches=_str_tuple(ns.patches),
                labels=_pair_tuple(ns.labels),
                workers=cast("int | None", ns.workers),
                snapshot_root=cast("str | None", ns.snapshot_root),
            ),
        )
    if command == "replay":
        return (
            command,
            env_file,
            _ReplayArgs(
                run=str(ns.run),
                params=cast("Path | None", ns.params),
                param=_pair_tuple(ns.param),
                data=_str_tuple(ns.data),
                patches=_str_tuple(ns.patches),
                labels=_pair_tuple(ns.labels),
                workers=cast("int | None", ns.workers),
                snapshot_root=cast("str | None", ns.snapshot_root),
            ),
        )
    if command == "plan":
        return (
            command,
            env_file,
            _PlanArgs(
                model=str(ns.model),
                fixture=bool(ns.fixture),
                params=cast("Path | None", ns.params),
                param=_pair_tuple(ns.param),
                as_of=cast("date | None", ns.as_of),
                portfolios=_opt_str_tuple(ns.portfolios),
                data=_str_tuple(ns.data),
                patches=_str_tuple(ns.patches),
                snapshot_root=cast("str | None", ns.snapshot_root),
            ),
        )
    if command == "load":
        return (
            command,
            env_file,
            _LoadArgs(
                model=str(ns.model),
                as_of=cast("date | None", ns.as_of),
                portfolios=_opt_str_tuple(ns.portfolios),
                params=cast("Path | None", ns.params),
                data=_str_tuple(ns.data),
                patches=_str_tuple(ns.patches),
                labels=_pair_tuple(ns.labels),
                snapshot_root=cast("str | None", ns.snapshot_root),
            ),
        )
    if command == "publish":
        return (command, env_file, _PublishArgs(run=str(ns.run), only=_opt_str_tuple(ns.only), again=_opt_str_tuple(ns.again), snapshot_root=cast("str | None", ns.snapshot_root)))
    if command == "runs":
        return (command, env_file, _RunsArgs(model=cast("str | None", ns.model), snapshot_root=cast("str | None", ns.snapshot_root), last=int(ns.last), out=cast("Path | None", ns.out)))
    if command == "show":
        return (command, env_file, _ShowArgs(run=str(ns.run), model=cast("str | None", ns.model), as_json=bool(ns.json), snapshot_root=cast("str | None", ns.snapshot_root)))
    if command == "diff":
        return (
            command,
            env_file,
            _DiffArgs(
                before=str(ns.before),
                after=str(ns.after),
                model=cast("str | None", ns.model),
                atol=float(ns.atol),
                rtol=float(ns.rtol),
                samples=int(ns.samples),
                snapshot_root=cast("str | None", ns.snapshot_root),
            ),
        )
    if command == "doctor":
        return command, env_file, _DoctorArgs(model=str(ns.model), snapshot_root=cast("str | None", ns.snapshot_root))
    if command == "sweep":
        return (
            command,
            env_file,
            _SweepArgs(
                run=str(ns.run), variants=cast("Path", ns.variants), out=cast("Path | None", ns.out), workers=cast("int | None", ns.workers), snapshot_root=cast("str | None", ns.snapshot_root)
            ),
        )
    if command == "regress":
        return (
            command,
            env_file,
            _RegressArgs(
                model=str(ns.model),
                snapshot_root=cast("str | None", ns.snapshot_root),
                last=int(ns.last),
                labels=_pair_tuple(ns.labels),
                atol=float(ns.atol),
                rtol=float(ns.rtol),
                samples=cast("int | None", ns.samples),
                out=cast("Path | None", ns.out),
                workers=cast("int | None", ns.workers),
            ),
        )
    if command == "describe":
        return command, env_file, _DescribeArgs(model=str(ns.model))
    if command == "list":
        return command, env_file, _ListArgs()
    if command == "manifest":
        return (
            command,
            env_file,
            _ManifestArgs(
                models=_str_tuple(ns.models),
                environments=cast("str | None", ns.environments),
                environment=cast("str | None", ns.environment),
                image=cast("str | None", ns.image),
                repo=cast("str | None", ns.repo),
                output=cast("Path | None", ns.output),
            ),
        )
    if command == "new":
        what = str(ns.what)
        if what == "repo":
            return (
                command,
                env_file,
                _NewRepoArgs(
                    name=str(ns.name),
                    model=str(ns.model),
                    directory=cast("Path", ns.dir),
                    index=cast("str | None", ns.index),
                    trellis_path=cast("Path | None", ns.trellis_path),
                    template=cast("str | None", ns.template),
                    no_sync=bool(ns.no_sync),
                ),
            )
        return command, env_file, _NewModelArgs(name=str(ns.name), template=cast("str | None", ns.template), no_sync=bool(ns.no_sync))
    if command == "docs":
        return command, env_file, _DocsArgs(page=cast("str | None", ns.page))
    msg = f"unknown command {command!r}"
    raise ValueError(msg)


def _dispatch(parsed: _CommandArgs, runtime: _Runtime) -> int:  # noqa: PLR0911, PLR0912, C901 -- exhaustive match over command dataclasses
    match parsed:
        case _RunArgs():
            return _run(parsed, runtime)
        case _ReplayArgs():
            return _replay(parsed, runtime)
        case _PlanArgs():
            return _plan(parsed, runtime)
        case _LoadArgs():
            return _load(parsed, runtime)
        case _PublishArgs():
            return _publish(parsed, runtime)
        case _RunsArgs():
            return _runs(parsed, runtime)
        case _ShowArgs():
            return _show(parsed, runtime)
        case _DiffArgs():
            return _diff(parsed, runtime)
        case _DoctorArgs():
            return _doctor(parsed, runtime)
        case _SweepArgs():
            return _sweep(parsed, runtime)
        case _RegressArgs():
            return _regress(parsed, runtime)
        case _DescribeArgs():
            return _describe(parsed, runtime)
        case _ListArgs():
            return _list(parsed, runtime)
        case _ManifestArgs():
            return _manifest(parsed, runtime)
        case _NewRepoArgs():
            return _new_repo(parsed, runtime)
        case _NewModelArgs():
            return _new_model(parsed, runtime)
        case _DocsArgs():
            return _docs(parsed, runtime)
        case _:
            assert_never(parsed)


def _load_cli_environ(env_file: str | None) -> tuple[dict[str, str], Path]:
    """Load `<repo_root>/.env` if present (or explicit `--env-file`, failing fast if missing) without mutating
    `os.environ`. `os.environ` always wins."""
    process_env = dict(os.environ)
    cwd = Path.cwd()
    base = cwd if env_file is not None else repo_root(cwd)
    merged, env_base = load_env_file(env_file, base_dir=base, environ=process_env, required=env_file is not None)
    had_selector = any(bool((process_env.get(name) or "").strip()) for name in (FI_ENVIRONMENTS_ENV, "TRELLIS_ENVIRONMENTS"))
    has_selector = any(bool((merged.get(name) or "").strip()) for name in (FI_ENVIRONMENTS_ENV, "TRELLIS_ENVIRONMENTS"))
    relative_to = env_base if (not had_selector and has_selector) else cwd
    return merged, relative_to


def main(argv: Sequence[str] | None = None) -> int:
    """Exit 0 only when every portfolio was accepted, and with a unified code per kind of failure otherwise, as
    `EXIT_CODES` lists them, so any scheduler can wait on data that is not ready and alert on the rest. An error is
    logged once, with its root cause; a command that runs a job writes its phases to the termination log."""
    ns = _parser().parse_args(argv)
    command, env_file, parsed = _parse_command(ns)
    in_main = threading.current_thread() is threading.main_thread()
    previous_sigterm = signal.signal(signal.SIGTERM, _stopped) if in_main else None
    tracker: Tracker | None = None
    if command in TRACKED:
        job = parsed.model if isinstance(parsed, _RunArgs | _LoadArgs) else command
        partition = parsed.as_of.isoformat() if isinstance(parsed, _RunArgs | _LoadArgs) and parsed.as_of is not None else None
        tracker = Tracker("trellis", job, partition)
    try:
        if isinstance(parsed, _DocsArgs):  # prints a page, often into a pipe: no record of it
            engine.setup_logs()
            return _docs(parsed, _Runtime(dict(os.environ), Path.cwd(), None))
        try:
            environ, relative_to = _load_cli_environ(env_file)
        except Exception:
            engine.setup_logs()
            raise
        engine.setup_logs(environ=environ)
        runtime = _Runtime(environ=environ, relative_to=relative_to, tracker=tracker)
        with logs.timed(log, f"finished {command}") as fields:
            fields["exit_code"] = code = _dispatch(parsed, runtime)
    except (Exception, KeyboardInterrupt) as error:  # noqa: BLE001 -- every failure and stop ends with its exit code, logged once
        code = ExitCode.of(error)
        logs.failure(log, f"{command} failed", error)
        if tracker is not None:
            tracker.done(code, summary=f"{type(error).__name__}: {error}")
        return code
    finally:
        if in_main and previous_sigterm is not None:
            signal.signal(signal.SIGTERM, previous_sigterm)
    return code


def _stopped(signum: int, _frame: object) -> None:
    """A scheduler stops a run with SIGTERM, on a deadline or a cancellation: unwind as for Ctrl-C, so the termination
    log records the stop, the publish lock, open transactions and worker processes are released, and it exits 1."""
    signal.signal(signum, signal.SIG_IGN)  # once: a second SIGTERM does not interrupt the unwinding
    msg = f"stopped by {signal.Signals(signum).name} before finishing"
    raise KeyboardInterrupt(msg)


def _run(args: _RunArgs, runtime: _Runtime) -> int:
    """Dry-run by default: renders outputs into the snapshot and delivers nothing unless `--publish` is given.
    Combining `--publish` with `--fixture`, `--data`, or `--patches` fails fast. With `--publish`, fails before loading
    when any non-`reviewed` output's destination cannot open in the environment."""
    if args.publish and (args.fixture or args.data or args.patches):
        msg = "--publish cannot be combined with --fixture, --data, or --patches: render first and run `trellis publish RUN_ID` on purpose"
        raise ValueError(msg)
    settings = Settings.from_environ(runtime.environ)
    worker_count = resolve_workers(args.workers, settings.workers)
    model = models.load(args.model)
    tracker = runtime.tracker
    if tracker is None:
        msg = "internal error: run command started without a status tracker"
        raise RuntimeError(msg)
    environment = read_environment(settings, relative_to=runtime.relative_to, environ=runtime.environ)
    layers = _layers(model, _data(args.fixture, args.data, model), settings, environment, explicit_root=args.snapshot_root, environ=runtime.environ)
    patches = _patches(args.patches)
    what_if = patches is not None or any(isinstance(layer, SnapshotLayer) for layer in layers)
    delivering = args.publish
    if delivering:
        _check_destinations(model, environment, environ=runtime.environ, include_reviewed=False)
    given = _given(args.params, args.param, model)  # before anything loads, so a misspelled --param fails at once
    as_of_date = args.as_of or first_date(layers) or today(settings.timezone)
    tracker.partition = as_of_date.isoformat()
    tracker.start()
    root = _root(settings, environment, explicit=args.snapshot_root, local=not delivering, environ=runtime.environ)
    with open_context(settings, relative_to=runtime.relative_to, environ=runtime.environ) as ctx:
        ran = run_model(
            ctx.loader,
            root,
            model,
            given,
            as_of_date=as_of_date,
            portfolio_ids=args.portfolios,
            layers=layers,
            patches=patches,
            workers=worker_count,
            labels=dict(args.labels),
            environment=settings.environment,
            on_loaded=tracker.loaded,
        )
        delivered: dict[str, OutputStatus] = {}
        auto_outputs = {name for name, status in ran.outputs.items() if not status.reviewed}
        deliverable_auto = {name for name, status in ran.outputs.items() if not status.reviewed and status.file is not None}
        reviewed_outputs = {name for name, status in ran.outputs.items() if status.reviewed}
        if deliverable_auto and delivering:
            tracker.recover_cmd = f"trellis publish {ran.run_id}"  # left in the log by a process that dies publishing
            tracker.publishing()
            after = publish.deliver(root / str(ran.run_id), ctx.environment, only=deliverable_auto, environ=runtime.environ)
            delivered = {name: status for name, status in after.items() if ran.outputs.get(name) != status}
    code = _report(ran, delivered)
    statuses = {**ran.outputs, **delivered}
    tracker.recover_cmd = _recover_cmd(str(ran.run_id), statuses, has_blotter=False, delivering=delivering)
    tracker.done(ExitCode(code), side_effects=side_effects(delivered), summary=_summary(ran, statuses))
    if unresolved := _unresolved(str(ran.run_id), statuses):
        sys.stderr.write(f"trellis run: {unresolved}\n")
    if reviewed_outputs:
        sys.stdout.write(f"reviewed outputs ({', '.join(sorted(reviewed_outputs))}) rendered only; assemble an approved blotter to publish\n")
    if auto_outputs and not delivering:
        why = "a what-if, a run with patches or on a saved run's data" if what_if else "a fixture run" if args.fixture else "dry run (pass --publish to deliver)"
        sys.stdout.write(f"{why}: outputs rendered, not delivered; trellis publish {ran.run_id} delivers them\n")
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


def _recover_cmd(run_id: str, statuses: Mapping[str, OutputStatus], *, has_blotter: bool = False, delivering: bool = True) -> str | None:
    """The command that finishes the run's delivery: `trellis publish` only when delivering and at least one output
    rendered (`file is not None`), failed delivery, and is publishable without blotter approval (or has a blotter)."""
    if not delivering:
        return None
    recoverable = any(status.state == "failed" and status.file is not None and (not status.reviewed or has_blotter) for status in statuses.values())
    return f"trellis publish {run_id}" if recoverable else None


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
    render_failed = [name for name in publish.unresolved(statuses) if statuses[name].state == "failed" and statuses[name].file is None]
    delivery_failed = [name for name in publish.unresolved(statuses) if statuses[name].state == "failed" and statuses[name].file is not None]
    delivering_names = [name for name in publish.unresolved(statuses) if statuses[name].state == "delivering"]
    parts: list[str] = []
    if render_failed:
        parts.append(f"outputs failed to render: {', '.join(render_failed)}: {UNRESOLVED_HINTS['render_failed']}")
    if delivery_failed:
        parts.append(f"outputs failed: {', '.join(delivery_failed)}: {UNRESOLVED_HINTS['failed'].replace('RUN', run_id)}")
    if delivering_names:
        parts.append(f"outputs delivering: {', '.join(delivering_names)}: {UNRESOLVED_HINTS['delivering'].replace('RUN', run_id)}")
    return "; ".join(parts)


def _replay(args: _ReplayArgs, runtime: _Runtime) -> int:
    """Reads the snapshot, and a source only for a dataset the saved run lacks, and writes a snapshot."""
    settings = Settings.from_environ(runtime.environ)
    worker_count = resolve_workers(args.workers, settings.workers)
    environment = read_environment(settings, relative_to=runtime.relative_to, environ=runtime.environ)
    snapshot = _snapshot(args.run, settings, environment, explicit_root=args.snapshot_root, environ=runtime.environ)
    saved = open_snapshot(snapshot)
    tracker = runtime.tracker
    if tracker is None:
        msg = "internal error: replay command started without a status tracker"
        raise RuntimeError(msg)
    tracker.job, tracker.partition = saved.model.name, saved.info.as_of_date.isoformat()
    tracker.start()
    params = with_overrides(saved.model, args.params if args.params is not None else saved.params, dict(args.param)) if args.param else args.params
    with open_context(settings, relative_to=runtime.relative_to, environ=runtime.environ) as ctx:
        ran = replay_run(
            saved,
            _root(settings, environment, explicit=args.snapshot_root, local=True, environ=runtime.environ),
            ctx.loader,
            params=params,
            layers=_layers(saved.model, args.data, settings, environment, explicit_root=args.snapshot_root, environ=runtime.environ),
            patches=_patches(args.patches),
            workers=worker_count,
            labels=dict(args.labels),
            environment=settings.environment,
            on_loaded=tracker.loaded,
        )
    code = _report(ran)
    tracker.run_id = ran.run_id
    tracker.done(ExitCode(code), summary=_summary(ran, ran.outputs))
    return code


def _plan(args: _PlanArgs, runtime: _Runtime) -> int:
    """Loads the model's data, saving nothing, runs `prepare_shared` and prints its plan, preparing and deciding nothing."""
    settings = Settings.from_environ(runtime.environ)
    model = models.load(args.model)
    environment = read_environment(settings, relative_to=runtime.relative_to, environ=runtime.environ)
    layers = _layers(model, _data(args.fixture, args.data, model), settings, environment, explicit_root=args.snapshot_root, environ=runtime.environ)
    with open_context(settings, relative_to=runtime.relative_to, environ=runtime.environ) as ctx:
        planned = plan_run(
            ctx.loader,
            model,
            _given(args.params, args.param, model),
            as_of_date=args.as_of or first_date(layers) or today(settings.timezone),
            portfolio_ids=args.portfolios,
            layers=layers,
            patches=_patches(args.patches),
        )
    shown = plan_summary(planned.plan) or "plan: each portfolio alone, at once, with decide\n"
    rejected = "".join(f"{outcome.portfolio_id}: not ready: {reason}\n" for outcome in planned.failed for reason in outcome.reasons)
    sys.stdout.write(shown + rejected)
    return 0


def _load(args: _LoadArgs, runtime: _Runtime) -> int:
    """Loads and saves the inputs, as a run that has not decided, and decides nothing."""
    settings = Settings.from_environ(runtime.environ)
    model = models.load(args.model)
    environment = read_environment(settings, relative_to=runtime.relative_to, environ=runtime.environ)
    layers = _layers(model, args.data, settings, environment, explicit_root=args.snapshot_root, environ=runtime.environ)
    as_of_date = args.as_of or first_date(layers) or today(settings.timezone)
    tracker = runtime.tracker
    if tracker is None:
        msg = "internal error: load command started without a status tracker"
        raise RuntimeError(msg)
    tracker.partition = as_of_date.isoformat()
    tracker.start()
    with open_context(settings, relative_to=runtime.relative_to, environ=runtime.environ) as ctx:
        info = load_run(
            ctx.loader,
            _root(settings, environment, explicit=args.snapshot_root, local=True, environ=runtime.environ),
            model,
            as_of_date=as_of_date,
            portfolio_ids=args.portfolios,
            layers=layers,
            patches=_patches(args.patches),
            params=args.params,
            labels=dict(args.labels),
            environment=settings.environment,
        )
    tracker.loaded(info.run_id)
    datasets = pd.DataFrame([{"dataset": name, **read.model_dump(include={"layer", "source", "rows", "dropped", "seconds", "retries"})} for name, read in (info.datasets or {}).items()])
    sys.stdout.write(f"run {info.run_id}\n{datasets.to_string(index=False)}\n")
    tracker.done(ExitCode.OK, summary=f"loaded {len(info.portfolios)} portfolios")
    return 0


def _runs(args: _RunsArgs, runtime: _Runtime) -> int:
    """Lists the runs that decided under the snapshot root, newest first, each with its kind: `run`, `what-if`,
    `blotter` or `replay`."""
    model = models.load(args.model) if args.model is not None else None
    settings = Settings.from_environ(runtime.environ)
    env = read_environment(settings, relative_to=runtime.relative_to, environ=runtime.environ)
    root = snapshot_root(settings, env, explicit=args.snapshot_root, fallback=LOCAL_SNAPSHOTS, environ=runtime.environ)
    found = list(itertools.islice(iter_saved_runs(root, model), args.last))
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
        for _, info in found
    ]
    _write(pd.DataFrame(rows, columns=pd.Index(["run_id", "model", "as_of_date", "portfolios", "started_at", "kind", "replay_of", "labels"])), args.out)
    return 0


def _show(args: _ShowArgs, runtime: _Runtime) -> int:
    """A saved run in brief: what it was asked, how each portfolio and output ended, and its metrics' totals."""
    settings = Settings.from_environ(runtime.environ)
    env = read_environment(settings, relative_to=runtime.relative_to, environ=runtime.environ)
    snapshot = _snapshot(args.run, settings, env, model=args.model, explicit_root=args.snapshot_root, environ=runtime.environ)
    info = read_info(snapshot)
    statuses = publish.read_statuses(snapshot)
    saved = read_results(snapshot) if info.state == "decided" else None
    portfolios_summary: dict[str, int] = {} if saved is None else {str(status): int(count) for status, count in saved.portfolios["status"].value_counts().sort_index().items()}
    rejected_summary: dict[str, list[str]] = {}
    if saved is not None:
        for row in saved.reasons.itertuples():
            rejected_summary.setdefault(str(row.portfolio_id), []).append(str(row.reason))
    tables_summary: dict[str, int] = {} if saved is None else {name: len(frame) for name, frame in saved.tables.tables.items()}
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
        "portfolios": portfolios_summary,
        "rejected": rejected_summary,
        "tables": tables_summary,
        "outputs": {name: {"state": status.state, "destination": status.destination, "error": status.error} for name, status in statuses.items()},
    }
    if args.as_json:
        sys.stdout.write(json.dumps(shown, indent=2) + "\n")
        return 0
    lines = [f"{key}: {value}" for key, value in shown.items() if not isinstance(value, dict) and value is not None]
    lines += [f"portfolios: {', '.join(f'{count} {status}' for status, count in portfolios_summary.items()) or 'none decided'}"]
    lines += [f"  {portfolio}: {reason}" for portfolio, reasons in rejected_summary.items() for reason in reasons]
    lines += [f"table {name}: {rows} rows" for name, rows in tables_summary.items()]
    lines += [f"output {name}: {status.state} to {status.destination}{f' ({status.error})' if status.error is not None else ''}" for name, status in statuses.items()]
    sys.stdout.write("\n".join(lines) + "\n")
    return 0


def _parquet_table_key(folder: Root, name: str) -> tuple[str, ...] | None:
    """Read `fi.key` metadata from `folder/results/NAME.parquet`, returning None when metadata is absent."""
    file = folder / "results" / f"{name}.parquet"
    if not file.exists():
        return None
    schema = pq.read_schema(file.path, filesystem=file.fs)
    raw = (schema.metadata or {}).get(b"fi.key")
    if raw is None:
        return None
    parsed: object = json.loads(raw)
    if isinstance(parsed, list) and all(isinstance(col, str) for col in parsed):
        return tuple(str(col) for col in parsed)
    return None


def _diff(args: _DiffArgs, runtime: _Runtime) -> int:
    """How run B's results differ from run A's, table by table, matched by each table's key (from Parquet `fi.key`
    metadata, falling back to the model without validating `Params`, or multiset comparison when keyless); exits 5 if
    any differ."""
    settings = Settings.from_environ(runtime.environ)
    environment = read_environment(settings, relative_to=runtime.relative_to, environ=runtime.environ)
    before = _snapshot(args.before, settings, environment, model=args.model, explicit_root=args.snapshot_root, environ=runtime.environ)
    after = _snapshot(args.after, settings, environment, model=args.model, explicit_root=args.snapshot_root, environ=runtime.environ)
    before_info, after_info = read_info(before), read_info(after)
    for label, info in (("before", before_info), ("after", after_info)):
        if info.state != "decided":
            msg = f"{label} run {info.run_id} has state {info.state!r} and did not decide, so it has no results to diff"
            raise ValueError(msg)
    was, now = read_results(before), read_results(after)
    all_tables = sorted(set(was.tables.tables) | set(now.tables.tables))
    loaded_model: LoadedModel | None = None

    def key_for(table_name: str) -> tuple[str, ...]:
        nonlocal loaded_model
        for folder in (after, before):
            if (found := _parquet_table_key(folder, table_name)) is not None:
                return found
        if loaded_model is None:
            ref = after_info.model.name if after_info.model.name in models.installed() else after_info.model.module
            loaded_model = models.load(ref)
        declared_table = loaded_model.results.declared().get(table_name)
        return (PORTFOLIO_ID, *declared_table.key) if declared_table is not None and declared_table.key else ()

    compared: dict[str, tuple[pd.DataFrame, pd.DataFrame, tuple[str, ...]]] = {
        "portfolios": (was.portfolios[["portfolio_id", "status"]], now.portfolios[["portfolio_id", "status"]], ("portfolio_id",)),
        "metrics": (was.metrics, now.metrics, ("portfolio_id", "metric")),
    }
    for name in all_tables:
        old_df = was.tables.tables.get(name)
        new_df = now.tables.tables.get(name)
        if old_df is None:
            if new_df is None:
                continue
            left_df, right_df = new_df.iloc[0:0], new_df
        elif new_df is None:
            left_df, right_df = old_df, old_df.iloc[0:0]
        else:
            left_df, right_df = old_df, new_df
        aligned_left, aligned_right = align_columns(left_df, right_df)
        table_key = key_for(name)
        usable_key = table_key if table_key and all(col in aligned_left.columns for col in table_key) else ()
        compared[name] = (aligned_left, aligned_right, usable_key)
    if was.group_metrics is not None and now.group_metrics is not None:
        compared["group_metrics"] = (was.group_metrics, now.group_metrics, ("group_id", "metric"))
    elif was.group_metrics is not None:
        compared["group_metrics"] = (was.group_metrics, was.group_metrics.iloc[0:0], ("group_id", "metric"))
    elif now.group_metrics is not None:
        compared["group_metrics"] = (now.group_metrics.iloc[0:0], now.group_metrics, ("group_id", "metric"))
    changed = False
    for name, (old, new_, key) in compared.items():
        found = diff_frames(old, new_, key=list(key), atol=args.atol, rtol=args.rtol) if key else diff_frames(old, new_, key=[])
        changed |= not found.same
        sys.stdout.write(f"{name}: {found.summary(sample=args.samples)}\n")
    return ExitCode.INVALID_DATA if changed else ExitCode.OK


def _doctor(args: _DoctorArgs, runtime: _Runtime) -> int:
    """Checks what a run of the model needs, without loading anything: its params, its meta, the environment, each
    source its datasets read and each destination its outputs go to, and where its runs are saved. The checks that
    need the environment are skipped when it cannot be read."""
    settings = Settings.from_environ(runtime.environ)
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
        environment = read_environment(settings, relative_to=runtime.relative_to, environ=runtime.environ)
    except Exception as error:  # noqa: BLE001 -- reported as the environment's check
        failed += 1
        sys.stdout.write(f"FAIL  environment: {type(error).__name__}: {error}\n")
        sys.stdout.writelines(f"skip  {name}: skipped: environment failed\n" for name in ("sources", "destinations", "snapshots"))
    else:
        check("environment", lambda: f"{environment.name} in {environment.file}" if environment is not None else "none set: only files and saved runs answer datasets, and outputs are skipped")
        check("sources", lambda: _check_sources(model, environment, environ=runtime.environ))
        check("destinations", lambda: _check_destinations(model, environment, environ=runtime.environ))
        check(
            "snapshots", lambda: _check_snapshots(snapshot_root(settings, environment, explicit=args.snapshot_root, fallback=LOCAL_SNAPSHOTS if environment is None else None, environ=runtime.environ))
        )
    fixture = model.directory / "tests" / "fixture"
    check("fixture", lambda: str(fixture) if fixture.is_dir() else "none: trellis run --fixture has no data")
    return ExitCode.ERROR if failed else ExitCode.OK


def _check_params(model: LoadedModel) -> str:
    default = model.directory / "params" / "default.json"
    if default.exists():
        read_params(model, default)
        return f"{default} is valid"
    if model.takes_params:
        msg = f"{default} does not exist, and {model.name} takes params: write it, or pass --params"
        raise FileNotFoundError(msg)
    return "the model takes none"


def _check_sources(model: LoadedModel, environment: Environment | None, *, environ: Mapping[str, str] | None = None) -> str:
    """Each source the environment reads the model's datasets from is defined, and every `${VAR}` it names is set."""
    sources = manifest.used_sources(model, environment)
    if environment is None:
        return f"reads {', '.join(sources) or 'files alone'}; with no environment, each must be answered by --data"
    if reasons := preflight(environment, sources=sources, environ=environ):
        raise LookupError("; ".join(reasons))
    return ", ".join(sources) or "files alone"


def _check_snapshots(root: Root) -> str:
    """The snapshot root takes a file: written, then deleted."""
    probe = root / f".trellis-doctor-{uuid.uuid4().hex}"
    probe.write_bytes(b"")
    probe.delete_file()
    return f"{root.location}, writable"


def _check_destinations(model: LoadedModel, environment: Environment | None, *, environ: Mapping[str, str] | None = None, include_reviewed: bool = True) -> str:
    """Each destination the model's outputs go to can open in the environment, as `preflight_destinations` finds
    without opening one: defined, its `${VAR}`s set, trellis wrapper options valid, and allowed there. With no
    environment, nothing is delivered."""
    destinations = sorted({output.to for output in _outputs(model).values() if include_reviewed or not output.reviewed})
    if environment is not None and (reasons := preflight_destinations(environment, destinations, environ=environ)):
        msg = f"{model.name}'s outputs cannot be delivered here: {'; '.join(reasons)}; define each destination, as kind = 'noop' to deliver nothing there, or run without --publish"
        raise LookupError(msg)
    return ", ".join(destinations) or "the model has no outputs"


def _outputs(model: LoadedModel) -> dict[str, Output]:
    return dict(model.outputs.declared()) if model.outputs else {}


def _sweep(args: _SweepArgs, runtime: _Runtime) -> int:
    """Reads a snapshot alone, and writes only the table."""
    worker_count = resolve_workers(args.workers, 1)
    if not (variants := sorted(args.variants.glob("*.json"))):
        msg = f"{args.variants} has no params files (*.json) to sweep"
        raise FileNotFoundError(msg)
    settings = Settings.from_environ(runtime.environ)
    env = read_environment(settings, relative_to=runtime.relative_to, environ=runtime.environ)
    snapshot = _snapshot(args.run, settings, env, explicit_root=args.snapshot_root, environ=runtime.environ)
    _write(research.sweep(open_snapshot(snapshot), variants, workers=worker_count), args.out)
    return 0


def _regress(args: _RegressArgs, runtime: _Runtime) -> int:
    """Exits 5 if a result changed, as a check of data that differs from what was saved; a crash exits 1."""
    worker_count = resolve_workers(args.workers, 1)
    settings = Settings.from_environ(runtime.environ)
    env = read_environment(settings, relative_to=runtime.relative_to, environ=runtime.environ)
    snapshots = snapshot_root(settings, env, explicit=args.snapshot_root, fallback=LOCAL_SNAPSHOTS, environ=runtime.environ)
    changes = research.regress(models.load(args.model), snapshots, last=args.last, labels=dict(args.labels), workers=worker_count, atol=args.atol, rtol=args.rtol, samples=args.samples)
    _write(changes, args.out)
    return ExitCode.INVALID_DATA if len(changes) else ExitCode.OK


def _describe(args: _DescribeArgs, _runtime: _Runtime) -> int:
    sys.stdout.write(json.dumps(research.describe(models.load(args.model)), indent=2) + "\n")
    return 0


def _list(_args: _ListArgs, _runtime: _Runtime) -> int:
    for name, module in sorted(models.installed().items()):
        sys.stdout.write(f"{name}  {module}\n")
    return ExitCode.OK


def _new_repo(args: _NewRepoArgs, runtime: _Runtime) -> int:
    index = args.index or (None if args.trellis_path else runtime.environ.get("UV_INDEX"))
    repo = new.new_repo(args.name, args.model, directory=args.directory, index=index, trellis_path=args.trellis_path, template=args.template, uv_sync=not args.no_sync)
    sys.stdout.write(f"created {repo}: commit it once you have read it\n")
    return 0


def _new_model(args: _NewModelArgs, _runtime: _Runtime) -> int:
    sys.stdout.write(f"created {new.new_model(args.name, repo=Path.cwd(), template=args.template, uv_sync=not args.no_sync)}\n")
    return 0


DOCS = Path(__file__).parent / "docs"


def _docs(args: _DocsArgs, _runtime: _Runtime) -> int:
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
        return ExitCode.PARTIAL_PUBLISH
    if ran.outcomes and not any(outcome.accepted for outcome in ran.outcomes):
        return ExitCode.INVALID_DATA
    return ExitCode.OK if ran.ok else ExitCode.PARTIAL_REJECTED


def _manifest(args: _ManifestArgs, runtime: _Runtime) -> int:
    built = manifest.export_manifest(
        args.models or None,
        environments_path=args.environments,
        environment=args.environment,
        image=args.image,
        repo=args.repo,
        output=args.output,
        environ=runtime.environ,
        relative_to=runtime.relative_to,
    )
    if args.output is None:
        sys.stdout.write(built.model_dump_json(indent=2) + "\n")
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
        lines.append(f"{line}{f' ({status.error})' if status.error is not None else ''}\n")
    return "".join(lines)


def _publish(args: _PublishArgs, runtime: _Runtime) -> int:
    """Delivers a saved run's outputs that have not been, and those `--again` names; never sends one twice otherwise,
    nor one a process that died left `delivering`, which exits 6 until someone checks its destination."""
    settings = Settings.from_environ(runtime.environ)
    environment = read_environment(settings, relative_to=runtime.relative_to, environ=runtime.environ)
    snapshot = _snapshot(args.run, settings, environment, explicit_root=args.snapshot_root, environ=runtime.environ)
    info = read_info(snapshot)
    if info.state != "decided":
        msg = f"run {info.run_id} loaded and did not decide, so it has nothing to publish: replay it"
        raise ValueError(msg)
    before = publish.read_statuses(snapshot)
    if unknown := sorted((set(args.only or ()) | set(args.again or ())) - set(before)):
        sys.stderr.write(f"trellis publish: the run has no outputs {unknown}: it has {sorted(before) or 'none'}\n")
        return ExitCode.USAGE
    tracker = runtime.tracker
    if tracker is None:
        msg = "internal error: publish command started without a status tracker"
        raise RuntimeError(msg)
    tracker.job, tracker.partition = info.model.name, info.as_of_date.isoformat()
    tracker.start()
    tracker.loaded(info.run_id)
    tracker.recover_cmd = f"trellis publish {info.run_id}"  # left in the log by a process that dies publishing
    tracker.publishing()
    statuses = publish.deliver(snapshot, environment, only=set(args.only) if args.only is not None else None, again=set(args.again or ()), environ=runtime.environ)
    sys.stdout.write(_states(before, statuses))
    delivered = {name: status for name, status in statuses.items() if before.get(name) != status}
    tracker.recover_cmd = _recover_cmd(info.run_id, statuses, has_blotter=info.blotter is not None, delivering=True)
    if summary := _unresolved(info.run_id, statuses):
        sys.stderr.write(f"trellis publish: {summary}\n")
        tracker.done(ExitCode.PARTIAL_PUBLISH, side_effects="partial" if side_effects(delivered) == "partial" else "unknown", summary=summary)
        return ExitCode.PARTIAL_PUBLISH
    tracker.done(ExitCode.OK, side_effects=side_effects(delivered), summary=f"{sum(status.state == 'delivered' for status in delivered.values())} outputs delivered")
    return ExitCode.OK


def _root(settings: Settings, environment: Environment | None, *, explicit: str | None = None, local: bool = False, environ: Mapping[str, str] | None = None) -> Root:
    """Where this command saves its run; for a run that delivers nothing, `./snapshots` when nothing else is set."""
    return snapshot_root(settings, environment, explicit=explicit, fallback=LOCAL_SNAPSHOTS if local else None, environ=environ)


def _snapshot(run: str, settings: Settings, environment: Environment | None, *, model: str | None = None, explicit_root: str | None = None, environ: Mapping[str, str] | None = None) -> Root:
    """A run by the path or URL of its snapshot, by its id under the snapshot root, or `latest` or `prev`."""
    root = _root(settings, environment, explicit=explicit_root, local=True, environ=environ)
    return resolve_snapshot(run, [root], model=models.load(model) if model is not None else None)


def _data(fixture: bool, data: Sequence[str], model: LoadedModel) -> list[str]:  # noqa: FBT001 -- internal helper from parsed dataclass
    """`--data`, after the model's fixture with `--fixture`."""
    given = list(data)
    return [str(model.directory / "tests" / "fixture"), *given] if fixture else given


def _given(params: Path | None, param: Sequence[tuple[str, str]], model: LoadedModel) -> GivenParams:
    """`--params`, else the model's `params/default.json`, with each `--param` set."""
    given: GivenParams = params if params is not None else model.directory / "params" / "default.json"
    return with_overrides(model, given, dict(param))


def _layers(model: LoadedModel, entries: Sequence[str], settings: Settings, environment: Environment | None, *, explicit_root: str | None, environ: Mapping[str, str] | None = None) -> list[Layer]:
    """Each `--data` entry as a layer: a folder, a saved run's path, a run's id under the snapshot root (falling back to
    `./snapshots`), or `latest`/`prev`."""
    root = _root(settings, environment, explicit=explicit_root, local=True, environ=environ)
    return resolve_layers(model, entries, [root], param_name="--data")


def _patches(entries: Sequence[str]) -> Patches | None:
    return Patches([Root.at(entry) for entry in entries]) if entries else None


def _label(text: str) -> tuple[str, str]:
    key, equals, value = text.partition("=")
    if not (key and equals):
        msg = f"expected KEY=VALUE, got {text!r}"
        raise argparse.ArgumentTypeError(msg)
    return key, value


def _param(text: str) -> tuple[str, str]:
    key, equals, value = text.partition("=")
    if not (key and equals):
        msg = f"expected PATH=VALUE, such as limits.cap=0.1, got {text!r}"
        raise argparse.ArgumentTypeError(msg)
    return key, value


def _command(commands: argparse._SubParsersAction[argparse.ArgumentParser], name: str, help_: str, *parents: argparse.ArgumentParser) -> argparse.ArgumentParser:
    return commands.add_parser(name, parents=list(parents), help=help_)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="trellis", description=__doc__, epilog=EXIT_CODES, formatter_class=argparse.RawDescriptionHelpFormatter, fromfile_prefix_chars="@")
    parser.add_argument("--version", action="version", version=f"%(prog)s {trellis.__version__}")
    parser.add_argument("--env-file", default=None, metavar="PATH", help="load variables from PATH (default: <repo_root>/.env if present; process env always wins)")
    commands = parser.add_subparsers(dest="command", required=True)

    env_parent = argparse.ArgumentParser(add_help=False)
    env_parent.add_argument("--env-file", default=argparse.SUPPRESS, metavar="PATH", help="load variables from PATH (default: <repo_root>/.env if present; process env always wins)")
    rooted = argparse.ArgumentParser(add_help=False)
    rooted.add_argument("--snapshot-root", default=None, metavar="ROOT", help="snapshot root path or URL (default: TRELLIS_SNAPSHOT_ROOT, environment's snapshot_root, or ./snapshots)")
    deciding = argparse.ArgumentParser(add_help=False)
    deciding.add_argument("--label", type=_label, action="append", default=[], dest="labels", metavar="KEY=VALUE", help="recorded in the run's run.json, e.g. purpose=production; repeat for more")
    deciding.add_argument("--workers", type=int, help="worker processes >= 1 (default: TRELLIS_WORKERS, or 1)")
    outputted = argparse.ArgumentParser(add_help=False)
    outputted.add_argument("--out", type=Path, help="write the table to this .csv or .parquet file (default: CSV on stdout)")
    parallel_tabled = argparse.ArgumentParser(add_help=False, parents=[outputted])
    parallel_tabled.add_argument("--workers", type=int, help="worker processes >= 1 (default: 1)")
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
    fixtured.add_argument("--fixture", action="store_true", help="run on the model's tests/fixture, saving in ./snapshots when no snapshot root is set")
    fixtured.add_argument("--params", type=Path, help="the params JSON file (default: the model's params/default.json, or none for a model without Params)")
    fixtured.add_argument("--portfolios", nargs="+", help="portfolio ids, or @file with one per line (default: every portfolio the model lists)")
    fixtured.add_argument("model", help="a model's name in the trellis.models entry points, or its module path")

    _run_commands(commands, env_parent=env_parent, rooted=rooted, deciding=deciding, dated=dated, layered=layered, tuned=tuned, fixtured=fixtured)
    _inspect_commands(commands, env_parent, rooted)
    _research_commands(commands, env_parent, rooted, outputted, parallel_tabled)

    describe_command = _command(commands, "describe", "print a model's params schema, meta, datasets, result tables and metrics as JSON", env_parent)
    describe_command.add_argument("model", help="a model's name in the trellis.models entry points, or its module path")
    _command(commands, "list", "list installed models in the trellis.models entry points", env_parent)
    _manifest_command(commands, env_parent)
    _new_commands(commands, env_parent)

    docs_command = _command(commands, "docs", "print a page of trellis's docs, or list them")
    docs_command.add_argument("page", nargs="?", help="such as tutorial, agent-guide, how-to/add-a-dataset, reference or explanation (default: list the pages)")
    return parser


def _run_commands(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],
    *,
    env_parent: argparse.ArgumentParser,
    rooted: argparse.ArgumentParser,
    deciding: argparse.ArgumentParser,
    dated: argparse.ArgumentParser,
    layered: argparse.ArgumentParser,
    tuned: argparse.ArgumentParser,
    fixtured: argparse.ArgumentParser,
) -> None:
    """The commands that run, replay, plan, load, or publish a model."""
    run_command = _command(
        commands,
        "run",
        "decide portfolios with a model and save the snapshot (dry-run by default; pass --publish to deliver non-reviewed outputs)",
        env_parent,
        rooted,
        deciding,
        dated,
        layered,
        tuned,
        fixtured,
    )
    run_command.add_argument("--publish", action="store_true", help="deliver non-reviewed outputs to the destinations the environment defines (refused with --fixture, --data or --patches)")

    replay_command = _command(
        commands,
        "replay",
        "decide a saved run again, whole, with today's code, and other params if given; reads a source only for a dataset the run lacks",
        env_parent,
        rooted,
        deciding,
        layered,
        tuned,
    )
    replay_command.add_argument("run", help="a run id under the snapshot root, latest, prev, or a snapshot's path or URL")
    replay_command.add_argument("--params", type=Path, help="a params JSON file (default: the params the run used)")

    _command(commands, "plan", "load a model's data, saving nothing, run prepare_shared and print its plan, preparing and deciding nothing", env_parent, rooted, dated, layered, tuned, fixtured)

    load_command = _command(commands, "load", "load a model's data and save it as a run that has not decided, to check the data or replay it later", env_parent, rooted, dated, layered)
    load_command.add_argument("model", help="a model's name in the trellis.models entry points, or its module path")
    load_command.add_argument("--portfolios", nargs="+", help="portfolio ids, or @file with one per line (default: every portfolio the model lists)")
    load_command.add_argument("--params", type=Path, help="a params JSON file to record, for a later replay (default: none)")
    load_command.add_argument("--label", type=_label, action="append", default=[], dest="labels", metavar="KEY=VALUE", help="recorded in the run's run.json; repeat for more")

    publish_command = _command(commands, "publish", "deliver a saved run's outputs that have not been delivered, to the destinations the environment defines", env_parent, rooted)
    publish_command.add_argument("run", help="a run id under the snapshot root, latest, prev, or a snapshot's path or URL")
    publish_command.add_argument("--only", nargs="+", metavar="NAME", help="only these outputs")
    publish_command.add_argument("--again", nargs="+", metavar="NAME", help="these outputs too, though delivered, skipped, or left delivering before")


def _inspect_commands(commands: argparse._SubParsersAction[argparse.ArgumentParser], env_parent: argparse.ArgumentParser, rooted: argparse.ArgumentParser) -> None:
    """The commands that read a saved run or a model and change nothing: `show`, `diff` and `doctor`."""
    show_command = _command(commands, "show", "print a saved run in brief: what it was asked, and how its portfolios and outputs ended", env_parent, rooted)
    show_command.add_argument("run", help="a run id under the snapshot root, latest, prev, or a snapshot's path or URL")
    show_command.add_argument("--model", help="for latest and prev, only this model's runs")
    show_command.add_argument("--json", action="store_true", help="as JSON")

    diff_command = _command(commands, "diff", "compare two saved runs' results, table by table; exits 5 if they differ", env_parent, rooted)
    diff_command.add_argument("before", help="a run id under the snapshot root, latest, prev, or a snapshot's path or URL")
    diff_command.add_argument("after", help="the same, for the run to compare with it")
    diff_command.add_argument("--model", help="for latest and prev, only this model's runs")
    diff_command.add_argument("--atol", type=float, default=0.0, metavar="X", help="absolute float/decimal tolerance (default: 0.0)")
    diff_command.add_argument("--rtol", type=float, default=0.0, metavar="X", help="relative float/decimal tolerance (default: 0.0)")
    diff_command.add_argument("--samples", type=int, default=5, metavar="N", help="differences to print per table (default: 5)")

    doctor_command = _command(commands, "doctor", "check what a run of a model needs, its params, meta, environment, sources, destinations and snapshot root, loading nothing", env_parent, rooted)
    doctor_command.add_argument("model", help="a model's name in the trellis.models entry points, or its module path")


def _new_commands(commands: argparse._SubParsersAction[argparse.ArgumentParser], env_parent: argparse.ArgumentParser) -> None:
    new_command = commands.add_parser("new", help="make a model repo, or add a model to this one, from trellis's skeleton or a template")
    new_kind = new_command.add_subparsers(dest="what", required=True)
    syncing = argparse.ArgumentParser(add_help=False, parents=[env_parent])
    syncing.add_argument("--no-sync", action="store_true", help="leave out `uv sync`")
    syncing.add_argument("--template", help="a template repo, a path or a git URL, whose [tool.trellis.template] model to copy (default: trellis's skeleton)")
    repo_command = _command(new_kind, "repo", "make a model repo with one model, run git init and uv sync", syncing)
    repo_command.add_argument("name", help="the repo")
    repo_command.add_argument("model", help="its first model, which names its folder in models/ and its entry point")
    repo_command.add_argument("--dir", type=Path, default=Path.cwd(), help="where to make it (default: here)")
    repo_command.add_argument("--index", help="the internal index trellis is published to, written into its pyproject (default: UV_INDEX)")
    repo_command.add_argument("--trellis-path", type=Path, help="take trellis from this checkout of it, editable, instead of an index: to try a change to trellis")
    model_command = _command(new_kind, "model", "add a model to the repo this runs in, with its entry point, and models/shared/ with the second", syncing)
    model_command.add_argument("name", help="the model's name, which names its folder in models/ and its entry point")


def _manifest_command(commands: argparse._SubParsersAction[argparse.ArgumentParser], env_parent: argparse.ArgumentParser) -> None:
    manifest_command = _command(commands, "manifest", "emit flat orchestrator-agnostic manifest.json (schema 3)", env_parent)
    manifest_command.add_argument("models", nargs="*", help="models to include (entry point names or module paths); omit for all installed models")
    manifest_command.add_argument("--environments", help="environments.toml path or package:file.toml for static ${VAR} extraction (default: FI_ENVIRONMENTS)")
    manifest_command.add_argument("--environment", help="environment section in environments.toml, such as prod (default: FI_ENVIRONMENT)")
    manifest_command.add_argument("--image", help="container image digest to record in each job entry")
    manifest_command.add_argument("--repo", help="repository name to record at the top level")
    manifest_command.add_argument("--output", type=Path, help="write manifest.json atomically to this path instead of stdout")


def _research_commands(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],
    env_parent: argparse.ArgumentParser,
    rooted: argparse.ArgumentParser,
    outputted: argparse.ArgumentParser,
    parallel_tabled: argparse.ArgumentParser,
) -> None:
    """The commands that read saved runs: `runs`, `sweep` and `regress`."""
    runs_command = _command(commands, "runs", "list the runs that decided under the snapshot root, newest first", env_parent, outputted)
    runs_command.add_argument("model", nargs="?", help="only this model's runs")
    runs_command.add_argument(
        "--snapshot-root", "--snapshots", dest="snapshot_root", default=None, help="the snapshot root to read (default: TRELLIS_SNAPSHOT_ROOT, the environment's, or ./snapshots)"
    )
    runs_command.add_argument("--last", type=int, default=50, help="how many of the most recent runs (default: 50)")

    sweep_command = _command(commands, "sweep", "decide a saved run once per params file in a directory, into one comparison table; reads only the snapshot", env_parent, rooted, parallel_tabled)
    sweep_command.add_argument("run", help="a run id under the snapshot root, latest, prev, or a snapshot's path or URL")
    sweep_command.add_argument("variants", type=Path, help="a directory of params JSON files, one per variant")

    regress_command = _command(commands, "regress", "replay a model's recent runs with today's code, and list every result that changed; exits 5 if any did", env_parent, parallel_tabled)
    regress_command.add_argument("model", help="a model's name in the trellis.models entry points, or its module path")
    regress_command.add_argument(
        "--snapshot-root", "--snapshots", dest="snapshot_root", default=None, help="the snapshot root to read, such as production's (default: TRELLIS_SNAPSHOT_ROOT, the environment's, or ./snapshots)"
    )
    regress_command.add_argument("--last", type=int, default=20, help="how many of the most recent runs (default: 20)")
    regress_command.add_argument("--label", type=_label, action="append", default=[], dest="labels", metavar="KEY=VALUE", help="only runs labelled so, e.g. purpose=production")
    regress_command.add_argument("--atol", type=float, default=0.0, metavar="X", help="absolute float/decimal tolerance (default: 0.0)")
    regress_command.add_argument("--rtol", type=float, default=0.0, metavar="X", help="relative float/decimal tolerance (default: 0.0)")
    regress_command.add_argument("--samples", type=int, metavar="N", help="at most N changes per run and table (default: every one)")
