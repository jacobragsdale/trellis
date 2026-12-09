"""A run stopped by SIGTERM, as a scheduler stops one on a deadline or a cancellation: it unwinds, ends its worker
processes rather than waiting for their work, records the stop in the termination log, and exits 1."""

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fi_job_contract.status import TERMINATION_LOG_ENV, parse_termination_status
from toys.basic import ITEMS, POSITIONS

from trellis.testing import frame

pytestmark = pytest.mark.skipif(not Path("/proc").is_dir(), reason="finds the run's worker processes in /proc")


def children(pid: int) -> set[int]:
    """The processes whose parent is `pid`."""
    found = set()
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            fields = stat.read_text().rpartition(")")[2].split()
        except OSError:
            continue
        if int(fields[1]) == pid:
            found.add(int(stat.parent.name))
    return found


def alive(pid: int) -> bool:
    try:
        state = (Path("/proc") / str(pid) / "stat").read_text().rpartition(")")[2].split()[0]
    except OSError:
        return False
    return state != "Z"


def test_sigterm_while_workers_decide_ends_them_records_the_stop_and_exits_1(tmp_path: Path) -> None:
    (data := tmp_path / "data").mkdir()
    frame(POSITIONS, {"portfolio_id": "P1", "item_id": "A"}, {"portfolio_id": "P2", "item_id": "B"}, default={"amount": 1.0}).to_csv(data / "positions.csv", index=False)
    frame(ITEMS, {"item_id": "A", "score": 1.0}, {"item_id": "B", "score": 2.0}).to_csv(data / "items.csv", index=False)
    (params := tmp_path / "params.json").write_text("{}")
    log = tmp_path / "termination-log"
    environ = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join([str(Path(__file__).parent), os.environ.get("PYTHONPATH", "")]),
        "TRELLIS_SNAPSHOT_ROOT": str(tmp_path / "snapshots"),
        TERMINATION_LOG_ENV: str(log),
    }
    command = [sys.executable, "-m", "trellis", "run", "toys.slow", "--params", str(params), "--data", str(data), "--as-of", "2026-10-16", "--portfolios", "P1", "P2", "--workers", "2", "--no-deliver"]
    with subprocess.Popen(command, env=environ, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as run:  # noqa: S603 -- this interpreter
        deadline = time.monotonic() + 60
        workers: set[int] = set()
        while time.monotonic() < deadline and len(workers) < 2:  # both portfolios deciding, each in a worker of its own
            time.sleep(0.2)
            assert run.poll() is None
            workers = {pid for pid in children(run.pid) if json.loads(log.read_text() or "{}").get("phase") == "loaded"} if log.exists() else set()
        assert len(workers) >= 2
        time.sleep(1)  # the workers are sleeping in `decide`
        started = time.monotonic()
        run.send_signal(signal.SIGTERM)
        _, err = run.communicate(timeout=30)

    assert run.returncode == 1
    assert time.monotonic() - started < 15  # not the 60 s each decision takes
    assert not any(alive(pid) for pid in workers)
    status = parse_termination_status(log.read_text())
    assert status is not None
    assert (status.outcome, status.exit_code, status.side_effects, status.recover_cmd) == ("error", 1, "none", None)
    assert "stopped by SIGTERM before finishing" in (status.summary or "")
    assert "run failed" in err
