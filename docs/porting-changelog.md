# Porting changelog: 0.3.1 to 0.8.0

This page is for a coding agent that brings this public repo's changes into the internal work fork. It lists every
commit since the baseline the fork took, grouped by feature in the order to port them, the spots that need work-only
values, the behavior a reviewer could miss, and the checks to run after each step.

## Unreleased breaking change for sequential models

Replace `earlier` and `group.earlier` with an explicit plan, `initial_state(inputs, params)`,
`next_state(results, inputs, params, *, state, portfolio_id)` and required `*, state` on every solve
hook. Rename `Shared` and `shared` to `RunInputs` and `inputs`. Use `inputs=` on group builders,
`common=` or `each=` on callbacks, and `uses_state` in descriptions. Leave the `models/shared/`
directory alone. [Migrate a series](../src/trellis/docs/how-to/solve-portfolios-in-turn.md) and
check each balance, including rejected and empty results. A state hook failure stops the run.

Compare orders, status, reasons and metrics on frozen inputs with publication disabled. Inspect one
decision with `trellis.state_before`. Only completed stateful runs carrying `state_contract_version=1`
support inspection. A subset starts fresh. Stored result columns use saved units and skip transforming
validators just like stored inputs. Exercise full replay, retries, multiple workers and a constrained day.

## 0.8.0 upgrade

Use fi-core 0.3.1 or newer. Replay requires saved or explicitly supplied inputs, including any new datasets.
Stored columns already have their model units. Replay checks keys and declarative constraints, skipping
function validators on those columns, including functions that only reject values. Use `Field` constraints
for bounds that must be checked on restore. New defaults and fresh input files still run validators.
Use a new run with `--data` when fresh reads are intended. Compare rejection reasons as well as status.
Reopened `.tables` now selects accepted rows just like `Run.tables`. Move any diagnostic reader that needs
rejected rows to `.all`. For dict methods like `.items()` use `opened.tables.tables`, or iterate over the table names
and read `opened.tables[name]` to keep reads lazy. In-memory solves isolate changes that hooks make to input frames.

A result table named `portfolios` or `group_metrics` appears under `results/` in the diff so that its name
cannot hide changes to the run summary. When tolerances are requested, comparisons warn on exact
row matching where the two tables lack a shared key.

A table replacement refuses rows outside its date, batch or accepted portfolio scope before deletion.
Timestamp date columns use UTC days. Numeric portfolio IDs must round-trip to the original ID.
An append that fails target validation before writing reports a failed delivery and can be retried.
The scheduler no longer infers retry safety for batch or portfolio replacements. Reviewed outputs require
an approved batch and no longer generate automatic output assets. Check any downstream dependencies.
Test recovery with a partial delivery before enabling automatic retries.

The release history below uses the names from each release. When porting the current checkout, update Trellis and
the investment models together. The loader reports the new name for each obsolete hook. Hook arguments and return
types are unchanged.

| Through 0.7.0 | Current checkout |
|---|---|
| `prepare_shared(data, params)` | `prepare_run(data, params)` |
| `decide` and `decide_group` | `solve` and `solve_group` |
| `group.decide_each` | `group.solve_each` |
| `trellis.decide` | `trellis.solve` |
| `trellis.deciding` | `trellis.solving` |
| `describe` field `decide` | `solve` |
| `decide_ms`, `plan_decide_ms`, `save_decided_ms` | `solve_ms`, `plan_solve_ms`, `save_solved_ms` |

Check existing helpers and imports in `model.py` for the new hook names before renaming. A group model with a helper
called `solve` would export both hooks. Give the helper a descriptive name such as `solve_with_budget`. Keep
`trellis.Decisions` as the group result type. The value from `prepare_run` was called `shared` in 0.8.0.
Use `inputs` when porting the unreleased state changes above.

Update snapshot readers before writers. Trellis reads the old `decided` state as `solved` and writes `solved` for
new completed runs. Older readers may reject those files. A solved run can contain rejected portfolios. Check the
portfolio outcomes separately. Compare a replay of a pre-change snapshot with its original results before rollout.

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
- The version in `pyproject.toml` is `0.8.0` here: feature 6 added to the model contract (0.4.0), features 8 to 11
  move `trellis` onto `fi-core` (0.5.0), feature 13 folds `fi-job-contract` into `fi-core` (0.6.0), and feature 14
  adopts `fi-core` 0.3.0 with dry-run-by-default CLI, consolidated `.env` loading, blotter safety, and strict `ty`
  (0.7.0), followed by the solve migration and replay checks (0.8.0). That is this repo's number, not the fork's, which reached `0.4.0` by itself: keep the fork's version, and
  bump it as the fork's release process says.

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
  [the `PORT:` table](#new-dependencies-and-port-markers).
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

### 8. `fi-core` migration and toolchain, `trellis` 0.5.0 (this change)

`trellis` 0.5.0 is built on `fi-core` 0.1.0, the shared data and I/O layer that `job-framework` uses too, and on
`fi-job-contract` 0.3.1. About 2,500 lines that duplicated `fi-core` are gone. Port this feature first and whole: every
later feature builds on it.

- **Toolchain.** Python `>=3.14`, `uv_build>=0.13.13,<0.14`, `ruff==0.17.6`, `ty==1.3.0`, `pytest>=9.2.0`, and
  `import-linter>=2.17`. The pre-commit hooks pin `ruff` v0.17.6, `uv` 0.13.13 and `ty` v1.3.0. ty 1.3 renames rules:
  `unresolved-attribute` is now `missing-attribute`, `call-non-callable` is `not-callable`, and
  `unsound-return-statement` is `unsound-return`. Rename every `# ty: ignore[...]` that names an old rule.
- **Deleted, now `fi-core`'s:**

  | Deleted from `trellis` | Now in `fi-core` |
  |---|---|
  | `storage.py` | `fi_core.storage` |
  | `logs.py` | `fi_core.logs` |
  | `sources/` | `fi_core.environments`, `fi_core.drivers`, `fi_core.files`, `fi_core.http` |
  | `data/graph.py` | `fi_core.data.graph` |
  | `data/loader.py` | `fi_core.data.loader` |
  | `data/layers.py` | `fi_core.data.layers` |
  | `data/shadow.py` | `fi_core.data.shadow` |

  The work fork's own `sources/` changes, such as feature 7's fixes or an internal driver, belong in `fi-core`. If
  `fi-core` lacks one, keep it as an adapter class named in the environments file. Don't add it back to `trellis`.
- **Kept as thin re-exports.** These modules keep their public imports working:
  - `trellis.errors`, `trellis.meta` and `trellis.schema`;
  - `trellis.data.dataset`, which adds `trellis.Dataset`'s `allow_empty`;
  - `trellis.data.frames`, which checks result tables and metric frames over `fi_core.data.row.conform`.

  `trellis` re-exports these names:

  | From | Names |
  |---|---|
  | `fi_core.data` | `Row`, `Precision`, `MaxLength`, `Zone`, `UtcDatetime`, `Id`, `RunId`, `Dataset`, `Provider`, `ShadowRoute`, `ShadowReport`, `Http`, `NextLink`, `Cursor`, `FetchContext`, `compute`, `AS_OF` |
  | `fi_core.meta` | `Meta`, `Owner`, `Sla`, `Runbook`, `Schedule` |
  | `fi_core.errors` | `NotReady`, `Unavailable`, `InvalidData`, `ContractError` |
- **`runs.load_data`** keeps `trellis`'s own part of loading:
  1. It loads the `portfolios` listing first.
  2. It cuts the listing to `--portfolios` and applies its patches.
  3. It loads the rest with `fi_core.data.loader.load_all(..., loaded=...)`.

  `Loaded.portfolio_ids` is now `Loaded.portfolios`.
- **One frame mapping**, `fi_core.data.row`, with no style flag:
  - A `datetime` column is `datetime64[us, UTC]`. It was `[ms, UTC]`.
  - A `Decimal(p, s)` column is `pd.ArrowDtype(decimal128(p, s))`.

  Snapshots read through `Dataset.saved` (`fi_core.data.row.frame` of `conform(..., missing="default")`). They write
  through `Root.write_arrow_table`. Snapshots saved by 0.4 still load. A notebook that compares datetimes against
  millisecond values may need `.astype("datetime64[ms, UTC]")`.
- **`Provider.transform`** takes and returns a `pyarrow.Table`. It used to take raw columns.
- **`allow_empty`.** `trellis.Dataset(..., allow_empty=True)` is still accepted:
  - `allow_empty=True` is `empty="allow"`.
  - `allow_empty=False` is `empty="not_ready"`.
  - Giving both `allow_empty` and `empty` is a `TypeError`.

  `fi-core` adds `empty="error"`, which exits `5` at once. `trellis describe` reports `empty`, not `allow_empty`.
- **Import contracts.** `fi_core` is a root package of the contracts, so they can forbid its I/O modules one by one:
  `fi_core.data.loader`, `.data.layers`, `.storage`, `.files`, `.http`, `.drivers`, `.environments`, `.logs`,
  `.manifest` and `.testing`. The contracts forbid these drivers too: `mssql_python`, `oracledb`, `httpx` and `openpyxl`.
  - Model code may import none of these.
  - Workers (`deciding`, `engine`) may import `fi_core.logs` alone.
  - `trellis/__init__.py` loads `api.py` by name (`importlib.import_module`), so no import graph has that edge, and
    no contract ignores it.
- **Messages.** Validation, schema and deadline messages are now `fi-core`'s. A test that matches the old text needs
  updating. Some examples:
  - "positions does not match Position: amount: missing" replaces "expected columns [...]".
  - "Failed to parse string: 'x'" replaces "Input should be a valid number".
  - "the load passed its deadline of N seconds" no longer names `TRELLIS_LOAD_DEADLINE_S`.

### 9. Termination, delivery and manifest safety (this change)

- **Termination log.** `trellis run`, `load`, `replay` and `publish` write their phases through
  `fi_job_contract.status.TerminationTracker`. No other command writes it: `runs`, `describe`, `show`, `diff`, `plan`
  and `doctor` only read.
  - `run_model(..., on_loaded=...)` marks `loaded` with the run's id as soon as its data has loaded, before deciding.
  - Once publishing starts, an error never downgrades `side_effects` from `unknown` to `none`.
  - `run_id` and `recover_cmd="trellis publish RUN_ID"` survive a failure.
  - `side_effects` is set by `cli.side_effects`:

    | Value | When |
    |---|---|
    | `committed` | An output was delivered and none failed. |
    | `partial` | Some outputs were delivered and some failed. |
    | `unknown` | Any output is `delivering`, or one failed and none was delivered. |
    | `none` | Nothing was sent: a what-if, `--no-deliver`, `--fixture`, no outputs, or every output skipped. |
- **`Output(..., when="any_accepted" | "always")`.** The default is `any_accepted`: a run that accepted no portfolio
  (exit `5`) leaves the output `rendered`, for `trellis publish` to send on purpose. An alert to a desk declares
  `when="always"`.
- **`publish.unresolved`** lists `failed` and `delivering` outputs. For an output left `delivering`, `trellis publish`
  exits `6` with `side_effects="unknown"` and prints "verify destination, then re-run with --again NAME if not
  received". It never sends that output again on its own.
- **Missing destinations fail fast.** When an active environment does not define a declared output's destination,
  `trellis run` fails with exit `1` before it loads anything. Three cases skip this check: `--no-deliver`,
  `--fixture`, and a what-if. `kind = "noop"` skips an output on purpose, with `side_effects="none"`. With no
  environment at all, every output is still `skipped`. **Check the fork's environment files:** an environment that
  meant to skip a destination by leaving it out must now say `kind = "noop"`.
- **Destinations** open through `fi_core.environments.open_destination`:

  | Kind | What it does |
  |---|---|
  | `mssql`, the old `mssql-table`, `oracle` | Writes `table` through `fi_core.data.table` in one transaction. `mode = "append"`, the default, inserts; `"replace_as_of"` first deletes the run's date's rows by `date_column = "as_of_date"`. |
  | `parquet-table` | The same, into a folder of Parquet tables, for dev. It is refused in `prod`. |
  | `file` | Writes under `root`, as `{as_of_date}/{name}-{run_id}.EXT`. The 0.4 `path` template still works. |
  | `http` | Posts through `fi_core.http.HttpPoster`, with `Idempotency-Key: RUN_ID:NAME`, `batch_size`, and `idempotent = false` by default. It sends no empty batch. |

  No delivery ledger and no SQLite are involved. The `replace_as_of` mode makes delivering again safe.
- **Snapshot root.** `TRELLIS_SNAPSHOT_ROOT` still wins. Where it is unset, an environment's `snapshot_root` (its
  `${VAR}`s replaced) is used, through `fi_job_contract.resolve_snapshot_root`. This applies in the command line,
  `api.py`, `research` and `pytest_plugin.qa_problems`.
- **`trellis manifest`:**
  - With no `--environments` and `--environment`, it reads `FI_ENVIRONMENTS` and `FI_ENVIRONMENT` (or `TRELLIS_*`).
    Giving one flag without the other is an error.
  - `required_env_vars` holds `FI_ENVIRONMENTS` and `FI_ENVIRONMENT`, not `TRELLIS_*`, through
    `fi_core.manifest.extract_required_vars`.
  - It leaves out `TRELLIS_SNAPSHOT_ROOT` when the environment sets `snapshot_root`, and scans that root's `${VAR}`.
  - For a dataset with several providers, `sources` lists only the active provider's source and its shadow's.
  - `retry_safe` defaults to what the outputs allow. It is `True` for a model that delivers nothing, or only to
    `replace_as_of` tables and `noop`s. Otherwise it is `False`.
  - `compute_profile` defaults to `optimizer` and `partitioning` to `daily`, as before.

### 10. Command line, QA and author ergonomics (this change)

- **`trellis run MODEL --fixture`** reads `models/MODEL/tests/fixture` and delivers nothing. Where no snapshot root is
  set, it saves in `./snapshots`. `trellis plan` takes `--fixture` too.
- **Optional `--params`.** It defaults to `models/MODEL/params/default.json`, or to no params for a model without
  `Params`, which is now optional.
- **`--param PATH=VALUE`** can be repeated, with dotted paths, on `run`, `plan` and `replay`. A value is read as JSON
  where it is valid JSON. A field that does not exist fails before anything loads.
- **`--no-deliver`**, or its alias `--dry-run`, on `trellis run`. **`trellis run` still delivers by default**, which
  keeps the work fork's DAGs as they are.
- **`prev`** works beside `latest` in `show`, `diff`, `replay`, `sweep`, `publish` and `--data`.
- **New commands:**
  - `trellis show RUN|latest|prev [--json]`
  - `trellis diff A B [--tolerance] [--samples]`, which uses `fi_core.diff` and exits `5` on a difference
  - `trellis doctor MODEL`, which checks params, meta, the environment, sources, destinations, `${VAR}`s and that the
    snapshot root is writable
- **`trellis regress`** exits `5` on a change and `1` on a crash. It compares groups' metrics, takes `--samples N`, and
  uses the shared snapshot-root resolver.
- **`trellis describe`** adds `meta`: owner, tier, `retry_safe`, partitioning, produces, consumes, `schedule` and
  `schedules`.
- **Logs** come from `fi_core.logs.setup(env_prefix="TRELLIS_LOG_")`: text on a terminal and JSON when piped.
  `TRELLIS_LOG_FORMAT` overrides the choice.
- **`ContractTests`** has eight tests. The two new ones:
  - `test_its_meta_and_scheduled_params_are_valid`, through `check_meta`;
  - `test_its_manifest_builds`, through `check_manifest`.

  `require_meta = False` is the default, so existing work models pass. `check_imports` delegates to
  `fi_core.testing.check_imports` and also checks `trellis`'s own I/O modules.
- **The skeleton** declares a `Meta`.

### 11. Docs, templates, and retiring `trellis sync` (this change)

- **Retired:**
  - `trellis sync` and `sync.py`;
  - `src/trellis/skills/`;
  - `templates/contract.md`;
  - `check_agent_files`;
  - the generated `tests/test_agent_files.py`.

  A new repo gets a static ten-line `AGENTS.md` that points to `uv run trellis docs agent-guide`. That page ships
  with `trellis`, so it never goes stale. **In each existing model repo:**
  1. Delete `tests/test_agent_files.py` and `.agents/skills/trellis-*`.
  2. Replace `AGENTS.md`'s trellis block with the template's text.
- **Templates:**
  - `environments.example.toml` uses structured MSSQL fields, a `snapshot_root` per environment, a dev
    `parquet-table` destination with `mode = "replace_as_of"`, a QA `noop`, and a prod `mssql` table.
  - `.env.example` sets `FI_ENVIRONMENTS` and `FI_ENVIRONMENT`.
  - `pyproject.toml.in` pins `uv_build>=0.13.13,<0.14`, `ruff==0.17.6` and `ty==1.3.0`.
  - The Dockerfile's uv is 0.13.13.
  - Generated repos depend on `trellis>=0.5,<0.6`.
- **Docs:**
  - The reference's `Meta` example now validates: its `Owner` has `slack`, and its critical tier has runbook `steps`.
  - "exit 70" is now exit `1`.
  - Versions read 0.5.0.
  - `datetime64[us, UTC]` replaces `[ms, UTC]`.
  - The tutorial's test counts are fixed.
  - `etl-framework` is now `job-framework`, except in this page's history.
- **`tests/test_docs.py`:**
  - Every fenced Python block in the shipped docs compiles, and each self-contained one runs.
  - Every exit-code table matches `fi_job_contract.exit_codes`.

### 12. Smoke-test fixes: one publisher, uncertain deliveries, preflight and original runs (this change)

Needs `fi-core` with `storage.held`, `environments.preflight` and `logs.failure` (its Wave 5 changes, still `0.1.0`).

- **One process publishes a run at a time.** `publish.deliver` holds `fi_core.storage.held(RUN/publish.lock)`, in the
  run's folder, never in `outputs/`, and reads `status.json` inside it. A second `trellis publish`, or a `trellis run`
  racing it, fails with exit `1`, naming the holder. A SIGKILL leaves the file: the runbook step is to check that the
  process is gone and the output's destination, delete the file, then `--again NAME`.
- **A delivery that may have arrived stays `delivering`.** Each destination says whether sending it twice is safe,
  `resend_safe`: `file` (root or path) always, a table with `mode = "replace_as_of"`, and `http` with
  `idempotent = true`; an appending table, a non-idempotent `http` endpoint and an adapter are not, unless the
  adapter's opened object sets `resend_safe = True`. A delivery that raises after its destination opened, to one that
  is not, is left `delivering` with its `error`, and plain `trellis publish` never sends it again. **Check the fork's
  adapters:** one whose sends are idempotent should set `resend_safe = True`, or its failures will need `--again`.
- **Hints by state.** `UNRESOLVED_HINT` became `UNRESOLVED_HINTS`: `failed` says `trellis publish RUN sends it again`,
  `delivering` says to check the destination, then `--again NAME`. `trellis run` now prints them on stderr too.
- **`recover_cmd`.** Set to `trellis publish RUN` just before publishing begins, so a process that dies publishing
  leaves it; at the end, kept only while an output is `failed`, and assigned on the tracker, never passed to
  `finish`, which ignores `None`. A clean run, a run that failed before publishing, and one whose only unresolved
  outputs are `delivering` carry none.
- **`trellis publish` refuses a run that never decided** (`state == "loaded"`), exit `1`: replay it.
- **SIGTERM unwinds.** `_stopped` raises `KeyboardInterrupt`, and `main` catches it with `Exception`: the termination
  log records the stop, the lock and transactions are released, and the exit is `1`, not death by the signal.
  `engine.Workers` terminates its worker processes (`ProcessPoolExecutor.terminate_workers`, Python 3.14) when its
  block raises, rather than waiting for their work.
- **Preflight.** `_check_destinations` calls `fi_core.environments.preflight(environment, destinations=...)`, so
  `trellis run` fails before it loads, and `doctor` fails, for an undefined destination, an unset `${VAR}`, or a
  `parquet-table` in `prod`. `doctor`'s sources check is the same preflight; `_check_variables`,
  `publish.undefined` and `manifest.required_vars` are gone, and `manifest._used_sources` is `used_sources`.
- **`doctor`.** Reads the environment first; when that fails, it prints `skip` for `sources`, `destinations` and
  `snapshots` and still checks `params`, `meta` and `fixture`. With no environment, the snapshot check falls back to
  `./snapshots`, as `run --fixture` does, so a new repo passes.
- **Original runs.** `RunInfo.layers` records the names of the layers a run was given (`--fixture`, `--data`, `data=`),
  never the environment's own data folders. `RunInfo.kind` is `replay`, `what-if` (given layers or patches) or `run`,
  and `original` is `kind == "run"`: only such a run is `latest`, `prev`, or replayed by `regress`. `trellis runs` adds
  a `kind` column after `started_at`. Delivery is unchanged: a `--data FOLDER` run still delivers.
- **Manifest params.** A model without `Params` whose `params/default.json` does not exist gets no `--params` in its
  job's args, and `resolve_scheduled_params` returns its defaults. A model with `Params` still needs its file.
- **Small ones.** `main` logs what ended a command through `fi_core.logs.failure`: one WARNING line for an exit code
  other than `1`, a traceback otherwise. A misspelled `--param` raises `LookupError`, so its message has no repr
  quotes. The generated `main.py` runs on `data="tests/fixture"`. The template's ruff config ignores `EM` and `TRY003`
  in `models/*/model.py`, for `raise trellis.Reject(f"...")`.
- **`http` queries.** With `fi-core`'s change, a `str` query sends no query parameters: write
  `trellis.Http(path, params=...)` for them. No query in this repo relied on the old behaviour; check the fork's models.

### 13. `fi-job-contract` folded into `fi-core`, `trellis` 0.6.0 (this change)

`trellis` 0.6.0 is built on `fi-core` 0.2.0 alone: `fi-job-contract` is folded into it, and `trellis` no longer depends
on it. Port it after feature 12, and whole.

- **Where each name moved:**

  | Was | Now |
  |---|---|
  | `fi_job_contract.exit_codes.EXIT_*`, `EXIT_CODE_TO_OUTCOME[code]` | `fi_core.errors.ExitCode.<NAME>`, an `IntEnum`, and `ExitCode(code).outcome` |
  | `trellis.errors.EXIT_*` | Gone: `trellis` code uses `ExitCode`. `WorkerDiedError.exit_code` is `ExitCode.ERROR` |
  | `fi_job_contract.status.TerminationTracker` | `fi_core.status.Tracker`: `mark_loaded` is `loaded`, `mark_publishing` is `publishing`, and `finish` and `fail` are one `done(code, side_effects=..., summary=...)` |
  | `TerminationStatus`, `parse_termination_status`, `TERMINATION_LOG_ENV` | `fi_core.status.Status`, `read_status` (raises pydantic's `ValidationError`, where it returned None), `STATUS_PATH_ENV`, still `JOB_STATUS_PATH` |
  | `RepoManifest`, `JobManifest`, `dump_manifest`, `load_manifest` | `fi_core.manifest.Manifest` and `JobManifest`, pydantic: `model_dump_json(indent=2)` and `Manifest.model_validate_json` |
  | `AssetRef`, `normalize_asset_name`, `model_asset_uri` | `fi_core.meta.Asset`, `asset_name`, `Asset.output(model, output)` |
  | `trellis.meta.derived_asset_refs`, `to_meta_spec` | `trellis.meta.produced_assets`, over `fi_core.meta.produced_assets`; `to_meta_spec` is gone |
  | `fi_core.manifest.extract_required_vars` | `fi_core.environments.variables(env, sources=..., destinations=..., plain=...)` |
  | `fi_job_contract.environments.substitute_env_vars` | `fi_core.environments.substitute` |

- **Manifest schema 3.** `schema_version` is the number `3`, where it was the string `"2"`, and `contract_version` is
  gone. A job's `meta` is gone too: its `owner`, `tier`, `runbook`, `sla` and `blast_radius` are fields of the job, each
  schedule's `sla` its own, else `Meta`'s. `manifest.py` builds each model's job as it runs unscheduled and passes it to
  `fi_core.manifest.scheduled`, which writes one job, or one per `Meta.schedules` entry; the args, labels and params
  are as before. `export_manifest` returns the `Manifest`; `build_manifest` its JSON.
- **Termination status schema 2.** The same fields, written by `fi_core.status.Tracker`. After `publishing`,
  `side_effects` stays `unknown` unless `done` is told what landed; `trellis run` and `trellis publish` say it, as
  before, and the log never says `none` once anything may have been delivered.
- **Exit codes are unchanged:** the same numbers, `0` to `7`.
- **Import contracts and `FORBIDDEN`** list `fi_core.status`, which writes the termination log.
- **Porting step.** Delete the `fi-job-contract` dependency and its `[tool.uv.sources]` line, require
  `fi-core[all]>=0.2.0`, publish `fi-core` v0.2.0 to the internal index, and `uv lock`. In `new.py`, `_CONTRACT_GIT`
  and `_CONTRACT_TAG` are gone, and `_CORE_TAG` is `v0.2.0`. Generated repos depend on `trellis>=0.6,<0.7` and
  `fi-core` alone.

### 14. Operational safety, blotters, `.env` loading, dry-run default, and `fi-core` 0.3.0 (`trellis` 0.7.0)

`trellis` 0.7.0 builds on `fi-core` 0.3.0 (matching `job-framework`), adopts `all = "error"` in `[tool.ty.rules]`
with `strict-equality-semantics = true`, adds `license = "MIT"`, and hardens the CLI, Python API, snapshots, blotter
delivery, manifest generation, research sweeps/regressions, and scaffolding.

- **Dry-run by default (`--publish`).** `trellis run MODEL` now renders outputs into the snapshot and delivers nothing
  unless `--publish` is given (matching `job run JOB --publish`). `--no-deliver` and `--dry-run` are removed.
  Combining `--publish` with `--fixture`, `--data`, or `--patches` fails fast. `trellis manifest` emits `"--publish"`
  in every scheduled job's `args`.
- **Consolidated `.env` loading & zero `os.environ` mutation.** Both `trellis` CLI and `trellis.api` use
  `fi_core.environments.load_env_file`:
  - The CLI auto-loads `<repo_root>/.env` when present and accepts `--env-file PATH` (fails fast if missing);
    `os.environ` always wins.
  - `trellis.api` takes `env_file=` (no longer mutating `os.environ` via `os.environ.clear()`); explicit non-default
    missing `env_file=` raises `FileNotFoundError`, while default `env_file=".env"` is optional when absent (and never
    errors when `FI_ENVIRONMENTS`/`FI_ENVIRONMENT` are already set in `os.environ`).
  - `context.read_environment` falls back to `fi_core.environments.discover_default_location()` when `FI_ENVIRONMENTS`
    is unset; blank selector env vars (`TRELLIS_ENVIRONMENT=""`, etc.) normalize to `None`.
- **Split tolerance (`--atol` / `--rtol`).** `trellis diff`, `trellis regress`, and `research.regress` replace
  `--tolerance` with `--atol` and `--rtol` (both default `0.0`) via `fi_core.diff.diff_frames`, handle keyless tables
  (`key=()`), diff the union of tables and aligned columns, compare one-sided `group_metrics`, and read `fi.key` from
  Parquet metadata without validating `Params`.
- **Reviewed outputs & blotter safety.** `Output(..., reviewed=True)` outputs are excluded from `trellis run --publish`
  preflight and from `trellis manifest` (`destinations`, `required_secrets`, `retry_safe`). `RunInfo` adds
  `schema_version: int = 1`, persisted snapshot models set `extra="ignore"`, and `RunInfo.kind` returns `"blotter"` when
  `blotter` is set (`original == False`, so blotters never hijack `latest`/`prev` or crash `regress`).
  `publish.assemble_blotter` refuses overwriting existing folders (`FileExistsError`) and hashes actual rendered result
  tables and output files into `content_hash`. `publish.deliver` validates `BlotterProvenance`, checks `reviewed` up
  front for all candidates before delivering any, skips render-failed (`file=None`) outputs cleanly, lets `--again`
  override `when="any_accepted"`, and classifies pre-send validation errors (`Preparable`) as `"failed"` instead of
  `"delivering"`.
- **Destination hardening.** `TableDestination` supports `replace_batch` and `replace_portfolios` (clearing accepted
  portfolios with 0 rows too) and coerces empty `pa.null()` date columns cleanly. `open_destination` resolves Key Vault
  and substitutes `${VAR}` before wrapping, strictly validates table/HTTP options (`idempotent`, `batch_size`), anchors
  relative `PathDestination` paths to `environment.base`, and forwards `resend_safe` on function wrappers. `Excel`
  rejects empty sheets and handles Arrow timestamp-tz columns; `Message` rejects path separators / `..` in attachment
  names; `_write` sets `allow_nan=False`.
- **Manifest & runs hardening.** Hyphenated model `--params` paths derive from `model.directory` (e.g.
  `models/real_income/params/default.json`); `manifest.py` uses `fi_core.manifest.used_sources`, emits
  `consumes: tuple[Asset, ...]` and `schedule_timezone`, validates unique job names, and fails loudly on half-configured
  `FI_ENVIRONMENTS`/`FI_ENVIRONMENT`. `load_run` and `replay_run` write canonical Arrow schemas (`loaded.tables`
  directly); `load_data` patches the listing before portfolio filtering and shares one deadline budget; `Snapshot.params`
  is lazy (supporting paramless `trellis load` snapshots); `with_overrides` uses `fi_core.params.apply_overrides`;
  `iter_saved_runs` is lazy (1 RPC per folder, warning & skipping corrupt folders).
- **Overloaded `trellis.describe`, `OpenedRun`, and CLI polish.** `trellis.describe(model | dataset)` dispatches to
  `fi_core.data.describe` or `research.describe`. `OpenedRun` is frozen with lazy `@cached_property` accessors
  including `outputs`, `dropped`, and `shadow`, and `trellis.open_run` accepts `"latest"`/`"prev"` without mutating
  logging or `os.environ`. CLI adds `--version`, `trellis list`, `--snapshot-root` across all snapshot-touching
  commands, frozen dataclass args, `SIGTERM` handler restoration, multi-reason `trellis show`, and UUID doctor probes.
  `research.sweep` isolates `snapshot.data.frames` per variant and shares one `Workers` pool across variants.
- **Testing & scaffolding.** `ContractTests` now has 9 tests (adding `test_no_env_files_are_committed_to_git`, with
  `timeout=10` on git calls); `check_fixture` runs `check_agg_weights`; `check_pickles` fails if `prepare_portfolio`
  raises; `"dotenv"` is added to `FORBIDDEN` and `import-linter` contracts. `new.py` handles binary `.parquet` files
  in `--template`, rejects keywords / `"shared"`, generates `.pre-commit-config.yaml` and a multi-stage `Dockerfile`
  using `ficore auth check-no-desktop`, pins `trellis>=0.7,<0.8`, and derives `_CORE_TAG` dynamically from installed
  `fi-core`.

## New dependencies and `PORT:` markers

`trellis` depends on `fi-core[all]>=0.3.0` (`fi-job-contract` was folded into `fi-core` in 0.6.0). Here `fi-core` comes
from a sibling checkout as an editable path source, and at work it must come from the internal package index. Search for
the markers with `grep -rn "PORT:" --include=*.py --include=*.toml .`.

| Where | Marker | What to do at work |
|---|---|---|
| `pyproject.toml`, `[tool.uv.sources]` | `# PORT: fi-core, the shared data engine and runtime ...` | Delete the `fi-core = { path = "../fi-core", ... }` line and take `fi-core[all]` from the internal index once v0.3.0 or later is published there. Then `uv lock`. |
| `src/trellis/new.py`, `_CORE_GIT` and `_CORE_TAG` | `# PORT: fi-core, the shared data and I/O layer ...` | A repo made with `--trellis-path` takes `fi-core` from the checkout's own `[tool.uv.sources]`, made absolute, or else from this git URL and dynamic tag. Point the fallback at the internal git mirror, or the internal index, as the non-checkout branch of `_source` already does. |
| Internal package index | none here | Publish `fi-core` (v0.3.0 or later) to the index the fork's `[[tool.uv.index]]` names before porting. Model repos made by `trellis new repo` without `--trellis-path` already ask that index for `trellis` and `fi-core`. |

## Behavior changes to check while reconciling

- **Fixture and `--data` runs are never `latest`** (feature 12). A script that runs `--fixture` or `--data FOLDER` and
  then reads `latest`, or a `regress` that relied on such runs, now finds only original runs.
- **SIGTERM exits `1`** (feature 12), with the stop in the termination log, where it used to die by the signal.
- **A failed delivery to an appending table, a non-idempotent endpoint or an adapter is `delivering`** (feature 12),
  which plain `trellis publish` leaves alone; it used to be `failed`, which it sent again.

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
- **`FI_ENVIRONMENTS` and `FI_ENVIRONMENT`** override `TRELLIS_ENVIRONMENTS` and `TRELLIS_ENVIRONMENT`, which are
  now only fallbacks (0.5.0; in feature 3, `TRELLIS_ENVIRONMENT` still won). A pod with both set reads the `FI_`
  file's `FI_` section.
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
- **Generated repos** depend on `trellis>=0.5,<0.6` (0.5.0), and `fi-core`.
- **Manifest schema 3** (0.6.0): a DAG factory or release tool that reads a job's `meta.owner`, `meta.sla` or
  `meta.runbook` reads `owner`, `sla` and `runbook` instead, and `schema_version` is the number `3`.
- **Missing destinations** (0.5.0) fail `trellis run` before it loads, where they were skipped. Declare
  `kind = "noop"` for an environment that delivers nothing there.
- **All rejected** (0.5.0): a run that accepts no portfolio no longer delivers an output declared `any_accepted`, the
  default.
- **`trellis regress`** (0.5.0) exits `5`, not `1`, when a result changed.
- **Datetimes** (0.5.0) are `datetime64[us, UTC]` in frames, and decimals `ArrowDtype(decimal128)`.
- **`Meta` defaults** (0.5.0): `tier="standard"`, `retry_safe`, `compute_profile` and `partitioning` `None` until the
  manifest derives them; an `Owner` needs `slack` or `email`.
- **Contract tests** (0.5.0) count eight, with the meta and manifest checks, and the generated `test_agent_files.py`
  is gone.
- **`trellis run` is dry-run by default** (0.7.0). Scheduled runs and scripts that expect delivery must pass
  `--publish` (`trellis manifest` emits `"--publish"` automatically). `--no-deliver` and `--dry-run` are removed, and
  `--publish` combined with `--fixture`, `--data`, or `--patches` fails fast.
- **`--atol` / `--rtol` replace `--tolerance`** (0.7.0) on `trellis diff`, `trellis regress`, and `research.regress`.
- **`env_file=` replaces `env=`** (0.7.0) across `trellis.api`, without mutating `os.environ`; `os.environ` always wins
  over `.env`, and the CLI auto-loads `<repo_root>/.env` (or `--env-file PATH`).
- **Reviewed outputs and blotters** (0.7.0). `Output(..., reviewed=True)` destinations are excluded from automated
  `trellis run --publish` preflight and `trellis manifest`, and blotter snapshots have `kind="blotter"`
  (`original=False`), so they never become `latest`/`prev` or get replayed by `regress`.
- **`JobManifest.consumes` holds `tuple[Asset, ...]`** (0.7.0) and `schedule_timezone` is emitted on scheduled jobs.
- **Contract tests** (0.7.0) count nine, adding `test_no_env_files_are_committed_to_git` and `check_agg_weights`, and
  generated repos depend on `trellis>=0.7,<0.8` with `.pre-commit-config.yaml` and a multi-stage `Dockerfile`.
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

After features 3, 5, 8 and 11, also generate a model repo and run its checks, as `AGENTS.md`'s Checks section says:

```sh
uv run trellis new repo sma income --dir SCRATCH --trellis-path .
cd SCRATCH/sma
uv run trellis new model ladder
uv run pytest && uv run ruff check . && uv run ruff format --check . && uv run ty check
cp .env.example .env
uv run python -c 'from trellis import run; from models.ladder import model; run(model, data="tests/fixture")'
uv run trellis run ladder --fixture && uv run trellis show latest
uv run trellis manifest ladder   # each job's args end in --label run_kind=scheduled --label schedule=ladder
```

Finally, confirm that `grep -rn "PORT:" .` lists only spots the fork has filled in or decided to keep.
