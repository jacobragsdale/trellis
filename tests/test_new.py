"""`trellis new`: a model repo, or another model in one, from the installed example and templates, whose own contract
tests pass as generated."""

import subprocess
import tomllib
from pathlib import Path

import pytest

from trellis import models
from trellis.models import listed
from trellis.new import TRELLIS, new_model, new_repo
from trellis.testing import check_fixture, check_imports, check_params

INDEX = "https://pypi.contoso.com/simple"
CHECKOUT = Path(__file__).parents[1]


def test_a_new_repo_holds_one_model_folder_and_everything_around_it(tmp_path: Path) -> None:
    repo = new_repo("sma-optimizer", "real-income", directory=tmp_path, index=INDEX, uv_sync=False)

    project = tomllib.loads((repo / "pyproject.toml").read_text())
    assert project["project"]["dependencies"] == [TRELLIS]  # the version range from the index
    assert project["project"]["entry-points"]["trellis.models"] == {"real-income": "models.real_income.model"}
    folder = repo / "models" / "real_income"
    for path in ("__init__.py", "main.py", "model.py", "README.md", "datasets/README.md", "datasets/positions.py", "datasets/sql/positions.sql", "params/default.json"):
        assert (folder / path).is_file(), path
    for path in ("tests/test_contract.py", "tests/test_model.py", "tests/builders.py", "tests/fixture/fixture.json", "tests/fixture/portfolios.csv"):
        assert (folder / path).is_file(), path
    for path in ("prep.py", "rules", "optimizer"):  # the fixed income starter's conventions, not the skeleton's
        assert not (folder / path).exists(), path
    for path in (
        "models/__init__.py",
        "tests/e2e/test_smoke.py",
        "Dockerfile",
        ".dockerignore",
        ".pre-commit-config.yaml",
        "azure-pipelines.yml",
        ".gitignore",
        ".env.example",
        "environments.example.toml",
        "AGENTS.md",
        ".git",
    ):
        assert (repo / path).exists(), path
    dockerfile = (repo / "Dockerfile").read_text()
    assert "AS build" in dockerfile
    assert "ficore auth check-no-desktop" in dockerfile
    assert "_desktop" not in dockerfile
    assert project["tool"]["ty"]["rules"]["all"] == "error"
    assert project["tool"]["ty"]["analysis"]["strict-equality-semantics"] is True
    assert any(dep.startswith("pytest-randomly") for dep in project["dependency-groups"]["dev"])
    for path in ("src", "models/shared", "CLAUDE.md", ".claude", "models/real_income/ruff.toml"):
        assert not (repo / path).exists(), path
    code = "".join(path.read_text() for path in (repo / "models").rglob("*.py"))
    assert "trellis.example" not in code  # imports point at the repo's own model
    assert "{{" not in (repo / "README.md").read_text() + (repo / "pyproject.toml").read_text()
    assert "uv run trellis docs agent-guide" in (repo / "AGENTS.md").read_text()
    assert not (repo / ".agents").exists()  # the guide ships with trellis, so no repo holds a copy that goes stale
    assert not any(path.is_symlink() for path in repo.rglob("*"))  # copies, which Git on Windows checks out as files


def test_a_new_repos_own_lint_takes_a_reject_with_its_reason_inline(tmp_path: Path) -> None:
    repo = new_repo("sma", "income", directory=tmp_path, index=INDEX, uv_sync=False)
    model = repo / "models" / "income" / "model.py"
    model.write_text(model.read_text() + '\n\ndef _limit(weight: float) -> None:\n    if weight > 1:\n        raise trellis.Reject(f"weight {weight} is over 1")\n')

    ruff = subprocess.run(["ruff", "check", "--select", "EM,TRY003", str(model)], cwd=repo, capture_output=True, text=True, check=False)  # noqa: S603, S607 -- the checkout's ruff

    assert ruff.returncode == 0, ruff.stdout
    assert "from trellis import run\n" in (main := (repo / "models" / "income" / "main.py").read_text())
    assert 'data="tests/fixture")' in main  # runs as generated, with no settings file


def test_a_new_repo_takes_trellis_from_the_internal_index_or_a_checkout(tmp_path: Path) -> None:
    indexed = tomllib.loads((new_repo("sma", "income", directory=tmp_path, index=INDEX, uv_sync=False) / "pyproject.toml").read_text())
    checked_out = tomllib.loads((new_repo("sma", "income", directory=tmp_path / "dev", trellis_path=CHECKOUT, uv_sync=False) / "pyproject.toml").read_text())

    assert indexed["tool"]["uv"]["index"] == [{"name": "internal", "url": INDEX}]
    assert indexed["tool"]["uv"]["sources"] == {"trellis": {"index": "internal"}, "fi-core": {"index": "internal"}}
    sources = checked_out["tool"]["uv"]["sources"]
    assert sources["trellis"] == {"path": CHECKOUT.resolve().as_posix(), "editable": True}
    assert set(sources) == {"trellis", "fi-core"}  # where the checkout takes them from, so the repo resolves them as it does


@pytest.mark.parametrize("sources", [{}, {"index": INDEX, "trellis_path": CHECKOUT}], ids=["neither", "both"])
def test_a_new_repo_that_does_not_say_where_trellis_comes_from_is_refused(tmp_path: Path, sources: dict[str, object]) -> None:
    """PyPI has an unrelated package named `trellis`, which a repo with no source for trellis would install."""
    with pytest.raises(ValueError, match="PyPI"):
        new_repo("sma", "income", directory=tmp_path, uv_sync=False, **sources)  # ty: ignore[invalid-argument-type] -- each case's keywords

    assert not (tmp_path / "sma").exists()


def test_the_second_model_brings_the_shared_folder_and_both_pass_their_contract_tests(tmp_path: Path, on_path: list[str]) -> None:
    repo = new_repo("sma", "income", directory=tmp_path, index=INDEX, uv_sync=False)
    new_model("ladder", repo=repo, uv_sync=False)
    on_path.insert(0, str(repo))

    assert listed(repo) == {"income": "models.income.model", "ladder": "models.ladder.model"}
    assert (repo / "models" / "shared" / "README.md").is_file()
    for module in listed(repo).values():
        model = models.load(module)
        check_params(model, model.directory / "params" / "default.json")
        check_fixture(model, model.directory / "tests" / "fixture", model.directory / "params" / "default.json")
        check_imports(model)


def test_a_new_model_is_listed_in_the_repos_readme_whatever_columns_its_table_has(tmp_path: Path) -> None:
    repo = new_repo("sma", "income", directory=tmp_path, index=INDEX, uv_sync=False)
    readme = repo / "README.md"
    readme.write_text(readme.read_text().replace("| Model | Folder |\n|---|---|", "| Model | Folder | What it does |\n|---|---|---|"))

    new_model("model-portfolio", repo=repo, uv_sync=False)

    assert "| `income` | `models/income/` |\n| `model-portfolio` | `models/model_portfolio/` | |\n" in readme.read_text()


def test_a_model_name_that_is_taken_or_cannot_name_a_module_is_refused(tmp_path: Path) -> None:
    repo = new_repo("sma", "income", directory=tmp_path, index=INDEX, uv_sync=False)

    with pytest.raises(FileExistsError, match="already has a model named income"):
        new_model("income", repo=repo, uv_sync=False)
    with pytest.raises(ValueError, match="cannot name a Python package"):
        new_model("2fast", repo=repo, uv_sync=False)


def starter(tmp_path: Path) -> Path:
    """A template repo, as a firm keeps one: a model repo whose model, `fixed`, splits each budget across its best two
    items, marked as a template, with a checkout's leftovers that a copy leaves out."""
    repo = new_repo("starter", "fixed", directory=tmp_path / "templates", trellis_path=CHECKOUT, uv_sync=False)
    with (repo / "pyproject.toml").open("a") as pyproject:
        pyproject.write('\n# What `trellis new repo --template` copies.\n[tool.trellis.template]\nmodel = "fixed"\n')
    params = repo / "models" / "fixed" / "params" / "default.json"
    params.write_text(params.read_text().replace('"top": 3', '"top": 2'))
    (repo / ".env").write_text("WAREHOUSE_CONNECTION_STRING=Server=sql.contoso.com;PWD=secret\n")
    (repo / "snapshots").mkdir()
    (repo / "uv.lock").write_text("version = 1\n")
    return repo


def test_a_repo_from_a_template_is_the_template_with_its_model_renamed_and_passes_its_own_checks(tmp_path: Path, on_path: list[str]) -> None:
    repo = new_repo("sma", "real-income", directory=tmp_path, index=INDEX, template=starter(tmp_path), uv_sync=False)
    on_path.insert(0, str(repo))

    project = tomllib.loads((repo / "pyproject.toml").read_text())
    assert project["project"]["name"] == "sma"
    assert project["project"]["entry-points"]["trellis.models"] == {"real-income": "models.real_income.model"}
    assert "trellis" not in project["tool"]  # no longer a template
    assert "--template` copies" not in (repo / "pyproject.toml").read_text()  # nor the comment that said so
    readme = (repo / "README.md").read_text()
    assert "| `real-income` | `models/real_income/` |" in readme
    assert "models/fixed/" not in readme
    assert project["tool"]["uv"]["sources"] == {"trellis": {"index": "internal"}, "fi-core": {"index": "internal"}}
    assert project["tool"]["uv"]["index"] == [{"name": "internal", "url": INDEX}]
    assert (repo / "models" / "real_income" / "params" / "default.json").read_text().count('"top": 2') == 1  # the template's own code
    assert not (repo / "models" / "fixed").exists()
    for path in (".env", "snapshots", "uv.lock"):
        assert not (repo / path).exists(), path
    assert (repo / ".git").is_dir()  # a repo of its own, not the template's history
    code = "".join(path.read_text() for path in (repo / "models").rglob("*.py"))
    assert "models.fixed" not in code
    assert "models.real_income" in code
    model = models.load("models.real_income.model")
    check_params(model, model.directory / "params" / "default.json")
    check_fixture(model, model.directory / "tests" / "fixture", model.directory / "params" / "default.json")
    check_imports(model)


def test_a_template_may_be_a_git_url_cloned_for_the_copy(tmp_path: Path) -> None:
    template = starter(tmp_path)
    for command in (["init", "--quiet", "--initial-branch=main"], ["add", "--all"], ["-c", "user.name=t", "-c", "user.email=t@contoso.com", "commit", "--quiet", "-m", "starter"]):
        subprocess.run(["git", *command], cwd=template, check=True)  # noqa: S603, S607 -- git, from PATH
    subprocess.run(["git", "clone", "--quiet", "--bare", str(template), str(tmp_path / "starter.git")], check=True)  # noqa: S603, S607

    repo = new_repo("sma", "income", directory=tmp_path / "made", trellis_path=CHECKOUT, template=f"file://{tmp_path / 'starter.git'}", uv_sync=False)

    assert (repo / "models" / "income" / "model.py").is_file()
    assert not (repo / ".env").exists()  # git ignores it: it was never in the template's history
    sources = tomllib.loads((repo / "pyproject.toml").read_text())["tool"]["uv"]["sources"]
    assert sources["trellis"] == {"path": CHECKOUT.resolve().as_posix(), "editable": True}
    assert set(sources) == {"trellis", "fi-core"}


def test_a_model_from_a_template_is_its_model_folder_alone_renamed(tmp_path: Path) -> None:
    template = starter(tmp_path)
    repo = new_repo("sma", "income", directory=tmp_path, index=INDEX, uv_sync=False)

    new_model("ladder", repo=repo, template=template, uv_sync=False)

    assert (repo / "models" / "ladder" / "params" / "default.json").read_text().count('"top": 2') == 1
    assert "models.ladder" in (repo / "models" / "ladder" / "model.py").read_text()
    assert listed(repo) == {"income": "models.income.model", "ladder": "models.ladder.model"}


def test_a_folder_that_is_not_a_template_is_refused(tmp_path: Path) -> None:
    plain = new_repo("plain", "income", directory=tmp_path / "templates", index=INDEX, uv_sync=False)

    with pytest.raises(LookupError, match=r"is not a template: its pyproject.toml has no \[tool.trellis.template\]"):
        new_repo("sma", "income", directory=tmp_path, index=INDEX, template=plain, uv_sync=False)


def test_template_copies_binary_parquet_files_rejects_keywords_and_shared_and_handles_quoted_entry_point(tmp_path: Path) -> None:
    import pandas as pd  # noqa: PLC0415

    # Starter template with a hyphenated quoted model name AND a binary .parquet fixture file
    template = new_repo("starter", "real-fixed", directory=tmp_path / "templates", trellis_path=CHECKOUT, uv_sync=False)
    with (template / "pyproject.toml").open("a") as pyproject:
        pyproject.write('\n[tool.trellis.template]\nmodel = "real-fixed"\n')
    parquet_src = template / "models" / "real_fixed" / "tests" / "fixture" / "extra.parquet"
    pd.DataFrame({"x": [1, 2, 3]}).to_parquet(parquet_src, index=False)

    # Both new_repo --template and new_model --template preserve binary .parquet files and handle quoted entry-point keys
    made = new_repo("sma", "real-income", directory=tmp_path / "out", index=INDEX, template=template, uv_sync=False)
    assert pd.read_parquet(made / "models" / "real_income" / "tests" / "fixture" / "extra.parquet")["x"].tolist() == [1, 2, 3]
    assert listed(made) == {"real-income": "models.real_income.model"}

    new_model("ladder", repo=made, template=template, uv_sync=False)
    assert pd.read_parquet(made / "models" / "ladder" / "tests" / "fixture" / "extra.parquet")["x"].tolist() == [1, 2, 3]

    # Python keywords and "shared" are refused as model names
    with pytest.raises(ValueError, match="Python keywords"):
        new_model("class", repo=made, uv_sync=False)
    with pytest.raises(ValueError, match="shared"):
        new_model("shared", repo=made, uv_sync=False)
