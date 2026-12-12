"""Delivery by `trellis run` and `trellis publish`: to a table, appended or replacing the run's date's rows, to a file
under a root, posted over HTTP, or to nowhere on purpose; refused before anything loads where the environment does not
define a destination; and what each says downstream in the termination log."""

import json
import logging
from datetime import date
from pathlib import Path
from typing import Any, cast

import httpx
import pandas as pd
import pyarrow as pa
import pytest
from fi_core import environments
from fi_core.environments import Environment, NoopDestination
from fi_core.files import ParquetDestination
from fi_core.status import STATUS_PATH_ENV, Status, read_status
from fi_core.storage import Root
from toys.basic import ITEMS, POSITIONS
from toys.outbox import Outbox

from trellis import Excel, Message, Output, Outputs, publish
from trellis.cli import _recover_cmd, main, side_effects
from trellis.destinations import Artifact, Destination, HttpDestination, Mode, PathDestination, RootDestination, TableDestination, open_destination, preflight_destinations, resend_safe
from trellis.publish import OutputStatus, excel_bytes, read_statuses, write_statuses
from trellis.snapshots import write_frame
from trellis.testing import frame

HELD = frame(POSITIONS, {"portfolio_id": "P1", "item_id": "A"}, {"portfolio_id": "P2", "item_id": "B"}, default={"amount": 1.0})
SCORED = frame(ITEMS, {"item_id": "A", "score": 1.0}, {"item_id": "B", "score": 2.0})
AT = pd.Timestamp("2026-10-16 13:00", tz="UTC").to_pydatetime()


@pytest.fixture
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """`trellis run` of the ledger toy, its snapshots and termination log under the tmp folder; its data is files, which
    the environment's own data folder serves, so it is an original run, which delivers."""
    (data := tmp_path / "data").mkdir()
    HELD.to_csv(data / "positions.csv", index=False)
    SCORED.to_csv(data / "items.csv", index=False)
    (params := tmp_path / "params.json").write_text("{}")
    monkeypatch.setenv("TRELLIS_SNAPSHOT_ROOT", str(tmp_path / "snapshots"))
    monkeypatch.setenv(STATUS_PATH_ENV, str(tmp_path / "termination-log"))
    return ["run", "toys.ledger", "--params", str(params), "--as-of", "2026-10-16", "--portfolios", "P1", "P2"]


def environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ledger: str, *, name: str = "dev") -> None:
    (file := tmp_path / "environments.toml").write_text(f"[environments.{name}]\ndata = [{json.dumps(str(tmp_path / 'data'))}]\n\n[environments.{name}.destinations.ledger]\n{ledger}\n")
    monkeypatch.setenv("FI_ENVIRONMENTS", str(file))
    monkeypatch.setenv("FI_ENVIRONMENT", name)


def status(tmp_path: Path) -> Status:
    return read_status((tmp_path / "termination-log").read_text())


def last_run(tmp_path: Path) -> Root:
    return Root.at(tmp_path / "snapshots") / max(path.name for path in (tmp_path / "snapshots").iterdir())


def test_replace_as_of_replaces_the_dates_rows_and_append_adds_them_again(run: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    table = tmp_path / "tables" / "staging.picks.parquet"
    environment(tmp_path, monkeypatch, f'kind = "parquet-table"\nroot = "{(tmp_path / "tables").as_posix()}"\ntable = "staging.picks"\nmode = "replace_as_of"')

    assert main([*run, "--publish"]) == 0
    assert main([*run, "--publish"]) == 0

    assert sorted(pd.read_parquet(table)["portfolio_id"]) == ["P1", "P2"]  # the second run's rows replaced the first's
    assert (status(tmp_path).side_effects, status(tmp_path).recover_cmd) == ("committed", None)  # nothing to recover

    environment(tmp_path, monkeypatch, f'kind = "parquet-table"\nroot = "{(tmp_path / "tables").as_posix()}"\ntable = "staging.picks"')
    assert main([*run, "--publish"]) == 0
    assert sorted(pd.read_parquet(table)["portfolio_id"]) == ["P1", "P1", "P2", "P2"]  # appended


def test_a_parquet_table_is_refused_in_prod_before_the_run_loads(run: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    environment(tmp_path, monkeypatch, f'kind = "parquet-table"\nroot = "{(tmp_path / "tables").as_posix()}"', name="prod")

    assert main([*run, "--publish"]) == 1

    assert not (tmp_path / "snapshots").exists()
    assert not (tmp_path / "tables").exists()
    assert (status(tmp_path).outcome, status(tmp_path).side_effects) == ("error", "none")
    assert "toys.ledger's outputs cannot be delivered here:" in (err := capsys.readouterr().err)
    assert "parquet-table is a dev stand-in for a SQL table, and is refused in prod" in err


def test_a_run_whose_environment_lacks_a_destination_fails_before_it_loads_unless_it_delivers_nothing(run: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (file := tmp_path / "environments.toml").write_text(f'[environments.dev]\ndata = [{json.dumps(str(tmp_path / "data"))}]\n\n[environments.dev.destinations.elsewhere]\nkind = "noop"\n')
    monkeypatch.setenv("FI_ENVIRONMENTS", str(file))
    monkeypatch.setenv("FI_ENVIRONMENT", "dev")

    assert main([*run, "--publish"]) == 1

    assert not (tmp_path / "snapshots").exists()  # refused before anything loaded or saved
    assert (status(tmp_path).outcome, status(tmp_path).side_effects) == ("error", "none")
    assert main(run) == 0  # dry-run by default: renders and delivers nothing
    assert read_statuses(last_run(tmp_path))["picks"].state == "rendered"
    assert status(tmp_path).side_effects == "none"


def test_a_noop_destination_skips_its_output_on_purpose(run: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    environment(tmp_path, monkeypatch, 'kind = "noop"')

    assert main([*run, "--publish"]) == 0

    assert read_statuses(last_run(tmp_path))["picks"].state == "skipped"
    assert status(tmp_path).side_effects == "none"


def test_a_run_that_accepts_no_portfolio_delivers_nothing_it_declares_for_accepted_ones(run: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    environment(tmp_path, monkeypatch, f'kind = "parquet-table"\nroot = "{(tmp_path / "tables").as_posix()}"')
    (tmp_path / "params.json").write_text('{"reject": ["P1", "P2"]}')

    assert main([*run, "--publish"]) == 5

    assert read_statuses(last_run(tmp_path))["picks"].state == "rendered"  # left for `trellis publish`, on purpose
    assert not (tmp_path / "tables").exists()
    assert (status(tmp_path).outcome, status(tmp_path).side_effects) == ("invalid_data", "none")


def test_publish_never_sends_blind_an_output_a_dead_process_left_delivering(run: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    environment(tmp_path, monkeypatch, f'kind = "parquet-table"\nroot = "{(tmp_path / "tables").as_posix()}"')
    assert main(run) == 0
    saved = last_run(tmp_path)
    write_statuses(saved, {"picks": read_statuses(saved)["picks"].model_copy(update={"state": "delivering"})})  # as a process that died mid-delivery left it
    capsys.readouterr()

    assert main(["publish", saved.path]) == 6

    assert f"outputs delivering: picks: it may have arrived: check its destination, then trellis publish {saved.name} --again NAME" in capsys.readouterr().err
    assert (status(tmp_path).outcome, status(tmp_path).side_effects, status(tmp_path).run_id) == ("partial_publish", "unknown", saved.name)
    assert status(tmp_path).recover_cmd is None  # plain publish cannot finish it: someone checks first
    assert not (tmp_path / "tables").exists()
    assert main(["publish", saved.path, "--again", "picks"]) == 0
    assert (status(tmp_path).side_effects, read_statuses(saved)["picks"].state) == ("committed", "delivered")


@pytest.mark.parametrize(
    ("states", "expected"),
    [
        ({}, "none"),
        ({"a": "skipped"}, "none"),
        ({"a": "delivered", "b": "skipped"}, "committed"),
        ({"a": "delivered", "b": "failed"}, "partial"),
        ({"a": "failed"}, "unknown"),
        ({"a": "delivered", "b": "delivering"}, "unknown"),
    ],
)
def test_what_a_delivery_did_downstream_is_never_claimed_none_while_any_output_may_have_landed(states: dict[str, str], expected: str) -> None:
    statuses = {name: OutputStatus.model_validate({"state": state, "destination": "d", "at": AT}) for name, state in states.items()}

    assert side_effects(statuses) == expected


def artifact(tmp_path: Path, kind: str = "frame") -> Artifact:
    file = Root.at(tmp_path / "rendered") / ("picks.parquet" if kind == "frame" else "summary.json")
    if kind == "frame":
        write_frame(file, pd.DataFrame({"portfolio_id": ["P1", "P2"], "amount": [1.5, 2.0]}))
    else:
        file.write_bytes(b'{"accepted": 2}')
    return Artifact("picks" if kind == "frame" else "summary", kind, file, "RUN", date(2026, 10, 16), {})  # ty: ignore[invalid-argument-type] -- a kind, as the case gives it


def test_a_file_destination_writes_under_its_root_by_date_or_to_its_old_path_template(tmp_path: Path) -> None:
    template = f"{tmp_path.as_posix()}/old/{{as_of_date}}/{{name}}-{{run_id}}.parquet"
    (file := tmp_path / "environments.toml").write_text(
        f'[environments.dev.destinations.root]\nkind = "file"\nroot = "{(tmp_path / "out").as_posix()}"\n\n[environments.dev.destinations.path]\nkind = "file"\npath = "{template}"\n'
    )
    env = environments.read(str(file), "dev")

    for name in ("root", "path"):
        with open_destination(env, name) as destination:
            assert not isinstance(destination, NoopDestination)
            destination.deliver(artifact(tmp_path))

    assert pd.read_parquet(tmp_path / "out" / "2026-10-16" / "picks-RUN.parquet")["amount"].tolist() == [1.5, 2.0]
    assert (tmp_path / "old" / "2026-10-16" / "picks-RUN.parquet").exists()


def test_a_table_destination_keeps_its_old_kind_and_its_table_and_mode(tmp_path: Path) -> None:
    login = 'server = "sql.contoso.com"\ndatabase = "orders"\nauth = "sql"\nuser = "writer"\npassword = "secret"\ntable = "staging.orders"'
    (file := tmp_path / "environments.toml").write_text(
        f'[environments.dev.destinations.old]\nkind = "mssql-table"\n{login}\nmode = "replace_as_of"\n\n[environments.dev.destinations.new]\nkind = "mssql"\n{login}\n'
    )
    env = environments.read(str(file), "dev")

    for name, mode in (("old", "replace_as_of"), ("new", "append")):
        with open_destination(env, name) as destination:  # nothing connects until a delivery writes
            assert isinstance(destination, TableDestination)
            assert (destination.table, destination.mode, destination.date_column) == ("staging.orders", mode, "as_of_date")


def test_an_http_destination_posts_a_frames_rows_in_batches_with_the_runs_idempotency_key(tmp_path: Path) -> None:
    sent: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200)

    with httpx.Client(base_url="https://desk.contoso.com", transport=httpx.MockTransport(answer)) as client:
        HttpDestination(client, "/v1/picks", batch_size=1).deliver(artifact(tmp_path))
        HttpDestination(client, "/v1/summary").deliver(artifact(tmp_path, "json"))

    assert [(request.url.path, request.headers["Idempotency-Key"].partition(":")[0]) for request in sent] == [("/v1/picks", "RUN"), ("/v1/picks", "RUN"), ("/v1/summary", "RUN")]
    assert [json.loads(request.content) for request in sent[:2]] == [[{"portfolio_id": "P1", "amount": 1.5}], [{"portfolio_id": "P2", "amount": 2.0}]]
    assert json.loads(sent[2].content) == {"accepted": 2}


def test_one_process_publishes_a_run_at_a_time_and_the_lock_names_its_holder(run: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    environment(tmp_path, monkeypatch, f'kind = "parquet-table"\nroot = "{(tmp_path / "tables").as_posix()}"')
    assert main(run) == 0
    saved = last_run(tmp_path)
    (saved / "publish.lock").write_bytes(b"host elsewhere, pid 4242, since 2026-10-16T13:00:00+00:00")  # another process, publishing it
    capsys.readouterr()

    assert main(["publish", saved.path]) == 1

    assert "publish.lock is held by host elsewhere, pid 4242" in capsys.readouterr().err
    assert read_statuses(saved)["picks"].state == "rendered"  # nothing sent, and nothing it wrote
    assert not (tmp_path / "tables").exists()
    (saved / "publish.lock").delete_file()  # the holder finished, or someone checked it was gone
    assert main(["publish", saved.path]) == 0
    assert not (saved / "publish.lock").exists()  # released however delivering ends
    assert not (saved / "outputs" / "publish.lock").exists()  # beside the outputs, which a message attaches, never among them


def test_publish_refuses_a_run_that_never_solved_and_a_failed_run_recovers_by_replaying(run: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    environment(tmp_path, monkeypatch, 'kind = "noop"')
    stopped = ["run", "toys.fragile", *run[run.index("--params") :], "--param", "explode=true"]

    assert main(stopped) == 1  # its data loaded and saved, and solving failed

    saved = last_run(tmp_path)
    assert (status(tmp_path).outcome, status(tmp_path).run_id, status(tmp_path).recover_cmd) == ("error", saved.name, None)  # nothing to publish: replay it
    capsys.readouterr()
    assert main(["publish", saved.path]) == 1
    assert f"run {saved.name} loaded and did not solve, so it has nothing to publish: replay it" in capsys.readouterr().err
    assert status(tmp_path).outcome == "error"


def test_a_process_that_fails_while_publishing_leaves_the_command_that_finishes_it(run: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    environment(tmp_path, monkeypatch, f'kind = "parquet-table"\nroot = "{(tmp_path / "tables").as_posix()}"')

    def dies(*_: object, **__: object) -> None:
        msg = "the pod was evicted"
        raise RuntimeError(msg)

    monkeypatch.setattr(publish, "deliver", dies)
    assert main([*run, "--publish"]) == 1

    assert (status(tmp_path).outcome, status(tmp_path).side_effects, status(tmp_path).recover_cmd) == ("error", "unknown", f"trellis publish {last_run(tmp_path).name}")


def test_a_failed_output_recovers_by_publish_and_one_that_may_have_arrived_by_a_person(run: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    environment(tmp_path, monkeypatch, f'kind = "parquet-table"\nroot = "{(tmp_path / "tables").as_posix()}"')
    assert main(run) == 0
    saved = last_run(tmp_path)
    rendered = read_statuses(saved)["picks"]

    write_statuses(saved, {"picks": rendered.model_copy(update={"state": "failed", "error": "could not deliver"})})
    monkeypatch.setattr(publish, "_deliver_one", lambda *_, **__: rendered.model_copy(update={"state": "failed"}))
    assert main(["publish", saved.path]) == 6
    assert status(tmp_path).recover_cmd == f"trellis publish {saved.name}"

    monkeypatch.setattr(publish, "_deliver_one", lambda *_, **__: rendered.model_copy(update={"state": "delivering"}))
    assert main(["publish", saved.path]) == 6
    assert status(tmp_path).recover_cmd is None


@pytest.mark.parametrize(
    ("destination", "safe"),
    [
        (TableDestination(cast("Any", None), mode="replace_as_of"), True),
        (TableDestination(cast("Any", None), mode="append"), False),
        (HttpDestination(cast("Any", None), idempotent=True), True),
        (HttpDestination(cast("Any", None)), False),
        (RootDestination(Root.at("/out")), True),
        (PathDestination("/out/{name}"), True),
        (Outbox(Path("/out"), fail=False, resend_safe=False), False),
        (Outbox(Path("/out"), fail=False, resend_safe=True), True),
    ],
)
def test_a_destination_is_resend_safe_only_where_sending_twice_leaves_what_sending_once_does(destination: Destination, *, safe: bool) -> None:
    assert resend_safe(destination) is safe


def test_open_destination_substitutes_vars_anchors_relative_path_and_strictly_validates_options(tmp_path: Path) -> None:
    env_file = tmp_path / "environments.toml"
    env_file.write_text(
        "[environments.dev.destinations.tbl]\n"
        'kind = "parquet-table"\n'
        'root = "tables"\n'
        'table = "${TARGET_TABLE}"\n'
        'mode = "replace_as_of"\n\n'
        "[environments.dev.destinations.rel_file]\n"
        'kind = "file"\n'
        'path = "relative/${SUBDIR}/{name}.parquet"\n\n'
        "[environments.dev.destinations.bad_http_bool]\n"
        'kind = "http"\n'
        'url = "https://desk.contoso.com"\n'
        'idempotent = "false"\n\n'
        "[environments.dev.destinations.bad_http_batch]\n"
        'kind = "http"\n'
        'url = "https://desk.contoso.com"\n'
        "batch_size = true\n"
    )
    env = environments.read(str(env_file), "dev")
    custom_env = {"TARGET_TABLE": "staging.orders", "SUBDIR": "daily"}

    with open_destination(env, "tbl", environ=custom_env) as dest:
        assert isinstance(dest, TableDestination)
        assert dest.table == "staging.orders"
        assert dest.mode == "replace_as_of"

    with open_destination(env, "rel_file", environ=custom_env) as dest:
        assert isinstance(dest, PathDestination)
        assert dest.path == str(tmp_path / "relative/daily/{name}.parquet")

    with pytest.raises(ValueError, match="idempotent"), open_destination(env, "bad_http_bool", environ=custom_env):
        pass

    with pytest.raises(ValueError, match="batch_size"), open_destination(env, "bad_http_batch", environ=custom_env):
        pass

    assert preflight_destinations(env, ["bad_http_bool", "bad_http_batch"], environ=custom_env)
    assert not preflight_destinations(env, ["tbl", "rel_file"], environ=custom_env)


def test_function_destination_forwards_resend_safe(tmp_path: Path) -> None:
    from trellis.destinations import _Function  # noqa: PLC0415 -- testing internal wrapper attribute forwarding

    def safe_fn(_artifact: Artifact) -> None:
        return None

    safe_fn.resend_safe = True  # ty: ignore[missing-attribute] -- custom function marker
    assert resend_safe(_Function(safe_fn)) is True

    def unsafe_fn(_artifact: Artifact) -> None:
        return None

    assert resend_safe(_Function(unsafe_fn)) is False
    assert tmp_path.is_dir()


def test_publish_deliver_edge_cases_render_failed_mixed_reviewed_again_and_presend_validation(run: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Covers: (1) render-failed file=None untouched + _recover_cmd=None, (2) mixed reviewed fails upfront before any
    delivery, (3) --again overrides when='any_accepted' on 0-accepted run, (4) pre-send error on non-resend_safe
    destination is marked 'failed' not 'delivering'."""
    environment(tmp_path, monkeypatch, f'kind = "parquet-table"\nroot = "{(tmp_path / "tables").as_posix()}"')
    assert main(run) == 0
    saved = last_run(tmp_path)

    # 1. Render-failed output (file=None) stays untouched with original error, and _recover_cmd returns None
    broken = OutputStatus(state="failed", kind=None, file=None, destination="ledger", when="any_accepted", at=AT, error="could not render: boom")
    write_statuses(saved, {"picks": broken})
    env = Environment(name="dev", file="test.toml", base=tmp_path, destinations={"ledger": {"kind": "parquet-table", "root": str(tmp_path / "tables")}})
    after_broken = publish.deliver(saved, env)
    assert after_broken["picks"].state == "failed"
    assert after_broken["picks"].error == "could not render: boom"
    assert _recover_cmd(saved.name, after_broken, has_blotter=False, delivering=True) is None

    # 2. Mixed auto + reviewed=True outputs fail upfront BEFORE delivering the auto output
    file_a = saved / "outputs" / "auto.parquet"
    write_frame(file_a, pd.DataFrame({"portfolio_id": ["P1"], "amount": [1.0]}))
    file_r = saved / "outputs" / "oms.parquet"
    write_frame(file_r, pd.DataFrame({"portfolio_id": ["P1"], "amount": [1.0]}))
    mixed = {
        "auto": OutputStatus(state="rendered", kind="frame", file="auto.parquet", destination="auto_dest", when="any_accepted", reviewed=False, at=AT),
        "oms": OutputStatus(state="rendered", kind="frame", file="oms.parquet", destination="oms_dest", when="any_accepted", reviewed=True, at=AT),
    }
    write_statuses(saved, mixed)
    mixed_env = Environment(
        name="dev",
        file="test.toml",
        base=tmp_path,
        destinations={"auto_dest": {"kind": "parquet-table", "root": str(tmp_path / "auto_tables")}, "oms_dest": {"kind": "parquet-table", "root": str(tmp_path / "oms_tables")}},
    )
    with pytest.raises(PermissionError, match="reviewed=True"):
        publish.deliver(saved, mixed_env)
    assert not (tmp_path / "auto_tables").exists()  # auto output was NOT partially delivered
    assert read_statuses(saved)["auto"].state == "rendered"
    assert _recover_cmd(saved.name, {"oms": mixed["oms"].model_copy(update={"state": "failed"})}, has_blotter=False, delivering=True) is None
    assert _recover_cmd(saved.name, {"auto": mixed["auto"].model_copy(update={"state": "failed"})}, has_blotter=False, delivering=False) is None

    # 3. Pre-send validation error (workbook sent to non-resend_safe append table) is marked 'failed', NOT 'delivering'
    wb = saved / "outputs" / "book.xlsx"
    wb.write_bytes(excel_bytes(Excel({"s": pd.DataFrame({"x": [1]})}).sheets))
    write_statuses(saved, {"book": OutputStatus(state="rendered", kind="workbook", file="book.xlsx", destination="ledger", when="any_accepted", at=AT)})
    after_presend = publish.deliver(saved, env)
    assert after_presend["book"].state == "failed"
    assert "table destination writes a frame" in str(after_presend["book"].error)

    # 4. --again overrides when="any_accepted" on a 0-accepted run
    (tmp_path / "params.json").write_text('{"reject": ["P1", "P2"]}')
    assert main([*run, "--publish"]) == 5
    zero_run = last_run(tmp_path)
    assert read_statuses(zero_run)["picks"].state == "rendered"
    assert main(["publish", zero_run.path, "--again", "picks"]) == 0
    assert read_statuses(zero_run)["picks"].state == "delivered"


def test_outputs_validation_excel_tz_arrow_and_json_nan_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="at least one sheet"):
        Excel({})
    for bad_name in ("", "../evil.csv", "sub/a.csv", r"sub\a.csv", "."):
        with pytest.raises(ValueError, match="attachment"):
            Message(subject="s", body="b", attachments={bad_name: "ok"})

    # excel_bytes strips tz on Arrow timestamp columns too
    arrow_ts = pd.Series(pa.array([pd.Timestamp("2026-10-16 12:00:00", tz="UTC")], type=pa.timestamp("us", tz="UTC")), dtype=pd.ArrowDtype(pa.timestamp("us", tz="UTC")))
    raw_xlsx = excel_bytes(Excel({"ts": pd.DataFrame({"at": arrow_ts})}).sheets)
    assert raw_xlsx[:2] == b"PK"

    # JSON output rejects NaN (allow_nan=False)
    class NanOutputs(Outputs):
        bad = Output(lambda _run: {"x": float("nan")}, to="d")

    folder = Root.at(tmp_path / "nan_run")
    rendered = publish.render(NanOutputs, cast("Any", None), folder)
    assert rendered["bad"].state == "failed"
    assert "NaN" in str(rendered["bad"].error) or "JSON" in str(rendered["bad"].error)


def test_publish_with_render_failure_reports_accurate_side_effects_and_stderr(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """When one auto output fails to render under `trellis run --publish`, other auto outputs deliver cleanly,
    side_effects reports partial success, and stderr reports the render failure."""
    (data := tmp_path / "data").mkdir()
    frame(POSITIONS, {"portfolio_id": "P1", "item_id": "BROKEN"}, default={"amount": 1.0}).to_csv(data / "positions.csv", index=False)
    frame(ITEMS, {"item_id": "BROKEN", "score": 1.0}).to_csv(data / "items.csv", index=False)
    (params := tmp_path / "params.json").write_text('{"pick": "BROKEN"}')
    env_file = tmp_path / "environments.toml"
    env_file.write_text(f'[environments.dev]\ndata = [{json.dumps(str(data))}]\n\n[environments.dev.destinations.inbox]\nkind = "file"\nroot = {json.dumps(str(tmp_path / "outbox"))}\n')
    monkeypatch.setenv("FI_ENVIRONMENTS", str(env_file))
    monkeypatch.setenv("FI_ENVIRONMENT", "dev")
    monkeypatch.setenv("TRELLIS_SNAPSHOT_ROOT", str(tmp_path / "snapshots"))
    monkeypatch.setenv(STATUS_PATH_ENV, str(tmp_path / "termination-log"))

    code = main(["run", "toys.reporting", "--publish", "--params", str(params), "--as-of", "2026-10-16", "--portfolios", "P1"])
    err = capsys.readouterr().err

    assert code == 6
    assert "outputs failed to render: broken" in err
    assert status(tmp_path).side_effects == "partial"  # four deliveries succeeded, one failed to render
    assert status(tmp_path).recover_cmd is None


def test_plan_accepts_snapshot_root_and_cli_honors_dotenv_log_level(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`trellis plan --snapshot-root` resolves `--data RUN_ID`, and `.env` log settings take effect without mutating `os.environ`."""
    root_logger = logging.getLogger()
    saved_handlers, saved_level = list(root_logger.handlers), root_logger.level
    saved_trellis_level = logging.getLogger("trellis").level
    try:
        (data := tmp_path / "data").mkdir()
        HELD.to_csv(data / "positions.csv", index=False)
        SCORED.to_csv(data / "items.csv", index=False)
        (params := tmp_path / "params.json").write_text("{}")
        custom_snaps = tmp_path / "custom_snaps"
        env_dotenv = tmp_path / ".env"
        env_dotenv.write_text("TRELLIS_LOG_LEVEL=DEBUG\nTRELLIS_LOG_FORMAT=text\n")
        for key in ("TRELLIS_LOG_LEVEL", "TRELLIS_LOG_FORMAT", "FI_LOG_LEVEL", "FI_LOG_FORMAT", "TRELLIS_SNAPSHOT_ROOT"):
            monkeypatch.delenv(key, raising=False)

        assert (
            main(
                ["--env-file", str(env_dotenv), "run", "toys.basic", "--params", str(params), "--as-of", "2026-10-16", "--portfolios", "P1", "--data", str(data), "--snapshot-root", str(custom_snaps)]
            )
            == 0
        )
        assert logging.getLogger("trellis").level == logging.DEBUG
        saved_id = next(custom_snaps.iterdir()).name
        assert main(["plan", "toys.basic", "--params", str(params), "--portfolios", "P1", "--data", saved_id, "--snapshot-root", str(custom_snaps)]) == 0
    finally:
        root_logger.handlers[:] = saved_handlers
        root_logger.setLevel(saved_level)
        logging.getLogger("trellis").setLevel(saved_trellis_level)


@pytest.mark.parametrize(
    ("mode", "column", "bad"),
    [("replace_as_of", "as_of_date", date(2026, 10, 17)), ("replace_batch", "batch_id", "other"), ("replace_portfolios", "portfolio_id", "P2"), ("replace_portfolios", "as_of_date", None)],
)
def test_replace_scope_is_checked_before_mutation(tmp_path: Path, mode: Mode, column: str, bad: object) -> None:
    root = Root.at(tmp_path)
    file = root / "outputs" / "orders.parquet"
    file.parent.make_dir()
    day = date(2026, 10, 16)
    (root / "portfolios.parquet").write_arrow_table(pa.table({"portfolio_id": ["P1", "P2"], "status": ["accepted", "rejected"]}))
    rows = pa.table({"portfolio_id": ["P1"], "as_of_date": [day], "batch_id": ["run"]})
    file.write_arrow_table(rows)
    artifact = Artifact("orders", "frame", file, "run", day, {})
    dest = TableDestination(ParquetDestination(root / "tables"), mode=mode)
    dest.deliver(artifact)
    dest.deliver(artifact)
    target = root / "tables" / "orders.parquet"
    assert target.read_arrow_table().to_pylist() == rows.to_pylist()
    file.write_arrow_table(rows.set_column(rows.column_names.index(column), column, pa.array([bad], type=rows[column].type)))
    with pytest.raises(ValueError, match="outside"):
        dest.deliver(artifact)
    assert target.read_arrow_table().to_pylist() == rows.to_pylist()


def test_append_schema_failure_is_known_to_have_written_nothing(run: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "tables"
    environment(tmp_path, monkeypatch, f'kind = "parquet-table"\nroot = "{target.as_posix()}"')
    target.mkdir()
    file = Root.at(target / "picks.parquet")
    existing = pa.table({"different": [1]})
    file.write_arrow_table(existing)
    assert main([*run, "--publish"]) == 6
    saved = last_run(tmp_path)
    assert read_statuses(saved)["picks"].state == "failed"
    assert status(tmp_path).side_effects == "none"
    assert main(["publish", saved.path]) == 6
    assert status(tmp_path).side_effects == "none"
    assert file.read_arrow_table().equals(existing)


def test_replacing_integer_portfolios_on_a_utc_day(tmp_path: Path) -> None:
    root = Root.at(tmp_path)
    file = root / "outputs" / "orders.parquet"
    file.parent.make_dir()
    statuses = root / "portfolios.parquet"
    statuses.write_arrow_table(pa.table({"portfolio_id": ["101"], "status": ["accepted"]}))
    rows = pa.table({"portfolio_id": [101], "as_of_date": [AT]})
    file.write_arrow_table(rows)
    artifact = Artifact("orders", "frame", file, "run", AT.date(), {})
    dest = TableDestination(ParquetDestination(root / "tables"), mode="replace_portfolios")
    dest.deliver(artifact)
    dest.deliver(artifact)
    target = root / "tables" / "orders.parquet"
    assert target.read_arrow_table().to_pylist() == rows.to_pylist()
    statuses.write_arrow_table(pa.table({"portfolio_id": ["0101"], "status": ["accepted"]}))
    with pytest.raises(ValueError, match="change portfolio IDs"):
        dest.deliver(artifact)
    assert target.read_arrow_table().to_pylist() == rows.to_pylist()
