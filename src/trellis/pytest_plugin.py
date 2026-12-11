"""trellis's pytest plugin, which registers itself when `trellis` is installed: the e2e suite's `trellis_qa` fixture and its
safeguards. A model's contract tests are not here: they are `trellis.testing.ContractTests`, which each model's
`tests/test_contract.py` subclasses, so they appear in the IDE like any test.

For the repo's e2e suite, marked `e2e`, the `trellis_qa` fixture runs `trellis run` against the QA environment. It refuses
to run unless `FI_ENVIRONMENT` (or legacy `TRELLIS_ENVIRONMENT`) is the environment the ini option `trellis_e2e_environment`
names, `qa` by default, so every source is the one the environments file defines for QA, and every write goes to the
allowlist (`trellis_e2e_writes`: the QA snapshot root). `QA.listed` picks a model's first portfolios from its `portfolios`
dataset, and `QA.portfolios` picks portfolios with a read-only query, for a model that lists none."""

import re
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pytest
from fi_core.data.source import Bind
from fi_core.storage import Root

from trellis import models
from trellis.context import open_context, read_environment, snapshot_root
from trellis.contract import LISTING, declared
from trellis.runs import today
from trellis.settings import Settings
from trellis.snapshots import read_results


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addini("trellis_e2e_environment", "the environment of the environments file the e2e suite runs against", default="qa")
    parser.addini("trellis_e2e_writes", "the only snapshot roots the e2e suite may write to", type="linelist", default=[])
    parser.addini("trellis_e2e_command", "the command that runs the deployed trellis (default: this interpreter's)", type="args", default=[sys.executable, "-m", "trellis"])


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "e2e: runs the deployed trellis against the QA environment; refuses to run anywhere else")


def _normalized_root(value: str, *, relative_to: Path | None) -> str:
    """Normalize a snapshot root location for allowlist comparison without touching remote storage."""
    text = value.strip()
    if "://" in text:
        return text.split("?", 1)[0].rstrip("/")
    if text.startswith("//"):
        return text.rstrip("/")
    path = Path(text)
    if relative_to is not None and not path.is_absolute():
        path = relative_to / path
    return path.resolve().as_posix()


def qa_problems(settings: Settings, *, environment: str, writes: Sequence[str], relative_to: Path | None = None) -> list[str]:
    """Why the process is not safe for the e2e suite: an environment other than QA's, or a write outside the
    allowlist. Empty when it is."""
    problems = []
    if settings.environment != environment:
        problems.append(f"FI_ENVIRONMENT ({settings.environment or 'not set'}) is not {environment}, which trellis_e2e_environment names")
    try:
        found = read_environment(settings, relative_to=relative_to)
    except OSError, ValueError, LookupError:
        found = None
    try:
        root = snapshot_root(settings, found).location
    except ValueError, LookupError:
        root = None
    allowed = {_normalized_root(entry, relative_to=relative_to) for entry in writes if entry.strip()}
    if root is None or _normalized_root(root, relative_to=relative_to) not in allowed:
        problems.append(f"the snapshot root, TRELLIS_SNAPSHOT_ROOT or the environment's snapshot_root ({root or 'not set'}), is not in trellis_e2e_writes {list(writes)}")
    return problems


_READ_ONLY = re.compile(r"^\s*(--[^\n]*\n\s*|/\*.*?\*/\s*)*(SELECT|WITH)\b", re.IGNORECASE | re.DOTALL)


@dataclass(frozen=True)
class E2ERun:
    run_id: str
    exit_code: int
    snapshot: Root


@dataclass(frozen=True)
class QA:
    """The QA environment, checked safe: what the e2e suite runs `trellis` against."""

    settings: Settings
    command: Sequence[str]
    root: Path
    """The repo, where the command runs, so params paths relative to it resolve in an image whose workdir holds it."""

    @property
    def snapshots(self) -> Root:
        """Where the runs it starts are saved."""
        return snapshot_root(self.settings, read_environment(self.settings, relative_to=self.root))

    def listed(self, model: str, count: int = 3, *, as_of_date: date | None = None) -> list[str]:
        """The first `count` portfolios `model` lists in its `portfolios` dataset on `as_of_date`, today unless given, as
        the run the smoke case starts takes it, read from QA in a read-only transaction."""
        if (listing := declared(models.load(model).data).get(LISTING)) is None:
            msg = f"{model} does not list its portfolios in a `portfolios` dataset: pick them with QA.portfolios and a SELECT"
            raise LookupError(msg)
        with open_context(self.settings, relative_to=self.root) as ctx, ctx.loader.read_only(ctx.loader.resolve(listing)[1].source) as scoped:
            frame = scoped.load(listing, as_of_date=as_of_date or today(self.settings.timezone))
        return list(dict.fromkeys(str(portfolio_id) for portfolio_id in frame["portfolio_id"]))[:count]

    def portfolios(self, query: Path, *, source: str, **params: Bind) -> list[str]:
        """Portfolio ids, picked with a SELECT in a SQL file that returns `portfolio_id`, read in a read-only transaction
        and rolled back, rather than by fixed ids that drift."""
        if not _READ_ONLY.match(query.read_text(encoding="utf-8")):
            msg = f"{query} is not a SELECT: the e2e suite only reads"
            raise ValueError(msg)
        with open_context(self.settings, relative_to=self.root) as ctx, ctx.loader.read_only(source) as scoped:
            found = scoped.scoped[source].fetch(str(query), params)
        ids = found.column("portfolio_id").to_pylist() if isinstance(found, pa.Table) else list(pd.DataFrame(found)["portfolio_id"])
        return list(dict.fromkeys(str(portfolio_id) for portfolio_id in ids))

    def run(self, model: str, params: Path, portfolios: Sequence[str], *args: str, timeout: float | None = 600.0) -> E2ERun:
        """`trellis run` as the deployed image runs it, labelled `purpose=e2e`, from the repo (dry-run by default; pass
        `"--publish"` in `args` to deliver QA outputs): `params` is best relative to the repo, as
        `models/MODEL/params/default.json`."""
        command = [*self.command, "run", model, "--params", params.as_posix(), "--portfolios", *portfolios, "--label", "purpose=e2e", *args]
        ran = subprocess.run(command, cwd=self.root, capture_output=True, text=True, check=False, timeout=timeout)  # noqa: S603 -- the configured command
        if not (found := re.search(r"^run (\S+)$", ran.stdout, re.MULTILINE)):
            msg = f"trellis run did not complete (exit {ran.returncode}):\n{ran.stderr[-4000:]}"
            raise AssertionError(msg)
        return E2ERun(found.group(1), ran.returncode, self.snapshots / found.group(1))

    def replay(self, run: E2ERun, *, timeout: float | None = 600.0) -> E2ERun:
        ran = subprocess.run([*self.command, "replay", run.run_id, "--label", "purpose=e2e"], cwd=self.root, capture_output=True, text=True, check=False, timeout=timeout)  # noqa: S603 -- the configured command
        if not (found := re.search(r"^run (\S+)$", ran.stdout, re.MULTILINE)):
            msg = f"trellis replay did not complete (exit {ran.returncode}):\n{ran.stderr[-4000:]}"
            raise AssertionError(msg)
        return E2ERun(found.group(1), ran.returncode, self.snapshots / found.group(1))

    def smoke(self, model: str, params: Path, portfolios: Sequence[str], *args: str) -> E2ERun:
        """Every model's smoke case: the run completes (exit 0 or 7), each portfolio is accepted or rejected with
        reasons, and its replay exits with the same code and gives the same status and result tables."""
        ran = self.run(model, params, portfolios, *args)
        if ran.exit_code not in (0, 7):
            msg = f"trellis run exited with {ran.exit_code}, expected 0 or 7"
            raise AssertionError(msg)
        results = read_results(ran.snapshot)
        decided = results.portfolios
        if set(decided["portfolio_id"]) != set(portfolios):
            msg = f"the run decided {sorted(decided['portfolio_id'])}, not {sorted(portfolios)}"
            raise AssertionError(msg)
        if silent := set(decided.loc[decided["status"] == "rejected", "portfolio_id"]) - set(results.reasons["portfolio_id"]):
            msg = f"rejected without reasons: {sorted(silent)}"
            raise AssertionError(msg)
        replayed = self.replay(ran)
        if replayed.exit_code != ran.exit_code:
            msg = f"trellis replay exited with {replayed.exit_code}, expected {ran.exit_code}"
            raise AssertionError(msg)
        again = read_results(replayed.snapshot)
        pd.testing.assert_frame_equal(decided[["portfolio_id", "status"]], again.portfolios[["portfolio_id", "status"]], obj="status, run then replayed")
        for name in results.tables:
            before, after = (frame.sort_values(list(frame.columns)).reset_index(drop=True) for frame in (results.tables[name], again.tables[name]))
            pd.testing.assert_frame_equal(before, after, obj=f"result table {name}, run then replayed")
        return ran


@pytest.fixture(scope="session")
def trellis_qa(pytestconfig: pytest.Config) -> QA:
    """The QA environment, from `FI_*` / `TRELLIS_*` settings, or a failure that says why it is not safe to run against."""
    settings = Settings()
    environment, writes = pytestconfig.getini("trellis_e2e_environment"), pytestconfig.getini("trellis_e2e_writes")
    if problems := qa_problems(settings, environment=environment, writes=writes, relative_to=pytestconfig.rootpath):
        pytest.fail("refusing to run the e2e suite outside QA:\n" + "\n".join(problems), pytrace=False)
    return QA(settings, pytestconfig.getini("trellis_e2e_command"), pytestconfig.rootpath)
