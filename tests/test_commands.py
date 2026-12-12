"""The commands a quant and an agent reach for between runs: `run --fixture` with `--param`, `show` and `diff` of saved
runs by `latest` and `prev`, `doctor`, `regress`'s exit code, and `manifest`'s environment; none that only reads writes
the termination log."""

import json
import signal
from decimal import Decimal
from pathlib import Path

import pandas as pd
import pytest
from fi_core.status import STATUS_PATH_ENV
from fi_core.storage import Root

import trellis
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
    monkeypatch.setenv(STATUS_PATH_ENV, str(tmp_path / "termination-log"))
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
    assert "no run solved under snapshots" in capsys.readouterr().err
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

    assert "has no field 'tops'; available fields: ['min_score', 'top']" in capsys.readouterr().err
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

    assert main(["run", EXAMPLE, "--publish", *AS_OF]) == 1  # before it loads: nothing saved, and nothing delivered
    assert not any((here / "runs").iterdir())  # doctor made the folder, and the run saved nothing in it
    assert not (here / "tables").exists()
    assert json.loads((here / "termination-log").read_text())["side_effects"] == "none"
    assert main(["run", EXAMPLE, *AS_OF]) == 0  # dry-run by default: renders without preflighting or delivering
    assert not (here / "tables").exists()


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
    run = ["run", "toys.paramless", "--data", str(data), "--as-of", "2026-10-16", "--portfolios", "P1"]

    assert main(run) == 0
    assert main([*run, "--param", "pick=B"]) == 1
    assert "has no field 'pick'" in capsys.readouterr().err


def test_version_list_sigterm_restore_workers_validation_and_publish_guard(here: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # --version prints installed version
    with pytest.raises(SystemExit) as exited:
        main(["--version"])
    assert exited.value.code == 0
    assert trellis.__version__ in capsys.readouterr().out

    # trellis list succeeds cleanly
    assert main(["list"]) == 0
    capsys.readouterr()

    # SIGTERM handler is restored after main() finishes
    original_handler = signal.getsignal(signal.SIGTERM)
    assert main(["run", EXAMPLE, "--fixture"]) == 0
    assert signal.getsignal(signal.SIGTERM) is original_handler

    # --workers 0 fails cleanly
    assert main(["run", EXAMPLE, "--fixture", "--workers", "0"]) == 1
    assert ">= 1" in capsys.readouterr().err

    # --publish refused with --fixture, --data, or --patches
    assert main(["run", EXAMPLE, "--fixture", "--publish"]) == 1
    assert "--publish cannot be combined" in capsys.readouterr().err
    assert main(["run", EXAMPLE, "--data", str(FIXTURE), "--publish"]) == 1
    assert "--publish cannot be combined" in capsys.readouterr().err
    (patch := here / "p").mkdir()
    assert main(["run", EXAMPLE, "--patches", str(patch), "--publish"]) == 1
    assert "--publish cannot be combined" in capsys.readouterr().err


def test_cli_auto_loads_dotenv_supports_env_file_override_and_os_environ_precedence(here: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    (here / "pyproject.toml").write_text('[project]\nname = "demo"\n')
    (here / "env.toml").write_text(f'[environments.dev]\nsnapshot_root = "snaps_dev"\ndata = [{json.dumps(str(FIXTURE))}]\n')
    (here / "env_alt.toml").write_text(f'[environments.alt]\nsnapshot_root = "snaps_alt"\ndata = [{json.dumps(str(FIXTURE))}]\n')
    (here / ".env").write_text("FI_ENVIRONMENTS=env.toml\nFI_ENVIRONMENT=dev\nTRELLIS_WORKERS=2\n")
    (here / ".env.alt").write_text("FI_ENVIRONMENTS=env_alt.toml\nFI_ENVIRONMENT=alt\n")

    # Auto-loads .env at repo root
    assert main(["run", EXAMPLE, *AS_OF]) == 0
    assert (here / "snaps_dev").is_dir()
    run_info = json.loads((next((here / "snaps_dev").iterdir()) / "run.json").read_text())
    assert (run_info["environment"], run_info["workers"]) == ("dev", 2)

    # os.environ wins over .env
    monkeypatch.setenv("TRELLIS_WORKERS", "1")
    assert main(["run", EXAMPLE, *AS_OF]) == 0
    latest_dir = max((here / "snaps_dev").iterdir())
    assert json.loads((latest_dir / "run.json").read_text())["workers"] == 1

    # Explicit --env-file overrides auto-loaded .env
    assert main(["--env-file", str(here / ".env.alt"), "run", EXAMPLE, *AS_OF]) == 0
    assert (here / "snaps_alt").is_dir()

    # Missing explicit --env-file fails fast
    assert main(["--env-file", str(here / ".env.missing"), "run", EXAMPLE, "--fixture"]) == 1
    assert "there is no file" in capsys.readouterr().err


def test_show_preserves_multiple_rejection_reasons_and_data_load_regress_local_fallback_and_snapshot_root(here: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Local fallback: load, --data RUN_ID, and regress all work against ./snapshots with no env set
    custom_root = here / "custom_snaps"
    assert main(["load", EXAMPLE, "--data", str(FIXTURE), *AS_OF]) == 0
    loaded_id = next((here / "snapshots").iterdir()).name

    # Paramless `trellis load` snapshot can be replayed with --params (lazy Snapshot.params) and used as --data RUN_ID
    assert main(["replay", loaded_id, "--params", str(Path(trellis.__file__).parent / "example" / "params" / "default.json")]) == 0
    assert main(["run", EXAMPLE, "--data", loaded_id, *AS_OF]) == 0
    # And --snapshot-root routes snapshots to an explicit root across run/show/runs
    assert main(["run", EXAMPLE, "--fixture", "--snapshot-root", str(custom_root)]) == 0
    custom_id = next(custom_root.iterdir()).name
    capsys.readouterr()
    assert main(["show", custom_id, "--snapshot-root", str(custom_root), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["run_id"] == custom_id
    assert main(["runs", "--snapshot-root", str(custom_root)]) == 0
    assert custom_id in capsys.readouterr().out

    # Multi-reason rejection preserved in both JSON and text output of `trellis show`
    reasons_file = custom_root / custom_id / "reasons.parquet"
    pd.DataFrame({"portfolio_id": ["P1", "P1"], "reason": ["first reason", "second reason"]}).to_parquet(reasons_file, index=False)
    capsys.readouterr()
    assert main(["show", custom_id, "--snapshot-root", str(custom_root), "--json"]) == 0
    shown_json = json.loads(capsys.readouterr().out)
    assert shown_json["rejected"] == {"P1": ["first reason", "second reason"]}
    assert main(["show", custom_id, "--snapshot-root", str(custom_root)]) == 0
    shown_text = capsys.readouterr().out
    assert "first reason" in shown_text
    assert "second reason" in shown_text

    # regress falls back to ./snapshots cleanly (0 original runs -> exit 0)
    assert main(["regress", EXAMPLE]) == 0


def test_diff_handles_atol_rtol_keyless_dropped_tables_columns_group_metrics_and_unsolved_runs(served: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["run", EXAMPLE, *AS_OF]) == 0
    assert main(["run", EXAMPLE, *AS_OF]) == 0
    snaps = sorted((served / "snapshots").iterdir())
    first, second = snaps[0], snaps[1]

    # Small numeric drift passes under --atol / --rtol and fails at 0.0
    targets_path = second / "results" / "targets.parquet"
    targets = pd.read_parquet(targets_path)
    targets.assign(amount=targets["amount"] + 1e-5).to_parquet(targets_path, index=False)
    assert main(["diff", str(first), str(second)]) == 5
    assert main(["diff", str(first), str(second), "--atol", "1e-4"]) == 0
    assert main(["diff", str(first), str(second), "--rtol", "1e-4"]) == 0

    # Keyless table (no fi.key metadata) and added/dropped table + added column + one-sided group_metrics
    pd.DataFrame({"portfolio_id": ["P1"], "extra": [1.0]}).to_parquet(second / "results" / "only_after.parquet", index=False)
    pd.DataFrame({"group_id": ["g1"], "metric": ["score"], "value": [1.0]}).to_parquet(second / "group_metrics.parquet", index=False)
    capsys.readouterr()
    assert main(["diff", str(first), str(second), "--atol", "1e-4"]) == 5
    out = capsys.readouterr().out
    assert "only_after:" in out
    assert "group_metrics:" in out

    # Unsolved snapshot is rejected cleanly by diff
    assert main(["load", EXAMPLE, *AS_OF]) == 0
    loaded_snap = max((served / "snapshots").iterdir())
    capsys.readouterr()
    assert main(["diff", str(first), str(loaded_snap)]) == 1
    assert "has state 'loaded' and did not solve" in capsys.readouterr().err


def test_param_overrides_preserve_numeric_string_and_decimal_precision() -> None:
    import types  # noqa: PLC0415

    from trellis import models  # noqa: PLC0415
    from trellis.runs import read_params, with_overrides  # noqa: PLC0415

    class TypedParams(trellis.Params):
        code: str = "00001"
        rate: Decimal = Decimal("0.01")

    class EmptyData(trellis.Datasets):
        pass

    class EmptyResults(trellis.Results):
        pass

    mod = types.ModuleType("typed_params_toy")
    mod.Params = TypedParams  # ty: ignore[missing-attribute]
    mod.Data = EmptyData  # ty: ignore[missing-attribute]
    mod.Results = EmptyResults  # ty: ignore[missing-attribute]
    mod.solve = lambda _p, _s, _pr: EmptyResults()  # ty: ignore[missing-attribute]
    loaded = models.read("typed_params_toy", mod)

    updated = with_overrides(loaded, {}, {"code": "00123", "rate": "0.1234567890123456789"})
    validated, _ = read_params(loaded, updated)
    assert isinstance(validated, TypedParams)
    assert validated.code == "00123"
    assert validated.rate == Decimal("0.1234567890123456789")


def test_publish_preflight_excludes_reviewed_destinations_and_paramless_load_sweeps(here: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import sys  # noqa: PLC0415
    import types  # noqa: PLC0415

    from trellis.example import model as ex  # noqa: PLC0415
    from trellis.publish import read_statuses  # noqa: PLC0415

    # Model with required Params (no defaults) and both an auto output + reviewed=True output
    class StrictParams(trellis.Params):
        top: int
        min_score: float

    class MixedOutputs(trellis.Outputs):
        report = trellis.Output(lambda _r: {"ok": True}, to="report_dest")
        oms = trellis.Output(lambda _r: {"ok": True}, to="missing_oms_dest", reviewed=True)

    mod = types.ModuleType("reviewed_cli_toy")
    mod.__file__ = ex.__file__
    mod.Params = StrictParams  # ty: ignore[missing-attribute]
    mod.Data = ex.Data  # ty: ignore[missing-attribute]
    mod.Results = ex.Results  # ty: ignore[missing-attribute]
    mod.Metrics = ex.Metrics  # ty: ignore[missing-attribute]
    mod.Outputs = MixedOutputs  # ty: ignore[missing-attribute]
    mod.prepare_run = ex.prepare_run  # ty: ignore[missing-attribute]
    mod.prepare_portfolio = ex.prepare_portfolio  # ty: ignore[missing-attribute]
    mod.solve = ex.solve  # ty: ignore[missing-attribute]
    monkeypatch.setitem(sys.modules, "reviewed_cli_toy", mod)

    # Environment defines ONLY report_dest (NOT missing_oms_dest)
    (here / "environments.toml").write_text(f'[environments.prod]\nsnapshot_root = "snaps"\ndata = [{json.dumps(str(FIXTURE))}]\n\n[environments.prod.destinations.report_dest]\nkind = "noop"\n')
    monkeypatch.setenv("FI_ENVIRONMENTS", str(here / "environments.toml"))
    monkeypatch.setenv("FI_ENVIRONMENT", "prod")
    (here / "p.json").write_text('{"top": 2, "min_score": 0.0}')

    # trellis run --publish succeeds without failing preflight on missing_oms_dest, delivers report (skipped), leaves oms rendered
    assert main(["run", "reviewed_cli_toy", "--params", str(here / "p.json"), "--publish", *AS_OF]) == 0
    saved = next((here / "snaps").iterdir())
    statuses = read_statuses(Root.at(saved))
    assert statuses["report"].state == "skipped"
    assert statuses["oms"].state == "rendered"

    # Paramless trellis load on model with required Params can be swept with explicit params=[...] (lazy Snapshot.params)
    assert main(["load", "reviewed_cli_toy", *AS_OF]) == 0
    loaded_dir = max((here / "snaps").iterdir())
    table = trellis.sweep(mod, str(loaded_dir), params=[{"top": 1, "min_score": 0.0}, {"top": 2, "min_score": 0.0}], env_file=None)
    assert len(table) == 4


def test_diff_cannot_hide_a_status_change_behind_a_table_named_portfolios(served: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["run", EXAMPLE, *AS_OF]) == 0
    assert main(["run", EXAMPLE, *AS_OF]) == 0
    first, second = sorted((served / "snapshots").iterdir())
    for folder in (first, second):
        pd.DataFrame({"portfolio_id": ["P1"], "size": [1.0]}).to_parquet(folder / "results" / "portfolios.parquet", index=False)
    statuses = pd.read_parquet(second / "portfolios.parquet")
    statuses.loc[0, "status"] = "rejected"
    statuses.to_parquet(second / "portfolios.parquet", index=False)
    capsys.readouterr()
    assert main(["diff", str(first), str(second), "--atol", "0.01"]) == 5
    out = capsys.readouterr()
    assert "results/portfolios:" in out.out
    assert "without tolerances" in out.err
