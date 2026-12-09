"""What a model repo's tests use from trellis: each model's contract tests, which its `tests/test_contract.py` subclasses
from `trellis.testing.ContractTests`, and the check of the repo's agent files. They run in throwaway model repos, as any
of the repo's own tests do."""

import json
from pathlib import Path

import pytest
from toys.basic import ITEMS, POSITIONS

from trellis import sync
from trellis.testing import frame

TOY = (Path(__file__).parent / "toys" / "basic.py").read_text()
CONTRACT = 'from trellis.testing import ContractTests\n\nfrom models.toy import model\n\n\nclass TestContract(ContractTests):\n    model = model\n    portfolios = ("P1", "P2")\n'
AGENT_FILES = "from pathlib import Path\n\nfrom trellis.testing import check_agent_files\n\n\ndef test_agent_files() -> None:\n    check_agent_files(Path(__file__).parents[1])\n"


def model_repo(pytester: pytest.Pytester, *, model: str = TOY, params: dict[str, object] | None = None, synced: bool = True) -> Path:
    """A model repo with one model, `toy`, laid out as `trellis new` lays it out, with its default params, its fixture and
    its contract tests, which decide P1 and P2."""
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
    (repo / "tests").mkdir()
    (repo / "tests" / "test_agent_files.py").write_text(AGENT_FILES)
    if synced:
        sync.sync(repo)
    pytester.syspathinsert()
    return repo


def test_a_model_that_keeps_the_contract_passes_its_contract_tests(pytester: pytest.Pytester) -> None:
    model_repo(pytester)

    result = pytester.runpytest("-p", "no:randomly")

    result.assert_outcomes(passed=7)  # params, fixture, plan, pickles, queries, imports and agent files
    result.stdout.no_fnmatch_line("*FAILED*")


@pytest.mark.parametrize(
    ("change", "failure"),
    [
        ({"model": TOY + "\nimport httpx  # noqa: E402, F401\n"}, ["*can reach I/O through its imports*", "*models.toy.model -> httpx*"]),
        ({"model": TOY + "\nfrom trellis import api  # noqa: E402, F401\n"}, ["*can reach I/O through its imports*", "*models.toy.model -> trellis.api*"]),
        ({"params": {"reject": ["P2"]}}, ["*rejects portfolios of its fixture*", "*P2: the params reject it*"]),
        ({"synced": False}, ["*run `uv run trellis sync`*"]),
    ],
    ids=["io-import", "api-import", "fixture-rejected", "stale-agent-files"],
)
def test_a_model_that_breaks_the_contract_fails_saying_what_to_do(pytester: pytest.Pytester, change: dict[str, object], failure: list[str]) -> None:
    model_repo(pytester, **change)  # ty: ignore[invalid-argument-type] -- each case's keyword

    result = pytester.runpytest("-p", "no:randomly")

    result.assert_outcomes(passed=6, failed=1)
    result.stdout.fnmatch_lines(failure)


def test_a_models_main_and_tests_are_not_model_code(pytester: pytest.Pytester) -> None:
    """`main.py` runs the model through `trellis.run`, which reaches every source; workers import `model.py` alone."""
    repo = model_repo(pytester)
    (repo / "models" / "toy" / "main.py").write_text('from trellis import run\n\nfrom models.toy import model\n\nif __name__ == "__main__":\n    run(model)\n')

    pytester.runpytest("-p", "no:randomly").assert_outcomes(passed=7)


def test_a_model_that_lists_no_portfolios_must_name_its_fixtures_in_its_contract_tests(pytester: pytest.Pytester) -> None:
    repo = model_repo(pytester)
    test = repo / "models" / "toy" / "tests" / "test_contract.py"
    test.write_text(test.read_text().replace('    portfolios = ("P1", "P2")\n', ""))

    result = pytester.runpytest("-p", "no:randomly")

    result.assert_outcomes(passed=6, failed=1)
    result.stdout.fnmatch_lines(["*lists no portfolios of its own: set `portfolios` on its contract tests*"])


def test_misspelled_default_params_fail_the_params_and_the_fixture_tests(pytester: pytest.Pytester) -> None:
    model_repo(pytester, params={"pik": "A"})

    result = pytester.runpytest("-p", "no:randomly")

    result.assert_outcomes(passed=5, failed=2)
    result.stdout.fnmatch_lines(["*pik*", "*Extra inputs are not permitted*"])
