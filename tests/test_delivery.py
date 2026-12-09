"""Delivery by `trellis run` and `trellis publish`: to a table, appended or replacing the run's date's rows, to a file
under a root, posted over HTTP, or to nowhere on purpose; refused before anything loads where the environment does not
define a destination; and what each says downstream in the termination log."""

import json
from datetime import date
from pathlib import Path

import httpx
import pandas as pd
import pytest
from fi_core import environments
from fi_core.environments import NoopDestination
from fi_core.storage import Root
from fi_job_contract.status import TERMINATION_LOG_ENV, TerminationStatus, parse_termination_status
from toys.basic import ITEMS, POSITIONS

from trellis.cli import main, side_effects
from trellis.destinations import Artifact, HttpDestination, TableDestination, open_destination
from trellis.publish import OutputStatus, read_statuses, write_statuses
from trellis.snapshots import write_frame
from trellis.testing import frame

HELD = frame(POSITIONS, {"portfolio_id": "P1", "item_id": "A"}, {"portfolio_id": "P2", "item_id": "B"}, default={"amount": 1.0})
SCORED = frame(ITEMS, {"item_id": "A", "score": 1.0}, {"item_id": "B", "score": 2.0})
AT = pd.Timestamp("2026-10-16 13:00", tz="UTC").to_pydatetime()


@pytest.fixture
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """`trellis run` of the ledger toy on files, its snapshots and termination log under the tmp folder."""
    (data := tmp_path / "data").mkdir()
    HELD.to_csv(data / "positions.csv", index=False)
    SCORED.to_csv(data / "items.csv", index=False)
    (params := tmp_path / "params.json").write_text("{}")
    monkeypatch.setenv("TRELLIS_SNAPSHOT_ROOT", str(tmp_path / "snapshots"))
    monkeypatch.setenv(TERMINATION_LOG_ENV, str(tmp_path / "termination-log"))
    return ["run", "toys.ledger", "--params", str(params), "--as-of", "2026-10-16", "--data", str(data), "--portfolios", "P1", "P2"]


def environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ledger: str, *, name: str = "dev") -> None:
    (file := tmp_path / "environments.toml").write_text(f"[environments.{name}.destinations.ledger]\n{ledger}\n")
    monkeypatch.setenv("FI_ENVIRONMENTS", str(file))
    monkeypatch.setenv("FI_ENVIRONMENT", name)


def status(tmp_path: Path) -> TerminationStatus:
    found = parse_termination_status((tmp_path / "termination-log").read_text())
    assert found is not None
    return found


def last_run(tmp_path: Path) -> Root:
    return Root.at(tmp_path / "snapshots") / max(path.name for path in (tmp_path / "snapshots").iterdir())


def test_replace_as_of_replaces_the_dates_rows_and_append_adds_them_again(run: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    table = tmp_path / "tables" / "staging.picks.parquet"
    environment(tmp_path, monkeypatch, f'kind = "parquet-table"\nroot = "{tmp_path / "tables"}"\ntable = "staging.picks"\nmode = "replace_as_of"')

    assert main(run) == 0
    assert main(run) == 0

    assert sorted(pd.read_parquet(table)["portfolio_id"]) == ["P1", "P2"]  # the second run's rows replaced the first's
    assert (status(tmp_path).side_effects, status(tmp_path).recover_cmd) == ("committed", f"trellis publish {last_run(tmp_path).name}")

    environment(tmp_path, monkeypatch, f'kind = "parquet-table"\nroot = "{tmp_path / "tables"}"\ntable = "staging.picks"')
    assert main(run) == 0
    assert sorted(pd.read_parquet(table)["portfolio_id"]) == ["P1", "P1", "P2", "P2"]  # appended


def test_a_parquet_table_is_refused_in_prod(run: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    environment(tmp_path, monkeypatch, f'kind = "parquet-table"\nroot = "{tmp_path / "tables"}"', name="prod")

    assert main(run) == 6

    assert "prod" in read_statuses(last_run(tmp_path))["picks"].error  # ty: ignore[unsupported-operator] -- a failed delivery has its error
    assert "output picks: failed" in capsys.readouterr().out


def test_a_run_whose_environment_lacks_a_destination_fails_before_it_loads_unless_it_delivers_nothing(run: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (file := tmp_path / "environments.toml").write_text('[environments.dev.destinations.elsewhere]\nkind = "noop"\n')
    monkeypatch.setenv("FI_ENVIRONMENTS", str(file))
    monkeypatch.setenv("FI_ENVIRONMENT", "dev")

    assert main(run) == 1

    assert not (tmp_path / "snapshots").exists()  # refused before anything loaded or saved
    assert (status(tmp_path).outcome, status(tmp_path).side_effects) == ("error", "none")
    assert main([*run, "--no-deliver"]) == 0
    assert read_statuses(last_run(tmp_path))["picks"].state == "rendered"
    assert status(tmp_path).side_effects == "none"


def test_a_noop_destination_skips_its_output_on_purpose(run: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    environment(tmp_path, monkeypatch, 'kind = "noop"')

    assert main(run) == 0

    assert read_statuses(last_run(tmp_path))["picks"].state == "skipped"
    assert status(tmp_path).side_effects == "none"


def test_a_run_that_accepts_no_portfolio_delivers_nothing_it_declares_for_accepted_ones(run: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    environment(tmp_path, monkeypatch, f'kind = "parquet-table"\nroot = "{tmp_path / "tables"}"')
    (tmp_path / "params.json").write_text('{"reject": ["P1", "P2"]}')

    assert main(run) == 5

    assert read_statuses(last_run(tmp_path))["picks"].state == "rendered"  # left for `trellis publish`, on purpose
    assert not (tmp_path / "tables").exists()
    assert (status(tmp_path).outcome, status(tmp_path).side_effects) == ("invalid_data", "none")


def test_publish_never_sends_blind_an_output_a_dead_process_left_delivering(run: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    assert main([*run, "--no-deliver"]) == 0
    saved = last_run(tmp_path)
    write_statuses(saved, {"picks": read_statuses(saved)["picks"].model_copy(update={"state": "delivering"})})  # as a process that died mid-delivery left it
    environment(tmp_path, monkeypatch, f'kind = "parquet-table"\nroot = "{tmp_path / "tables"}"')
    capsys.readouterr()

    assert main(["publish", saved.path]) == 6

    assert "verify destination, then re-run with --again NAME if not received" in capsys.readouterr().err
    assert (status(tmp_path).outcome, status(tmp_path).side_effects, status(tmp_path).run_id) == ("partial_publish", "unknown", saved.name)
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
    template = f"{tmp_path}/old/{{as_of_date}}/{{name}}-{{run_id}}.parquet"
    (file := tmp_path / "environments.toml").write_text(
        f'[environments.dev.destinations.root]\nkind = "file"\nroot = "{tmp_path / "out"}"\n\n[environments.dev.destinations.path]\nkind = "file"\npath = "{template}"\n'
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
