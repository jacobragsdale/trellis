# Porting changelog: 0.3.1 to now

This page is for a coding agent that brings this public repo's changes into the internal work fork. It lists every
commit since the baseline the fork took, grouped by feature in the order to port them, the spots that need work-only
values, the behavior a reviewer could miss, and the checks to run after each step.

## Baseline and strategy

- **Baseline:** commit `04e41d0`, "Document the 0.3.1 fixes, and set the version to 0.3.1". The work fork started
  from it.
- **The work fork is the source of truth.** It has moved on by itself to `0.4.0`, so its files differ from this repo's
  in ways this page cannot list. Where the two disagree, keep the fork's behavior unless a change below is the reason
  for porting.
- **Port feature by feature, in the order below; don't run `git merge` blindly.** Each feature builds on the ones
  before it: the job contract (3) uses the data layer's providers (2), and multi-schedule `Meta` (5) extends the
  `Meta` and `trellis manifest` that (3) adds. For each feature, read its commit (`git show COMMIT`), apply it to the
  fork by hand or with `git cherry-pick -n COMMIT` followed by conflict resolution, then run the
  [checklist](#verification-checklist) before starting the next.
- The version in `pyproject.toml` is `0.4.0` here, since feature 6 adds to the model contract. That is this repo's
  number, not the fork's, which reached `0.4.0` by itself: keep the fork's version, and bump it as the fork's release
  process says.

To see every file a feature touched:

```sh
git log --stat 04e41d0..HEAD
git show --stat COMMIT
```

## Changes, by feature

### 1. Interactive architecture page (`87dd7d7`, `1c3204a`): docs only, optional

| Commit | Files |
|---|---|
| `87dd7d7` Add trellis in pictures | `docs/visual/index.html`, `docs/visual/app.js` (new), `README.md` (a link) |
| `1c3204a` Rebuild trellis in pictures | `docs/visual/index.html`, `docs/visual/app.js`, `docs/visual/fonts/` (Inter and JetBrains Mono `.woff2`, and their OFL licenses) |

One page of plain HTML, SVG and JavaScript, with no build step and no libraries, which opens from disk. It describes
0.3.1 by hand, so it drifts when commands or modules change. No code depends on it, so skipping it is safe. Its
examples are made up.

### 2. Shared datasets data layer (`6a2b39c`)

New: `src/trellis/data/shadow.py`, `docs/shared-datasets-design.md`, `tests/test_shared_data.py`. Changed:
`data/dataset.py`, `data/frames.py`, `data/graph.py`, `data/loader.py`, `api.py`, `context.py`, `contract.py`,
`runs.py`, `snapshots.py`, `sources/environments.py`, `research.py`, `testing.py`, `pytest_plugin.py`, `__init__.py`,
`reference.md`, `AGENTS.md`, `README.md`, `pyproject.toml` (the import contract).

- **Multi-provider `Dataset`.** A dataset sets either `source` and `query` or `providers={name: trellis.Provider(...)}`,
  never both. `default_provider` defaults to the first one declared. A `Provider` holds `source`, `query`, a `rename`
  of raw columns, a pure `transform`, and its own `batch_size`, `timeout` and `max_rows`. `Dataset.provider(name)`,
  `.all_providers()` and `.using(name)` pick one.
- **Choosing a provider per environment.** An environments section may set `provider = "..."` (the default for every
  multi-provider dataset) and `[environments.X.providers]` (one dataset's provider, or a `ShadowRoute`).
- **Shadow reconciliation.** `trellis.ShadowRoute(primary=..., shadow=...)` loads both providers, serves the primary,
  and records a key-aligned diff (`diff_frames`) as a `trellis.ShadowReport`. The snapshot gains
  `shadow/NAME.parquet`, and `run.json`'s `datasets` gain `provider` and `shadow_diffs`.
- **Arrow schemas.** `frames.arrow_schema(row)` derives a canonical PyArrow schema from a row model.
  `Dataset.arrow_schema()` and `Dataset.to_arrow(...)` use it.
- **Standalone loads.** `trellis.load(dataset, ...)` and `trellis.load_arrow(...)` load a dataset without a model.
  `as_of_date` and `portfolios` may be left out when the dataset's query does not use them. A dataset's `check` may take
  `(frame)` alone for an undated dataset.
- `Dataset.finish` no longer checks for duplicate keys when a dataset has no `key`.
- A run without `--portfolios` now fails early, with a clear message, when the model declares no `portfolios`
  dataset.

### 3. Unified job contract and operational hardening (`7fba8ef`, `fi-job-contract` v0.2.0)

New: `src/trellis/meta.py`, `src/trellis/manifest.py`, `tests/test_job_contract.py`, `tests/test_cache.py`,
`tests/test_saving.py`. Changed: `cli.py`, `errors.py`, `engine.py`, `runs.py`, `snapshots.py`, `storage.py`,
`settings.py`, `publish.py`, `models.py`, `new.py`, `data/dataset.py`, `data/loader.py`, `sources/environments.py`,
`docs/design.md`, `explanation.md`, `reference.md`, `AGENTS.md`, `pyproject.toml`, `uv.lock`.

- **New dependency: `fi-job-contract`**, the contract `trellis` shares with `etl-framework`. See
  [the `PORT:` table](#new-dependency-and-port-markers).
- **Unified exit codes** (`fi_job_contract.exit_codes`): `0` ok, `1` error, `2` usage, `3` `NotReady`, `4`
  `Unavailable`, `5` `InvalidData` or zero accepted portfolios, `6` an output failed to render or deliver, `7` some
  portfolios rejected. Before, `1` meant rejected portfolios and `70` meant any other error.
- **Termination log.** `trellis run` writes a `fi_job_contract.status.TerminationStatus` after each phase (`started`,
  `loaded`, `publishing`, `done`) to `/dev/termination-log`, or to the path the contract's variable names, with
  `outcome`, `exit_code`, `side_effects`, `summary` and, for a failed delivery, `recover_cmd` (`trellis publish
  RUN_ID`).
- **`WorkerDiedError`** (exit `1`). A worker process that dies repeatedly, for example when it runs out of memory,
  now fails the run. Before, it only rejected the portfolio.
- **Output state `delivering`.** It is written to `outputs/status.json` before a delivery starts, so a crash in the
  middle of a delivery shows up as one.
- **`trellis.Meta` and `trellis manifest`.** A model may export `Meta` (`Owner`, `Sla`, `Runbook`, tier, `schedule`
  or `consumes`, `produces`, `retry_safe=False`, `compute_profile`, `timeout_minutes`, `partitioning`,
  `blast_radius`). `trellis manifest` writes the flat v2 `manifest.json` (`fi_job_contract.manifest`) without opening
  any source.
- **Snapshots save while the model decides.** The data saves in a thread while the portfolios decide. The run waits
  for that save however deciding ends, so a run that fails while deciding still replays. Parquet is written with zstd
  at level 1, up to `WRITERS = 4` files at once. Frames are shallow-copied before the save, and pandas copies on
  write, so a hook that changes its data in place never changes the snapshot.
- **Dataset cache.** `Dataset(cacheable=True)`, the pure `Dataset.cache_key(provider, binds)`, a `Cache` protocol
  (`name`, `get`, `put`) that a `Loader` may be given, and `fresh=True` to read past the cache. The core keeps no cache
  of its own.
- **Fail-closed secret classification.** `trellis manifest` sorts `${VAR}`s with
  `fi_job_contract.env_secrets.extract_env_vars`.
- **Unified `environments.toml`.** It is read through `fi_job_contract.environments.read_environment_section`, which
  rejects unknown keys. `FI_ENVIRONMENTS` takes precedence over `TRELLIS_ENVIRONMENTS`, and `FI_ENVIRONMENT` is read
  when `TRELLIS_ENVIRONMENT` is unset, so one ConfigMap serves both frameworks.
### 4. Structured MSSQL connections and `etl-framework` source parity (`940c83e`, `fi-job-contract` v0.3.0)

New: `tests/test_structured_connections.py`. Changed: `sources/mssql.py`, `sources/oracle.py`,
`sources/environments.py`, `manifest.py`, `new.py`, `reference.md`, `pyproject.toml`, `uv.lock`.

- **Structured MSSQL fields:** `server`, `database`, `port`, `auth` (`sql`, `entra` or `integrated`), `user`,
  `password`, `encrypt` (`yes`, `strict` or `no`), `trust_server_certificate` and `options`.
  `fi_job_contract.connections` builds the connection string from them, with `Encrypt=yes;TrustServerCertificate=no`
  by default, and `auth` defaults to `entra` (`ActiveDirectoryDefault`) when no `user` or `password` is set. A whole
  `connection_string` still works, but a source may not set both.
- **`isolation`.** MSSQL takes `snapshot`, the default, or `read_committed`. Oracle takes `read_only`, the default, or
  `read_committed`.
- **`write` table ignored.** An Oracle or MSSQL source may hold `etl-framework`'s `write` login. `trellis` never
  substitutes its `${VAR}`s, so they need not be set.
- **Least-privilege manifest secrets.** `trellis manifest` leaves a source's `write` table out of the variables it
  lists, so a model's job never asks for the login that writes.

### 5. Multi-schedule `Meta`, standard run labels and `resolve_scheduled_params` (`0f57a68`)

New: `src/trellis/labels.py`, `tests/test_schedules.py`, this page. Changed: `meta.py`, `manifest.py`, `snapshots.py`
(re-exports), `__init__.py`, `pyproject.toml` (the import contracts list `trellis.labels`), `reference.md` (a scheduling
section, and an exit-code table corrected to the unified codes), `AGENTS.md`, `README.md`, `tests/test_docs.py`.

- **`trellis.Schedule`** has `name` (a slug, `^[a-z][a-z0-9_-]{0,63}$`), `cron` (5 fields) or `consumes` (exactly one
  of the two), `params` (default `params/default.json`, relative to the model's folder unless it starts with `models/`
  or `/`), `portfolios`, `description`, and `sla`, `timeout_minutes` and `compute_profile` to override `Meta`'s.
- **`Meta.schedules`.** It may not be set together with `Meta.schedule` or `Meta.consumes`, and its names must be
  unique. A `Meta` that uses only `schedule` works exactly as before.
- **Standard labels** live in `trellis.labels`, which is pure, and are exported from `trellis` and `trellis.snapshots`:
  `RUN_KIND_LABEL`, `SCHEDULE_LABEL`, `TRIGGERED_BY_LABEL`, `ORCHESTRATOR_RUN_ID_LABEL`, `REQUEST_ID_LABEL`,
  `STANDARD_LABELS` and `type RunKind = Literal["scheduled", "on_demand", "what_if", "scenario", "sandbox"]`. They are
  in their own module because model code imports `trellis`, and `snapshots.py` does I/O, which the import contract
  forbids model code to reach.
- **`trellis manifest`** emits one job per `Schedule`, named `MODEL_SCHEDULE` and ordered by name, with
  `--params models/MODEL/PATH`, `--portfolios ...` only when the schedule names portfolios, and the schedule's
  overrides. Every job, single-schedule ones included, ends its `args` with
  `--label run_kind=scheduled --label schedule=JOB`.
- **`trellis.manifest.resolve_scheduled_params(model)`** returns `{job name: params}`: each job's params file,
  validated by the model's `Params`, defaults included, as JSON. It raises `FileNotFoundError` for a missing file and
  pydantic's `ValidationError` for an invalid one, and is meant for CI release records and a console.

### 6. Decision plans: `plan`, `decide_group` and `trellis.Group`, `trellis` 0.4.0 (this change)

A contract change, so `trellis` is 0.4.0 here, and a repo `trellis new repo` makes depends on `trellis>=0.4,<0.5`
(was `>=0.3,<0.4`). The work fork keeps its own version, already `0.4.0`: give the change the fork's next version, and
set the pin in `new.py` to match it. This entry replaces an earlier draft of this change that was never committed,
which added `decide_together(portfolios, shared, params[, group])`, a `groups` hook, partial replays by `--groups`, and
`trial_group`: none of those ship. It also replaces 0.3.1's `order` hook. Port the redesign alone.

New: `plan.py`, `tests/test_plan.py`, `tests/toys/households.py`, `tests/toys/allocator.py`,
`how-to/decide-portfolios-together.md`. Rewritten: `deciding.py` and `engine.py`. Changed: `contract.py`, `models.py`,
`logs.py`, `snapshots.py`, `runs.py`, `api.py`, `cli.py`, `research.py`, `testing.py`, `new.py`, `__init__.py`,
`data/frames.py`, `pyproject.toml` (`trellis.plan` among the import contract's pure modules), the toys `scarce.py`,
`grouped.py` and `pooled.py`, `tests/test_in_turn.py`, `tests/test_decide_together.py`, the docs, the contract block,
the skills and the skeleton's `main.py` docstring.

- **`plan(ready, shared, params) -> trellis.Plan`** replaces `order`. It runs after `prepare_portfolio`; `ready` is a
  `trellis.Group` of the ready portfolios. A `Plan` is a series-parallel tree of portfolio ids, decided alone with
  `decide`, and `Plan.group(id, ids)`, decided together with `decide_group`, built with `Plan.series`,
  `Plan.parallel`, `Plan.group`, `Plan.groups(..., solo=...)`, `Plan.waves` and `Plan.chains`, normalized as built. It
  is checked before anything decides: every ready portfolio once, each in a step the model can decide.
- **`decide(portfolio, shared, params, *, earlier)`**: `earlier` is now keyword-only, and only a `decide` the plan puts
  after other steps takes it. `earlier[Results.buys]` reads a table by its `Table`, empty with its columns when no step
  before decided one.
- **`decide_group(group, shared, params) -> trellis.Decisions`** decides a group in one call. `trellis.Group` has `id`,
  `portfolio_ids`, `portfolios` and `data` (both lazy), `earlier`, and `map_portfolios` and `decide_each`, which run a
  top-level function per portfolio on the run's workers. A model may export `decide`, `decide_group`, or both, which
  needs `plan`. **`GroupMetrics`** declares what each group reports. `trellis.Decisions` is the only return: a bare
  mapping of `Results` rejects the group.
- **`trellis.Reject(reasons)`**, raised by any deciding or preparing hook, rejects with those reasons, logged at INFO
  with no traceback.
- **Load-time rules** in `models.read`: `decide` or `decide_group`; both need `plan`; `GroupMetrics` needs
  `decide_group`; three positional arguments per hook; `earlier` keyword-only and only on `decide`, which needs
  `plan`. `order`, `groups` and `decide_together` are refused, saying what to write.
- **Engine.** One `spawn` pool per run (`engine.Workers`), up to `workers` pieces of work in flight. A model with
  `decide` and no `plan` prepares and decides each portfolio in one piece of work; a series of leaves is one piece; a
  step with nothing parallel above it decides in the parent, after the run's data has saved. Results are validated and
  stacked where they are made. A worker's death retries the work in flight once, each piece alone in a process of one,
  a series a step at a time, and a step that dies alone raises `WorkerDiedError` (exit `1`) naming it. `each_portfolio`
  is gone.
- **Snapshots.** `RunInfo.plan` (default null) saves the plan as JSON; a `run.json` with 0.3.1's `order` reads it as a
  series. `groups.parquet` and `group_metrics.parquet` are written only for a plan with a group.
- **`Run`** gains `plan`, `group_outcomes`, `groups`, `group_members` and `group_metrics`; `summary()` prints the plan
  and the groups, and the portfolios in the plan's order. `Outcome` gains `metrics` and `group_id`.
- **Replay is whole.** `trellis replay` and `trellis.replay` lose `--portfolios`/`portfolios=`; 0.3.1's replay of some
  portfolios against saved results is gone. Run some portfolios on a saved run's data instead,
  `run(model, data=RUN_ID, portfolios=[...], workers=1)`.
- **Delivery.** `trellis run` with a saved run's path, its id or `latest` among its `--data` entries is a what-if: it
  renders its outputs and delivers none.
- **Commands.** `trellis plan MODEL [--params] [--data] [--portfolios]` prints the plan and the portfolios not ready,
  deciding nothing. `describe` reports `decide` as a list of hooks, and `takes_earlier`.
- **Research.** `trellis.research.trial` is gone. `sweep` adds `group_id` and `group.NAME` columns for a model with
  `decide_group`.
- **Testing.** `trellis.testing.group(...)` builds a `Group` for a behaviour test. `ContractTests` gains
  `test_its_plan_of_its_fixture_holds_each_portfolio_once` (`check_plan`) and `test_what_it_prepares_pickles`
  (`check_pickles`), so a model's contract tests now count seven. `check_group_metrics` checks each group's metrics.
- **Logs.** `logs.fields` is a `ContextVar` overlay, so a block's fields belong to its thread; one INFO line per group,
  DEBUG per portfolio of it.

### 7. SQL Server, Synapse, Oracle and Data Lake fixes (this change)

Changed: `sources/sql.py`, `sources/mssql.py`, `sources/oracle.py`, `sources/file.py`, `sources/environments.py`,
`storage.py`, `destinations.py`, `pyproject.toml` (`mssql-python>=1.18.0`), the reference. New:
`tests/test_database_sources.py`, `tests/test_data_lake.py`.

- **SQL Server snapshot reads.** Every read connects with autocommit on; a read-only transaction runs `SET TRANSACTION
  ISOLATION LEVEL ...` then `BEGIN TRANSACTION`, and ends with `IF @@TRANCOUNT > 0 ROLLBACK TRANSACTION`, whose failure
  is logged and never hides the query's error. Before, the implicit transaction began at the `SET`, and SQL Server
  refused to switch it to snapshot. `SqlSource.begin_read_only` is now a tuple of statements, with `end_read_only`
  and a `prepare` hook beside it.
- **Synapse.** `isolation = "none"` begins, sets and rolls back nothing (serverless pools); dedicated pools take
  `read_committed` or `none`.
- **UTF-8 char data.** On Linux under a UTF-8 or C locale, a connection fetches `SQL_CHAR` as UTF-8
  (`fetches_char_as_utf8`), so `varchar(max)` and `json` keep characters outside the BMP.
- **`mssql-table`.** Takes the structured MSSQL fields, binds rows by position (`?`, tuples), connects with autocommit
  off, and rolls back a failed delivery before closing.
- **Oracle.** A bind longer than 4,000 UTF-8 bytes binds as a CLOB (ORA-01460 before); `init_oracle_client` runs once
  under a lock; a login that answers after its deadline is closed; ORA-01466 gets a note.
- **Transient errors.** Thick-mode timeouts, dropped Oracle connections (`ORA-03113` and others, `DPY-6xxx`) and ODBC
  `08001`/`08003`/`08004`/`08007`/`HY008`, by SQLSTATE or mssql-python's phrase for it, are retried.
- **Data Lake.** `abfs[s]://` URLs must name the account's full host (`...@ACCOUNT.dfs.core.windows.net`); a URL's query
  never appears in `Root.location`; a failed rename deletes its temporary file, and one refused for want of the
  hierarchical namespace says so; a container's root is checked, never created. The `file` kind takes
  `credential_kind` (`cli`, `workload_identity`), keeps a root's query for each file under it, and treats a dated file
  a filesystem reports missing with a plain `OSError` as `NotReady`.

## New dependency and `PORT:` markers

`fi-job-contract` is the only new runtime dependency (`>=0.3.0`). Here it comes from GitHub, and at work it must come
from the internal package index. Search for the markers with `grep -rn "PORT:" --include=*.py --include=*.toml .`.

| Where | Marker | What to do at work |
|---|---|---|
| `pyproject.toml`, `[tool.uv.sources]` | `# PORT: replace this GitHub source with the internal package index ...` | Delete the `fi-job-contract = { git = ..., tag = "v0.3.0" }` line, and take it from the internal index, as `trellis`'s other dependencies are, once `fi-job-contract` v0.3.0 or later is published there. Then `uv lock`. |
| `src/trellis/new.py`, `_CONTRACT_GIT` and `_CONTRACT_TAG` | `# PORT: replace this GitHub source with the internal package index ...` | A repo made with `--trellis-path` takes `fi-job-contract` from this git URL and tag. Point it at the internal index (as the non-checkout branch of `_source` already does, with `fi-job-contract = { index = "internal" }`), or at the internal git mirror and the tag published there. |
| Internal package index | none here | Publish `fi-job-contract` (v0.3.0 or later) to the index the fork's `[[tool.uv.index]]` names before porting feature 3. Model repos made by `trellis new repo` without `--trellis-path` already ask that index for it. |

## Behavior changes to check while reconciling

- **Exit codes.** `1` used to mean "some portfolios rejected" and now means an error. Rejected portfolios exit `7`, and
  zero accepted portfolios exit `5` (`InvalidData`). Anything else that used to exit `70` now exits `1`. Update any
  scheduler, wrapper script or alert that reads the old codes.
- **Worker crashes.** Work a dead worker took is tried again alone, once; a portfolio or group that kills its process
  alone raises `WorkerDiedError` and the run exits `1`, naming it. Before, the portfolio was rejected and the run
  continued.
- **`order` is refused** (0.4.0). A model that defines it fails to load, saying to write `plan` returning
  `trellis.Plan.series(ids)`, with a keyword-only `earlier` on `decide`.
- **Replay is whole** (0.4.0). `--portfolios` on `trellis replay`, and `portfolios=` on `trellis.replay`, are gone, as is
  `trellis.research.trial`. A wrapper or notebook that replays a subset runs it on the run's data instead.
- **No delivery from a run on saved data** (0.4.0). `trellis run --data RUN_ID` or `--data latest` renders its outputs
  and delivers none; `trellis publish` delivers them on purpose.
- **Contract tests** (0.4.0) count seven, with the plan and pickle checks: a test that counts them changes.
- **Fail-closed secrets.** `trellis manifest` puts `*_USER` variables, and any `${VAR}` whose name or key is not
  provably safe, in `required_secrets`, not `required_env_vars`. A deployment that injects them as plain settings has to
  inject them as secrets instead.
- **Strict `environments.toml`.** An unknown key in a section now fails. A typo such as `[environments.prod.proivders]`
  fails loudly rather than being ignored. Check the fork's environment files before porting feature 3.
- **`FI_ENVIRONMENTS` and `FI_ENVIRONMENT`** override `TRELLIS_ENVIRONMENTS` and back up `TRELLIS_ENVIRONMENT`. A
  pod with both set reads the `FI_` file.
- **MSSQL encryption.** Structured MSSQL sources default to `Encrypt=yes;TrustServerCertificate=no`. A server with a
  certificate the client does not trust fails until it is trusted, or until the source sets `trust_server_certificate =
  true` (only where policy allows it). A plain `connection_string` is passed through as written.
- **Manifest `args`.** Every job's `args` now ends with `--label run_kind=scheduled --label schedule=JOB`. A DAG
  factory that appends its own `--label schedule=...` would record two values, and the last one wins. A test that
  compares `args` exactly has to include the labels.
- **Snapshots.** Parquet is zstd-compressed (readers need no setting), and `shadow/` is a new folder. Snapshots from
  0.3.1 still load, because every new `RunInfo` field has a default.
- **Output state.** `outputs/status.json` may now hold `delivering`. A tool that reads it should treat `delivering` as
  in flight, or as interrupted when the run is over.
- **No `portfolios` dataset.** A run with no `--portfolios` fails early when the model does not declare a
  `portfolios` dataset.
- **`Metrics` must subclass `trellis.Metrics`** (0.4.0). A model whose `Metrics` does not was loaded with its metrics
  ignored; it is now refused when it loads, as a `GroupMetrics` that does not is.
- **Metrics must be finite** (0.4.0). A portfolio metric that is NaN or infinite rejects that portfolio, with a reason
  naming the metric, for every model. Before, it reached the save and failed the run with exit `5`.
- **`OPENBLAS_NUM_THREADS`** (0.4.0) is no longer set when `trellis.engine` is imported, which set it for the parent
  process too. It is set to 1, unless set, only while a pool of workers runs, which its workers inherit; work in the
  run's own process keeps the environment's.
- **Generated repos** (0.4.0) depend on `trellis>=0.4,<0.5`.
- **`abfs://container@account/...`** (feature 7) is refused: it named the wrong account. Use
  `abfs://container@account.dfs.core.windows.net/...`.

## Verification checklist

Run these after each feature, from the fork's root, with the internal index reachable (`UV_SYSTEM_CERTS=1` behind the
TLS-inspecting proxy):

```sh
uv sync --locked
uv run pre-commit run --all-files   # ruff, ty, the lockfile, import contracts
uv run lint-imports
uv run pytest
```

After features 3 and 5, also generate a model repo and run its checks, as `AGENTS.md`'s Checks section says:

```sh
uv run trellis new repo sma income --dir SCRATCH --trellis-path .
cd SCRATCH/sma
uv run trellis new model ladder
uv run pytest && uv run ruff check . && uv run ruff format --check . && uv run ty check
cp .env.example .env
uv run python -c 'from trellis import run; from models.ladder import model; run(model, data="tests/fixture")'
uv run --env-file .env trellis run ladder --params models/ladder/params/default.json --data models/ladder/tests/fixture
uv run trellis manifest ladder   # each job's args end in --label run_kind=scheduled --label schedule=ladder
```

Finally, confirm that `grep -rn "PORT:" .` lists only spots the fork has filled in or decided to keep.
