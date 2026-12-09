import json
from datetime import time
from pathlib import Path

import pytest
from fi_core import environments
from fi_job_contract import EXIT_INVALID_DATA, EXIT_OK, EXIT_PARTIAL_REJECTED, TERMINATION_LOG_ENV, load_manifest, parse_termination_status
from pydantic import ValidationError
from toys.basic import ITEMS, POSITIONS

import trellis
from trellis import manifest, models
from trellis.cli import main
from trellis.settings import Settings
from trellis.testing import frame

HELD = frame(POSITIONS, {"portfolio_id": "P1", "item_id": "A"}, {"portfolio_id": "P2", "item_id": "A"}, default={"amount": 1.0})
ITEMS_FRAME = frame(ITEMS, {"item_id": "A", "score": 1.0}, {"item_id": "B", "score": 2.0})


def params(tmp_path: Path, **values: object) -> Path:
    path = tmp_path / "params.json"
    path.write_text(json.dumps(values), encoding="utf-8")
    return path


def test_trellis_termination_log_records_done_status_for_ok_partial_rejected_and_all_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data = tmp_path / "data"
    data.mkdir()
    HELD.to_csv(data / "positions.csv", index=False)
    ITEMS_FRAME.to_parquet(data / "items.parquet", index=False)
    status_file = tmp_path / "termination-log"
    monkeypatch.setenv("TRELLIS_SNAPSHOT_ROOT", str(tmp_path / "snapshots"))
    monkeypatch.setenv(TERMINATION_LOG_ENV, str(status_file))
    base = ["run", "toys.basic", "--data", str(data), "--as-of", "2026-10-16", "--portfolios", "P1", "P2", "--params"]

    assert main([*base, str(params(tmp_path))]) == EXIT_OK
    ok_status = parse_termination_status(status_file.read_text(encoding="utf-8"))
    assert ok_status is not None
    assert ok_status.framework == "trellis"
    assert ok_status.outcome == "ok"
    assert ok_status.partition == "2026-10-16"
    assert ok_status.side_effects == "none"  # the model has no outputs: nothing left the run

    assert main([*base, str(params(tmp_path, reject=["P1"]))]) == EXIT_PARTIAL_REJECTED
    partial_status = parse_termination_status(status_file.read_text(encoding="utf-8"))
    assert partial_status is not None
    assert partial_status.outcome == "partial_rejected"
    assert partial_status.exit_code == EXIT_PARTIAL_REJECTED

    assert main([*base, str(params(tmp_path, reject=["P1", "P2"]))]) == EXIT_INVALID_DATA
    all_rejected = parse_termination_status(status_file.read_text(encoding="utf-8"))
    assert all_rejected is not None
    assert all_rejected.outcome == "invalid_data"
    assert all_rejected.exit_code == EXIT_INVALID_DATA


def test_trellis_manifest_emits_valid_v2_contract_and_extracts_env_vars(tmp_path: Path) -> None:
    env_file = tmp_path / "environments.toml"
    env_file.write_text(
        """
[environments.prod.sources.mssql]
kind = "mssql"
connection_string = "${POSITIONS_CONN_STR}"

[environments.prod.sources.oracle]
kind = "oracle"
dsn = "${ITEMS_DSN}"
user = "${ITEMS_USER}"
password = "${ITEMS_PASSWORD}"
""",
        encoding="utf-8",
    )
    out = tmp_path / "manifest.json"
    code = main(["manifest", "toys.basic", "--environments", str(env_file), "--environment", "prod", "--image", "contoso.azurecr.io/sma@sha256:abc123", "--repo", "contoso-sma", "--output", str(out)])
    assert code == 0
    loaded = load_manifest(out.read_bytes())
    assert loaded.schema_version == "2"
    assert loaded.framework == "trellis"
    assert loaded.repo == "contoso-sma"
    assert len(loaded.jobs) == 1
    entry = loaded.jobs[0]
    assert entry.args[0] == "run"
    assert entry.date_arg == "--as-of"
    assert entry.retry_safe is True  # no Meta says otherwise, and it delivers nothing
    assert entry.compute_profile == "optimizer"
    assert entry.sources == ("mssql", "oracle")
    assert "POSITIONS_CONN_STR" in entry.required_secrets
    assert "ITEMS_PASSWORD" in entry.required_secrets
    assert "ITEMS_USER" in entry.required_secrets  # fail-closed: `user` is not a key known to be safe
    assert set(entry.required_env_vars) == {"FI_ENVIRONMENT", "FI_ENVIRONMENTS", "TRELLIS_SNAPSHOT_ROOT"}

    built = manifest.build_manifest([models.load("toys.basic")], repo="contoso-sma")
    assert built["schema_version"] == "2"


def test_trellis_meta_rejects_schedule_plus_consumes_and_bad_uris() -> None:
    owner = trellis.Owner(team="Contoso Quant", primary="alice", slack="#contoso-alerts")
    runbook = trellis.Runbook(impact="Morning orders delayed.", steps=("Check snapshot.",))
    valid = trellis.Meta(owner=owner, tier="critical", sla=trellis.Sla(deadline=time(6, 45)), runbook=runbook, consumes=("prices_eod",))
    assert valid.retry_safe is None  # the framework derives it from the outputs
    assert valid.compute_profile is None  # trellis.meta.COMPUTE_PROFILE, where the manifest needs one

    with pytest.raises(ValidationError, match="sets schedule and consumes"):
        trellis.Meta(owner=owner, tier="standard", runbook=runbook, schedule="30 6 * * 1-5", consumes=("prices_eod",))

    with pytest.raises(ValidationError, match="asset URI"):
        trellis.Meta(owner=owner, tier="standard", runbook=runbook, produces=("fi://bad/{date}",))


def test_trellis_manifest_classifies_credentials_and_unknown_variables_as_secrets(tmp_path: Path) -> None:
    env_file = tmp_path / "environments.toml"
    env_file.write_text(
        """
[environments.prod.sources.mssql]
kind = "mssql"
connection_string = "${CUSTOM_VAR}"

[environments.prod.sources.oracle]
kind = "oracle"
dsn = "${ORACLE_DSN}"
password = "${ORACLE_PWD}"
host = "${ITEMS_HOST}"
""",
        encoding="utf-8",
    )
    env = environments.read(str(env_file), "prod")

    entry = manifest.build_repo_manifest([models.load("toys.basic")], env=env, repo="contoso-sma").jobs[0]

    assert {"ORACLE_PWD", "ORACLE_DSN", "CUSTOM_VAR"} <= set(entry.required_secrets)
    assert not {"ORACLE_PWD", "ORACLE_DSN", "CUSTOM_VAR"} & set(entry.required_env_vars)
    assert "ITEMS_HOST" in entry.required_env_vars


def test_environments_rejects_an_unknown_key_in_a_section(tmp_path: Path) -> None:
    env_file = tmp_path / "environments.toml"
    env_file.write_text('[environments.prod]\nprovider = "warehouse"\n\n[environments.prod.proivders]\n', encoding="utf-8")

    with pytest.raises(ValueError, match=r"unknown keys \['proivders'\]"):
        environments.read(str(env_file), "prod")


def test_environments_reads_a_firm_wide_file_shared_with_etl_framework(tmp_path: Path) -> None:
    env_file = tmp_path / "environments.toml"
    env_file.write_text(
        """
[environments.prod]
snapshot_root = "abfs://runs@contoso.dfs.core.windows.net/trellis"

[environments.prod.alerting]
default_channel = "#contoso-alerts"

[environments.prod.sources.warehouse]
kind = "mssql"
connection_string = "${WAREHOUSE_CONNECTION_STRING}"

[environments.prod.destinations.warehouse]
kind = "mssql"
connection_string = "${WAREHOUSE_CONNECTION_STRING}"

[environments.prod.destinations.ledger]
kind = "oracle"
dsn = "${LEDGER_DSN}"

[environments.prod.destinations.orders]
kind = "mssql-table"
connection_string = "${WAREHOUSE_CONNECTION_STRING}"
table = "dbo.orders"
""",
        encoding="utf-8",
    )

    env = environments.read(str(env_file), "prod")

    assert set(env.sources) == {"warehouse"}
    assert {name: definition["kind"] for name, definition in env.destinations.items()} == {"warehouse": "mssql", "ledger": "oracle", "orders": "mssql-table"}


def test_settings_prefer_the_firm_wide_environments_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("FI_ENVIRONMENTS", "FI_ENVIRONMENT", "TRELLIS_ENVIRONMENTS", "TRELLIS_ENVIRONMENT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TRELLIS_ENVIRONMENTS", "trellis.toml")
    monkeypatch.setenv("FI_ENVIRONMENT", "qa")
    assert (Settings().environments, Settings().environment) == ("trellis.toml", "qa")

    monkeypatch.setenv("FI_ENVIRONMENTS", "contoso_envs:environments.toml")
    monkeypatch.setenv("TRELLIS_ENVIRONMENT", "prod")
    assert (Settings().environments, Settings().environment) == ("contoso_envs:environments.toml", "qa")  # FI_* wins over TRELLIS_*
    assert Settings(environments="explicit.toml").environments == "explicit.toml"
