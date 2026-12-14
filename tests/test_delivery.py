"""Outputs and their delivery: each rendered into the run's snapshot as a file of its kind, and delivered by
`trellis run --publish` to a folder the environment defines, or to nowhere on purpose; refused before anything loads
where the environment does not define a destination."""

import json
from pathlib import Path

import pandas as pd
import pytest
from fi_core.storage import Root
from toys.basic import ITEMS, POSITIONS

from trellis import Output, Outputs
from trellis.cli import main
from trellis.publish import read_statuses, render
from trellis.testing import frame

HELD = frame(POSITIONS, {"portfolio_id": "P1", "item_id": "A"}, {"portfolio_id": "P2", "item_id": "B"}, default={"amount": 1.0})
SCORED = frame(ITEMS, {"item_id": "A", "score": 1.0}, {"item_id": "B", "score": 2.0})


@pytest.fixture
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """`trellis run` of the ledger toy, its snapshots under the tmp folder; its data is files, which the environment's
    own data folder serves, so it is an original run, which delivers."""
    (data := tmp_path / "data").mkdir()
    HELD.to_csv(data / "positions.csv", index=False)
    SCORED.to_csv(data / "items.csv", index=False)
    (tmp_path / "params.json").write_text("{}")
    monkeypatch.setenv("TRELLIS_SNAPSHOT_ROOT", str(tmp_path / "snapshots"))
    return ["run", "toys.ledger", "--params", str(tmp_path / "params.json"), "--as-of", "2026-10-16", "--portfolios", "P1", "P2"]


def environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ledger: str, *, destination: str = "ledger") -> None:
    (file := tmp_path / "environments.toml").write_text(f"[environments.dev]\ndata = [{json.dumps(str(tmp_path / 'data'))}]\n\n[environments.dev.destinations.{destination}]\n{ledger}\n")
    monkeypatch.setenv("FI_ENVIRONMENTS", str(file))
    monkeypatch.setenv("FI_ENVIRONMENT", "dev")


def last_run(tmp_path: Path) -> Root:
    return Root.at(tmp_path / "snapshots") / max(path.name for path in (tmp_path / "snapshots").iterdir())


def test_a_file_destination_writes_each_output_under_its_root_by_date(run: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    environment(tmp_path, monkeypatch, f'kind = "file"\nroot = "{(tmp_path / "out").as_posix()}"')

    assert main([*run, "--publish"]) == 0
    assert main([*run, "--publish"]) == 0

    saved = last_run(tmp_path)
    assert read_statuses(saved)["picks"].state == "delivered"
    written = pd.read_parquet(tmp_path / "out" / "2026-10-16" / f"picks-{saved.name}.parquet")
    assert sorted(written["portfolio_id"]) == ["P1", "P2"]
    assert len(list((tmp_path / "out" / "2026-10-16").iterdir())) == 2  # one file per run


def test_a_file_destination_writes_to_its_path_with_the_runs_id_date_and_the_outputs_name(run: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    environment(tmp_path, monkeypatch, 'kind = "file"\npath = "out/{as_of_date}/{name}-{run_id}.parquet"')

    assert main([*run, "--publish"]) == 0

    assert (tmp_path / "out" / "2026-10-16" / f"picks-{last_run(tmp_path).name}.parquet").exists()  # relative to the environments file


def test_a_run_is_dry_by_default_and_publish_is_refused_with_a_what_if(run: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    environment(tmp_path, monkeypatch, f'kind = "file"\nroot = "{(tmp_path / "out").as_posix()}"')

    assert main(run) == 0

    assert read_statuses(last_run(tmp_path))["picks"].state == "rendered"
    assert not (tmp_path / "out").exists()
    assert "a dry run (pass --publish to deliver): outputs rendered, not delivered" in capsys.readouterr().out
    assert main([*run, "--publish", "--data", str(tmp_path / "data")]) == 1
    assert "--publish cannot be combined with --fixture, --data, or --patches" in capsys.readouterr().err


def test_a_run_whose_environment_lacks_a_destination_fails_before_it_loads(run: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    environment(tmp_path, monkeypatch, 'kind = "noop"', destination="elsewhere")

    assert main([*run, "--publish"]) == 1

    assert not (tmp_path / "snapshots").exists()  # refused before anything loaded or saved
    assert "toys.ledger's outputs go to destinations ['ledger']" in capsys.readouterr().err


def test_a_noop_destination_skips_its_output_on_purpose(run: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    environment(tmp_path, monkeypatch, 'kind = "noop"')

    assert main([*run, "--publish"]) == 0

    assert read_statuses(last_run(tmp_path))["picks"].state == "skipped"


def test_a_destination_trellis_does_not_deliver_to_fails_the_output_alone(run: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    environment(tmp_path, monkeypatch, f'kind = "parquet-table"\nroot = "{(tmp_path / "tables").as_posix()}"')

    assert main([*run, "--publish"]) == 6

    status = read_statuses(last_run(tmp_path))["picks"]
    assert status.state == "failed"
    assert status.error is not None
    assert "is not a destination trellis delivers to" in status.error


def test_a_run_that_accepts_no_portfolio_delivers_nothing_it_declares_for_accepted_ones(run: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    environment(tmp_path, monkeypatch, f'kind = "file"\nroot = "{(tmp_path / "out").as_posix()}"')
    (tmp_path / "params.json").write_text('{"reject": ["P1", "P2"]}')

    assert main([*run, "--publish"]) == 5

    assert read_statuses(last_run(tmp_path))["picks"].state == "rendered"
    assert not (tmp_path / "out").exists()


def _frame(_run: object) -> pd.DataFrame:
    return pd.DataFrame({"a": [1, 2]})


def _broken(_run: object) -> object:
    msg = "no such table"
    raise KeyError(msg)


class _Every(Outputs):
    table = Output(_frame, to="x")
    sheet = Output(_frame, to="x", suffix="csv")
    summary = Output(lambda _run: {"accepted": 2}, to="x")
    note = Output(lambda _run: "two accepted", to="x")
    blob = Output(lambda _run: b"\x00\x01", to="x")
    broken = Output(_broken, to="x")
    wrong = Output(lambda _run: 3, to="x")


def test_each_output_renders_as_a_file_of_its_kind_and_one_that_fails_fails_alone(tmp_path: Path) -> None:
    folder = Root.at(tmp_path)

    statuses = render(_Every, object(), folder)

    assert {name: (status.state, status.kind, status.file) for name, status in statuses.items()} == {
        "table": ("rendered", "frame", "table.parquet"),
        "sheet": ("rendered", "frame", "sheet.csv"),
        "summary": ("rendered", "json", "summary.json"),
        "note": ("rendered", "text", "note.txt"),
        "blob": ("rendered", "bytes", "blob.bin"),
        "broken": ("failed", None, None),
        "wrong": ("failed", None, None),
    }
    assert pd.read_parquet(tmp_path / "outputs" / "table.parquet")["a"].tolist() == [1, 2]
    assert (tmp_path / "outputs" / "sheet.csv").read_text() == "a\n1\n2\n"
    assert json.loads((tmp_path / "outputs" / "summary.json").read_text()) == {"accepted": 2}
    assert (tmp_path / "outputs" / "blob.bin").read_bytes() == b"\x00\x01"
    assert read_statuses(folder) == statuses
