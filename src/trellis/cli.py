"""The command line, for a scheduler, Docker, CI and agents; an analyst runs a model's `main.py` instead, which calls the
same code (`trellis.api`). Settings come from environment variables and `<repo_root>/.env` (auto-loaded when present;
`os.environ` always wins), or an explicit `--env-file`:

uv run trellis run income --fixture
uv run trellis run income --publish --params models/income/params/default.json --portfolios P1 P2 --as-of 2026-10-16
uv run trellis run income --param limits.cap=0.1 --data latest --patches whatif/
uv run trellis plan income --fixture
uv run trellis list
uv run trellis show latest
uv run trellis diff prev latest --atol 1e-6
uv run trellis replay RUN_ID --params models/income/params/wider.json
uv run trellis sweep RUN_ID models/income/params/sweep --out sweep.csv
uv run trellis regress income --last 30 --out changes.csv
"""

import argparse
import json
import logging
import os
import signal
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import cast

import pandas as pd
from fi_core import logs
from fi_core.data.layers import Layer, Patches, SnapshotLayer, first_date
from fi_core.diff import diff_frames
from fi_core.environments import FI_ENVIRONMENTS_ENV, Environment, load_env_file, repo_root
from fi_core.errors import ExitCode
from fi_core.storage import Root

import trellis
from trellis import engine, models, publish, research
from trellis.context import LOCAL_SNAPSHOTS, open_context, read_environment, snapshot_root
from trellis.contract import PORTFOLIO_ID
from trellis.models import LoadedModel
from trellis.publish import OutputStatus
from trellis.runs import GivenParams, Run, align_columns, open_snapshot, plan_run, plan_summary, replay_run, resolve_layers, resolve_snapshot, resolve_workers, run_model, today, with_overrides
from trellis.settings import Settings
from trellis.snapshots import read_info, read_results, read_statuses

log = logging.getLogger(__name__)

EXIT_CODES = """exit codes (fi_core.errors.ExitCode):
  0   every portfolio accepted and every output delivered or skipped
  1   unexpected, configuration, or worker error
  2   wrong usage
  3   not ready: a dataset was empty and may not be, or its check says its data has not landed
  4   unavailable: a source failed after its retries, or the load passed its deadline
  5   invalid data: rows failed validation, a dataset's check disagreed, or zero portfolios were accepted; for regress
      and diff, a result changed
  6   an output failed to render or to deliver
  7   the run finished and delivered accepted portfolios, and some portfolios were rejected
"""


@dataclass(frozen=True)
class _Runtime:
    environ: Mapping[str, str]
    relative_to: Path
    settings: Settings

    @property
    def environment(self) -> Environment | None:
        return read_environment(self.settings, relative_to=self.relative_to, environ=self.environ)

    def root(self, explicit: str | None, *, local: bool = True) -> Root:
        """Where this command saves or finds runs; `./snapshots` when nothing else is set, unless it delivers."""
        return snapshot_root(self.settings, self.environment, explicit=explicit, fallback=LOCAL_SNAPSHOTS if local else None, environ=self.environ)

    def snapshot(self, run: str, explicit: str | None, model: str | None = None) -> Root:
        """A run by the path or URL of its snapshot, by its id under the snapshot root, or `latest` or `prev`."""
        return resolve_snapshot(run, [self.root(explicit)], model=models.load(model) if model is not None else None)

    def layers(self, model: LoadedModel, entries: Sequence[str], explicit: str | None) -> list[Layer]:
        """Each `--data` entry as a layer: a folder, a saved run's path, a run's id under the snapshot root, or
        `latest`/`prev`."""
        return resolve_layers(model, entries, [self.root(explicit)], param_name="--data")


def _load_environ(env_file: str | None) -> tuple[dict[str, str], Path]:
    """Load `<repo_root>/.env` if present (or explicit `--env-file`, failing fast if missing) without mutating
    `os.environ`. `os.environ` always wins."""
    process_env = dict(os.environ)
    cwd = Path.cwd()
    merged, env_base = load_env_file(env_file, base_dir=cwd if env_file is not None else repo_root(cwd), environ=process_env, required=env_file is not None)
    had_selector = any((process_env.get(name) or "").strip() for name in (FI_ENVIRONMENTS_ENV, "TRELLIS_ENVIRONMENTS"))
    has_selector = any((merged.get(name) or "").strip() for name in (FI_ENVIRONMENTS_ENV, "TRELLIS_ENVIRONMENTS"))
    return merged, env_base if (not had_selector and has_selector) else cwd


def main(argv: Sequence[str] | None = None) -> int:
    """Exit 0 only when every portfolio was accepted, and with a code per kind of failure otherwise, as `EXIT_CODES`
    lists them, so any scheduler can wait on data that is not ready and alert on the rest. An error is logged once,
    with its root cause."""
    ns = _parser().parse_args(argv)
    command = str(ns.command)
    in_main = threading.current_thread() is threading.main_thread()
    previous_sigterm = signal.signal(signal.SIGTERM, _stopped) if in_main else None
    try:
        try:
            environ, relative_to = _load_environ(cast("str | None", ns.env_file))
        except Exception:
            engine.setup_logs()
            raise
        engine.setup_logs(environ=environ)
        runtime = _Runtime(environ, relative_to, Settings.from_environ(environ))
        with logs.timed(log, f"finished {command}") as fields:
            fields["exit_code"] = code = COMMANDS[command](ns, runtime)
    except (Exception, KeyboardInterrupt) as error:  # noqa: BLE001 -- every failure and stop ends with its exit code, logged once
        logs.failure(log, f"{command} failed", error)
        return ExitCode.of(error)
    finally:
        if in_main and previous_sigterm is not None:
            signal.signal(signal.SIGTERM, previous_sigterm)
    return code


def _stopped(signum: int, _frame: object) -> None:
    """A scheduler stops a run with SIGTERM, on a deadline or a cancellation: unwind as for Ctrl-C, so open
    transactions and worker processes are released, and it exits 1."""
    signal.signal(signum, signal.SIG_IGN)  # once: a second SIGTERM does not interrupt the unwinding
    msg = f"stopped by {signal.Signals(signum).name} before finishing"
    raise KeyboardInterrupt(msg)


def _run(ns: argparse.Namespace, runtime: _Runtime) -> int:
    """Dry-run by default: renders outputs into the snapshot and delivers nothing unless `--publish` is given, which
    is refused with `--fixture`, `--data` or `--patches`."""
    fixture, deliver, data, patches = bool(ns.fixture), bool(ns.publish), _strs(ns.data), _strs(ns.patches)
    if deliver and (fixture or data or patches):
        msg = "--publish cannot be combined with --fixture, --data, or --patches: a what-if renders its outputs and delivers none"
        raise ValueError(msg)
    model = models.load(str(ns.model))
    environment = runtime.environment
    if deliver and environment is not None and (missing := sorted({output.to for output in (model.outputs.declared() if model.outputs else {}).values()} - set(environment.destinations))):
        msg = f"{model.name}'s outputs go to destinations {missing}, which {environment.file} does not define: define each, as kind = 'noop' to deliver nothing there"
        raise LookupError(msg)
    explicit = cast("str | None", ns.snapshot_root)
    layers = runtime.layers(model, _with_fixture(model, data, fixture=fixture), explicit)
    given = _given(model, ns)  # before anything loads, so a misspelled --param fails at once
    with open_context(runtime.settings, relative_to=runtime.relative_to, environ=runtime.environ) as ctx:
        ran = run_model(
            ctx.loader,
            runtime.root(explicit, local=not deliver),
            model,
            given,
            as_of_date=cast("date | None", ns.as_of) or first_date(layers) or today(runtime.settings.timezone),
            portfolio_ids=_portfolios(ns),
            layers=layers,
            patches=_patches(patches),
            workers=resolve_workers(cast("int | None", ns.workers), runtime.settings.workers),
            labels=dict(cast("list[tuple[str, str]]", ns.labels)),
            environment=runtime.settings.environment,
        )
        delivered: dict[str, OutputStatus] = {}
        if deliver and any(status.file is not None for status in ran.outputs.values()):
            delivered = publish.deliver(runtime.root(explicit, local=False) / str(ran.run_id), ctx.environment, environ=runtime.environ)
    code = _report(ran, delivered)
    if ran.outputs and not deliver:
        why = "a what-if, a run with patches or on a saved run's data" if patches or any(isinstance(layer, SnapshotLayer) for layer in layers) else "a dry run (pass --publish to deliver)"
        sys.stdout.write(f"{why}: outputs rendered, not delivered\n")
    return code


def _report(ran: Run, delivered: Mapping[str, OutputStatus] | None = None) -> int:
    """Print the run's summary and its outputs' states; exit 6 if an output failed, 5 if zero portfolios were
    accepted, 7 if some portfolios were rejected, and 0 when every portfolio was accepted."""
    statuses = {**ran.outputs, **(delivered or {})}
    sys.stdout.write(ran.summary())
    sys.stdout.writelines(f"output {name}: {status.state}{f' ({status.error})' if status.error is not None else ''}\n" for name, status in statuses.items())
    if publish.failed(statuses):
        return ExitCode.PARTIAL_PUBLISH
    if ran.outcomes and not any(outcome.accepted for outcome in ran.outcomes):
        return ExitCode.INVALID_DATA
    return ExitCode.OK if ran.ok else ExitCode.PARTIAL_REJECTED


def _replay(ns: argparse.Namespace, runtime: _Runtime) -> int:
    """Reads saved and explicitly supplied inputs and writes a new snapshot."""
    explicit = cast("str | None", ns.snapshot_root)
    saved = open_snapshot(runtime.snapshot(str(ns.run), explicit))
    params = cast("Path | None", ns.params)
    if overrides := dict(cast("list[tuple[str, str]]", ns.param)):
        params = with_overrides(saved.model, params if params is not None else saved.params, overrides)
    ran = replay_run(
        saved,
        runtime.root(explicit),
        deadline_s=runtime.settings.load_deadline_s,
        params=params,
        layers=runtime.layers(saved.model, _strs(ns.data), explicit),
        patches=_patches(_strs(ns.patches)),
        workers=resolve_workers(cast("int | None", ns.workers), runtime.settings.workers),
        labels=dict(cast("list[tuple[str, str]]", ns.labels)),
        environment=runtime.settings.environment,
    )
    return _report(ran)


def _plan(ns: argparse.Namespace, runtime: _Runtime) -> int:
    """Loads the model's data, saving nothing, runs `prepare_run` and prints its plan, preparing and solving nothing."""
    model = models.load(str(ns.model))
    layers = runtime.layers(model, _with_fixture(model, _strs(ns.data), fixture=bool(ns.fixture)), cast("str | None", ns.snapshot_root))
    with open_context(runtime.settings, relative_to=runtime.relative_to, environ=runtime.environ) as ctx:
        planned = plan_run(
            ctx.loader,
            model,
            _given(model, ns),
            as_of_date=cast("date | None", ns.as_of) or first_date(layers) or today(runtime.settings.timezone),
            portfolio_ids=_portfolios(ns),
            layers=layers,
            patches=_patches(_strs(ns.patches)),
        )
    shown = plan_summary(planned.plan) or "plan: each portfolio alone, at once, with solve\n"
    sys.stdout.write(shown + "".join(f"{outcome.portfolio_id}: not ready: {reason}\n" for outcome in planned.failed for reason in outcome.reasons))
    return ExitCode.OK


def _show(ns: argparse.Namespace, runtime: _Runtime) -> int:
    """A saved run in brief: what it was asked, how each portfolio and output ended, and its tables' sizes."""
    snapshot = runtime.snapshot(str(ns.run), cast("str | None", ns.snapshot_root), cast("str | None", ns.model))
    info = read_info(snapshot)
    statuses = read_statuses(snapshot)
    saved = read_results(snapshot) if info.state == "solved" else None
    counts = {} if saved is None else {str(status): int(count) for status, count in saved.portfolios["status"].value_counts().sort_index().items()}
    rejected: dict[str, list[str]] = {}
    for row in saved.reasons.itertuples() if saved is not None else ():
        rejected.setdefault(str(row.portfolio_id), []).append(str(row.reason))
    tables = {} if saved is None else {name: len(frame) for name, frame in saved.tables.tables.items()}
    shown: dict[str, object] = {
        "run_id": info.run_id,
        "model": info.model.name,
        "as_of_date": info.as_of_date.isoformat(),
        "state": info.state,
        "kind": info.kind,
        "location": snapshot.location,
        "started_at": info.started_at.isoformat(),
        "finished_at": info.finished_at.isoformat() if info.finished_at else None,
        "replay_of": info.replay.of if info.replay else None,
        "labels": dict(info.labels),
        "environment": info.environment,
        "portfolios": counts,
        "rejected": rejected,
        "tables": tables,
        "outputs": {name: {"state": status.state, "destination": status.destination, "error": status.error} for name, status in statuses.items()},
    }
    if ns.json:
        sys.stdout.write(json.dumps(shown, indent=2) + "\n")
        return ExitCode.OK
    lines = [f"{key}: {value}" for key, value in shown.items() if not isinstance(value, dict) and value is not None]
    lines.append(f"portfolios: {', '.join(f'{count} {status}' for status, count in counts.items()) or 'none solved'}")
    lines += [f"  {portfolio}: {reason}" for portfolio, reasons in rejected.items() for reason in reasons]
    lines += [f"table {name}: {rows} rows" for name, rows in tables.items()]
    lines += [f"output {name}: {status.state} to {status.destination}{f' ({status.error})' if status.error is not None else ''}" for name, status in statuses.items()]
    sys.stdout.write("\n".join(lines) + "\n")
    return ExitCode.OK


def _diff(ns: argparse.Namespace, runtime: _Runtime) -> int:
    """How run B's results differ from run A's, table by table, matched by each table's key (from Parquet `fi.key`
    metadata, or a multiset comparison when keyless); exits 5 if any differ."""
    explicit, model = cast("str | None", ns.snapshot_root), cast("str | None", ns.model)
    before, after = runtime.snapshot(str(ns.before), explicit, model), runtime.snapshot(str(ns.after), explicit, model)
    for label, folder in (("before", before), ("after", after)):
        if (info := read_info(folder)).state != "solved":
            msg = f"{label} run {info.run_id} has state {info.state!r} and did not solve, so it has no results to diff"
            raise ValueError(msg)
    was, now = read_results(before), read_results(after)
    atol, rtol = float(ns.atol), float(ns.rtol)
    compared: dict[str, tuple[pd.DataFrame, pd.DataFrame, tuple[str, ...]]] = {
        "portfolios": (was.portfolios[[PORTFOLIO_ID, "status"]], now.portfolios[[PORTFOLIO_ID, "status"]], (PORTFOLIO_ID,)),
        "metrics": (was.metrics, now.metrics, (PORTFOLIO_ID, "metric")),
        "reasons": (was.reasons, now.reasons, ()),
    }
    previous, current = was.tables.tables, now.tables.tables
    for name in sorted(set(previous) | set(current)):
        if (pair := research.pair_frames(previous.get(name), current.get(name))) is None:
            continue
        found = research.saved_table_key(after, name) or research.saved_table_key(before, name) or ()
        key = research.comparable_key(name, found, *pair, atol=atol, rtol=rtol)
        compared[f"results/{name}" if name in compared or name == "group_metrics" else name] = (*align_columns(*pair), key)
    if (groups := research.pair_frames(was.group_metrics, now.group_metrics)) is not None:
        compared["group_metrics"] = (*groups, ("group_id", "metric"))
    changed = False
    for name, (old, new, key) in compared.items():
        diff = diff_frames(old, new, key=list(key), atol=atol, rtol=rtol) if key else diff_frames(old, new, key=[])
        changed |= not diff.same
        sys.stdout.write(f"{name}: {diff.summary(sample=int(ns.samples))}\n")
    return ExitCode.INVALID_DATA if changed else ExitCode.OK


def _list(_ns: argparse.Namespace, _runtime: _Runtime) -> int:
    sys.stdout.writelines(f"{name}  {module}\n" for name, module in sorted(models.installed().items()))
    return ExitCode.OK


def _sweep(ns: argparse.Namespace, runtime: _Runtime) -> int:
    """Reads a snapshot alone, and writes only the table."""
    folder = cast("Path", ns.variants)
    if not (variants := sorted(folder.glob("*.json"))):
        msg = f"{folder} has no params files (*.json) to sweep"
        raise FileNotFoundError(msg)
    snapshot = runtime.snapshot(str(ns.run), cast("str | None", ns.snapshot_root))
    _write(research.sweep(open_snapshot(snapshot), variants, workers=resolve_workers(cast("int | None", ns.workers), 1)), cast("Path | None", ns.out))
    return ExitCode.OK


def _regress(ns: argparse.Namespace, runtime: _Runtime) -> int:
    """Exits 5 if a result changed, as a check of data that differs from what was saved; a crash exits 1."""
    changes = research.regress(
        models.load(str(ns.model)),
        runtime.root(cast("str | None", ns.snapshot_root)),
        last=int(ns.last),
        labels=dict(cast("list[tuple[str, str]]", ns.labels)),
        workers=resolve_workers(cast("int | None", ns.workers), 1),
        atol=float(ns.atol),
        rtol=float(ns.rtol),
        samples=cast("int | None", ns.samples),
    )
    _write(changes, cast("Path | None", ns.out))
    return ExitCode.INVALID_DATA if len(changes) else ExitCode.OK


COMMANDS = {"run": _run, "replay": _replay, "plan": _plan, "show": _show, "diff": _diff, "list": _list, "sweep": _sweep, "regress": _regress}


def _write(table: pd.DataFrame, out: Path | None) -> None:
    """A table as CSV on stdout, or to `out` as Parquet or CSV by its suffix."""
    if out is None:
        sys.stdout.write(table.to_csv(index=False))
    elif out.suffix == ".parquet":
        table.to_parquet(out, index=False)
    else:
        table.to_csv(out, index=False)


def _strs(value: object) -> list[str]:
    return [str(item) for item in cast("Sequence[object]", value or ())]


def _portfolios(ns: argparse.Namespace) -> list[str] | None:
    return None if ns.portfolios is None else _strs(ns.portfolios)


def _with_fixture(model: LoadedModel, data: Sequence[str], *, fixture: bool) -> list[str]:
    """`--data`, after the model's fixture with `--fixture`."""
    return [str(model.directory / "tests" / "fixture"), *data] if fixture else list(data)


def _given(model: LoadedModel, ns: argparse.Namespace) -> GivenParams:
    """`--params`, else the model's `params/default.json`, with each `--param` set."""
    params = cast("Path | None", ns.params)
    return with_overrides(model, params if params is not None else model.directory / "params" / "default.json", dict(cast("list[tuple[str, str]]", ns.param)))


def _patches(entries: Sequence[str]) -> Patches | None:
    return Patches([Root.at(entry) for entry in entries]) if entries else None


def _pair(what: str) -> Callable[[str], tuple[str, str]]:
    def parse(text: str) -> tuple[str, str]:
        key, equals, value = text.partition("=")
        if not (key and equals):
            msg = f"expected {what}, got {text!r}"
            raise argparse.ArgumentTypeError(msg)
        return key, value

    return parse


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="trellis", description=__doc__, epilog=EXIT_CODES, formatter_class=argparse.RawDescriptionHelpFormatter, fromfile_prefix_chars="@")
    parser.add_argument("--version", action="version", version=f"%(prog)s {trellis.__version__}")
    parser.add_argument("--env-file", default=None, metavar="PATH", help="load variables from PATH (default: <repo_root>/.env if present; process env always wins)")
    commands = parser.add_subparsers(dest="command", required=True)

    run_id = "a run id under the snapshot root, latest, prev, or a snapshot's path or URL"
    rooted = argparse.ArgumentParser(add_help=False)
    rooted.add_argument("--snapshot-root", "--snapshots", dest="snapshot_root", metavar="ROOT", help="snapshot root path or URL (default: TRELLIS_SNAPSHOT_ROOT, the environment's, or ./snapshots)")
    solving = argparse.ArgumentParser(add_help=False)
    solving.add_argument("--label", type=_pair("KEY=VALUE"), action="append", default=[], dest="labels", metavar="KEY=VALUE", help="recorded in the run's run.json; repeat for more")
    solving.add_argument("--workers", type=int, help="worker processes >= 1 (default: TRELLIS_WORKERS, or 1)")
    layered = argparse.ArgumentParser(add_help=False)
    layered.add_argument("--data", action="append", metavar="ENTRY", help="a folder of NAME.parquet or NAME.csv files, a saved run's path, a run id, latest or prev; repeat for more")
    layered.add_argument("--patches", action="append", metavar="FOLDER", help="a folder of files that change rows by key as each dataset lands; repeat for more")
    layered.add_argument("--param", type=_pair("PATH=VALUE"), action="append", default=[], metavar="PATH=VALUE", help="set one param, by field or a nested group's path, as limits.cap=0.1")
    modelled = argparse.ArgumentParser(add_help=False)
    modelled.add_argument("model", help="a model's name in the trellis.models entry points, or its module path")
    modelled.add_argument("--fixture", action="store_true", help="run on the model's tests/fixture")
    modelled.add_argument("--params", type=Path, help="the params JSON file (default: the model's params/default.json)")
    modelled.add_argument("--portfolios", nargs="+", help="portfolio ids, or @file with one per line (default: every portfolio the model lists)")
    modelled.add_argument("--as-of", type=date.fromisoformat, help="the as-of date (default: the first --data entry's, or today in TRELLIS_TIMEZONE)")
    tolerant = argparse.ArgumentParser(add_help=False)
    tolerant.add_argument("--atol", type=float, default=0.0, metavar="X", help="absolute float/decimal tolerance (default: 0.0)")
    tolerant.add_argument("--rtol", type=float, default=0.0, metavar="X", help="relative float/decimal tolerance (default: 0.0)")
    tabled = argparse.ArgumentParser(add_help=False)
    tabled.add_argument("--out", type=Path, help="write the table to this .csv or .parquet file (default: CSV on stdout)")
    tabled.add_argument("--workers", type=int, help="worker processes >= 1 (default: 1)")

    run = commands.add_parser("run", parents=[rooted, solving, layered, modelled], help="solve portfolios with a model and save the snapshot (dry-run by default)")
    run.add_argument("--publish", action="store_true", help="deliver outputs to the destinations the environment defines (refused with --fixture, --data or --patches)")
    replay = commands.add_parser("replay", parents=[rooted, solving, layered], help="solve a saved run with today's code and optional params")
    replay.add_argument("run", help=run_id)
    replay.add_argument("--params", type=Path, help="a params JSON file (default: the params the run used)")
    commands.add_parser("plan", parents=[rooted, layered, modelled], help="load a model's data, saving nothing, and print its plan, solving nothing")
    show = commands.add_parser("show", parents=[rooted], help="print a saved run in brief")
    show.add_argument("run", help=run_id)
    show.add_argument("--model", help="for latest and prev, only this model's runs")
    show.add_argument("--json", action="store_true", help="as JSON")
    diff = commands.add_parser("diff", parents=[rooted, tolerant], help="compare two saved runs' results, table by table; exits 5 if they differ")
    diff.add_argument("before", help=run_id)
    diff.add_argument("after", help="the same, for the run to compare with it")
    diff.add_argument("--model", help="for latest and prev, only this model's runs")
    diff.add_argument("--samples", type=int, default=5, metavar="N", help="differences to print per table (default: 5)")
    commands.add_parser("list", help="list installed models in the trellis.models entry points")
    sweep = commands.add_parser("sweep", parents=[rooted, tabled], help="solve a saved run once per params file in a directory, into one comparison table")
    sweep.add_argument("run", help=run_id)
    sweep.add_argument("variants", type=Path, help="a directory of params JSON files, one per variant")
    regress = commands.add_parser("regress", parents=[rooted, tolerant, tabled], help="replay a model's recent runs with today's code, and list every result that changed; exits 5 if any did")
    regress.add_argument("model", help="a model's name in the trellis.models entry points, or its module path")
    regress.add_argument("--last", type=int, default=20, help="how many of the most recent runs (default: 20)")
    regress.add_argument("--label", type=_pair("KEY=VALUE"), action="append", default=[], dest="labels", metavar="KEY=VALUE", help="only runs labelled so, e.g. purpose=production")
    regress.add_argument("--samples", type=int, metavar="N", help="at most N changes per run and table (default: every one)")
    return parser
