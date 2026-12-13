# trellis

**Upgrading from 0.7.0** — See the [hook and snapshot migration](docs/porting-changelog.md#080-upgrade)
for `prepare_run`, `solve`, `solve_group` and related changes.

Formerly `optim`: renamed on 2026-11-11, with its command, its `OPTIM_*` settings, now `TRELLIS_*`, and the
`optim.models` entry points, now `trellis.models`. Model repos pinned to `optim` keep working until they move.

The run loop that a firm's portfolio models share. A model is a folder of plain Python, whose `model.py` declares its
parameters, its datasets and how they depend on each other, the tables it returns and what its runs send where, and
solves each portfolio in a pure function, or groups of portfolios together, alone, at once or in the order its plan
says; `trellis` runs everything else the same way for every model: loading in the
parent process, along the graph the model declares, from sources the environment defines or from saved runs and
files; solving in parallel worker processes; checking each portfolio's results against the tables it declares;
snapshots that replay; outputs rendered and delivered; research sweeps; and logging. It knows tables, keys, params and
portfolio ids, and nothing about finance, which lives in the repos that use it. Models live in their own repos, which
depend on `trellis`, and an analyst runs one by pressing Run on its `main.py`. This is `trellis` 0.8.0. Its data
layer, sources, storage, logging, schedule metadata, import check, exit codes, manifest, termination log, auth and
environments file are `fi-core`'s, which `job-framework` shares; `trellis` keeps the model contract, planning,
solving, snapshots, outputs and the command line. For what the generic core left out, see
[What 0.3.0 removes](docs/developer-experience.md#what-030-removes).

When portfolios compete for a limited supply, [solve them in order](src/trellis/docs/how-to/solve-portfolios-in-turn.md).
Keep starting values in `inputs` and current availability in `state`. Use `trellis.state_before` to
inspect a saved decision without calling the optimizer.

## Start a model repo

You need [uv](https://docs.astral.sh/uv/) and git. `INDEX_URL` is the internal package index `trellis` is published to.

```sh
uvx --index INDEX_URL trellis new repo sma-optimizer income --index INDEX_URL
cd sma-optimizer
uv run pytest
```

The new repo holds one model, `models/income/`, copied from `trellis`'s skeleton: its `main.py`, `model.py`,
`outputs.py`, `datasets/`, params, and tests with a fixture and the model's contract tests. Around it are a README that
maps each kind of change to the file it goes in, a `Dockerfile`, an `azure-pipelines.yml` stub, the `.env.example` its
settings files are copied from, an `environments.example.toml` of its sources and destinations, and an `AGENTS.md`
that points coding agents at `uv run trellis docs agent-guide`, the guide of the `trellis` the repo installs.
`uv run trellis run income --fixture` runs the model on its fixture with no settings at all, and
`uv run trellis doctor income` checks what a live run needs. The second `--index` is required: PyPI has an unrelated package named `trellis`,
which a repo without it would install. `uv run trellis new model ladder` adds a second model, and `models/shared/` for
what they share. `--template REPO`, a path or a git URL, copies a template repo the firm keeps instead, such as a fixed
income starter.

## Documentation

[**Trellis overview (PDF)**](docs/trellis-overview.pdf) follows a portfolio model through data loading, optimization,
automated testing, replay and a data feed migration.

The docs ship with the package, so a repo reads the ones for the `trellis` it installed: `uv run trellis docs` lists them,
and `uv run trellis docs PAGE` prints one.

- [Build, replay and sweep your first model](src/trellis/docs/tutorial.md): from a new repo to a run, a reason to
  reject, a replay and a sweep, on the fixture.
- How-to guides: [run on live data](src/trellis/docs/how-to/run-on-live-data.md),
  [run on mock data](src/trellis/docs/how-to/run-on-mock-data.md), [write a patch](src/trellis/docs/how-to/write-a-patch.md),
  [add a dataset](src/trellis/docs/how-to/add-a-dataset.md), [wire a need](src/trellis/docs/how-to/wire-a-need.md),
  [add an output](src/trellis/docs/how-to/add-an-output.md),
  [find out why a portfolio was rejected](src/trellis/docs/how-to/find-out-why-a-portfolio-was-rejected.md),
  [compare params with a sweep](src/trellis/docs/how-to/compare-params-with-a-sweep.md),
  [share code between models](src/trellis/docs/how-to/share-code-between-models.md),
  [solve portfolios one at a time](src/trellis/docs/how-to/solve-portfolios-in-turn.md),
  [solve portfolios together, in groups, waves or chains](src/trellis/docs/how-to/solve-portfolios-together.md),
  and [run the QA suite](src/trellis/docs/how-to/run-the-qa-suite.md).
- [Reference](src/trellis/docs/reference.md): the repo's layout, the model contract, the Python API, the command line,
  the settings, the snapshot files, `trellis.testing` and the pytest plugin.
- [How trellis is put together](src/trellis/docs/explanation.md): why the core owns the loop, why it knows no finance,
  why model code does no I/O, and how runs replay.
- [The trellis framework](docs/design.md): the design this package implements, and the alternatives considered,
  [The developer experience](docs/developer-experience.md): how a quant works in a model repo, and
  [Shared datasets architecture](docs/shared-datasets-design.md): promoting the data layer into a firm-wide shared
  `Datasets` ecosystem (`fi-data` + `fi-datasets`), multi-provider routing, shadow reconciliation, and Arrow IPC.
- [trellis in pictures](docs/visual/index.html): the run, the graph, layers, snapshots, commands and tests as interactive
  figures. Open the file in a browser; it needs no server.
- [Porting changelog](docs/porting-changelog.md): every change since 0.3.1, the baseline a work fork took, through 0.8.0,
  grouped by feature in the order to port them, with the `PORT:` spots, behavior changes and a checklist.

## Develop trellis

```sh
uv sync
uv run pre-commit run --all-files   # ruff, ty, the lockfile and the import contract
uv run pytest                        # the core's tests, which also run the skeleton's
```

[AGENTS.md](AGENTS.md) maps every module and lists the rules to keep. The firm's pipeline builds and publishes the package to the internal index when a
version is tagged; the version is in `pyproject.toml`.
