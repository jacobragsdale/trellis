"""What a model repo's tests use from trellis: each model's contract tests, which its `tests/test_contract.py` subclasses
from `trellis.testing.ContractTests`. They run in throwaway model repos, as any of the repo's own tests do."""

import json
from pathlib import Path

import pytest
from toys.basic import ITEMS, POSITIONS

from trellis.testing import frame

TOY = (Path(__file__).parent / "toys" / "basic.py").read_text()
CONTRACT = 'from trellis.testing import ContractTests\n\nfrom models.toy import model\n\n\nclass TestContract(ContractTests):\n    model = model\n    portfolios = ("P1", "P2")\n'
SCHEDULED = """
import trellis  # noqa: E402

Meta = trellis.Meta(
    owner=trellis.Owner(team="Desk", primary="desk@contoso.com", slack="#contoso-alerts"),
    runbook="Reruns are safe.",
    schedules=[trellis.Schedule(name="toy-eod", cron="0 18 * * 1-5", params="params/eod.json")],
)
"""


def model_repo(pytester: pytest.Pytester, *, model: str = TOY, params: dict[str, object] | None = None) -> Path:
    """A model repo with one model, `toy`, laid out as `trellis new` lays it out, with its default params, its fixture and
    its contract tests, which solve P1 and P2."""
    repo = pytester.path
    (repo / "pyproject.toml").write_text('[project]\nname = "toyrepo"\nversion = "0"\n\n[project.entry-points."trellis.models"]\ntoy = "models.toy.model"\n')
    folder = repo / "models" / "toy"
    (folder / "params").mkdir(parents=True)
    (folder / "tests" / "fixture").mkdir(parents=True)
    for package in (repo / "models", folder, folder / "tests"):
        (package / "__init__.py").write_text("")
    (folder / "model.py").write_text(model)
    (folder / "params" / "default.json").write_text(json.dumps(params or {}))
    (folder / "tests" / "test_contract.py").write_text(CONTRACT)
    fixture = folder / "tests" / "fixture"
    frame(POSITIONS, {"portfolio_id": "P1"}, {"portfolio_id": "P2"}, default={"item_id": "A", "amount": 1.0}).to_csv(fixture / "positions.csv", index=False)
    frame(ITEMS, {"item_id": "A", "score": 1.0}).to_csv(fixture / "items.csv", index=False)
    (fixture / "fixture.json").write_text('{"as_of_date": "2026-10-16"}')
    pytester.syspathinsert()
    return repo


def test_a_model_that_keeps_the_contract_passes_its_contract_tests(pytester: pytest.Pytester) -> None:
    model_repo(pytester)

    result = pytester.runpytest("-p", "no:randomly")

    result.assert_outcomes(passed=10)  # params, fixture, plan, pickles, state, queries, imports, meta, manifest and no-env-files
    result.stdout.no_fnmatch_line("*FAILED*")


@pytest.mark.parametrize(
    ("change", "failure"),
    [
        ({"model": TOY + "\nimport httpx  # noqa: E402, F401\n"}, ["*can reach I/O through its imports*", "*models.toy.model -> httpx*"]),
        ({"model": TOY + "\nfrom trellis import api  # noqa: E402, F401\n"}, ["*can reach I/O through its imports*", "*models.toy.model -> trellis.api*"]),
        ({"model": TOY + "\nfrom fi_core.data import loader  # noqa: E402, F401\n"}, ["*can reach I/O through its imports*", "*models.toy.model -> fi_core.data.loader*"]),
        ({"params": {"reject": ["P2"]}}, ["*rejects portfolios of its fixture*", "*P2: the params reject it*"]),
    ],
    ids=["io-import", "api-import", "core-io-import", "fixture-rejected"],
)
def test_a_model_that_breaks_the_contract_fails_saying_what_to_do(pytester: pytest.Pytester, change: dict[str, object], failure: list[str]) -> None:
    model_repo(pytester, **change)  # ty: ignore[invalid-argument-type] -- each case's keyword

    result = pytester.runpytest("-p", "no:randomly")

    result.assert_outcomes(passed=9, failed=1)
    result.stdout.fnmatch_lines(failure)


def test_a_models_main_and_tests_are_not_model_code(pytester: pytest.Pytester) -> None:
    """`main.py` runs the model through `trellis.run`, which reaches every source; workers import `model.py` alone."""
    repo = model_repo(pytester)
    (repo / "models" / "toy" / "main.py").write_text('from trellis import run\n\nfrom models.toy import model\n\nif __name__ == "__main__":\n    run(model)\n')

    pytester.runpytest("-p", "no:randomly").assert_outcomes(passed=10)


def test_a_model_that_lists_no_portfolios_must_name_its_fixtures_in_its_contract_tests(pytester: pytest.Pytester) -> None:
    repo = model_repo(pytester)
    test = repo / "models" / "toy" / "tests" / "test_contract.py"
    test.write_text(test.read_text().replace('    portfolios = ("P1", "P2")\n', ""))

    result = pytester.runpytest("-p", "no:randomly")

    result.assert_outcomes(passed=9, failed=1)
    result.stdout.fnmatch_lines(["*lists no portfolios of its own: set `portfolios` on its contract tests*"])


def test_misspelled_default_params_fail_the_params_and_the_fixture_tests(pytester: pytest.Pytester) -> None:
    model_repo(pytester, params={"pik": "A"})

    result = pytester.runpytest("-p", "no:randomly")

    result.assert_outcomes(passed=8, failed=2)
    result.stdout.fnmatch_lines(["*pik*", "*Extra inputs are not permitted*"])


def test_a_schedule_whose_params_file_is_missing_fails_the_meta_test(pytester: pytest.Pytester) -> None:
    model_repo(pytester, model=TOY + SCHEDULED)

    result = pytester.runpytest("-p", "no:randomly")

    result.assert_outcomes(passed=9, failed=1)
    result.stdout.fnmatch_lines(["*scheduled params are wrong*toy-eod*params/eod.json*"])


def test_a_scheduled_model_whose_params_validate_passes_and_one_that_must_declare_meta_fails_without(pytester: pytest.Pytester) -> None:
    repo = model_repo(pytester, model=TOY + SCHEDULED)
    (repo / "models" / "toy" / "params" / "eod.json").write_text("{}")
    assert pytester.runpytest("-p", "no:randomly").ret == 0

    (repo / "models" / "toy" / "model.py").write_text(TOY)
    test = repo / "models" / "toy" / "tests" / "test_contract.py"
    test.write_text(test.read_text() + "    require_meta = True\n")
    result = pytester.runpytest("-p", "no:randomly")

    result.assert_outcomes(passed=9, failed=1)
    result.stdout.fnmatch_lines(["*declares no Meta*"])


def test_check_no_committed_env_files_enforces_git_hygiene_in_a_real_git_repo(tmp_path: Path) -> None:
    import subprocess  # noqa: PLC0415

    from trellis import models  # noqa: PLC0415
    from trellis.testing import ContractError, check_no_committed_env_files  # noqa: PLC0415

    repo = tmp_path / "gitrepo"
    folder = repo / "models" / "toy"
    folder.mkdir(parents=True)
    for cmd in (["init", "--quiet", "--initial-branch=main"], ["config", "user.name", "t"], ["config", "user.email", "t@contoso.com"]):
        subprocess.run(["git", *cmd], cwd=repo, check=True)  # noqa: S603, S607
    model = models.read("toy", __import__("toys.basic", fromlist=["basic"]))
    import dataclasses  # noqa: PLC0415

    repo_model = dataclasses.replace(model, directory=folder)

    # Without .gitignore ignoring .env -> fails
    with pytest.raises(ContractError, match=r"\.env is not ignored"):
        check_no_committed_env_files(repo_model)

    # Ignoring .env + tracking .env.example -> passes
    (repo / ".gitignore").write_text(".env\n.env.*\n!.env.example\n")
    (repo / ".env.example").write_text("FI_ENVIRONMENT=dev\n")
    subprocess.run(["git", "add", ".gitignore", ".env.example"], cwd=repo, check=True)  # noqa: S607
    check_no_committed_env_files(repo_model)

    # Force-tracking .env -> fails
    (repo / ".env").write_text("SECRET=1\n")
    subprocess.run(["git", "add", "-f", ".env"], cwd=repo, check=True)  # noqa: S607
    with pytest.raises(ContractError, match=r"tracked \.env files"):
        check_no_committed_env_files(repo_model)


def test_check_pickles_fails_when_prepare_portfolio_raises(tmp_path: Path) -> None:
    import types  # noqa: PLC0415

    import trellis  # noqa: PLC0415
    from trellis import models  # noqa: PLC0415
    from trellis.testing import ContractError, check_pickles  # noqa: PLC0415

    class Data(trellis.Datasets):
        positions = POSITIONS
        items = ITEMS

    class Results(trellis.Results):
        pass

    def prepare_portfolio(_data: Data, _shared: Data, _params: trellis.Params) -> object:
        msg = "broken prep"
        raise RuntimeError(msg)

    def solve(_portfolio: object, _shared: Data, _params: trellis.Params) -> Results:
        return Results()

    mod = types.ModuleType("bad_prep_toy")
    mod.Data = Data  # ty: ignore[missing-attribute]
    mod.Results = Results  # ty: ignore[missing-attribute]
    mod.prepare_portfolio = prepare_portfolio  # ty: ignore[missing-attribute]
    mod.solve = solve  # ty: ignore[missing-attribute]

    fixture = tmp_path / "fixture"
    fixture.mkdir()
    frame(POSITIONS, {"portfolio_id": "P1", "item_id": "A", "amount": 1.0}).to_csv(fixture / "positions.csv", index=False)
    frame(ITEMS, {"item_id": "A", "score": 1.0}).to_csv(fixture / "items.csv", index=False)
    (fixture / "fixture.json").write_text('{"as_of_date": "2026-10-16"}')
    params = tmp_path / "default.json"
    params.write_text("{}")

    with pytest.raises(ContractError, match="prepare_portfolio failed for P1"):
        check_pickles(models.read("bad_prep_toy", mod), fixture, params, portfolios=["P1"])
