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


@pytest.fixture
def here(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A folder to run in, with no environment and no snapshot root set, and the termination log in it."""
    for name in ("FI_ENVIRONMENTS", "FI_ENVIRONMENT", "TRELLIS_ENVIRONMENTS", "TRELLIS_ENVIRONMENT", "TRELLIS_SNAPSHOT_ROOT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(TERMINATION_LOG_ENV, str(tmp_path / "termination-log"))
    return tmp_path


@pytest.mark.usefixtures("here")
def test_a_fixture_run_takes_the_models_fixture_and_default_params_delivers_nothing_and_saves_here(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["run", EXAMPLE, "--fixture", "--param", "top=1"]) == 0

    shown = capsys.readouterr().out
    assert "rendered, not delivered" in shown
    assert main(["show", "latest", "--json"]) == 0
    run = json.loads(capsys.readouterr().out)
    assert (run["model"], run["as_of_date"], run["portfolios"]) == (EXAMPLE, "2026-10-16", {"accepted": 2, "rejected": 0})
    assert run["outputs"] == {"targets": {"state": "rendered", "destination": "targets_file", "error": None}}
    assert Path(run["location"]).parent == Path("snapshots")


def test_a_param_that_names_no_field_fails_naming_the_fields(here: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["run", EXAMPLE, "--fixture", "--param", "tops=1"]) == 1

    assert "have no field 'tops'; they have ['min_score', 'top']" in capsys.readouterr().err
    assert not (here / "snapshots").exists()


def test_diff_compares_prev_with_latest_and_exits_5_when_a_result_changed(here: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["run", EXAMPLE, "--fixture"]) == 0
    assert main(["run", EXAMPLE, "--fixture"]) == 0
    capsys.readouterr()
    log = (here / "termination-log").read_text()

    assert main(["diff", "prev", "latest"]) == 0
    assert main(["run", EXAMPLE, "--fixture", "--param", "top=1"]) == 0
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


def test_regress_exits_5_when_todays_code_changes_a_result(here: Path) -> None:
    assert main(["run", EXAMPLE, "--fixture"]) == 0
    targets = next((here / "snapshots").glob("*/results/targets.parquet"))
    saved = pd.read_parquet(targets)
    assert main(["regress", EXAMPLE, "--snapshots", "snapshots"]) == 0

    saved.assign(amount=saved["amount"] + 1.0).to_parquet(targets, index=False)
    assert main(["regress", EXAMPLE, "--snapshots", "snapshots", "--samples", "1"]) == 5


def test_doctor_checks_what_a_run_needs_and_says_what_is_missing(here: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["doctor", EXAMPLE]) == 1  # no snapshot root anywhere
    assert "FAIL  snapshots: ValueError: set TRELLIS_SNAPSHOT_ROOT" in capsys.readouterr().out

    (here / "environments.toml").write_text('[environments.dev]\nsnapshot_root = "runs"\n\n[environments.dev.destinations.targets_file]\nkind = "noop"\n')
    monkeypatch.setenv("FI_ENVIRONMENTS", str(here / "environments.toml"))
    monkeypatch.setenv("FI_ENVIRONMENT", "dev")
    assert main(["doctor", EXAMPLE]) == 1

    shown = capsys.readouterr().out
    assert "ok    params:" in shown
    assert "ok    snapshots: runs, writable" in shown
    assert "ok    variables: none needed" in shown
    assert "ok    destinations: targets_file" in shown
    assert "FAIL  sources: LookupError:" in shown
    assert "does not define warehouse" in shown
    assert not (here / "termination-log").exists()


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
