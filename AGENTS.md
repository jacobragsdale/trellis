# Agent guide

This repo is `trellis`, the package that quants' model repos depend on, built on `fi-core`, the firm's shared data and
I/O layer: datasets, loading, storage, logging, exit codes, `Meta` and the environments file. A model is a folder in a
repo's `models/`, whose `model.py` exports `Params`, `Data`, `Results` and `solve`, `solve_group` for portfolios solved
together, or both, plus optional hooks, `plan` among them, and `Outputs`; `trellis` loads its data in the parent
process, along the graph its `Data` declares, solves each portfolio, or each step of its plan, in worker processes,
checks each portfolio's results against the tables it declares, saves a snapshot that replays, and renders its
outputs and writes them to folders. It knows tables, keys, params and portfolio ids, and no finance.
[docs/design.md](docs/design.md) is the design it implements, with its deviations,
[docs/developer-experience.md](docs/developer-experience.md) specifies how a quant works in a model repo, and
[docs/trellis-overview.pdf](docs/trellis-overview.pdf) is the overview every feature here must keep accurate.

## Where things are

A run flows top to bottom through this table. Every module opens with a docstring that says what it holds. All paths
are under `src/trellis/`.

| Path | Holds |
|---|---|
| `__init__.py` | The model contract's names (`Group`, `Reject`, `Plan`, `Decisions`, `Output`, `Outputs`, the `schema` markers, and `fi-core`'s `Row`, `Dataset`, `Provider`, `FileQuery`, `compute`, `AS_OF`, `Meta`, `Owner` and the errors, re-exported), and `trellis.load`, `open_run`, `OpenedRun`, `solve`, `describe`, `run`, `replay`, `state_before`, `sweep`, `regress` and `Run`, which load `api.py` on first use, by name, so no import graph has an edge to it. |
| `api.py` | `load`, `open_run`, `solve`, `describe` (overloaded for model or `Dataset`), `run`, `replay`, `state_before`, `sweep` and `regress`, as a model's `main.py` or a notebook calls them: paths from the model's folder, `env_file=` read via `fi_core.environments.load_env_file` into an explicit mapping (never mutating `os.environ`; `os.environ` always wins; default `".env"` optional, explicit non-default required), `data=` entries and `patches=` folders, and snapshots in the repo's `snapshots/`. |
| `cli.py` | The commands `run`, `replay`, `plan`, `show`, `diff`, `list`, `sweep` and `regress`, in `COMMANDS`; global `--version` and `--env-file` (auto-loads `<repo_root>/.env`); `--snapshot-root` (alias `--snapshots`) on every command that reads or writes snapshots; `run` is **dry-run by default** and takes `--publish` to write outputs to the environment's destinations, refusing it with `--fixture`, `--data` or `--patches`, and failing before anything loads when the environment lacks a destination an output names; `--atol`/`--rtol` on `diff` and `regress`; SIGTERM unwinds (`KeyboardInterrupt`), restores its handler in `finally:`, and exits 1; `fi_core.errors.ExitCode` exit codes (`0` ok, `1` error, `2` usage, `3` NotReady, `4` Unavailable, `5` InvalidData / zero accepted / a diff, `6` an output failed, `7` partial rejected). |
| `settings.py`, `context.py` | The environment variables (`Settings.from_environ(environ)` without mutating `os.environ`), `FI_ENVIRONMENTS` and `FI_ENVIRONMENT` before `TRELLIS_*` (blank strings normalized to `None`, falling back to `fi_core.environments.discover_default_location()`); the only place sources open, through `fi_core.environments.open_loader`; and the snapshot root, `TRELLIS_SNAPSHOT_ROOT` or the environment's `snapshot_root`. |
| `models.py` | Finding a model by its `trellis.models` entry point or module path, and reading its hooks, checked against each other as it loads: `solve`, `solve_group` or both, the latter with `plan`, state hooks as a pair with a plan and required keyword-only `state` on all solve hooks, and each hook `trellis` no longer calls refused with what to write; `Params` is optional. |
| `contract.py` | `trellis.Params` (strict), `trellis.Datasets` (typed dataset attributes, `portfolios` among them), `trellis.Results` and `trellis.Table` (the tables a decision returns), `trellis.Decisions` (each portfolio's `Results`, what `solve_group` returns for a group), `trellis.Group` (what `solve_group` receives, with lazy `portfolios` and `data`, and `solve_each`, which solves each portfolio alone in the group's process), `trellis.Reject`, `trellis.Metrics`, and `Tables`, result tables stacked across portfolios, read by name or by `Table`. |
| `frames.py`, `schema.py` | A result table's checks and a stacked table's schema, over `fi_core.data.row.conform`; the row markers (`Id`, `Format`, `Agg`, ...). Declaring (`Dataset`, `Provider`), loading, layers and patches are `fi-core`'s (`fi_core.data`). |
| `errors.py` | `fi_core.errors`' `NotReady` (`3`), `Unavailable` (`4`), `InvalidData` (`5`) and `ContractError`, re-exported, and `WorkerDiedError` (`1`). |
| `runs.py` | `load_data`, the model's datasets through `fi_core.data.loader.load_all`, its `portfolios` listing first (patches applied before portfolio filtering, shared deadline budget); `run_model` (with `on_loaded`, fail-fast background save, shared precomputed frames), `replay_run` (always whole, canonical Arrow schemas, `on_loaded`), `plan_run`, `open_snapshot` (lazy `Snapshot.params`), `iter_saved_runs` (lazy, skips corrupt runs with a warning) and `latest` (with `prev`), which the command line and `api.py` share, params via `fi_core.params.apply_overrides`, and `Run`, a run's result with its status, reasons, metrics, result tables and `plan`, and for a plan with groups `groups`, `group_members` and `group_metrics`. |
| `plan.py` | `trellis.Plan`, the series-parallel tree of portfolios solved alone and groups solved together that a model's `plan` returns: its builders (`series`, `parallel`, `group`, `groups`, `waves`, `chains`), normalized as built, its check against the ready portfolios, its summary and its JSON (pure, no I/O). |
| `solving.py` | `solve_all`, which calls `prepare_run`, calls `plan(data, inputs, params)`, checks the plan before per-portfolio preparation, and walks it: each step with `solve` or `solve_group`, a `parallel`'s steps at once up to `workers` in flight, a `series` one after another, advancing model state from accepted results in plan order, prefetching `prepare_portfolio` across worker processes ahead of sequential steps and groups (bounded to `max(workers * 4, 32)` prepared portfolios), and fusing `prepare_portfolio` + `solve` for solo `Plan.parallel`, saturated `Plan.chains`, or no-`plan` models; a step with nothing parallel above it solves in this process after the data has saved. Results are checked where they are made; a solve error, or `trellis.Reject`, rejects its portfolio, or its group, with a reason that names the model's line; a portfolio that fails `prepare_portfolio` is left out of its group's `solve_group` call, and a group with no ready members is skipped. Work a dead worker took is tried again alone, a series a step at a time, and a step that dies alone raises `WorkerDiedError`. |
| `engine.py` | `Workers`, the run's one `spawn` process pool, started on first use, which sets `OPENBLAS_NUM_THREADS=1` for its workers, and a process of one for work tried again alone; a block that raises, as a stopped run's does, terminates its workers; `auditing_no_io`, which blocks I/O while model code runs. |
| `outputs.py` | `trellis.Outputs` and `trellis.Output` (with `when` and `suffix`): what a model's runs write where, a frame, JSON, text or bytes, with no I/O. |
| `publish.py` | Rendering each output into the run's snapshot (`outputs/NAME.parquet`, `.csv`, `.json`, `.txt` or `.bin`, with state in `outputs/status.json`), and delivering rendered outputs to the environment's destinations: `RootDestination` (`kind = "file"` with `root`: `ROOT/AS_OF/NAME-RUN_ID.EXT`), `PathDestination` (`kind = "file"` with a `path` template), and `noop`. |
| `snapshots.py` | The snapshot, through `fi_core.storage.Root`, saved in two phases: `run.json` (`RunInfo` with `schema_version=1`, `extra="ignore"` on persisted models, `state` `loaded` then `solved`, `layers`, and `kind` in `run`/`what-if`/`replay`), each dataset as canonical Arrow and dropped rows, then portfolio status/reasons/metrics, result tables, and `groups.parquet`/`group_metrics.parquet`; plus frozen lazy `OpenedRun` (`inputs`, `tables`, `dropped`, `outputs`, `portfolios`, `reasons`, `metrics`, `groups`, `group_metrics`). |
| `research.py` | `sweep` (isolates `snapshot.data.frames` per variant and shares one worker pool across variants), `regress` (uses `fi_core.diff.diff_frames` with `atol`/`rtol`, supports keyless tables and union of tables), `state_before` and `describe`. |
| `testing.py` | What a model repo's tests use: `ContractTests` (7 tests), with `check_params`, `check_fixture` (plus `check_agg_weights`), `check_plan`, `check_pickles`, `check_queries`, `check_imports` (`FORBIDDEN` including `"dotenv"`) and `check_no_committed_env_files`, and builders, `group(...)` among them. |
| `example/` | The skeleton: a neutral model, laid out as a model's folder in a repo, with its fixture, params and tests. It uses every part of the contract and nothing from finance. Its `ruff.toml` sorts imports as a model repo does. |

## Rules to keep

- Model code and workers do no I/O. The parent loads, the workers compute, and the parent saves; replay and snapshots
  depend on it. `lint-imports` enforces it for the core's pure modules and the skeleton's model, `fi_core`'s I/O
  modules included (workers may log, through `fi_core.logs`), and each model's contract tests enforce it in model
  repos, from `model.py`'s imports: `main.py` and the tests are not model code.
- What `fi-core` does, `trellis` does not do again: a module here adapts it, and holds only what is `trellis`'s own.
- The core holds no finance: no shared datasets, finance field types, rounding, checks of what a decision contains, or
  solver. Finance code lives in the repos that use `trellis`, or a library they share.
- No module of the core imports the skeleton, `trellis.example`: `lint-imports` enforces it.
- `trellis/__init__.py` loads `api.py` only on first use of `trellis.load`, `open_run`, `OpenedRun`,
  `solve`, `describe`, `run`, `replay`, `state_before`, `sweep`, `regress` or `Run`, by name, so model code, which imports `trellis`, imports no
  source, and no import graph has the edge.
- Snapshots hold each dataset as loaded, never a frame derived from one, so replay reruns the model's hooks. A run's
  data saves while it solves, and the run waits for that save however solving ends and before it saves, renders or
  delivers anything it solved, and before any step solves in the parent process, so a run that fails while solving,
  or whose worker dies, replays. The save holds copies of the frames, which
  pandas copies on write, so a hook that changes its data in place never changes the snapshot.
- Every query takes only the as-of date, its needs, filled from other datasets' frames by the model's `Data`, and for
  a dataset with `per` the portfolio ids. Params never change what is loaded, so a sweep can run every variant from
  one snapshot.
- A portfolio is accepted only when its hooks raised nothing and its `Results` carry no reasons.
- Every value is a float or an int.
- A result row model never has a `portfolio_id`: the core adds the column when it stacks portfolios' tables.
- A field added to `RunInfo` gets a default, so snapshots from older versions still load.
- A run from Python renders its outputs and never delivers them; only `trellis run --publish` delivers. `trellis run`
  is dry-run by default and refuses `--publish` with `--fixture`, `--data`, or `--patches`. An output declared
  `when="any_accepted"`, the default, is not delivered by a run that accepted no portfolio.
- A replay solves the whole run again; a few portfolios solve again with `run(model, data=RUN_ID, portfolios=...)`.
- Model state is read-only. Only checked, accepted decisions advance it. A parallel join applies them to the
  common incoming value in plan order. State errors fail the run before outputs. Inspection uses the saved
  plan, parameters, datasets, status, metrics and results without re-solving. Never save model state.
- A plan is checked before anything solves: every ready portfolio once, each in a step the model can solve.
- A field added to a row model gets a default, so saved runs still load: a snapshot's frame that lacks it is filled
  with the default, and a column the row model dropped is ignored. A load from a source needs every field's column,
  and ignores one the row model lacks.
- A dataset is read per portfolio only when it says `per`; nothing is inferred from a column's name. A row that fails
  validation fails the load unless the dataset says `on_invalid="drop"`, and `trellis` never picks one of two rows
  that share a key.
- The skeleton is what every model repo starts from: after changing it, run its own tests and `trellis run` on its
  fixture (see Checks).
- Say "portfolio", never "account", except in SQL Server's own table and column names.
- Document model fields with a docstring under them, not a comment: it becomes the field's description.

## Changing the core

- A source kind the firm shares belongs in `fi-core`, or an adapter class outside `trellis`, named in the environments
  file by its import path; `trellis` builds in none. `trellis` delivers outputs to folders and nowhere else. A new I/O module of `fi-core`'s, or a driver, goes
  in the import contracts in `pyproject.toml` and in `FORBIDDEN` in `testing.py`.
- A source's address, limits and credentials are the environment's, never a setting of `trellis` or a model repo's.
- A command is a handler in `cli.py`, registered in `COMMANDS`; its Python twin, if it has one, is in `api.py`.
- A docs page is a Markdown file in `docs/`, and a link from the README.

## Checks

```sh
uv run pre-commit run --all-files   # ruff, ty, lockfile, import contracts
uv run pytest                        # the core's tests and the skeleton's
```

To check the skeleton end to end, from this checkout:

```sh
uv run trellis run trellis.example.model --fixture && uv run trellis plan trellis.example.model --fixture
uv run python src/trellis/example/main.py   # fixture by default; drop data= for live data
```

`snapshots/` is not in git, and a snapshot written before a schema change may not load.
