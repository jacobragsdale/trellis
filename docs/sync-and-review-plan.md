# `trellis`: First-Principles Review & `fi-core` / `job-framework` Sync Plan

Architectural review and phased implementation plan for hardening `trellis` for production, moving shared data and runtime plumbing onto **`fi-core`** (`fi_core.data`) and **`fi-job-contract` v0.3.1**, and keeping `trellis` cleanly in sync with **`job-framework`** (renamed from `etl-framework`).

> **Important repo context:** Unlike `job-framework` (no production jobs yet, single breaking `0.2.0` release), `trellis` is already live in an internal work fork that moved independently to `0.4.0`. Every change in this plan preserves existing model-code imports (via re-exports from `fi-core`) and is designed to port **feature-by-feature** through [porting-changelog.md](porting-changelog.md) without breaking existing production models or Airflow DAGs.

> **Since `trellis` 0.6.0:** `fi-job-contract` is folded into `fi-core` 0.2.0, and `trellis` no longer depends on it. The
> exit codes are `fi_core.errors.ExitCode`, the termination log `fi_core.status.Tracker`, the manifest
> `fi_core.manifest.Manifest` (schema 3), and `${VAR}` substitution `fi_core.environments.substitute`. The findings and
> phases below name the package as it was when they were written.

---

## 1. Executive Summary & Verdict

### Verdict
**The core decision engine is ahead of its outer operational shell.** `trellis`'s model contract—pure hooks (`prepare_shared`, `prepare_portfolio`, `plan`, `decide`, `decide_group`), declarative dependency-graph datasets (`needs`/`.given(...)`, multi-provider routing, shadow reconciliation), parallel snapshot saving, `trellis.run`/`replay`/`sweep` from Python, and `trellis_qa` e2e safeguards—is cohesive and thoughtfully designed.

However, a first-principles audit against the `job-framework` plan uncovered **16 verified bugs and sync gaps** across termination reporting, output delivery safety, HTTP/SQL reliability, shared configuration, CLI/QA workflows, and shipped documentation—plus **~2,500 lines of plumbing duplicated with `job-framework`**:

1. **Critical termination-log and delivery safety bugs:**
   - A mid-delivery crash in `trellis run` **overwrites `TerminationStatus.side_effects="unknown"` with `"none"`** in `cli.main()`'s top-level exception handler.
   - `phase="loaded"` is emitted *after* deciding and rendering finish (never after loading), and `trellis publish` writes **no `TerminationStatus` at all**.
   - What-if runs (`--patches` or `--data RUN_ID`) and zero-output runs falsely report `side_effects="committed"`.
   - All-rejected runs (`0/N` portfolios accepted, exit `5`) **still execute `publish.deliver(...)`**, sending empty files or HTTP POSTs downstream before exiting `5`.
   - A misspelled destination name in an active environment silently marks the output `"skipped"` and **exits `0`**.
   - If a pod crashes mid-delivery leaving an output in state `"delivering"`, `trellis publish RUN_ID` skips it (safe) but **`publish.failed()` ignores `"delivering"` and exits `0`**.
2. **Same real-world REST & SQL Server write gaps caught in `etl-framework`:**
   - `RestSource` does not retry `429` (no `Retry-After`) or `500`, crashes with `ValueError` (exit `1`) on sparse JSON objects omitting optional keys, rejects `{"data": [...]}` envelopes, and has no pagination, `fields` mapping, `POST` body, or `on_404` policy.
   - `TableDestination` (`mssql-table`) runs raw `cursor.executemany` without `setinputsizes` (non-ASCII `??` corruption and >4,000 UTF-16 streaming issues in `mssql-python`), has no row chunking, no count check, no idempotent write modes (`ReplaceWhere`/`Upsert`), and no DB delivery ledger for crash-between-commit-and-`status.json` recovery.
   - `HttpDestination` bypasses `rest.client()`'s logging hooks, posts entire frames in one unbatched request, has no `Idempotency-Key`, no `idempotent` declaration, and no `send_empty=False` guard.
3. **Config, manifest, `sync` & CLI drift from `job-framework`:**
   - `environments.py` silently **drops `snapshot_root`** from `environments.toml` even though `fi_job_contract.environments` parses it; every CLI command and `trellis_qa` still demands `TRELLIS_SNAPSHOT_ROOT`.
   - `trellis manifest` ignores `FI_ENVIRONMENTS`/`FI_ENVIRONMENT` env vars unless flags are passed, always emits `TRELLIS_*` vars instead of `FI_*`, and collects secrets for *all* providers of multi-provider datasets instead of the active environment's provider(s).
   - `trellis sync` and `tests/test_agent_files.py` copy hundreds of lines of skill Markdown into every model repo and break `pytest` on every framework patch bump, duplicating what `uv run trellis docs` already serves live from `.venv`.
   - `trellis run` lacks `--fixture`, `--param k=v`, `--no-deliver` / `--dry-run`, and optional `--params`; `trellis` has no `show`, `diff`, or `doctor` commands; `trellis regress` exits `1` on diffs (clashing with `EXIT_ERROR = 1`); and `Meta.schedule` skips 5-field cron validation.
4. **Live documentation bugs:**
   - The headline `Meta` snippet in [reference.md](../src/trellis/docs/reference.md#L945-L954) raises `ValidationError` on import (`Owner` lacks `slack`/`email`).
   - [reference.md](../src/trellis/docs/reference.md#L860) still documents removed `exit 70` (now `1`); [README.md](../README.md#L14) and [reference.md](../src/trellis/docs/reference.md#L4) still claim `0.3.1`; [tutorial.md](../src/trellis/docs/tutorial.md#L49-L58) still shows 4 contract tests instead of 6; and 14+ files still name `etl-framework`.

### Shared Platform Strategy (`fi-core`)
Instead of fixing and maintaining 16 overlapping modules twice across `trellis` and `job-framework`:
- **`fi-core 0.2.0`** holds what `fi-job-contract` 0.3.1 held, once: `ExitCode` (`fi_core.errors`), `Tracker` and `Status` (`fi_core.status`), `check_cron` (`fi_core.meta`), `substitute` and `Environment.resolved_snapshot_root` (`fi_core.environments`).
- **`fi-core 0.1.0` (`>=3.14`, with `fi_core.data`)** extracts `trellis.data` + `trellis.sources` and merges them with `job-framework`'s Arrow/Decimal conformance and hardened drivers (`storage`, `logs`, `environments`, `drivers.{mssql,oracle}`, `http`, `files` + `ParquetTable`, `errors`, `meta`, `diff`, `manifest`, `testing`).
- **`trellis 0.5.0`** (0.6.0 on `fi-core` 0.2.0 alone) depends on `fi-core[all]`, **re-exports** `Dataset`, `Provider`, `ShadowRoute`, `ShadowReport`, `compute`, `Row`, `Meta`/`Owner`/`Sla`/`Runbook`/`Schedule`, and `NotReady`/`Unavailable`/`InvalidData` so existing model imports keep working untouched, and deletes ~2,500 LOC of duplicated I/O and plumbing.
- **No SQLite, no `sync`:** Dev table-delivery testing uses `fi_core.files.ParquetTable` (`kind = "parquet-table"`, refused in `prod`, exact Arrow types—no third SQL dialect!). `sync.py` and `test_agent_files.py` are retired in favor of a ~10-line static `AGENTS.md` pointing agents to `uv run trellis docs agent-guide` and shared skills in `team-skills`.

### Standard Toolchain Baseline
- **Python:** `>=3.14`
- **`uv` / `uv_build`:** `uv >= 0.13.13`, `uv_build >= 0.13.13, < 0.14`
- **`ruff`:** `ruff == 0.17.6` (`required-version = ">=0.17.6"`)
- **`ty`:** `ty == 1.3.0` (verify `[tool.ty.*]` config against `1.3.0`)
- **`pytest` / `import-linter`:** `pytest >= 9.2.0`, `import-linter >= 2.17`

---

## 2. Sync Matrix: `trellis` ↔ `fi-core` ↔ `job-framework`

### 2.1 Shared Directly via `fi-core` (Zero Duplication)

| Surface | Shared Owner | How `trellis` Uses It |
|---|---|---|
| **Exit codes & `Tracker`** | `fi_core.errors`, `fi_core.status` | `trellis run` and `trellis publish` drive `Tracker` (`started` → `loaded` → `publishing`/`unknown` → `done`); never overwrites `"unknown"` with `"none"`. |
| **`Row`, `Dataset`, `Provider`, `ShadowRoute`, `Loader`, `Layer`, `Patches`, `Cache`** | `fi_core.data` | Re-exported from `trellis` so existing model code imports stay unchanged. ADR 0001 already keeps `float` columns as numpy `float64` (solver-friendly); `Loader(..., frame_style="pandas")` stays available as a transition lever if any internal work model depends on `datetime64[ms]` or `CategoricalDtype`. |
| **`Meta`, `Owner`, `Sla`, `Runbook`, `Schedule`** | `fi_core.meta` | Re-exported from `trellis`; gains shorthands (`tier="standard"`, string `runbook`/`sla`/`email`) and 5-field cron validation on both `Meta.schedule` and `Schedule.cron`. |
| **Errors (`NotReady`, `Unavailable`, `InvalidData`, `ContractError`)** | `fi_core.errors` | Re-exported from `trellis`. |
| **`Root` storage, `logs`, `environments`, `manifest`, `diff`** | `fi_core.*` | Deletes duplicated `storage.py`, `logs.py`, `sources/environments.py`, and diff/manifest boilerplate; preserves `snapshot_root` from `environments.toml`, ContextVar + TTY-aware logs, and `FI_ENVIRONMENT(S)` defaults (keeping `TRELLIS_ENVIRONMENT(S)` as fallback). |
| **MSSQL, Oracle, HTTP, File & `ParquetTable` I/O** | `fi_core.{drivers,http,files}` | Fixes `RestSource` (`429`/`Retry-After`/`500`, sparse JSON, envelopes, pagination, `POST`, `on_404`), `TableDestination` (`setinputsizes`, chunked writes, count checks, unified `kind = "mssql"`, optional `replace_as_of` & ledger), `HttpDestination` (`HttpPoster`, `Idempotency-Key`, batching, `send_empty=False`), `.json`/`.jsonl`/`.xlsx` files, and `kind = "parquet-table"` dev destination (refused in `prod`). |
| **Import & doc verification** | `fi_core.testing` | Shared `grimp` purity checker and executable fenced-code / exit-code-table doc tests. |

### 2.2 Shared Operator Muscle Memory (Aligned CLI & QA Verbs)

| Surface | Shared Standard (`job-framework` & `trellis`) | Current `trellis` Gap |
|---|---|---|
| **CLI inner loop** | `run --fixture`, optional `--params` + `--param k=v`, `runs`, `show RUN_ID\|latest\|prev`, `diff RUN_A RUN_B`, `doctor TARGET`, `replay`, `regress` (exit `5` on diffs, `1` on errors), `manifest`, `docs`. | Missing `--fixture`, `--param`, `--no-deliver`, `show`, `diff`, `doctor`, `prev`; `--params` required on `run`; `regress` exits `1` on diffs. |
| **Agent guidance** | ~10-line static `AGENTS.md` → `uv run <cli> docs agent-guide`; shared skills in `team-skills`; **no `sync` command or `test_agent_files.py`**. | `sync.py` & `test_agent_files.py` currently copy skills into every model repo. |
| **Cross-repo naming** | Refer to sibling framework as `job-framework`. | 14+ stale `etl-framework` references. |

### 2.3 Intentionally Distinct in `trellis` (Do Not Flatten)

| Area | `trellis` (Portfolio Optimization) | `job-framework` (Batch Data Jobs) | Why They Differ |
|---|---|---|---|
| **Execution model** | `prepare_shared` → `prepare_portfolio` → `plan` → `decide`/`decide_group` across worker pool; per-portfolio accept/reject (`exit 7`) + `sweep`. | Single-process `transform` + `check` → transactional publish (`exit 0..6`). | Portfolio runs isolate per-portfolio infeasibility without aborting healthy portfolios. |
| **Python-first workflow** | `trellis.run`/`load`/`decide`/`replay`/`sweep` from `main.py` and notebooks (renders, never delivers). | CLI-first (`uv run job ...`), Python `api.py` secondary. | Quants iterate interactively in notebooks/IDE and sweep parameter grids over saved snapshots. |
| **`run` delivery default** | `trellis run` delivers by default (unless what-if, `--no-deliver`, or `--fixture`). | `job run` is dry-run by default; requires `--publish`. | Existing production `trellis` DAGs invoke `trellis run` expecting delivery; adding `--no-deliver` / `--dry-run` (and implying `--no-deliver` on `--fixture`) gives full operator safety without breaking live DAGs. |

---

## 3. All 16 Verified Bugs & Reliability Fixes

| # | Area | Verified Defect Today | Fixed In | Target Fix |
|---|---|---|---|---|
| 1 | `TerminationStatus` crash overwrite | `cli.py:122` writes `phase="publishing", side_effects="unknown"`, but any exception from `publish.deliver` is caught in `cli.main()` (`cli.py:81-84`), overwriting it with `side_effects="none"`. | `fi-job-contract` (`TerminationTracker`) + `trellis/cli.py` | Drive `trellis run` via `TerminationTracker`; once publishing starts, any uncaught error keeps `side_effects="unknown"`, `run_id`, and `recover_cmd="trellis publish <run_id>"`. |
| 2 | `TerminationStatus` `loaded` phase | `cli.py:118` emits `phase="loaded"` *after* `run_model(...)` finishes deciding and rendering. OOMKill during `decide_all` leaves status stuck at `started` with no `run_id`. | `trellis/cli.py` & `runs.py` | Invoke `tracker.mark_loaded(run_id)` via callback the moment data loads and saves (before deciding). |
| 3 | `TerminationStatus` what-if & zero-delivery | `cli.py:306` sets `side_effects="committed"` whenever `code in {0, 7}`, even on what-if runs, `--no-deliver`, zero outputs declared, or all outputs skipped. | `trellis/cli.py` | Set `side_effects="committed"` only when at least one output reached `"delivered"`; `"partial"` when mixed; `"unknown"` when any output is `"delivering"`; `"none"` otherwise. |
| 4 | `trellis publish` termination log | `cli._publish` (`cli.py:355-366`) writes no `TerminationStatus`, while `main()` writes error statuses for read-only CLI commands (`runs`, `describe`). | `trellis/cli.py` | Use `TerminationTracker` for `trellis run` and `trellis publish` only; stop writing `TerminationStatus` on read-only CLI commands. |
| 5 | All-rejected runs still deliver | When 0/N portfolios are accepted (`EXIT_INVALID_DATA = 5`), `cli._run` still runs `publish.deliver(...)`, writing empty files or POSTing to APIs before exiting `5` with `side_effects="committed"`. | `trellis/outputs.py` & `cli.py` | Add `when: Literal["any_accepted", "always"] = "any_accepted"` on `Output`. Skip delivering `"any_accepted"` outputs when `accepted == 0` (leaving them `"rendered"` in the snapshot). |
| 6 | Stuck `"delivering"` exits `0` on `publish` | `publish.deliver` skips `"delivering"` outputs (safe), but `publish.failed()` only checks `state == "failed"`, so `trellis publish RUN_ID` exits `0` while an output is unresolved. | `trellis/publish.py` & `cli.py` | Add `publish.unresolved(statuses)` (`{"failed", "delivering"}`). Exit `6` with `side_effects="unknown"` and print manual-verification hint (`--again NAME` if not received). |
| 7 | Silent `"skipped"` + exit `0` on destination typo | `publish.py:148-152` marks any output missing from `environment.destinations` as `"skipped"` and exits `0`. A typo in `prod` silently drops production orders. | `trellis/publish.py` & `destinations.py` | Add explicit `kind = "noop"` for environments that intentionally skip a destination. When an active environment is configured (and not `--no-deliver` / `--fixture`), missing destinations fail fast before loading (and fail delivery). Keep skipping only when `environment is None`. |
| 8 | `TableDestination` SQL Server reliability | `destinations.py:152-177` runs unchunked `executemany` with no `setinputsizes`, no count check, append-only `INSERT INTO`, no DB delivery ledger, and only `kind = "mssql-table"`. | `fi-core` (`drivers.mssql`) + `trellis/destinations.py` | Delegate to `fi_core.drivers.mssql` (`setinputsizes`, chunked writes, `rowcount` check); accept unified `kind = "mssql"` (honoring optional `write` sub-table) alongside `kind = "mssql-table"`; add optional `mode = "append" \| "replace_as_of"`, optional `ledger_table`, and dev `kind = "parquet-table"` (refused in `prod`). |
| 9 | `HttpDestination` safety & observability | `destinations.py:180-187, 229-232` uses bare `httpx.Client` (no logging hooks), sends whole frame in one POST, no `Idempotency-Key`, no `idempotent` flag, sends empty `[]`. | `fi-core` (`http.HttpPoster`) + `trellis/destinations.py` | Delegate to `fi_core.http.HttpPoster`: structured logging + body notes, `Idempotency-Key: <run_id>:<output>`, `batch_size`, `send_empty: bool = False`, `body=`, `idempotent: bool = False`. |
| 10 | `RestSource` real-world API gaps | `sources/rest.py` misses `429`/`Retry-After` and `500`; raises raw `HTTPStatusError` on 4xx; crashes with `ValueError` on sparse JSON; rejects envelopes; lacks `records_path`, `fields`, `POST`, pagination, `on_404`. | `fi-core` (`http.RestSource`) | Eliminated by switching to `fi_core.http.RestSource`. |
| 11 | `environments.toml` `snapshot_root` dropped | `sources/environments.py:45-89` discards `raw.snapshot_root`. CLI and `trellis_qa` ignore it completely. | `fi-job-contract` + `fi-core` (`environments`) + `trellis` | Preserve `Environment.snapshot_root` and wire `resolve_snapshot_root` across CLI, `api.py`, `research.py`, and `pytest_plugin.qa_problems`. |
| 12 | `manifest.py` env, var & provider gaps | `export_manifest` ignores `FI_ENVIRONMENT(S)` env vars (and silently drops half-set flags); emits `TRELLIS_*`; skips `env.snapshot_root`; collects secrets for inactive providers on multi-provider datasets. | `fi-core` (`manifest`) + `trellis/manifest.py` | Fall back to `Settings()` (error on half-set flags); emit `FI_ENVIRONMENTS`/`FI_ENVIRONMENT`; respect/scan `env.snapshot_root`; filter `_used_sources` to active provider(s) (`primary` + `shadow`) when `env` is given. |
| 13 | `Meta.schedule` cron unvalidated | `Schedule.cron` validates 5-field cron, but `Meta.schedule` accepts arbitrary invalid strings. | `fi-job-contract` + `fi-core` (`meta`) | Eliminated by switching to `fi_core.meta.Meta` (uses `fi_job_contract.meta.validate_cron` for both). |
| 14 | `trellis regress` exit code & scope | Exits `1` on diffs (clashing with `EXIT_ERROR = 1`); ignores `environments.toml` `snapshot_root`; skips `group_metrics`. | `trellis/cli.py` & `research.py` | Exit `5` on diffs (`1` for crashes), use shared snapshot-root resolver, compare `group_metrics`, add `--samples N` summary via `fi_core.diff`. |
| 15 | `Dataset.allow_empty` vs `empty="error"` | `allow_empty=False` always raises `NotReady` (`3`); cannot signal `empty="error"` (`5`, page immediately) without a custom `check`. | `fi-core` (`data.dataset`) | Unified `empty="not_ready" \| "error" \| "allow"` with backward-compatible `allow_empty` alias. |
| 16 | Live doc bugs, stale `sync` & references | `reference.md:945` `Meta` snippet raises `ValidationError`; `reference.md:860` cites `exit 70`; `README.md:14` & `reference.md:4` say `0.3.1`; `tutorial.md:49-58` counts 4 contract tests; 14+ `etl-framework` refs; `sync.py` churn. | `fi-core` (`testing`) + `trellis` docs/templates | Fix every broken snippet/version/exit code; update `etl-framework` → `job-framework`; remove `sync.py`/`test_agent_files.py`; add executable doc-sample & exit-code checks via `fi_core.testing`. |

---

## 4. Developer Ergonomics, CLI & QA Upgrades (Parity with `job-framework`)

### 4.1 The Unified Daily Inner Loop

```sh
# Fast zero-config local fixture run (no .env, no --params, no DB, never delivers, saves to ./snapshots)
uv run trellis run income --fixture

# Safe live dry run from CLI (loads & decides live data, renders outputs, delivers nothing)
uv run trellis run income --as-of 2026-11-05 --no-deliver

# Pre-flight check before deploy (validates env, ${VAR}s, DB logins, destinations, APIs, params)
uv run trellis doctor income

# Inspect runs, diffs & offline replays
uv run trellis runs income
uv run trellis show latest
uv run trellis replay latest --param min_score=2.5
uv run trellis diff prev latest --samples 5
```

### 4.2 Concrete CLI, Contract & Ergonomics Improvements

| Feature | Design (Synced with `job-framework`) | Backward-Compatibility Notes |
|---|---|---|
| **`--fixture` flag** | On `trellis run` and `trellis plan`: implies `--data models/<MODEL>/tests/fixture`, `--no-deliver`, and local `./snapshots` fallback. | Purely additive. |
| **Optional `--params` + `--param k=v`** | Default `--params` on `trellis run` to `models/<MODEL>/params/default.json` (matching `trellis plan` and `trellis.run`). Add repeatable `--param key=value` (including dot-paths) on `run`, `plan`, and `replay`. | Explicit `--params FILE` unchanged. |
| **`--no-deliver` / `--dry-run`** | On `trellis run`: loads, decides, saves snapshot, renders outputs, delivers none, emits `side_effects="none"`, prints `trellis publish RUN_ID` hint. | `trellis run` without the flag keeps delivering by default (protects live work DAGs). |
| **`latest` and `prev` aliases** | Support `prev` alongside `latest` in `show`, `diff`, `replay`, and `--data`. | Purely additive. |
| **`trellis show RUN_ID\|latest\|prev`** | Prints run metadata (`as_of_date`, `environment`, `labels`, `replay_of`), dataset load stats (rows, dropped, shadow diffs), portfolio accept/reject breakdown + top reasons, group summary, output delivery states, and exact `replay`/`publish` commands. Supports `--json`. | Purely additive. |
| **`trellis diff RUN_A RUN_B`** | Key-aligned diff between any two snapshots of the same model via `fi_core.diff` (status changes, result table diffs, portfolio & group metric diffs), with `--tolerance` and `--samples N`. | Purely additive. |
| **`trellis doctor MODEL`** | Pre-flight validator without loading full datasets: checks `environments.toml`, `${VAR}`s, DB logins (`SELECT 1`), `TableDestination` table/columns, `snapshot_root` writability, `Meta`, and all scheduled params files. | Purely additive. |
| **TTY-aware logs** | Provided by `fi_core.logs`: `text` on interactive TTY, `json` when piped/containerized (`TRELLIS_LOG_FORMAT` always overrides). | Zero impact on Kubernetes/Airflow pods. |
| **`trellis describe` completeness** | Include `meta` (`owner`, `tier`, `retry_safe`, `partitioning`, `produces`, `consumes`, `schedule`, `schedules`) in `describe(model)` JSON output. | Purely additive keys. |
| **`Meta` shorthands & optional `Params`** | `fi_core.meta.Meta` (`tier="standard"`, string `runbook`/`sla`/`email`, 5-field cron) + optional `Params` for parameterless models. | Existing models unchanged. |
| **`ContractTests` completeness** | Add `test_its_meta_and_scheduled_params_are_valid` (`check_meta`) and `test_its_manifest_builds` (`check_manifest`), with opt-in `require_meta = False` default so existing work models upgrade cleanly. | Non-breaking default. |
| **Dev `parquet-table` destination** | Provided by `fi_core.files.ParquetTable` (`kind = "parquet-table"`, refused in `prod`) for local SQL-output delivery tests without Docker or SQLite. | Purely additive. |
| **Retire `sync` & `test_agent_files.py`** | Delete `sync.py`, `src/trellis/skills/`, and `test_agent_files.py`. Generated repos get a ~10-line static `AGENTS.md` pointing agents to `uv run trellis docs agent-guide`; shared skills live once in `team-skills`. | Documented cleanly in `porting-changelog.md` (existing repos simply delete `test_agent_files.py` and `.agents/skills/trellis-*`). |

---

## 5. Phased Implementation Plan (Port-Ready for the Work Fork)

Every milestone is self-contained, ships with unit tests and updated docs, and appends a numbered feature entry to [porting-changelog.md](porting-changelog.md) so the work fork can adopt it feature-by-feature.

### Prerequisites (Shared Foundation — Built Once)
- **`fi-job-contract 0.3.1`** published (adds `TerminationTracker`, `validate_cron`, `substitute_env_vars`, `resolve_snapshot_root`, `JOB_FRAMEWORK_*` secret rules).
- **`fi-core 0.1.0`** published (unified `fi_core.data`, `storage`, `logs`, `environments`, `drivers.{mssql,oracle}`, `http`, `files` + `ParquetTable`, `errors`, `meta`, `diff`, `manifest`, `testing` on Python `>=3.14`, `uv 0.13.13`, `ruff 0.17.6`, `ty 1.3.0`).

### Pre-Flight (in `trellis`)
- Review, verify (`uv run pytest`, `uv run pre-commit run --all-files`, `uv run lint-imports`), and commit the existing uncommitted 0.4.0 working tree (65 modified/untracked files: features 6 & 7 in [porting-changelog.md](porting-changelog.md)).

### Milestone 1 — Toolchain Upgrade & `fi-core` Migration (`trellis 0.5.0` Base)
1. **Upgrade toolchain:** `uv >= 0.13.13`, `uv_build >= 0.13.13,<0.14`, `ruff == 0.17.6`, `ty == 1.3.0`, `pytest >= 9.2.0`, `import-linter >= 2.17`.
2. **Adopt `fi-core[all] >= 0.1.0` & `fi-job-contract >= 0.3.1`** (with `# PORT:` index markers in `pyproject.toml` and `new.py`).
3. **Swap duplicated modules onto `fi-core` (deleting ~2,500 LOC) with full import re-exports:**
   - Re-export `fi_core.data` (`Row`, `Precision`, `MaxLength`, `Zone`, `UtcDatetime`, `Dataset`, `Provider`, `ShadowRoute`, `ShadowReport`, `compute`, `AS_OF`), `fi_core.meta` (`Meta`, `Owner`, `Sla`, `Runbook`, `Schedule`), and `fi_core.errors` (`NotReady`, `Unavailable`, `InvalidData`, `ContractError`) from `trellis`.
   - Replace `storage.py`, `logs.py`, `sources/{environments,mssql,oracle,rest,file,sql}.py`, `data/{dataset,graph,loader,layers,shadow}.py`, and `testing.check_imports` with thin `trellis` adapters over `fi-core` (automatically fixing `RestSource`, `FileSource`, `snapshot_root`, `Meta.schedule` cron, `empty="error"`, and ContextVar/TTY logs in one sweep!).
   - Keep `import-linter` contract forbidding `fi_core`'s I/O submodules and drivers in model/worker code.
4. **Update [porting-changelog.md](porting-changelog.md)** with Feature 8 (including the new `fi-core` `PORT:` marker table and dtype migration notes).

### Milestone 2 — Critical Termination, Delivery & Manifest Safety Fixes (P0)
1. **Termination lifecycle (`cli.py`, `runs.py`):** Wire `fi_job_contract.status.TerminationTracker` across `trellis run` and `trellis publish` (`on_loaded` callback immediately after load/save; never overwrite `side_effects="unknown"` → `"none"`; honest `side_effects` on what-if/`--no-deliver`/zero-delivery; stop writing status on read-only CLI commands).
2. **Delivery guards (`outputs.py`, `publish.py`, `destinations.py`, `cli.py`):**
   - `Output(..., when="any_accepted" | "always")` (default `"any_accepted"`): prevent exit-5 all-rejected runs from delivering outputs.
   - `publish.unresolved()` treats `"delivering"` as exit `6` + `side_effects="unknown"` with recovery message.
   - Add `kind = "noop"` destination; fail fast when an active environment omits a declared output's destination (instead of silent `"skipped"` + exit `0`).
   - Route `TableDestination` (`kind = "mssql"` + legacy `"mssql-table"`, optional `mode="replace_as_of"` & `ledger_table`, dev `"parquet-table"`) through `fi_core.drivers.mssql` / `fi_core.files.ParquetTable`, and `HttpDestination` through `fi_core.http.HttpPoster`.
3. **`manifest.py` & `pytest_plugin.py`:** Wire `fi_core.manifest` + `resolve_snapshot_root` (env-var fallback, `FI_ENVIRONMENT(S)`, `env.snapshot_root` scanning, active-provider secret filtering, and `qa_problems` snapshot-root fix).
4. **Update [porting-changelog.md](porting-changelog.md)** with Feature 9.

### Milestone 3 — CLI, QA & Ergonomics Parity with `job-framework`
1. **CLI flags & commands (`cli.py`, `research.py`, `doctor.py`):**
   - `--fixture`, optional `--params` on `trellis run`, repeatable `--param k=v`, `--no-deliver` / `--dry-run`, `prev` alias, local `./snapshots` fallback on dry/fixture runs.
   - `trellis show RUN_ID|latest|prev [--json]`, `trellis diff RUN_A RUN_B`, `trellis doctor MODEL`.
   - `trellis regress`: exit `5` on diffs (`1` on errors), compare `group_metrics`, add `--samples N` summary via `fi_core.diff`.
   - Enrich `trellis describe` with `meta` and schedules.
2. **Author ergonomics (`models.py`, `testing.py`):** Optional `Params`; `ContractTests` adds `check_meta` + `check_manifest` (`require_meta = False` default).
3. **Update [porting-changelog.md](porting-changelog.md)** with Feature 10.

### Milestone 4 — Docs Overhaul, Retire `sync`, Templates & Verification
1. **Retire `sync`:** Delete `sync.py`, `src/trellis/skills/`, and `test_agent_files.py`; add `src/trellis/docs/agent-guide.md` (`uv run trellis docs agent-guide`); update `new.py` & `templates/repo/` to generate a ~10-line static `AGENTS.md`, structured MSSQL `environments.example.toml` + `snapshot_root` + `parquet-table` `dev` destination, and `FI_ENVIRONMENTS`/`FI_ENVIRONMENT` in `.env.example`.
2. **Fix all live doc bugs & stale references:** Fix broken `Meta` example (`reference.md:945`), remove `exit 70` (`reference.md:860`), update `0.3.1` → current version in `README.md` and `reference.md`, fix `tutorial.md` test counts, update `etl-framework` → `job-framework` refs, refresh `docs/visual/`.
3. **Automated doc integrity (`tests/test_docs.py`):** Wire `fi_core.testing` doc checks (execute fenced Python blocks, verify exit-code table against `fi_job_contract.exit_codes`).
4. **Verification gate:** Full `uv run pytest`, `uv run pre-commit run --all-files`, `uv run lint-imports`, and scaffold smoke test (`trellis new repo` → `trellis new model` → `trellis run MODEL --fixture` → `trellis doctor` → `trellis show latest` → `trellis manifest`) on Linux and Windows/VDI (`winbox`).
5. **Update [porting-changelog.md](porting-changelog.md)** with Feature 11.

### Explicitly Deferred
- Snapshot retention / `trellis prune` CLI (likely ADLS lifecycle rules).
- OpenTelemetry spans (planned family-wide).

---

## 6. Open Decisions Before Implementing

1. **Missing destination in an active environment:** Fail fast (requiring explicit `kind = "noop"` in `dev`/`qa` to intentionally skip a destination, recommended), or fail only when `environment == "prod"`?
2. **All-rejected (`0/N` accepted, exit `5`) output delivery:** Default `Output.when = "any_accepted"` (skip delivery on 0 accepted; desk-alert outputs opt into `when="always"`, recommended), or keep delivering every output even on exit `5`?
3. **`trellis regress` exit code on diffs:** Change from `1` to `5` (`EXIT_INVALID_DATA`, matching `job-framework` so CI distinguishes diffs from crashes), or keep `1` during work CI transition?
4. **`trellis` DataFrame dtype cutover on `fi_core.data`:** Switch directly to ADR 0001 Arrow-backed pandas (`float64` + `pd.ArrowDtype`, recommended) or default `trellis` to `frame_style="pandas"` during `0.5.0` for zero-surprise work-fork porting?
5. **Environment variable precedence in `Settings`:** Today `FI_ENVIRONMENTS` beats `TRELLIS_ENVIRONMENTS`, while `TRELLIS_ENVIRONMENT` beats `FI_ENVIRONMENT` (asymmetric). Align both so `FI_*` consistently wins (or `TRELLIS_*` consistently overrides `FI_*` locally)?
6. **Multi-provider `trellis manifest` secrets:** Scope `required_secrets` to the active provider(s) selected by `env` (`primary` + `shadow`, recommended), or keep unioning all declared providers?
7. **Commit timing for uncommitted `0.4.0` working tree:** Commit the 65 modified/untracked files (features 6 & 7) cleanly before Milestone 1?
