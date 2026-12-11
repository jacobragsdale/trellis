"""`trellis new`: a model repo, or a model in one, from the installed package's skeleton and templates, so a generated
repo matches the `trellis` version that made it, or from a template, a model repo the firm keeps, such as a fixed income
starter. `new_repo` writes the repo, with its first model in `models/MODEL/`, runs `git init` and `uv sync`, and leaves
the first commit to the quant; `new_model` adds a model to the repo it runs in, with its entry point and its row in
the README, and `models/shared/` with the repo's second model. A repo always says where it takes `trellis` from, the
firm's index or a checkout, because PyPI has an unrelated package of that name.

A template is a model repo, at a path or a git URL, whose `pyproject.toml` has `[tool.trellis.template]` with `model`,
the model to copy. `new_repo` copies the repo, without `.git`, `.venv`, `snapshots`, `uv.lock` and caches, renames that
model's folder and module to the new model's, sets the project's name and the entry point, and writes where `trellis`
comes from; `new_model` copies the model's folder alone. Copied code does not update: a fix in the template reaches new
repos only."""

import importlib.metadata
import keyword
import re
import shutil
import subprocess
import tempfile
import tomllib
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path

PACKAGE = Path(__file__).parent
EXAMPLE = PACKAGE / "example"
TEMPLATES = PACKAGE / "templates"


def _version_range(package: str, *, fallback: str) -> str:
    """`<package>>=major.minor,<upper>`: on 0.x caps at next minor (`<0.{minor+1}`); on 1.x+ caps at `<{major+1}.0`."""
    try:
        raw = importlib.metadata.version(package)
    except importlib.metadata.PackageNotFoundError:
        return fallback
    match = re.match(r"^(\d+)\.(\d+)", raw)
    if match is None:
        return fallback
    major, minor = int(match.group(1)), int(match.group(2))
    upper = f"0.{minor + 1}" if major == 0 else f"{major + 1}.0"
    return f"{package}>={major}.{minor},<{upper}"


def _core_tag() -> str:
    try:
        return f"v{importlib.metadata.version('fi-core')}"
    except importlib.metadata.PackageNotFoundError:
        return "v0.3.0"


TRELLIS = _version_range("trellis", fallback="trellis>=0.7,<0.8")
_SKIP = {"__pycache__", "ruff.toml"}  # the example's ruff.toml sorts its imports as a model repo's pyproject.toml does
# Stored under other names, so they act on no repo but the one they are copied into: without their dot, and
# pyproject.toml, which ruff would read as this package's config, as .in.
_STORED = {
    "gitignore": ".gitignore",
    "dockerignore": ".dockerignore",
    "env.example": ".env.example",
    "pre-commit-config.yaml": ".pre-commit-config.yaml",
    "python-version": ".python-version",
    "pyproject.toml.in": "pyproject.toml",
}


_LEFT_OUT = {".git", ".venv", "snapshots", "uv.lock", "__pycache__", ".pytest_cache", ".ruff_cache", ".grimp_cache", ".mypy_cache", "deliveries"}
"""What a template's copy leaves out: its history, environment, runs, lockfile and caches."""


def new_repo(name: str, model: str, *, directory: Path, index: str | None = None, trellis_path: Path | None = None, template: str | Path | None = None, uv_sync: bool = True) -> Path:
    """A model repo `directory/name`, with one model, `model`, copied from the skeleton into `models/MODEL/`, or the
    repo `template` is, with its model renamed to `model`. It takes `trellis` from `index`, the internal index it is
    published to, or from `trellis_path`, a checkout of it, editable."""
    if (index is None) == (trellis_path is None):
        msg = "say where the repo takes trellis from, with one of --index, the internal index it is published to, or --trellis-path, a checkout of it"
        msg += ": PyPI's trellis is an unrelated package, which a repo without either would install"
        raise ValueError(msg)
    repo = directory / name
    if repo.exists() and any(repo.iterdir()):
        msg = f"{repo} exists and is not empty"
        raise FileExistsError(msg)
    if template is not None:
        with _template(template) as found:
            _copy_template(found, repo, name, model, source=_source(index, trellis_path))
    else:
        names = {"repo": name, "model": model, "module": _identifier(model), "trellis": TRELLIS, "source": _source(index, trellis_path)}
        _copy(TEMPLATES / "repo", repo, names)
        _write(repo / "models" / "__init__.py", "")
        _copy_model(repo, model)
    _run(["git", "init", "--quiet", "--initial-branch=main"], repo)
    if uv_sync:
        _run(["uv", "sync", "--quiet"], repo)
    return repo


def new_model(name: str, *, repo: Path, template: str | Path | None = None, uv_sync: bool = True) -> Path:
    """Add model `name`, copied from the skeleton, or from `template`'s model, to the model repo at `repo`, with its
    entry point and its row in the README; with the repo's second model, add `models/shared/` too."""
    pyproject = repo / "pyproject.toml"
    if not pyproject.exists():
        msg = f"{repo} has no pyproject.toml: run trellis new model in a model repo, or trellis new repo to make one"
        raise FileNotFoundError(msg)
    others = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"].get("entry-points", {}).get("trellis.models", {})
    if name in others:
        msg = f"{repo} already has a model named {name}"
        raise FileExistsError(msg)
    if template is not None:
        with _template(template) as found:
            directory = _copy_template_model(found, repo, name)
    else:
        directory = _copy_model(repo, name)
    text = pyproject.read_text(encoding="utf-8")
    header = '[project.entry-points."trellis.models"]\n'
    line = f'{name} = "models.{_identifier(name)}.model"\n'
    pyproject.write_text(text.replace(header, header + line) if header in text else f"{text.rstrip()}\n\n{header}{line}", encoding="utf-8", newline="\n")
    _list_in_readme(repo / "README.md", name, f"models/{_identifier(name)}/")
    if others and not (repo / "models" / "shared").exists():
        _copy(TEMPLATES / "shared", repo / "models" / "shared", {})
    if uv_sync:  # the entry point is installed metadata: uv reinstalls the project to list it
        _run(["uv", "sync", "--quiet"], repo)
    return directory


@contextmanager
def _template(template: str | Path) -> Generator[Path]:
    """The template repo: a path, or a git URL, cloned shallowly into a temporary folder for the block."""
    text = str(template)
    if "://" in text or text.startswith("git@") or text.endswith(".git"):
        with tempfile.TemporaryDirectory(prefix="trellis-template-") as scratch:
            _run(["git", "clone", "--quiet", "--depth", "1", text, scratch], Path.cwd())
            yield Path(scratch)
        return
    if not (path := Path(template)).is_dir():
        msg = f"--template {template} is neither a folder nor a git URL"
        raise FileNotFoundError(msg)
    yield path


def template_model(template: Path) -> str:
    """The model a template repo copies: `model` of its `pyproject.toml`'s `[tool.trellis.template]`."""
    pyproject = template / "pyproject.toml"
    found = tomllib.loads(pyproject.read_text(encoding="utf-8")).get("tool", {}).get("trellis", {}).get("template", {}).get("model") if pyproject.exists() else None
    if found is None:
        msg = f"{template} is not a template: its pyproject.toml has no [tool.trellis.template] with model, the model to copy"
        raise LookupError(msg)
    if not isinstance(found, str):
        msg = f"{template}'s [tool.trellis.template] model is {found!r}: name the model to copy, as a string"
        raise TypeError(msg)
    if not (template / "models" / _identifier(found) / "model.py").exists():
        msg = f"{template}'s [tool.trellis.template] names model {found}, which has no models/{_identifier(found)}/model.py"
        raise FileNotFoundError(msg)
    return found


def _copy_file(source: Path, target: Path, names: dict[str, str], rename: dict[str, str] | None = None, *, transform: Callable[[str], str] | None = None) -> None:
    """Copy `source` to `target`, substituting text files and byte-copying binary files such as `.parquet` fixtures."""
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        text = source.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        shutil.copyfile(source, target)
        return
    text = _fill(text, names, rename)
    if transform is not None:
        text = transform(text)
    _write(target, text)


def _copy_template(template: Path, repo: Path, name: str, model: str, *, source: str) -> None:
    """The template repo into `repo`, its model renamed, its project named, and its `trellis` source set."""
    old = template_model(template)
    renames = _renames(old, model)
    for file in sorted(template.rglob("*")):
        relative = file.relative_to(template)
        if not file.is_file() or _LEFT_OUT & set(relative.parts) or _secret(file):
            continue
        parts = [_identifier(model) if part == _identifier(old) and i == 1 and relative.parts[0] == "models" else part for i, part in enumerate(relative.parts)]
        target = repo.joinpath(*parts)
        transform = (lambda text: text.replace(f"`{old}`", f"`{model}`")) if relative.parts == ("README.md",) else None
        _copy_file(file, target, {}, renames, transform=transform)
    pyproject = repo / "pyproject.toml"
    pyproject.write_text(_as_new_repo(pyproject.read_text(encoding="utf-8"), name, old, model, source), encoding="utf-8", newline="\n")


def _copy_template_model(template: Path, repo: Path, model: str) -> Path:
    """The template's model alone into `models/MODEL/`, its imports pointed at the new module."""
    old = template_model(template)
    source, directory = template / "models" / _identifier(old), repo / "models" / _identifier(model)
    if directory.exists():
        msg = f"{directory} exists"
        raise FileExistsError(msg)
    renames = _renames(old, model)
    for file in sorted(source.rglob("*")):
        if file.is_file() and not _LEFT_OUT & set(file.relative_to(source).parts) and not _secret(file):
            _copy_file(file, directory / file.relative_to(source), {}, renames)
    return directory


def _secret(file: Path) -> bool:
    """A settings file, which a checkout may hold and git ignores: never copied, since it holds credentials."""
    return file.name.startswith(".env") and file.name != ".env.example"


def _renames(old: str, new: str) -> dict[str, str]:
    return {f"models.{_identifier(old)}": f"models.{_identifier(new)}", f"models/{_identifier(old)}/": f"models/{_identifier(new)}/"}


def _as_new_repo(text: str, name: str, old: str, model: str, source: str) -> str:
    """A template's `pyproject.toml` as the new repo's: its project's name, its model's entry point under the new name,
    no `[tool.trellis.template]`, and `trellis` from `source` in place of wherever the template took it from."""
    text = re.sub(r'(?m)^(\[project\][^\[]*?^name\s*=\s*)"[^"]*"', lambda found: f'{found.group(1)}"{name}"', text, count=1)
    key_pattern = rf'(?:"{re.escape(old)}"|\'{re.escape(old)}\'|{re.escape(old)})'
    new_key = model if re.fullmatch(r"[A-Za-z0-9_-]+", model) else f'"{model}"'
    text = re.sub(rf'(?m)^{key_pattern}\s*=\s*"models\.{re.escape(_identifier(model))}\.model"', f'{new_key} = "models.{_identifier(model)}.model"', text)
    text = _drop_tables(text, lambda header, body: header == "[tool.trellis.template]" or (header == "[[tool.uv.index]]" and 'name = "internal"' in body))
    text = re.sub(r"(?m)^(?:trellis|fi-core)\s*=\s*\{[^\n]*\}\n", "", text)  # the template's own sources for trellis and the libraries it is built on
    text = _drop_tables(text, lambda header, body: header == "[tool.uv.sources]" and not body.strip())
    if re.search(r"(?m)^\[tool\.uv\.sources\]$", text):  # the template's other sources stay: trellis's joins them
        index, line = source.split("\n[tool.uv.sources]\n", 1)
        text = re.sub(r"(?m)^\[tool\.uv\.sources\]\n", lambda found: found.group(0) + line, text, count=1)
        return f"{text.rstrip()}\n{index}\n" if index.strip() else f"{text.rstrip()}\n"
    return f"{text.rstrip()}\n{source}"


def _drop_tables(text: str, drop: Callable[[str, str], bool]) -> str:
    """`text` without the TOML tables `drop` picks, by their header line and body, and the comment lines just above
    each, which describe it."""
    kept: list[str] = []
    for chunk in re.split(r"(?m)^(?=\[)", text):
        if chunk.startswith("[") and drop(chunk.split("\n", 1)[0].strip(), chunk.split("\n", 1)[1] if "\n" in chunk else ""):
            if kept:
                kept[-1] = re.sub(r"(?m)(?:^#[^\n]*\n)+\Z", "", kept[-1])
            continue
        kept.append(chunk)
    return "".join(kept)


def _list_in_readme(readme: Path, model: str, directory: str) -> None:
    """Add the model to the README's table of models, after its last row, where the README still has the table."""
    lines = readme.read_text(encoding="utf-8").splitlines(keepends=True) if readme.exists() else []
    if (header := next((i for i, line in enumerate(lines) if line.startswith("| Model | Folder |")), None)) is None:
        return
    last = header
    while last + 1 < len(lines) and lines[last + 1].startswith("|"):
        last += 1
    lines.insert(last + 1, f"| `{model}` | `{directory}` |{' |' * (lines[header].count('|') - 3)}\n")
    lines[last] = lines[last].rstrip("\n") + "\n"
    readme.write_text("".join(lines), encoding="utf-8", newline="\n")


def _copy_model(repo: Path, model: str) -> Path:
    """The example into `models/MODEL/`, with its imports pointed at the new module."""
    directory = repo / "models" / _identifier(model)
    if directory.exists():
        msg = f"{directory} exists"
        raise FileExistsError(msg)
    rename = {"trellis.example": f"models.{_identifier(model)}"}
    for file in sorted(EXAMPLE.rglob("*")):
        if file.is_file() and not _SKIP & set(file.relative_to(EXAMPLE).parts):
            _copy_file(file, directory / file.relative_to(EXAMPLE), {}, rename)
    return directory


def _copy(templates: Path, directory: Path, names: dict[str, str]) -> None:
    for template in sorted(templates.rglob("*")):
        if template.is_file() and "__pycache__" not in template.parts:
            relative = template.relative_to(templates)
            _copy_file(template, directory / relative.parent / _STORED.get(relative.name, relative.name), names)


def _fill(text: str, names: dict[str, str], rename: dict[str, str] | None = None) -> str:
    for old, new in (rename or {}).items():  # whole names: `models.income` but not `models.incomes`; `models/income/` before any character
        before, after = (r"\b" if old[0].isalnum() or old[0] == "_" else ""), (r"\b" if old[-1].isalnum() or old[-1] == "_" else "")
        text = re.sub(rf"{before}{re.escape(old)}{after}", new, text)
    return re.sub(r"\{\{(\w+)\}\}", lambda found: names.get(found.group(1), found.group(0)), text)


# PORT: replace this GitHub source with the internal package index once fi-core is published there. fi-core, the shared
# data and I/O layer trellis is built on, comes from the same index as trellis.
_CORE_GIT = "https://github.com/jacobragsdale/fi-core.git"
_CORE_TAG = _core_tag()


def _source(index: str | None, checkout: Path | None) -> str:
    """Where the repo takes `trellis` and the libraries it is built on from, as its pyproject says it: the internal index,
    or a checkout of `trellis`, editable, beside which its own sources say where the others are."""
    if checkout is not None:
        sources = _checkout_sources(checkout.resolve())
        lines = [f'trellis = {{ path = "{checkout.resolve().as_posix()}", editable = true }}', *(f"{name} = {spec}" for name, spec in sources.items())]
        return "\n[tool.uv.sources]\n" + "\n".join(lines) + "\n"
    sources = "".join(f'{name} = {{ index = "internal" }}\n' for name in ("trellis", "fi-core"))
    return f'\n[[tool.uv.index]]\nname = "internal"\nurl = "{index}"\n\n[tool.uv.sources]\n{sources}'


def _checkout_sources(checkout: Path) -> dict[str, str]:
    """Where a checkout of `trellis` takes fi-core from: its own `[tool.uv.sources]`, a path made absolute, so the
    generated repo resolves it as the checkout does; else its tag on GitHub."""
    found = tomllib.loads((checkout / "pyproject.toml").read_text(encoding="utf-8")).get("tool", {}).get("uv", {}).get("sources", {})
    spec = found.get("fi-core")
    if isinstance(spec, dict) and "path" in spec:
        path = (checkout / spec["path"]).resolve().as_posix()
        return {"fi-core": f'{{ path = "{path}", editable = true }}' if spec.get("editable") else f'{{ path = "{path}" }}'}
    return {"fi-core": f'{{ git = "{_CORE_GIT}", tag = "{_CORE_TAG}" }}'}


def _identifier(name: str) -> str:
    identifier = re.sub(r"\W", "_", name.replace("-", "_")).lower()
    if not identifier.isidentifier() or identifier[0].isdigit() or keyword.iskeyword(identifier) or identifier == "shared":
        msg = f"{name!r} cannot name a Python package or module: start with a letter, avoid Python keywords and 'shared', and use letters, digits, - and _"
        raise ValueError(msg)
    return identifier


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _run(command: list[str], cwd: Path) -> None:
    if shutil.which(command[0]) is None:
        msg = f"{command[0]} is not on PATH: run `{' '.join(command)}` in {cwd} once it is"
        raise FileNotFoundError(msg)
    subprocess.run(command, cwd=cwd, check=True)  # noqa: S603 -- fixed arguments, from PATH, as the quant runs them
