"""`Meta.schedules`, the standard run labels, the jobs `trellis manifest` emits for them, and the params each job runs
with."""

import dataclasses
import json
from datetime import time
from pathlib import Path

import pytest
from fi_core.manifest import Manifest
from fi_core.meta import Asset
from pydantic import ValidationError

import trellis
from trellis import manifest, models, snapshots
from trellis.testing import check_manifest, check_meta

OWNER = trellis.Owner(team="Contoso Quant", primary="alice", slack="#contoso-alerts")
RUNBOOK = trellis.Runbook(impact="Morning orders delayed.", steps=("Check snapshot.",))
CRON = "30 6 * * 1-5"


def meta(**fields: object) -> trellis.Meta:
    return trellis.Meta.model_validate({"owner": OWNER, "tier": "critical", "runbook": RUNBOOK, "sla": trellis.Sla(deadline=time(7, 0)), **fields})


def repo_model(tmp_path: Path, model_meta: trellis.Meta | None, params: dict[str, object] | None = None) -> models.LoadedModel:
    """`toys.basic` as the model `basic` of a repo in `tmp_path`, with `params`, by path under its folder, written."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "contoso-sma"\n', encoding="utf-8")
    directory = tmp_path / "models" / "basic"
    (directory / "params").mkdir(parents=True)
    for relative, values in (params or {}).items():
        path = tmp_path / relative if relative.startswith("models/") else directory / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(values), encoding="utf-8")
    return dataclasses.replace(models.load("toys.basic"), name="basic", directory=directory, meta=model_meta)


TWO_SCHEDULES = meta(
    compute_profile="optimizer",
    timeout_minutes=60,
    schedules=(
        trellis.Schedule(name="morning", cron=CRON, params="params/morning.json", portfolios=("P1", "P2"), description="Morning rebalance."),
        trellis.Schedule(name="eod", consumes=("prices_eod",), params="models/shared/params/eod.json", sla=trellis.Sla(deadline=time(18, 30)), timeout_minutes=15, compute_profile="small"),
    ),
)


def test_a_single_schedule_meta_emits_one_job_labelled_scheduled_with_its_model_name(tmp_path: Path) -> None:
    model = repo_model(tmp_path, meta(schedule=CRON))

    (job,) = manifest.build_repo_manifest([model]).jobs

    assert job.name == "basic"
    assert job.args == ("run", "basic", "--publish", "--params", "models/basic/params/default.json", "--label", "run_kind=scheduled", "--label", "schedule=basic")
    assert job.schedule == CRON
    assert job.sla is not None
    assert job.sla.deadline == time(7)


def test_a_model_without_meta_still_labels_its_job_scheduled() -> None:
    (job,) = manifest.build_repo_manifest([models.load("toys.basic")]).jobs

    assert job.args[-4:] == ("--label", "run_kind=scheduled", "--label", "schedule=toys.basic")
    assert (job.owner, job.runbook, job.sla) == (None, None, None)


def test_schedules_emit_one_job_each_ordered_by_name_with_their_overrides_and_round_trip(tmp_path: Path) -> None:
    model = repo_model(tmp_path, TWO_SCHEDULES)

    built = manifest.build_repo_manifest([model], repo="contoso-sma")
    eod, morning = Manifest.model_validate_json(built.model_dump_json(indent=2)).jobs

    assert (eod.name, morning.name) == ("basic_eod", "basic_morning")
    assert morning.args == (
        "run", "basic", "--publish", "--params", "models/basic/params/morning.json", "--portfolios", "P1", "P2", "--label", "run_kind=scheduled", "--label", "schedule=basic_morning",
    )  # fmt: skip
    assert eod.args == ("run", "basic", "--publish", "--params", "models/shared/params/eod.json", "--label", "run_kind=scheduled", "--label", "schedule=basic_eod")
    assert (morning.schedule, morning.consumes) == (CRON, ())
    assert (eod.schedule, eod.consumes) == (None, (Asset.declared("prices_eod"),))
    assert (morning.compute_profile, morning.timeout_minutes) == ("optimizer", 60)
    assert (eod.compute_profile, eod.timeout_minutes) == ("small", 15)
    assert morning.sla is not None
    assert eod.sla is not None
    assert (morning.sla.deadline, eod.sla.deadline) == (time(7), time(18, 30))
    assert built.jobs == manifest.build_repo_manifest([model], repo="contoso-sma").jobs  # deterministic


@pytest.mark.parametrize(
    ("fields", "match"),
    [
        ({"schedule": CRON, "schedules": ({"name": "morning", "cron": CRON},)}, "sets schedule and schedules"),
        ({"consumes": ("prices_eod",), "schedules": ({"name": "morning", "cron": CRON},)}, "sets consumes and schedules"),
        ({"schedules": ({"name": "morning", "cron": CRON}, {"name": "morning", "consumes": ("prices_eod",)})}, r"repeats the names \['morning'\]"),
        ({"schedules": ({"name": "morning", "cron": CRON, "consumes": ("prices_eod",)},)}, "both cron and consumes"),
        ({"schedules": ({"name": "morning"},)}, "sets neither cron and consumes"),
        ({"schedules": ({"name": "Morning Run", "cron": CRON},)}, "must match"),
        ({"schedules": ({"name": "morning", "cron": "30 6 * *"},)}, "must have 5 fields"),
        ({"schedules": ({"name": "morning", "consumes": ("Bad Asset",)},)}, "asset name"),
        ({"schedules": ({"name": "morning", "cron": CRON, "timeout_minutes": 0},)}, "greater than 0"),
    ],
)
def test_meta_rejects_conflicting_or_invalid_schedules(fields: dict[str, object], match: str) -> None:
    with pytest.raises(ValidationError, match=match):
        meta(**fields)


def test_resolve_scheduled_params_validates_each_jobs_params_with_defaults(tmp_path: Path) -> None:
    single = repo_model(tmp_path / "single", meta(schedule=CRON), {"params/default.json": {"pick": "B"}})
    multi = repo_model(tmp_path / "multi", TWO_SCHEDULES, {"params/morning.json": {"reject": ["P2"]}, "models/shared/params/eod.json": {}})

    assert manifest.resolve_scheduled_params(single) == {"basic": {"pick": "B", "fail": [], "reject": []}}
    assert manifest.resolve_scheduled_params(multi) == {"basic_eod": {"pick": "A", "fail": [], "reject": []}, "basic_morning": {"pick": "A", "fail": [], "reject": ["P2"]}}


def test_resolve_scheduled_params_raises_for_a_missing_or_invalid_params_file(tmp_path: Path) -> None:
    missing = repo_model(tmp_path / "missing", TWO_SCHEDULES, {"params/morning.json": {}})
    invalid = repo_model(tmp_path / "invalid", meta(schedule=CRON), {"params/default.json": {"pick": "A", "unknown": 1}})

    with pytest.raises(FileNotFoundError, match="job 'basic_eod'"):
        manifest.resolve_scheduled_params(missing)
    with pytest.raises(ValidationError, match="unknown") as raised:
        manifest.resolve_scheduled_params(invalid)
    assert any("job 'basic'" in note for note in raised.value.__notes__)


def test_the_standard_labels_are_exported_from_trellis_and_snapshots() -> None:
    assert frozenset({"run_kind", "schedule", "triggered_by", "orchestrator_run_id", "request_id"}) == trellis.STANDARD_LABELS
    assert (trellis.RUN_KIND_LABEL, trellis.SCHEDULE_LABEL) == ("run_kind", "schedule")
    assert (trellis.TRIGGERED_BY_LABEL, trellis.ORCHESTRATOR_RUN_ID_LABEL, trellis.REQUEST_ID_LABEL) == ("triggered_by", "orchestrator_run_id", "request_id")
    assert snapshots.STANDARD_LABELS is trellis.STANDARD_LABELS
    assert snapshots.RunKind is trellis.RunKind
    assert trellis.RunKind.__value__.__args__ == ("scheduled", "on_demand", "what_if", "scenario", "sandbox")


def bare_model(tmp_path: Path, model_meta: trellis.Meta | None) -> models.LoadedModel:
    """`toys.paramless`, a model without `Params`, as the model `bare` of a repo in `tmp_path`, with no params file."""
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "contoso-sma"\n', encoding="utf-8")
    (directory := tmp_path / "models" / "bare").mkdir(parents=True)
    return dataclasses.replace(models.load("toys.paramless"), name="bare", directory=directory, meta=model_meta)


def test_a_model_without_params_schedules_its_defaults_and_its_manifest_names_no_params_file(tmp_path: Path) -> None:
    model = bare_model(tmp_path, meta(schedule=CRON))

    (job,) = manifest.build_repo_manifest([model]).jobs

    assert job.args == ("run", "bare", "--publish", "--label", "run_kind=scheduled", "--label", "schedule=bare")
    assert manifest.resolve_scheduled_params(model) == {"bare": {}}
    check_meta(model)
    check_manifest(model)


def test_a_model_without_params_still_needs_a_params_file_a_schedule_names(tmp_path: Path) -> None:
    model = bare_model(tmp_path, meta(schedules=(trellis.Schedule(name="eod", cron=CRON, params="params/eod.json"),)))

    with pytest.raises(FileNotFoundError, match=r"names params 'params/eod\.json'"):
        manifest.resolve_scheduled_params(model)


def test_a_model_with_params_needs_its_default_params_file(tmp_path: Path) -> None:
    model = repo_model(tmp_path, meta(schedule=CRON))

    with pytest.raises(FileNotFoundError, match=r"names params 'params/default\.json'"):
        manifest.resolve_scheduled_params(model)


def test_manifest_hyphenated_model_params_reviewed_exclusion_timezone_and_half_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Covers: hyphenated model params path derived from model.directory, reviewed=True excluded from manifest
    destinations/secrets/retry_safe, schedule_timezone emitted, half-configured env fails loudly, duplicate jobs fail."""
    from fi_core import environments  # noqa: PLC0415

    (tmp_path / "pyproject.toml").write_text('[project]\nname = "contoso-sma"\n', encoding="utf-8")
    directory = tmp_path / "models" / "real_income"
    (directory / "params").mkdir(parents=True)
    (directory / "params" / "default.json").write_text("{}", encoding="utf-8")

    class MixedOutputs(trellis.Outputs):
        report = trellis.Output(lambda _r: {"ok": True}, to="report_file")
        oms = trellis.Output(lambda _r: {"ok": True}, to="oms_secret_dest", reviewed=True)

    tz_meta = meta(
        schedules=(
            trellis.Schedule(name="morning", cron=CRON, timezone="America/New_York", params="params/default.json"),
            trellis.Schedule(name="eod", consumes=("prices_eod",), params="params/default.json"),
        )
    )
    model = dataclasses.replace(models.load("toys.basic"), name="real-income", directory=directory, meta=tz_meta, outputs=MixedOutputs)

    env_file = tmp_path / "environments.toml"
    env_file.write_text(
        '[environments.prod]\nsnapshot_root = "snaps"\n\n'
        '[environments.prod.destinations.report_file]\nkind = "noop"\n\n'
        '[environments.prod.destinations.oms_secret_dest]\nkind = "mssql"\nserver = "sql.contoso.com"\ndatabase = "oms"\n'
        'auth = "sql"\nuser = "oms_writer"\npassword = "${OMS_SECRET_PWD}"\ntable = "oms.orders"\nmode = "append"\n'
    )
    env = environments.read(str(env_file), "prod")

    built = manifest.build_repo_manifest([model], env=env, repo="contoso-sma")
    eod, morning = built.jobs
    assert "--params" in morning.args
    assert morning.args[morning.args.index("--params") + 1] == "models/real_income/params/default.json"
    assert morning.schedule_timezone == "America/New_York"
    assert eod.schedule_timezone is None
    assert eod.consumes == (Asset.declared("prices_eod"),)
    # reviewed=True destination excluded from automated destinations, secrets, and retry_safe
    assert morning.destinations == ("report_file",)
    assert "OMS_SECRET_PWD" not in morning.required_secrets
    assert morning.retry_safe is True
    assert Asset.output(model.name, "oms") not in morning.produces
    assert Asset.output(model.name, "report") in morning.produces
    for mode in ("replace_batch", "replace_portfolios"):
        changed = dataclasses.replace(env, destinations={"report_file": {"kind": "parquet-table", "root": "orders", "mode": mode}})
        assert not manifest.build_repo_manifest([model], env=changed, repo="contoso-sma").jobs[0].retry_safe

    # Half-configured FI_ENVIRONMENTS without FI_ENVIRONMENT fails loudly in export_manifest
    monkeypatch.setenv("FI_ENVIRONMENTS", str(env_file))
    monkeypatch.delenv("FI_ENVIRONMENT", raising=False)
    monkeypatch.delenv("TRELLIS_ENVIRONMENT", raising=False)
    with pytest.raises(ValueError, match="FI_ENVIRONMENT"):
        manifest.export_manifest(["toys.basic"])

    # Duplicate job names across models fail validation
    with pytest.raises(ValueError, match="repeats job names"):
        manifest.build_repo_manifest([model, model], env=env, repo="contoso-sma")
