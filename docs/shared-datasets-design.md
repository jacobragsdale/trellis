# Shared datasets architecture

This document defines the architecture for promoting `trellis`'s data layer (`Dataset`, `Provider`, `Row`, `Loader`, `Sources`, `Layer`, `Patches`, and `Root`) into a firm-wide shared `Datasets` ecosystem consumed by `trellis` portfolio models, the Python Jobs Framework, Arrow HTTP APIs, notebooks, and citizen-developer apps. It records what is already implemented in `trellis` while the first production model (Taxable SMA) is early and changes are cheap, and what splits out next into `fi-data` and `fi-datasets`.

**Status, `trellis` 0.5.0.** Phase 2 is done, under another name: the generic engine this page calls `fi-data` is
`fi-core`, which `trellis` and `job-framework` both depend on. `trellis.data.dataset`, `graph`, `layers`, `loader` and
`shadow` are now `fi_core.data`; `trellis.sources` is `fi_core.drivers`, `fi_core.files` and `fi_core.http`, with
`Transient` in `fi_core.data.source`; `trellis.storage` is `fi_core.storage`; `trellis.logs` is `fi_core.logs`; and the
environments file is read by `fi_core.environments`, from `FI_ENVIRONMENTS` and `FI_ENVIRONMENT`. `trellis` re-exports
the names a model uses (`trellis.Dataset`, `Provider`, `Row`, `ShadowRoute` and the rest). Where the sections below
name a `trellis.*` module or `fi-data`, read the `fi_core` one; they are kept as the plan was written.

[The trellis framework](design.md) explains why `trellis` core holds no finance. This architecture keeps that boundary intact while eliminating duplicated SQL, divergent column schemas, and brittle one-off database adapters across every Python workload at the firm.

## Why promote the data layer now

Portfolio optimizers, nightly batch jobs, internal Arrow APIs, and analyst notebooks all read the same underlying firm tables: positions, securities, prices, ratings, benchmarks, curves, and reference hierarchies. Without a shared dataset layer, every team rewrites the same Oracle, SQL Server, Snowflake, and REST queries, invents slightly different column names and null-handling rules, and has to be patched separately when a backend migrates (such as moving from legacy systems to Project One).

`trellis` already solved the hard mechanical parts of typed data acquisition: column-wise Pydantic validation at Pandas speeds, explicit key and nullability rules, declared dependency graphs with automatic batching, bounded concurrency with transient retries, read-only transaction consistency, environment-driven source wiring without hardcoded addresses, and layered overrides/patches for fixtures and what-ifs. Generalizing those primitives slightly now lets every consumer share one data engine and one firm catalog without coupling any of them to portfolio optimization.

## Two-package split: `fi-data` engine vs. `fi-datasets` catalog

The ecosystem separates generic data mechanics from firm domain schemas into two packages, while keeping `trellis` focused on portfolio runs and keeping `fi-datasets` optional.

```text
                        +-----------------------+
                        |       fi-data         |  (generic engine, zero finance:
                        |  Row, Dataset,        |   extracted from trellis.data,
                        |  Provider, Loader,    |   trellis.sources, trellis.storage,
                        |  Sources, Layers,     |   trellis.schema, trellis.errors)
                        |  Shadow, Arrow, Root  |
                        +-----------+-----------+
                                    |
          +-------------------------+-------------------------+
          |                         |                         |
          v                         v                         v
+-------------------+     +-------------------+     +-------------------+
|      trellis      |     |    fi-datasets    |     | Python Jobs,      |
| (run loop, hooks, |     | (firm catalog:    |     | Arrow APIs,       |
|  workers, replay, |     |  canonical Rows,  |     | citizen-dev apps  |
|  sweeps, outputs) |     |  SQL/REST/P1      |     | (import fi-data   |
| re-exports fi-data|     |  providers, checks|     |  + fi-datasets)   |
+---------+---------+     |  environments.toml|     +-------------------+
          |               +---------+---------+
          |                         | (optional dependency)
          +------------+------------+
                       v
             +-------------------+
             | Model repos       |
             | (e.g. Taxable SMA)|
             +-------------------+
```

### `fi-data` (the generic engine)

`fi-data` (alternatively named `trellis-data` during extraction) owns all finance-free data acquisition and validation mechanics:

- **Schemas and frames:** `Model`, `Row`, `Id`, `validate_columns`, `arrow_schema`, `to_arrow`, `empty_frame`, `empty_arrow`.
- **Dataset contracts and graphs:** `Dataset`, `Provider`, `Column`, `Union`, `Compute`, `AS_OF`, `compute`, `load_order`.
- **Execution and isolation:** `Loader`, `Policy`, `TaskGroup`, `DatasetRead`, `Loaded`, `load_data`, `ShadowRoute`, `ShadowReport`, `diff_frames`.
- **Sources and environments:** `Source`, `SourceConfig`, `Transient`, `TooManyRowsError`, built-in kinds (`oracle`, `mssql`, `file`, `http`), adapter class loading (`package.module:ClassName`), `Environment`, `Sources`, and `environments.toml` parsing.
- **Storage, layers, and patches:** `Root` (`pyarrow.fs` with atomic writes), `Layer`, `FolderLayer`, `SnapshotLayer`, `Patches`, and `NotReady` / `Unavailable` / `InvalidData` error taxonomy.

Once `fi-data` is extracted, `trellis` depends on `fi-data` and re-exports every existing name (`trellis.Dataset`, `trellis.Provider`, `trellis.Row`, `trellis.ShadowRoute`, `trellis.data.*`, `trellis.sources.*`, `trellis.storage.*`) with zero breaking changes for optimizer repos. Non-optimizer workloads (jobs, APIs, notebooks, AI apps) depend directly on `fi-data` without pulling in worker pools, `openpyxl`, `grimp`, or the `trellis` CLI.

### `fi-datasets` (the firm catalog)

`fi-datasets` is a separate internal package owned by the data and quant engineering teams. It holds all firm-specific definitions:

- **Canonical domain `Row` models** with field docstrings documenting units, conventions, and semantics (e.g., clean vs. dirty price, basis points vs. decimals, timezone rules).
- **Shared `Dataset` declarations** with multi-provider bindings across Oracle, SQL Server, Azure Data Lake, Snowflake, REST APIs, and Project One, plus firm-wide `check` invariants (staleness, completeness, cross-row reconciliations).
- **Custom firm `Source` adapters** (such as Snowflake, Project One APIs, and the future Arrow Gateway) referenced by import path in `environments.toml`.
- **Packaged `environments.toml`** (`fi_datasets:environments.toml`) defining `dev`, `qa`, `uat`, and `prod` sources, limits, destinations, and active provider routing.

### `fi-datasets` stays optional in `trellis`

`trellis` never imports `fi-datasets` and never requires a model repo to depend on it. A model can use shared datasets from `fi-datasets`, define local datasets in `models/MODEL/datasets/`, mix both in the same `Data` class, or override a shared dataset locally with `.given(...)`, `.file(...)`, or `.using(...)`. Local experimentation and external/neutral templates continue working with zero firm dependencies.

## Multi-provider routing and Project One cutover

A `Dataset` represents a logical contract (`name`, `row`, `key`, `needs`, `per`, `on_invalid`, `empty`, `check`), decoupled from any single backend query or SQL dialect.

### Declaring single vs. multiple providers

Simple local datasets keep the concise single-provider syntax:

```python
SCORES = Dataset("scores", Score, source="warehouse", query=SQL / "scores.sql", key=("item_id",))
```

A shared dataset migrating across backends declares named `Provider` entries instead:

```python
from trellis import Dataset, Provider

PRICES = Dataset(
    "prices",
    Price,
    key=("security_id",),
    needs={"security_ids": list[str]},
    providers={
        "legacy": Provider(source="legacy_oracle", query=SQL / "prices_oracle.sql"),
        "project_one": Provider(
            source="project_one_snowflake", query=SQL / "prices_snowflake.sql", rename={"sec_id": "security_id", "px_clean": "clean_price"}, transform=_bps_to_decimal, batch_size=5000
        ),
    },
    default_provider="legacy",
)
```

Each `Provider` owns its backend-specific `source`, `query`, optional column `rename` map, optional pure `transform(columns) -> columns` function, and optional `batch_size`, `timeout`, and `max_rows` overrides. `rename` and `transform` run before validation (and before portfolio slicing on `whole` sources), so every provider is held to the exact same `Row` schema, key uniqueness, and `check` rules. `ContractTests.test_its_queries_bind_what_its_datasets_take` checks SQL binds across every declared provider, so an unmigrated SQL file cannot drift silently.

### Environment-driven routing

Consumers never hardcode which backend to query. Active provider selection lives in `environments.toml` and is passed into `Loader` by `open_context`:

```toml
[environments.qa]
provider = "project_one"  # environment-wide default for multi-provider datasets

[environments.qa.providers]
# Per-dataset overrides: a provider name or a shadow reconciliation table
holdings = "legacy"
prices = { primary = "legacy", shadow = "project_one", tolerance = { clean_price = 1e-4 } }
```

Provider resolution follows four explicit levels, from highest to lowest precedence:

1. **Explicit call-site override:** `loader.fetch_provider(..., provider=...)`, `trellis.load(PRICES, provider="project_one")`, or `PRICES.using("project_one")`. Fails with `LookupError` if the dataset lacks that provider.
2. **Per-dataset environment override** (`[environments.<env>.providers]`): routes that specific dataset to a named provider or a `ShadowRoute`. Fails with `LookupError` if the dataset lacks the named provider(s), catching typos immediately.
3. **Environment-wide default** (`[environments.<env>] provider = "..."`): applies to every multi-provider dataset that declares that provider name. Single-provider local datasets and multi-provider datasets that have not yet added the new provider fall through cleanly to their own default. This makes gradual dataset-by-dataset cutover possible without breaking unrelated datasets in the same model or job.
4. **Dataset default:** `default_provider` (the first key in `providers`), or the dataset's sole `(source, query)`.

`DatasetRead` records `provider` alongside `source`, `layer`, `rows`, `dropped`, `seconds`, and `retries` in every snapshot's `run.json`, so every run has exact backend provenance.

### Shadow-diff reconciliation mode (`shadow`)

Cutting over from `legacy` to `project_one` without silent numeric drift requires side-by-side validation on live production inputs. A `ShadowRoute(primary="legacy", shadow="project_one", tolerance=...)` runs both backends on the exact same binds and batches:

1. `Loader` fetches, prepares (`rename` + `transform`), validates, and finishes `primary` normally.
2. `Loader` fetches, prepares, validates, and finishes `shadow` with the identical binds (and portfolio slicing where applicable), without mutating `primary`'s `DatasetRead` timings or retry counts.
3. `diff_frames` aligns both validated frames on `dataset.key`, applies either a scalar float tolerance or per-column float tolerances (`math.isclose` with `rel_tol` and `abs_tol`), and produces a `ShadowReport` with counts (`primary_rows`, `shadow_rows`, `matched_rows`, `only_in_primary`, `only_in_shadow`, `value_diffs`) and a structured `diffs` DataFrame (`key`, `kind`, `column`, `primary`, `shadow`).
4. **Failure isolation:** if the shadow provider fails (network outage, SQL error, validation failure, or `NotReady`), `Loader` logs a warning with identifying context, records the exception string in `ShadowReport.error`, and still returns `primary`'s frame. Shadow mode never breaks a production run.
5. **Reconciliation artifacts:** `trellis` runs write non-empty diff frames to `RUN_ID/shadow/NAME.parquet` alongside `inputs/` and `dropped/`, and record `shadow_diffs` in `run.json`. Non-`trellis` callers receive every `ShadowReport` via `Loader(on_shadow=...)`, `Loaded.shadow`, or explicit `loader.compare(dataset, "legacy", "project_one", tolerance=..., **params)`.

A cutover follows a mechanical four-stage progression controlled purely through `environments.toml`:

| Stage | Environment config | Consumer code change |
|---|---|---|
| 1. Baseline | `prices = "legacy"` (or default) | None |
| 2. Shadow | `prices = { primary = "legacy", shadow = "project_one", tolerance = ... }` | None |
| 3. Canary / QA flip | `provider = "project_one"` in QA, shadow in prod | None |
| 4. Production cutover | `prices = "project_one"` in prod, then retire `"legacy"` provider | None |

## Generalizing beyond portfolio optimization

Portfolio optimizers need `portfolios`, `per="portfolio_id"`, and a business `as_of_date`. Batch ETL jobs, reference-data APIs, research notebooks, and citizen-dev apps often have neither portfolios nor an as-of date.

The data engine supports both shapes cleanly without diluting `trellis`'s optimizer guarantees:

- **Optional `as_of_date`:** `Dataset.finish(parts, as_of_date=None)` and `load_data(loader, datasets, as_of_date=None, portfolio_ids=None)` accept `as_of_date=None`. When omitted, `Loader` does not inject a synthetic `date.min` bind into queries, `NotReady` messages omit `"for 0001-01-01"`, and `Datasets.__init__` allows `as_of_date=None`. Undated datasets write a 1-argument `check(frame)` function; a 2-argument `check(frame, as_of_date)` or a `trellis.compute(..., AS_OF)` fill fails immediately with `TypeError` if `as_of_date` is missing.
- **Non-portfolio graphs:** `load_data` loads any `Datasets` DAG without `portfolio_ids` whenever there is no `portfolios` listing and no dataset declares `per`. A job can declare a dependency graph (`universe -> prices`, `universe -> ratings`) and execute it concurrently with automatic batching and layered fixtures using the exact same `load_data` engine.
- **Full-featured `Loader.load`:** `Loader.load(dataset, **params)` validates declared `needs`, converts Python `list` arguments to tuples, batches on `dataset.batch_on`, short-circuits empty list needs without hitting the database, honors environment `layers`, and runs shadow reconciliation when configured.
- **Intact `trellis` optimizer contract:** `trellis.runs.load_model` still enforces that portfolio models either declare a `portfolios` dataset or receive `portfolio_ids`, passes a concrete `as_of_date`, saves snapshots before deciding, and keeps worker processes free of I/O via `lint-imports` and `ContractTests`.

## Arrow-native across the wire with Pandas as the default

Quants work in Pandas DataFrames; Arrow APIs, Parquet storage, DuckDB/Polars jobs, and browser UIs (`basis-ui` over Arrow IPC) want exact Arrow schemas with zero type drift. `Row` is the single source of truth for all four representations:

| `Row` field annotation | Pandas dtype (`load`) | Canonical PyArrow type (`load_arrow`) | Arrow `nullable` |
|---|---|---|---|
| `str` / `str \| None` | `str` | `string` | `False` / `True` |
| `float` / `float \| None` | `float64` | `double` (`float64`) | `False` / `True` |
| `int` / `int \| None` | `int64` / `Int64` | `int64` | `False` / `True` |
| `bool` / `bool \| None` | `bool` / `boolean` | `bool` | `False` / `True` |
| `date` / `date \| None` | `datetime64[ms]` | `date32[day]` | `False` / `True` |
| `datetime` / `datetime \| None` | `datetime64[us, UTC]` | `timestamp[us, tz=UTC]` | `False` / `True` |
| `Decimal` with `Precision(p, s)` | `ArrowDtype(decimal128(p, s))` | `decimal128(p, s)` | `False` / `True` |
| `Literal["A", "B"]` | Ordered `CategoricalDtype` | `dictionary<values=string, indices=int32, ordered=1>` | `False` / `True` |
| `Literal[1, 2]` | Ordered `CategoricalDtype` | `dictionary<values=int64, indices=int32, ordered=1>` | `False` / `True` |

Field docstrings under `Row` attributes become both Pydantic JSON Schema `description` fields (for OpenAPI and `trellis describe`) and PyArrow field metadata (`{b"description": ...}`), carried automatically over Arrow IPC and into Parquet schemas.

`fi_core.data.row` provides `arrow_schema(row)`, `conform(...)`, `frame(table)` and `empty(row)`, the one mapping every consumer shares. `Dataset` exposes `dataset.arrow_schema()` and `dataset.to_arrow(columns)`, `Loader` exposes `loader.load_arrow(dataset, **params)`, and the top-level API exposes `trellis.load_arrow(dataset, ...)`. FastAPI endpoints can return `pa.ipc.new_stream` bytes directly from `load_arrow` while exposing `Row.model_json_schema()` in OpenAPI documentation, with guaranteed byte-for-byte schema stability even on zero-row responses.

## Standalone ergonomics, opt-in caching, and transport evolution

### One-liner standalone loading

A quant notebook, batch job, or API handler imports a dataset from `fi-datasets` and loads it in one call using the firm's packaged environments file (`FI_ENVIRONMENTS=fi_datasets:environments.toml`, `FI_ENVIRONMENT=prod`):

```python
from datetime import date
import trellis
from fi_datasets.pricing import PRICES

# Pandas DataFrame (default for quants and jobs)
df = trellis.load(PRICES, as_of=date(2026, 10, 16), security_ids=["912828ZT0", "037833100"])

# Canonical PyArrow Table (for Arrow IPC APIs and basis-ui)
table = trellis.load_arrow(PRICES, as_of=date(2026, 10, 16), security_ids=["912828ZT0", "037833100"])
```

Workloads that load multiple datasets or serve HTTP requests open one `open_context(Settings())` (for example in a FastAPI `lifespan` handler or job entrypoint) and reuse `ctx.loader` across calls so connection pools, HTTP clients, semaphores, and retry policies are shared.

### Explicit opt-in caching (`fi-data` Phase 2)

`trellis` 0.3 deliberately removed silent caching because portfolio optimizers reuse data via saved snapshots and serving stale intraday positions can generate bad trades. Outside `trellis` runs, however, notebooks, citizen-dev apps, and read-heavy APIs frequently re-query immutable end-of-day reference tables (curve histories, security master attributes, EOD prices).

In `fi-data`, caching is **strictly opt-in and never enabled by default**:

- A `Dataset` may declare a cache eligibility policy (`cache="none"` default, `cache="eod"` for immutable prior-day data keyed by `as_of_date`, or `cache=timedelta(...)` for bounded TTL). Intraday or mutable datasets (positions, cash, live restrictions) stay `cache="none"` and cannot be cached silently.
- Caching activates only when a caller explicitly configures a cache store on `Loader(cache=...)` (local Parquet directory or shared object-store prefix via `Root`). `trellis run` never enables a cache layer on `Loader` unless explicitly requested in research workflows.
- Cache keys are content-addressed by `(dataset.name, resolved_provider, row_schema_hash, canonical_binds_hash)`. Changing a provider, a bind value, or the `Row` schema automatically misses the cache. Every cache hit is recorded explicitly on `DatasetRead.layer = "cache:..."` so provenance stays auditable.

### Transport evolution: direct DB to Arrow HTTP Data API

Direct Oracle, SQL Server, and Snowflake drivers work well in server-side containers (Airflow, Kubernetes, `trellis` images) where service credentials and network paths exist. Citizen-developer apps, analysts' Windows laptops, and AI sandbox environments should not hold database drivers, Oracle Instant Client libraries, or direct warehouse credentials.

Because `Dataset` references sources only by name, transport can evolve in place with zero changes to `fi-datasets` definitions or consumer code:

1. **Today (Phase 1):** Server jobs and `trellis` runs use `oracle`, `mssql`, and custom `snowflake` / `http` source adapters in `[environments.prod.sources.*]`.
2. **Next (Phase 3):** Stand up an internal Arrow HTTP Data API backed by `fi-data` + `fi-datasets` (authenticating callers with SSO / OIDC / Entra ID tokens and enforcing row-level entitlements on the server). Ship an `ArrowGateway` source adapter (`fi_data.sources.arrow_gateway:ArrowGateway`) that implements the existing `Source` protocol, sends `(dataset/query, binds)` over HTTPS, and returns the decoded `pa.Table` directly from Arrow IPC (`pa.ipc.open_stream`).
3. **Zero-code switch:** A desktop or citizen-dev environment selects `[environments.desktop]` in `fi_datasets:environments.toml`, where source names point to `kind = "fi_data.sources.arrow_gateway:ArrowGateway"`. Every existing `load(PRICES, ...)` and `load_arrow(PRICES, ...)` call keeps working unchanged without local database drivers or database passwords.

## AI-agent-native discoverability

Humans browse docs; AI coding agents discover capabilities through structured manifests and installed skills. Without machine-readable discovery, an agent asked to build a report or model will invent raw SQL against whatever table name it guesses.

`trellis describe MODEL` already proves the pattern by emitting JSON schemas for a model's params, datasets, needs, columns, and results. `fi-datasets` extends that mechanism into a build-time catalog generator (`fi-datasets build-catalog` in CI):

1. **Introspect every registered `Dataset` in `fi-datasets`** (no database connections opened — declarations are pure):
   - Dataset `name`, Python import path (`fi_datasets.pricing:PRICES`), module docstring, `key`, `per`, `needs` (with types), `empty`, `on_invalid`, `providers` (names and source names), and `check` name/docstring.
   - Column schemas from `Row.model_json_schema()` (types, bounds, `Literal` values, defaults, and attribute docstrings describing units and conventions) paired with `arrow_schema(Row)` types and nullability.
2. **Emit two artifacts on every `fi-datasets` release:**
   - `catalog.json`: a compact, searchable JSON manifest shipped inside the `fi-datasets` wheel (and queryable via CLI `fi-datasets search <term>` / `fi-datasets describe <name>`).
   - An `agent-plugins` skill (`fi-datasets` skill with `SKILL.md` + generated domain reference tables) published alongside the package so Claude Code, Cursor, and Antigravity agents automatically know which canonical datasets exist, what parameters they take, what columns and units they return, and the exact Python import to use instead of writing SQL.

## Migration and phasing plan

| Phase | Scope | What ships | Impact on Taxable SMA / consumers |
|---|---|---|---|
| **Phase 0 (Done in `trellis` now)** | Foundational data-layer updates in `trellis` | `Provider` and multi-provider `Dataset`; `environments.toml` `provider` and `[environments.<env>.providers]` + `ShadowRoute`; pure `diff_frames` / `ShadowReport` + `shadow/*.parquet` in snapshots; canonical PyArrow `arrow_schema` / `to_arrow` / `load_arrow`; standalone `Loader.load` + `trellis.load(Dataset)` + non-portfolio / undated `load_data`. | Zero breaking changes for existing single-provider datasets and models. New datasets can declare multiple providers immediately. |
| **Phase 1 (Taxable SMA + `fi-datasets` v0.1)** | First firm catalog repo | Create `fi-datasets` depending on `trellis` (for `Dataset`, `Provider`, `Row`, `Sources`). Move Taxable SMA's reusable datasets (holdings, securities, prices, tax lots, ratings) into `fi-datasets` with `legacy` providers and packaged `fi_datasets:environments.toml`. Add CI catalog JSON generation. | Taxable SMA imports shared datasets from `fi-datasets` while keeping model-specific datasets local. Avoids premature two-repo churn while the first real model exercises the API. |
| **Phase 2 (Extract `fi-data`)** | Package split | Extract `trellis.data`, `trellis.sources`, `trellis.storage`, `trellis.schema`, and `trellis.errors` into `fi-data`. `trellis` depends on `fi-data` and re-exports every public symbol. `fi-datasets`, Python Jobs Framework, and Arrow APIs depend on `fi-data`. Add opt-in `cache="eod"` / TTL support in `fi-data`. | Zero breaking changes for `trellis` models (`from trellis import Dataset, Provider, Row` keeps working). Jobs and APIs gain lightweight install without optimizer dependencies. |
| **Phase 3 (Project One cutover & Arrow Gateway)** | Backend migration & citizen-dev transport | Add `project_one` providers to `fi-datasets`; run `ShadowRoute` in QA and prod and review `shadow/*.parquet` diff reports; flip `environments.toml` per dataset; ship `ArrowGateway` source adapter and Arrow HTTP Data API for laptops and citizen-dev apps; publish `agent-plugins` skill from `catalog.json`. | Zero consumer code changes across optimizers, jobs, APIs, and notebooks during both the Project One migration and the Arrow Gateway rollout. |

## Tradeoffs and decided against

| Decision | Alternative considered | Why we chose this path |
|---|---|---|
| Keep `fi-data` inside `trellis` through Phase 1, then extract | Split `fi-data` out before Taxable SMA ships | Extracting immediately creates two-repo lockstep releases while the first real model is still shaking out edge cases. Keeping the module boundary clean inside `trellis` now (already enforced by `lint-imports`) makes the Phase 2 extraction mechanical with zero breaking changes. |
| `Provider` lives on `Dataset`, active routing lives in `environments.toml` | Separate `Dataset` subclasses per backend, or provider selection hardcoded in model code | Hardcoding providers in consumer code forces a PR and redeploy in every model and job repo to flip from `legacy` to `project_one`. Config-driven routing flips every consumer via one `environments.toml` release. |
| Environment-wide `provider` falls back when a dataset lacks that provider; per-dataset overrides fail strictly | Environment-wide `provider` fails if any dataset lacks it | During a real migration, datasets cut over incrementally and models mix shared and local datasets. Graceful fallback on the global default plus strict failure on explicit per-dataset overrides prevents both stalled migrations and silent typos. |
| Shadow failures are isolated and recorded in `ShadowReport.error` | Shadow failure aborts the run | A flaky candidate backend must never take down production trading or batch runs. Logging the failure and writing `ShadowReport.error` surfaces regressions without causing outages. |
| Keep `Root.write_frame` Pandas-compatible while adding canonical `arrow_schema` / `to_arrow` | Rewrite snapshot Parquet files with `date32` immediately | Existing `read_results` calls `table.to_pandas()`, which expects `datetime64[ms]` for dates. Keeping snapshot I/O stable while providing canonical `arrow_schema` / `load_arrow` avoids breaking saved runs and delivers clean Arrow IPC for APIs and `basis-ui`. |
| Opt-in caching only in `fi-data`, never silent | Automatic disk cache for every dataset | Silent caching on intraday holdings or live restrictions produces silently wrong orders. Opt-in `cache="eod"` / TTL on immutable datasets gives notebooks and APIs speed without risking stale live state. |
| Keep `trellis` core finance-free and `fi-datasets` optional | Bundle firm datasets inside `trellis` | Bundling domain datasets into the engine couples every desk's release cycle and violates the 0.3 separation recorded in [The trellis framework](design.md#structure-not-finance). |
