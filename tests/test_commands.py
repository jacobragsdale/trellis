"""The commands a quant and an agent reach for between runs: `run --fixture` with `--param`, `show` and `diff` of saved
runs by `latest` and `prev`, `doctor`, `regress`'s exit code, and `manifest`'s environment; none that only reads writes
the termination log."""

import json
from pathlib import Path

import pandas as pd
import pytest
from fi_job_contract.status import TERMINATION_LOG_ENV

from trellis.cli import main

EXAMPLE = "trellis.example.model"
FIXTURE = Path(__file__).parent.parent / "src" / "trellis" / "example" / "tests" / "fixture"
AS_OF = ["--as-of", "2026-10-16"]


@pytest.fixture
def here(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A folder to run in, with no environment and no snapshot root set, and the termination log in it."""
    for name in ("FI_ENVIRONMENTS", "FI_ENVIRONMENT", "TRELLIS_ENVIRONMENTS", "TRELLIS_ENVIRONMENT", "TRELLIS_SNAPSHOT_ROOT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(TERMINATION_LOG_ENV, str(tmp_path / "termination-log"))
    return tmp_path


@pytest.fixture
def served(here: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """`here`, with an environment whose own data folder, the example's fixture, answers its sources, so a run in it is
    an original run, as `latest`, `prev` and `regress` take, and which delivers nothing."""
    (here / "environments.toml").write_text(f'[environments.dev]\nsnapshot_root = "snapshots"\ndata = [{json.dumps(str(FIXTURE))}]\n\n[environments.dev.destinations.targets_file]\nkind = "noop"\n')
    monkeypatch.setenv("FI_ENVIRONMENTS", str(here / "environments.toml"))
    monkeypatch.setenv("FI_ENVIRONMENT", "dev")
    return here


@pytest.mark.usefixtures("here")
def test_a_fixture_run_takes_the_models_fixture_and_default_params_delivers_nothing_and_saves_here(here: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["run", EXAMPLE, "--fixture", "--param", "top=1"]) == 0

    shown = capsys.readouterr().out
    assert "rendered, not delivered" in shown
    saved = next((here / "snapshots").iterdir())
    assert main(["show", str(saved), "--json"]) == 0
    run = json.loads(capsys.readouterr().out)
    assert (run["model"], run["as_of_date"], run["portfolios"]) == (EXAMPLE, "2026-10-16", {"accepted": 2, "rejected": 0})
    assert run["outputs"] == {"targets": {"state": "rendered", "destination": "targets_file", "error": None}}
    assert Path(run["location"]).parent == here / "snapshots"
    assert main(["show", "latest"]) == 1  # a run on its fixture is a what-if, never latest
    assert "no run decided under snapshots" in capsys.readouterr().err
    assert main(["runs"]) == 0  # in ./snapshots, as the run saved it
    assert capsys.readouterr().out.splitlines()[1].split(",")[5] == "what-if"


@pytest.mark.usefixtures("served")
def test_runs_says_each_runs_kind_and_only_an_original_run_is_latest(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["run", EXAMPLE, *AS_OF]) == 0
    capsys.readouterr()
    assert main(["show", "latest", "--json"]) == 0
    original = json.loads(capsys.readouterr().out)["run_id"]
    assert main(["run", EXAMPLE, "--data", original]) == 0
    assert main(["run", EXAMPLE, "--fixture"]) == 0
    assert main(["replay", original]) == 0
    capsys.readouterr()

    assert main(["show", "latest", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["run_id"] == original
    assert main(["runs"]) == 0
    listed = capsys.readouterr().out.splitlines()
    assert listed[0].split(",")[5] == "kind"
    assert [row.split(",")[5] for row in listed[1:]] == ["replay", "what-if", "what-if", "run"]


def test_a_param_that_names_no_field_fails_naming_the_fields(here: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["run", EXAMPLE, "--fixture", "--param", "tops=1"]) == 1

    assert "have no field 'tops'; they have ['min_score', 'top']" in capsys.readouterr().err
    assert not (here / "snapshots").exists()


def test_diff_compares_prev_with_latest_and_exits_5_when_a_result_changed(served: Path, capsys: pytest.CaptureFixture[str]) -> None:
    here = served
    assert main(["run", EXAMPLE, *AS_OF]) == 0
    assert main(["run", EXAMPLE, *AS_OF]) == 0
    capsys.readouterr()
    log = (here / "termination-log").read_text()

    assert main(["diff", "prev", "latest"]) == 0
    assert main(["run", EXAMPLE, *AS_OF, "--param", "top=1"]) == 0
    capsys.readouterr()
    assert main(["diff", "prev", "latest", "--samples", "1"]) == 5

    shown = capsys.readouterr().out
    assert "targets: " in shown
    assert "changed" in shown
    assert main(["show", "prev"]) == 0
    assert (here / "termination-log").read_text() != log  # the third run wrote it, and neither diff nor show did
    log = (here / "termination-log").read_text()
    assert main(["show", "latest"]) == 0
    assert (here / "termination-log").read_text() == log


def test_regress_exits_5_when_todays_code_changes_a_result_and_never_replays_a_what_if(served: Path) -> None:
    assert main(["run", EXAMPLE, *AS_OF]) == 0
    targets = next((served / "snapshots").glob("*/results/targets.parquet"))
    saved = pd.read_parquet(targets)
    assert main(["run", EXAMPLE, "--fixture"]) == 0
    assert main(["regress", EXAMPLE, "--snapshots", "snapshots", "--out", "changes.csv"]) == 0
    assert len(pd.read_csv(served / "changes.csv")) == 0
    log = (served / "termination-log").read_text()

    saved.assign(amount=saved["amount"] + 1.0).to_parquet(targets, index=False)
    assert main(["regress", EXAMPLE, "--snapshots", "snapshots", "--samples", "1"]) == 5
    assert (served / "termination-log").read_text() == log  # regress replays, and writes no termination status


def test_doctor_checks_what_a_run_needs_and_says_what_is_missing(here: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["doctor", EXAMPLE]) == 0  # no environment: nothing is delivered, and runs save in ./snapshots, as run --fixture's
    assert "ok    snapshots: snapshots, writable" in capsys.readouterr().out

    (here / "environments.toml").write_text('[environments.dev]\nsnapshot_root = "runs"\n\n[environments.dev.destinations.targets_file]\nkind = "noop"\n')
    monkeypatch.setenv("FI_ENVIRONMENTS", str(here / "environments.toml"))
    monkeypatch.setenv("FI_ENVIRONMENT", "dev")
    assert main(["doctor", EXAMPLE]) == 1

    shown = capsys.readouterr().out
    assert "ok    params:" in shown
    assert f"ok    snapshots: {here / 'runs'}, writable" in shown  # beside the environments file
    assert "ok    destinations: targets_file" in shown
    assert "FAIL  sources: LookupError:" in shown
    assert "source 'warehouse' is not defined" in shown
    assert not (here / "termination-log").exists()


def test_doctor_skips_what_needs_an_environment_it_cannot_read(here: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    (here / "environments.toml").write_text('[environments.dev]\nsnapshot_root = "runs"\n')
    monkeypatch.setenv("FI_ENVIRONMENTS", str(here / "environments.toml"))
    monkeypatch.setenv("FI_ENVIRONMENT", "staging")

    assert main(["doctor", EXAMPLE]) == 1

    shown = capsys.readouterr().out.splitlines()
    assert [line.split(":")[0] for line in shown] == ["ok    params", "ok    meta", "FAIL  environment", "skip  sources", "skip  destinations", "skip  snapshots", "ok    fixture"]
    assert shown[3] == "skip  sources: skipped: environment failed"


def test_doctor_fails_a_destination_that_cannot_open_in_its_environment(here: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    (here / "environments.toml").write_text(
        f'[environments.prod]\nsnapshot_root = "runs"\ndata = [{json.dumps(str(FIXTURE))}]\n\n[environments.prod.destinations.targets_file]\nkind = "parquet-table"\nroot = "tables"\n'
    )
    monkeypatch.setenv("FI_ENVIRONMENTS", str(here / "environments.toml"))
    monkeypatch.setenv("FI_ENVIRONMENT", "prod")

    assert main(["doctor", EXAMPLE]) == 1
    assert "FAIL  destinations: LookupError: " in (shown := capsys.readouterr().out)
    assert "parquet-table is a dev stand-in for a SQL table, and is refused in prod" in shown

    assert main(["run", EXAMPLE, *AS_OF]) == 1  # before it loads: nothing saved, and nothing delivered
    assert not any((here / "runs").iterdir())  # doctor made the folder, and the run saved nothing in it
    assert not (here / "tables").exists()
    assert json.loads((here / "termination-log").read_text())["side_effects"] == "none"


def test_describe_says_who_owns_a_model_and_when_it_runs(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["describe", EXAMPLE]) == 0

    meta = json.loads(capsys.readouterr().out)["meta"]
    assert (meta["owner"]["team"], meta["tier"], meta["schedule"], meta["partitioning"], meta["retry_safe"]) == ("Contoso Quant", "standard", "30 6 * * 1-5", "daily", None)
    assert meta["produces"] == ["trellis.example.model_targets"]


def test_manifest_reads_the_environment_from_the_settings_and_refuses_one_flag_alone(here: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    (here / "environments.toml").write_text(
        '[environments.prod]\nsnapshot_root = "${RUNS_ROOT}"\n\n'
        '[environments.prod.sources.warehouse]\nkind = "mssql"\nserver = "sql.contoso.com"\ndatabase = "w"\nauth = "sql"\nuser = "reader"\npassword = "${WAREHOUSE_PASSWORD}"\n\n'
        '[environments.prod.destinations.targets_file]\nkind = "mssql"\nserver = "sql.contoso.com"\ndatabase = "t"\nauth = "sql"\nuser = "writer"\npassword = "${TARGETS_PASSWORD}"\n'
        'table = "staging.targets"\nmode = "replace_as_of"\n'
    )
    monkeypatch.setenv("FI_ENVIRONMENTS", str(here / "environments.toml"))
    monkeypatch.setenv("FI_ENVIRONMENT", "prod")

    assert main(["manifest", EXAMPLE]) == 0

    job = json.loads(capsys.readouterr().out)["jobs"][0]
    assert job["required_env_vars"] == ["FI_ENVIRONMENT", "FI_ENVIRONMENTS", "RUNS_ROOT"]  # the environment's snapshot root, not TRELLIS_SNAPSHOT_ROOT
    assert job["required_secrets"] == ["TARGETS_PASSWORD", "WAREHOUSE_PASSWORD"]
    assert job["retry_safe"] is True  # it replaces its date's rows
    assert main(["manifest", EXAMPLE, "--environment", "prod"]) == 1


def test_a_model_without_params_runs_with_none_and_a_param_given_to_it_fails(here: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (data := here / "data").mkdir()
    (data / "positions.csv").write_text("portfolio_id,item_id,amount\nP1,A,1\n")
    (data / "items.csv").write_text("item_id,score\nA,1\n")
    run = ["run", "toys.paramless", "--data", str(data), "--as-of", "2026-10-16", "--portfolios", "P1", "--no-deliver"]

    assert main(run) == 0
    assert main([*run, "--param", "pick=B"]) == 1
    assert "have no field 'pick'" in capsys.readouterr().err
