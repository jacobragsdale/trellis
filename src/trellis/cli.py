"""The command line, for Airflow, Docker, CI and agents; an analyst runs a model's `main.py` instead, which calls the
same code (`trellis.api`). Settings come from `TRELLIS_*` environment variables; choose the settings file explicitly:

uv run --env-file .env trellis run income --params models/income/params/default.json
uv run --env-file .env trellis run income --params models/income/params/default.json --portfolios P1 P2 --as-of 2026-10-16
uv run --env-file .env trellis run income --params models/income/params/default.json --data models/income/tests/fixture
uv run --env-file .env trellis run income --params models/income/params/default.json --data latest --patches whatif/
uv run --env-file .env trellis load income --portfolios P1 P2
uv run --env-file .env trellis runs income
uv run --env-file .env trellis publish RUN_ID --again orders
uv run --env-file .env trellis replay RUN_ID --params models/income/params/wider.json
uv run --env-file .env trellis plan income --params models/income/params/default.json --data latest
uv run --env-file .env trellis sweep RUN_ID models/income/params/sweep --out sweep.csv
uv run --env-file .env trellis regress income --snapshots //share/trellis/snapshots --label purpose=production
uv run trellis describe income
uvx --index INDEX_URL trellis new repo sma-optimizer income --index INDEX_URL
uv run trellis new model ladder
uv run trellis new repo sma-optimizer income --index INDEX_URL --template https://git.contoso.com/quant/fixed-income-starter.git
uv run trellis sync
uv run trellis docs tutorial
"""

import argparse
import json
import logging
import os
import signal
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import date
from pathlib import Path

import pandas as pd
from fi_job_contract.exit_codes import EXIT_CODE_TO_OUTCOME, EXIT_ERROR, EXIT_INVALID_DATA, EXIT_OK, EXIT_PARTIAL_PUBLISH, EXIT_PARTIAL_REJECTED, Outcome, SideEffects
from fi_job_contract.status import TerminationStatus, write_status

from trellis import logs, manifest, models, new, publish, research, sync
from trellis.context import open_context, read_environment
from trellis.data.layers import FolderLayer, Layer, Patches, SnapshotLayer, first_date, is_snapshot
from trellis.errors import LoadError
from trellis.models import LoadedModel
from trellis.publish import OutputStatus
from trellis.runs import Run, latest, load_run, open_snapshot, plan_run, plan_summary, replay_run, run_model, saved_runs, today
from trellis.settings import Settings
from trellis.storage import Root

log = logging.getLogger(__name__)


EXIT_CODES = """exit codes (unified fi-job-contract):
  0   every portfolio accepted and every output delivered or skipped
  1   unexpected, configuration, or worker error
  2   wrong usage
  3   not ready: a dataset was empty and may not be, or its check says its data has not landed
  4   unavailable: a source failed after its retries, or the load passed its deadline
  5   invalid data: rows failed validation, a dataset's check disagreed, or zero portfolios were accepted
  6   an output failed to render or to deliver
  7   the run finished and delivered accepted portfolios, and some portfolios were rejected
"""


def main(argv: Sequence[str] | None = None) -> int:
    """Exit 0 only when every portfolio was accepted, and with a unified code per kind of failure otherwise, as
    `EXIT_CODES` lists them, so any scheduler can wait on data that is not ready and alert on the rest. An error is
    logged once, with its root cause."""
    args = _parser().parse_args(argv)
    handler: Callable[[argparse.Namespace], int] = args.handler  # each command's, set by `_command`
    signal.signal(signal.SIGTERM, _stopped)
    job_name = str(getattr(args, "model", None) or getattr(args, "run", None) or args.command)
    partition = args.as_of.isoformat() if isinstance(getattr(args, "as_of", None), date) else None
    try:
        logs.setup()
        if args.command == "docs":  # prints a page, often into a pipe: no record of it
            return handler(args)
        with logs.timed(log, f"finished {args.command}") as fields:
            fields["exit_code"] = code = handler(args)
    except LoadError as error:
        log.exception("%s failed: %s", args.command, type(error).__name__, extra={"cli": logs.brief(vars(args)), "exit_code": error.exit_code})
        _emit_error_status(job_name, exit_code=error.exit_code, partition=partition, summary=f"{type(error).__name__}: {error}")
        return error.exit_code
    except Exception as error:
        log.exception("%s failed", args.command, extra={"cli": logs.brief(vars(args)), "exit_code": EXIT_ERROR})
        _emit_error_status(job_name, exit_code=EXIT_ERROR, partition=partition, summary=f"{type(error).__name__}: {error}")
        return EXIT_ERROR
    return code


def _stopped(signum: int, _frame: object) -> None:
    """A scheduler stops a run with SIGTERM, on a deadline or a cancellation: log it, then die by it as usual."""
    log.error("stopped by %s before finishing", signal.Signals(signum).name)
    signal.signal(signum, signal.SIG_DFL)
    os.kill(os.getpid(), signum)


def _run(args: argparse.Namespace) -> int:
    """The one command that delivers outputs, to the destinations its environment defines, after it renders them; a
    what-if, a run with patches or on a saved run's data (`--data RUN_ID` or `--data latest`), renders them and delivers
    none, so `trellis publish` must send it on purpose."""
    settings, model = Settings(), models.load(args.model)
    layers, patches = _layers(model, args.data, settings), _patches(args.patches)
    as_of_date = args.as_of or first_date(layers) or today(settings.timezone)
    partition = as_of_date.isoformat()
    write_status(TerminationStatus(framework="trellis", job=model.name, partition=partition, phase="started", side_effects="none"))
    with open_context(settings) as ctx:
        ran = run_model(
            ctx.loader,
            settings.snapshots(),
            model,
            args.params,
            as_of_date=as_of_date,
            portfolio_ids=args.portfolios,
            layers=layers,
            patches=patches,
            workers=args.workers or settings.workers,
            labels=dict(args.labels),
            environment=settings.environment,
        )
        write_status(TerminationStatus(framework="trellis", job=model.name, run_id=ran.run_id, partition=partition, phase="loaded", side_effects="none"))
        what_if = bool(ran.info and ran.info.patches) or any(isinstance(layer, SnapshotLayer) for layer in layers)
        delivered: dict[str, OutputStatus] = {}
        if ran.outputs and not what_if:
            write_status(TerminationStatus(framework="trellis", job=model.name, run_id=ran.run_id, partition=partition, phase="publishing", side_effects="unknown"))
            delivered = publish.deliver(settings.snapshots() / str(ran.run_id), ctx.environment)
    code = _report(ran, delivered)
    _emit_run_done(model.name, ran, delivered, code=code, partition=partition)
    if what_if and ran.outputs:
        sys.stdout.write(f"a run with patches or on a saved run's data is a what-if: its outputs are rendered, not delivered; trellis publish {ran.run_id} delivers them\n")
    return code


def _replay(args: argparse.Namespace) -> int:
    """Reads the snapshot, and a source only for a dataset the saved run lacks, and writes a snapshot."""
    settings = Settings()
    snapshot = _snapshot(args.run, settings)
    model = open_snapshot(snapshot).model
    with open_context(settings) as ctx:
        ran = replay_run(
            snapshot,
            settings.snapshots(),
            ctx.loader,
            params=args.params,
            layers=_layers(model, args.data, settings),
            patches=_patches(args.patches),
            workers=args.workers or settings.workers,
            labels=dict(args.labels),
            environment=settings.environment,
        )
    return _report(ran)


def _plan(args: argparse.Namespace) -> int:
    """Loads the model's data, saving nothing, prepares its portfolios and prints its plan, deciding nothing."""
    settings, model = Settings(), models.load(args.model)
    layers = _layers(model, args.data, settings)
    params = args.params or model.directory / "params" / "default.json"
    with open_context(settings) as ctx:
        planned = plan_run(
            ctx.loader,
            model,
            params,
            as_of_date=args.as_of or first_date(layers) or today(settings.timezone),
            portfolio_ids=args.portfolios,
            layers=layers,
            patches=_patches(args.patches),
            workers=args.workers or settings.workers,
        )
    shown = plan_summary(planned.plan) or "plan: each ready portfolio alone, at once, with decide\n"
    rejected = "".join(f"{outcome.portfolio_id}: not ready: {reason}\n" for outcome in planned.failed for reason in outcome.reasons)
    sys.stdout.write(shown + rejected)
    return 0


def _load(args: argparse.Namespace) -> int:
    """Loads and saves the inputs, as a run that has not decided, and decides nothing."""
    settings, model = Settings(), models.load(args.model)
    layers = _layers(model, args.data, settings)
    with open_context(settings) as ctx:
        info = load_run(
            ctx.loader,
            settings.snapshots(),
            model,
            as_of_date=args.as_of or first_date(layers) or today(settings.timezone),
            portfolio_ids=args.portfolios,
            layers=layers,
            patches=_patches(args.patches),
            params=args.params,
            labels=dict(args.labels),
            environment=settings.environment,
        )
    datasets = pd.DataFrame([{"dataset": name, **read.model_dump(include={"layer", "source", "rows", "dropped", "seconds", "retries"})} for name, read in (info.datasets or {}).items()])
    sys.stdout.write(f"run {info.run_id}\n{datasets.to_string(index=False)}\n")
    return 0


def _runs(args: argparse.Namespace) -> int:
    """Lists the runs that decided under the snapshot root, newest first."""
    model = models.load(args.model) if args.model else None
    found = saved_runs(Root.at(args.snapshots) if args.snapshots else Settings().snapshots(), model)
    rows = [
        {
            "run_id": info.run_id,
            "model": info.model.name,
            "as_of_date": info.as_of_date,
            "portfolios": len(info.portfolios),
            "started_at": info.started_at,
            "replay_of": info.replay.of if info.replay else None,
            "labels": ",".join(f"{key}={value}" for key, value in info.labels.items()),
        }
        for _, info in found[: args.last]
    ]
    _write(pd.DataFrame(rows, columns=pd.Index(["run_id", "model", "as_of_date", "portfolios", "started_at", "replay_of", "labels"])), args.out)
    return 0


def _sweep(args: argparse.Namespace) -> int:
    """Reads a snapshot alone, and writes only the table."""
    if not (variants := sorted(args.variants.glob("*.json"))):
        msg = f"{args.variants} has no params files (*.json) to sweep"
        raise FileNotFoundError(msg)
    _write(research.sweep(open_snapshot(_snapshot(args.run, Settings())), variants, workers=args.workers or 1), args.out)
    return 0


def _regress(args: argparse.Namespace) -> int:
    snapshots = Root.at(args.snapshots) if args.snapshots else Settings().snapshots()
    changes = research.regress(models.load(args.model), snapshots, last=args.last, labels=dict(args.labels), workers=args.workers or 1, tolerance=args.tolerance)
    _write(changes, args.out)
    return 1 if len(changes) else 0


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


def _sync(_args: argparse.Namespace) -> int:
    for path in sync.sync(Path.cwd()):
        sys.stdout.write(f"wrote {path}\n")
    return 0


DOCS = Path(__file__).parent / "docs"


def _docs(args: argparse.Namespace) -> int:
    """A page of trellis's docs, or the list of them: the same text whichever repo installs this trellis."""
    pages = {path.relative_to(DOCS).with_suffix("").as_posix(): path for path in sorted(DOCS.rglob("*.md"))}
    sys.stdout.reconfigure(encoding="utf-8")  # ty: ignore[unresolved-attribute] -- a TextIOWrapper's; a redirected Windows console is cp1252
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
    """Print the run's summary and its outputs' states; exit 6 if an output failed, 5 if zero portfolios were accepted,
    7 if some portfolios were rejected, and 0 when every portfolio was accepted."""
    sys.stdout.write(ran.summary())
    statuses = {**ran.outputs, **(delivered or {})}
    sys.stdout.write(_states(ran.outputs, statuses))
    if publish.failed(statuses):
        return EXIT_PARTIAL_PUBLISH
    if ran.outcomes and not any(outcome.accepted for outcome in ran.outcomes):
        return EXIT_INVALID_DATA
    return EXIT_OK if ran.ok else EXIT_PARTIAL_REJECTED


def _emit_error_status(job: str, *, exit_code: int, partition: str | None, summary: str) -> None:
    outcome: Outcome = EXIT_CODE_TO_OUTCOME.get(exit_code, "error")
    write_status(TerminationStatus(framework="trellis", job=job, partition=partition, phase="done", outcome=outcome, exit_code=exit_code, side_effects="none", summary=summary))


def _emit_run_done(model_name: str, ran: Run, delivered: Mapping[str, OutputStatus], *, code: int, partition: str) -> None:
    statuses = {**ran.outputs, **delivered}
    any_delivered = any(st.state in {"delivered", "delivering"} for st in statuses.values())
    side_effects: SideEffects
    if code == EXIT_PARTIAL_PUBLISH:
        side_effects = "partial" if any_delivered else "none"
    elif any_delivered or code in {EXIT_OK, EXIT_PARTIAL_REJECTED}:
        side_effects = "committed"
    else:
        side_effects = "none"
    outcome: Outcome = EXIT_CODE_TO_OUTCOME.get(code, "error")
    accepted = sum(1 for item in ran.outcomes if item.accepted)
    rejected = len(ran.outcomes) - accepted
    summary = f"{accepted}/{len(ran.outcomes)} portfolios accepted"
    if rejected:
        summary += f" ({rejected} rejected)"
    if failed_out := publish.failed(statuses):
        summary += f"; failed outputs: {', '.join(failed_out)}"
    recover_cmd = f"trellis publish {ran.run_id}" if code == EXIT_PARTIAL_PUBLISH and ran.run_id is not None else None
    write_status(
        TerminationStatus(
            framework="trellis",
            job=model_name,
            run_id=ran.run_id,
            partition=partition,
            phase="done",
            outcome=outcome,
            exit_code=code,
            side_effects=side_effects,
            summary=summary,
            recover_cmd=recover_cmd,
        )
    )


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
    """Delivers a saved run's outputs that have not been, and those `--again` names; never sends one twice otherwise."""
    settings = Settings()
    environment = read_environment(settings)
    snapshot = _snapshot(args.run, settings)
    before = publish.read_statuses(snapshot)
    if unknown := sorted((set(args.only or ()) | set(args.again or ())) - set(before)):
        sys.stderr.write(f"trellis publish: the run has no outputs {unknown}: it has {sorted(before) or 'none'}\n")
        return 2
    statuses = publish.deliver(snapshot, environment, only=set(args.only) if args.only else None, again=set(args.again or ()))
    sys.stdout.write(_states(before, statuses))
    return 6 if publish.failed(statuses) else 0


def _snapshot(run: str, settings: Settings) -> Root:
    """A run by the path or URL of its snapshot, by its id under `TRELLIS_SNAPSHOT_ROOT`, or `latest`, the newest that
    decided, replays and what-ifs aside."""
    if "/" in run or "\\" in run:
        return Root.at(run)
    if run == "latest":
        found = next(((folder, info) for folder, info in saved_runs(settings.snapshots()) if info.original), None)
        if found is None:
            msg = f"no run has decided under {settings.snapshots().location}"
            raise LookupError(msg)
        return found[0]
    return settings.snapshots() / run


def _layers(model: LoadedModel, entries: Sequence[str] | None, settings: Settings) -> list[Layer]:
    """Each `--data` entry as a layer: a folder, a saved run's path, a run's id under `TRELLIS_SNAPSHOT_ROOT`, or
    `latest`, the model's newest run that decided."""
    layers: list[Layer] = []
    for entry in entries or []:
        if entry == "latest":
            layers.append(SnapshotLayer(latest([settings.snapshots()], model)))
            continue
        root = Root.at(entry)
        if root.exists():
            layers.append(SnapshotLayer(root) if is_snapshot(root) else FolderLayer(root))
        elif settings.snapshot_root and is_snapshot(found := settings.snapshots() / entry):
            layers.append(SnapshotLayer(found))
        else:
            msg = f"--data {entry} is neither a folder, a saved run nor a run's id under TRELLIS_SNAPSHOT_ROOT"
            raise FileNotFoundError(msg)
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
        "--data", action="append", metavar="ENTRY", help="a folder of NAME.parquet or NAME.csv files, a saved run's path, a run id, or latest; the first that has a dataset answers it; repeat for more"
    )
    layered.add_argument("--patches", action="append", metavar="FOLDER", help="a folder of files that change rows by key as each dataset lands; repeat for more")
    dated = argparse.ArgumentParser(add_help=False)
    dated.add_argument("--as-of", type=date.fromisoformat, help="the as-of date (default: the first --data entry's, a fixture.json or a saved run's, or today in TRELLIS_TIMEZONE)")

    run_command = _command(commands, "run", _run, "decide portfolios with a model, and save the run's snapshot", deciding, dated, layered)
    run_command.add_argument("model", help="a model's name in the trellis.models entry points, or its module path")
    run_command.add_argument("--params", type=Path, required=True, help="the params JSON file")
    run_command.add_argument("--portfolios", nargs="+", help="portfolio ids, or @file with one per line (default: every portfolio the model lists)")

    _replay_command(commands, deciding, layered)

    _plan_command(commands, dated, layered)

    load_command = _command(commands, "load", _load, "load a model's data and save it as a run that has not decided, to check the data or replay it later", dated, layered)
    load_command.add_argument("model", help="a model's name in the trellis.models entry points, or its module path")
    load_command.add_argument("--portfolios", nargs="+", help="portfolio ids, or @file with one per line (default: every portfolio the model lists)")
    load_command.add_argument("--params", type=Path, help="a params JSON file to record, for a later replay (default: none)")
    load_command.add_argument("--label", type=_label, action="append", default=[], dest="labels", metavar="KEY=VALUE", help="recorded in the run's run.json; repeat for more")

    publish_command = _command(commands, "publish", _publish, "deliver a saved run's outputs that have not been delivered, to the destinations the environment defines")
    publish_command.add_argument("run", help="a run id under TRELLIS_SNAPSHOT_ROOT, latest, or a snapshot's path or URL")
    publish_command.add_argument("--only", nargs="+", metavar="NAME", help="only these outputs")
    publish_command.add_argument("--again", nargs="+", metavar="NAME", help="these outputs too, though delivered or skipped before")

    _research_commands(commands, tabled)

    describe_command = _command(commands, "describe", _describe, "print a model's params schema, datasets, result tables and metrics as JSON")
    describe_command.add_argument("model", help="a model's name in the trellis.models entry points, or its module path")
    _manifest_command(commands)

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
    docs_command = _command(commands, "docs", _docs, "print a page of trellis's docs, or list them")
    docs_command.add_argument("page", nargs="?", help="such as tutorial, how-to/add-a-dataset, reference or explanation (default: list the pages)")
    _command(commands, "sync", _sync, "write trellis's contract into AGENTS.md and copy its skills, for the installed trellis")
    return parser


def _replay_command(commands: argparse._SubParsersAction[argparse.ArgumentParser], *parents: argparse.ArgumentParser) -> None:
    replay_command = _command(commands, "replay", _replay, "decide a saved run again, whole, with today's code, and other params if given; reads a source only for a dataset the run lacks", *parents)
    replay_command.add_argument("run", help="a run id under TRELLIS_SNAPSHOT_ROOT, latest, or a snapshot's path or URL")
    replay_command.add_argument("--params", type=Path, help="a params JSON file (default: the params the run used)")


def _plan_command(commands: argparse._SubParsersAction[argparse.ArgumentParser], *parents: argparse.ArgumentParser) -> None:
    plan_command = _command(commands, "plan", _plan, "load a model's data, saving nothing, prepare its portfolios and print its plan, deciding nothing", *parents)
    plan_command.add_argument("model", help="a model's name in the trellis.models entry points, or its module path")
    plan_command.add_argument("--params", type=Path, help="the params JSON file (default: the model's params/default.json)")
    plan_command.add_argument("--portfolios", nargs="+", help="portfolio ids, or @file with one per line (default: every portfolio the model lists)")
    plan_command.add_argument("--workers", type=int, help="worker processes that prepare the portfolios (default: TRELLIS_WORKERS, or 1)")


def _manifest_command(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    manifest_command = _command(commands, "manifest", _manifest, "emit flat orchestrator-agnostic manifest.json (schema v2)")
    manifest_command.add_argument("models", nargs="*", help="models to include (entry point names or module paths); omit for all installed models")
    manifest_command.add_argument("--environments", help="environments.toml path or package:file.toml for static ${VAR} extraction")
    manifest_command.add_argument("--environment", help="environment section in environments.toml, such as prod")
    manifest_command.add_argument("--image", help="container image digest to record in each job entry")
    manifest_command.add_argument("--repo", help="repository name to record at the top level")
    manifest_command.add_argument("--output", type=Path, help="write manifest.json atomically to this path instead of stdout")


def _research_commands(commands: argparse._SubParsersAction[argparse.ArgumentParser], tabled: argparse.ArgumentParser) -> None:
    """The commands that read saved runs: `runs`, `sweep` and `regress`."""
    runs_command = _command(commands, "runs", _runs, "list the runs that decided under the snapshot root, newest first", tabled)
    runs_command.add_argument("model", nargs="?", help="only this model's runs")
    runs_command.add_argument("--snapshots", help="the snapshot root to read (default: TRELLIS_SNAPSHOT_ROOT)")
    runs_command.add_argument("--last", type=int, default=50, help="how many of the most recent runs (default: 50)")

    sweep_command = _command(commands, "sweep", _sweep, "decide a saved run once per params file in a directory, into one comparison table; reads only the snapshot", tabled)
    sweep_command.add_argument("run", help="a run id under TRELLIS_SNAPSHOT_ROOT, or a snapshot's path or URL")
    sweep_command.add_argument("variants", type=Path, help="a directory of params JSON files, one per variant")

    regress_command = _command(commands, "regress", _regress, "replay a model's recent runs with today's code, and list every result that changed; exits 1 if any did", tabled)
    regress_command.add_argument("model", help="a model's name in the trellis.models entry points, or its module path")
    regress_command.add_argument("--snapshots", help="the snapshot root to read, such as production's (default: TRELLIS_SNAPSHOT_ROOT)")
    regress_command.add_argument("--last", type=int, default=20, help="how many of the most recent runs (default: 20)")
    regress_command.add_argument("--label", type=_label, action="append", default=[], dest="labels", metavar="KEY=VALUE", help="only runs labelled so, e.g. purpose=production")
    regress_command.add_argument("--tolerance", type=float, default=0.0, metavar="X", help="floats within X of each other, absolutely or relatively, are the same (default: 0, only equal ones)")
