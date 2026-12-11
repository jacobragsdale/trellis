"""Outputs: each rendered into the run's snapshot as a file of its kind, delivered by `trellis run` to the destinations
its environment defines and by `trellis publish` after, never twice, and never by a run from Python."""

import json
import re
from pathlib import Path

import pandas as pd
import pytest
from builders import Clock, Rows, loader
from fi_core.storage import Root
from toys.basic import ITEMS, POSITIONS

from trellis import models
from trellis.cli import main
from trellis.publish import read_statuses
from trellis.runs import latest, run_model
from trellis.snapshots import read_info
from trellis.testing import AS_OF, frame

HELD = frame(POSITIONS, {"portfolio_id": "P1", "item_id": "A"}, {"portfolio_id": "P2", "item_id": "B"}, default={"amount": 1.0})
SCORED = frame(ITEMS, {"item_id": "A", "score": 1.0}, {"item_id": "B", "score": 2.0})
REPORTING = models.load("toys.reporting")


def test_each_output_renders_into_the_snapshot_as_a_file_of_its_kind_and_a_run_from_python_delivers_none(tmp_path: Path) -> None:
    root = Root.at(tmp_path / "snapshots")

    ran = run_model(loader(Rows({POSITIONS: HELD, ITEMS: SCORED})), root, REPORTING, {"reject": ["P2"]}, as_of_date=AS_OF, portfolio_ids=["P1", "P2"], clock=Clock())

    outputs = tmp_path / "snapshots" / str(ran.run_id) / "outputs"
    assert {name: (status.state, status.kind, status.file) for name, status in ran.outputs.items()} == {
        "picks": ("rendered", "frame", "picks.parquet"),
        "book": ("rendered", "workbook", "book.xlsx"),
        "note": ("rendered", "message", "note.json"),
        "summary": ("rendered", "json", "summary.json"),
        "broken": ("rendered", "frame", "broken.parquet"),
    }
    assert pd.read_parquet(outputs / "picks.parquet")["portfolio_id"].tolist() == ["P1"]  # the accepted portfolios' rows
    assert pd.read_parquet(outputs / "broken.parquet")["portfolio_id"].tolist() == ["P1", "P2"]  # run.all, which asks for every one
    assert set(pd.read_excel(outputs / "book.xlsx", sheet_name=None)) == {"picks", "status"}
    assert json.loads((outputs / "note.json").read_text()) == {"subject": f"run {ran.run_id}", "body": "1 picks", "attachments": ["picks.csv"]}
    assert (outputs / "note" / "picks.csv").read_text().splitlines()[0] == "portfolio_id,item_id,amount"
    assert json.loads((outputs / "summary.json").read_text()) == {"accepted": 1, "run_id": ran.run_id}
    assert read_statuses(Root.at(tmp_path / "snapshots") / str(ran.run_id)) == ran.outputs


def test_an_output_that_fails_to_render_fails_alone(tmp_path: Path) -> None:
    ran = run_model(loader(Rows({POSITIONS: HELD, ITEMS: SCORED})), Root.at(tmp_path), REPORTING, {"pick": "BROKEN"}, as_of_date=AS_OF, portfolio_ids=["P1"], clock=Clock())

    assert ran.outputs["broken"].state == "failed"
    assert ran.outputs["broken"].error == "could not render: ValueError: a broken pick"
    assert {name for name, status in ran.outputs.items() if status.state == "rendered"} == {"picks", "book", "note", "summary"}


@pytest.fixture
def cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """`trellis run` of the reporting toy on files, its snapshots under the tmp folder."""
    (data := tmp_path / "data").mkdir()
    HELD.to_csv(data / "positions.csv", index=False)
    SCORED.to_csv(data / "items.csv", index=False)
    (params := tmp_path / "params.json").write_text("{}")
    monkeypatch.setenv("TRELLIS_SNAPSHOT_ROOT", str(tmp_path / "snapshots"))
    return ["run", "toys.reporting", "--params", str(params), "--as-of", "2026-10-16", "--data", str(data), "--portfolios", "P1", "P2"]


def outbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, fail: bool, resend_safe: bool = False) -> Path:
    """An environment whose `inbox` is the outbox adapter, failing or not, and whose own data folder is the run's files."""
    (environments := tmp_path / "environments.toml").write_text(
        f'[environments.test]\ndata = ["{(tmp_path / "data").as_posix()}"]\n\n'
        f'[environments.test.destinations.inbox]\nkind = "toys.outbox:Outbox"\nfolder = "{(tmp_path / "outbox").as_posix()}"\nfail = {str(fail).lower()}\nresend_safe = {str(resend_safe).lower()}\n'
    )
    monkeypatch.setenv("TRELLIS_ENVIRONMENTS", str(environments))
    monkeypatch.setenv("TRELLIS_ENVIRONMENT", "test")
    return tmp_path / "outbox"


def original(cli: list[str]) -> list[str]:
    """The run, given no `--data`: its environment's own data folder answers, so it is an original run."""
    at = cli.index("--data")
    return [*cli[:at], *cli[at + 2 :]]


def last_run(tmp_path: Path) -> Root:
    return Root.at(tmp_path / "snapshots") / max(path.name for path in (tmp_path / "snapshots").iterdir())


def test_trellis_run_skips_an_output_whose_destination_the_environment_does_not_define(cli: list[str], tmp_path: Path) -> None:
    assert main(cli) == 0  # dry-run by default: rendered, not delivered
    run = last_run(tmp_path)
    assert {status.state for status in read_statuses(run).values()} == {"rendered"}
    assert main(["publish", run.path]) == 0  # no environment: every output is skipped, and none fails
    assert {status.state for status in read_statuses(run).values()} == {"skipped"}


def test_a_delivery_that_fails_exits_6_and_publish_alone_delivers_it_and_never_twice(cli: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    outbox(tmp_path, monkeypatch, fail=True, resend_safe=True)
    assert main([*original(cli), "--publish"]) == 6
    run = last_run(tmp_path)
    assert {status.state for status in read_statuses(run).values()} == {"failed"}
    assert f"outputs failed: picks, book, note, summary, broken: trellis publish {run.name} sends it again" in capsys.readouterr().err

    delivered = outbox(tmp_path, monkeypatch, fail=False, resend_safe=True)
    capsys.readouterr()
    assert main(["publish", run.path]) == 0
    assert "output picks: delivered now\n" in capsys.readouterr().out
    assert main(["publish", run.path]) == 0  # nothing left to send
    assert re.search(r"^output picks: delivered before, at \S+: not sent again$", capsys.readouterr().out, re.MULTILINE)

    assert {status.state for status in read_statuses(run).values()} == {"delivered"}
    assert sorted((delivered / "deliveries.txt").read_text().split()) == ["book", "broken", "note", "picks", "summary"]  # each once
    assert (delivered / "picks.parquet").exists()


def test_a_delivery_that_raised_part_way_where_resending_is_not_safe_is_left_delivering_for_someone_to_check(
    cli: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    outbox(tmp_path, monkeypatch, fail=True)
    assert main([*original(cli), "--publish"]) == 6
    run = last_run(tmp_path)
    assert {status.state for status in read_statuses(run).values()} == {"delivering"}
    assert all("the outbox is down" in str(status.error) for status in read_statuses(run).values())
    assert f"outputs delivering: picks, book, note, summary, broken: it may have arrived: check its destination, then trellis publish {run.name} --again NAME" in capsys.readouterr().err

    delivered = outbox(tmp_path, monkeypatch, fail=False)
    assert main(["publish", run.path]) == 6  # never sent again blind
    assert not delivered.exists()
    assert main(["publish", run.path, "--again", "picks"]) == 6
    assert (delivered / "deliveries.txt").read_text().split() == ["picks"]


def test_publish_sends_again_only_what_it_is_told_to(cli: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    delivered = outbox(tmp_path, monkeypatch, fail=False)
    assert main([*original(cli), "--publish"]) == 0
    run = last_run(tmp_path)

    assert main(["publish", run.path, "--again", "summary"]) == 0
    assert main(["publish", run.path, "--only", "picks"]) == 0  # delivered already: not sent again

    assert sorted((delivered / "deliveries.txt").read_text().split()) == ["book", "broken", "note", "picks", "summary", "summary"]
    assert main(["publish", run.path, "--only", "ledger"]) == 2  # an output the run has not, which a typo names: wrong usage


def test_a_run_with_patches_is_a_what_if_that_delivers_nothing_until_published_and_is_never_latest(
    cli: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    delivered = outbox(tmp_path, monkeypatch, fail=False)
    assert main([*original(cli), "--publish"]) == 0
    real = last_run(tmp_path)
    (patch := tmp_path / "whatif").mkdir()
    (patch / "positions.csv").write_text("portfolio_id,item_id,amount\nP1,A,5\n")
    capsys.readouterr()

    assert main([*cli, "--patches", str(patch), "--publish"]) == 1  # --publish refused with --data/--patches
    assert main([*cli, "--patches", str(patch)]) == 0

    what_if = last_run(tmp_path)
    assert "rendered, not delivered; trellis publish" in capsys.readouterr().out
    assert {status.state for status in read_statuses(what_if).values()} == {"rendered"}
    assert sorted((delivered / "deliveries.txt").read_text().split()) == ["book", "broken", "note", "picks", "summary"]  # the first run's alone
    assert latest([Root.at(tmp_path / "snapshots")], REPORTING) == real
    assert main(["publish", what_if.path]) == 0  # on purpose
    assert {status.state for status in read_statuses(what_if).values()} == {"delivered"}


@pytest.mark.parametrize("data", ["RUN_ID", "latest"])
def test_a_run_on_a_saved_runs_data_is_a_what_if_that_delivers_nothing(cli: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], data: str) -> None:
    delivered = outbox(tmp_path, monkeypatch, fail=False)
    assert main([*original(cli), "--publish"]) == 0
    real = last_run(tmp_path)
    capsys.readouterr()
    again = [*original(cli), "--data", real.path if data == "RUN_ID" else "latest"]

    assert main([*again, "--publish"]) == 1  # --publish refused with --data
    assert main(again) == 0

    what_if = last_run(tmp_path)
    assert what_if != real
    assert "rendered, not delivered; trellis publish" in capsys.readouterr().out
    assert {status.state for status in read_statuses(what_if).values()} == {"rendered"}
    assert sorted((delivered / "deliveries.txt").read_text().split()) == ["book", "broken", "note", "picks", "summary"]  # the first run's alone
    assert latest([Root.at(tmp_path / "snapshots")], REPORTING) == real  # a what-if never moves latest
    assert main(again) == 0  # so `--data latest` is still the original run, not the last what-if
    assert read_info(last_run(tmp_path)).layers == [f"run:{real.name}"]


def test_a_file_destination_writes_to_its_path_with_the_runs_id_date_and_the_outputs_name(cli: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (environments := tmp_path / "environments.toml").write_text(
        f'[environments.test]\ndata = ["{(tmp_path / "data").as_posix()}"]\n\n'
        f'[environments.test.destinations.inbox]\nkind = "file"\npath = "{tmp_path.as_posix()}/out/{{as_of_date}}/{{name}}-{{run_id}}"\n'
    )
    monkeypatch.setenv("TRELLIS_ENVIRONMENTS", str(environments))
    monkeypatch.setenv("TRELLIS_ENVIRONMENT", "test")

    assert main([*original(cli), "--publish"]) == 0

    run_id = last_run(tmp_path).name
    written = sorted(path.name for path in (tmp_path / "out" / "2026-10-16").iterdir())
    assert written == sorted([*(f"{name}-{run_id}" for name in ("picks", "book", "note", "summary", "broken")), f"note-{run_id}.attachments"])
    assert [path.name for path in (tmp_path / "out" / "2026-10-16" / f"note-{run_id}.attachments").iterdir()] == ["picks.csv"]  # its run's own, never another's
