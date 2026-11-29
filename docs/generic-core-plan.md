# Build plan: the generic core

This page is the work order for building [The generic core](generic-core.md), `trellis` 0.3.0. That page says what and
why; this one fixes every name and layout the design left open, and splits the work into steps. Where the two differ,
this page wins. Read both, and `AGENTS.md`, before starting.

Status: written on 2026-11-29. Being built on the branch `generic-core`; steps 1 to 8 are done. The plan's step numbers run one behind the design page's "Getting there", which also
lists the cache's removal; and `trellis/decide.py` is `trellis/deciding.py`, since `trellis.decide` is the public
function.

## How to work

- One step at a time, in order, on a branch off `main`. Never start a step while the one before it fails its checks.
- A step is done when its "Done when" holds and both checks pass:

  ```sh
  uv run pre-commit run --all-files
  uv run pytest
  ```

- Write each step's tests with its code. A test states one behaviour in its name, as the existing tests do.
- Keep `AGENTS.md`'s "Where things are" table and "Rules to keep" true at the end of every step. Remove a row or a rule
  when the step removes what it describes.
- Every module opens with a docstring that says what it holds. Every error message says what to change.
- The fixed income example and the finance modules leave the package in step 2. They stay recoverable from commit
  `0267ed5`, which step 11 reads them from. Do not copy them anywhere else in this repo.
- This repo is public. Use `contoso` placeholders for hosts, databases and organisations, as `~/dev/home/docs/porting-to-work.md` says.
- Do not publish, tag, push or create a repo. Step 11 creates a repo and needs Jacob's go-ahead first.
- If a step cannot be built as written, stop and write what blocks it under "Blocked" at the end of this page. Do not
  invent a different design.

## Decisions this page makes

The design page left these open. They are fixed here so that no step has to choose.

### Names

| Thing | Name |
|---|---|
| A result table's declaration | `trellis.Table(row, key=(...))` |
| What `decide` returns | An instance of the model's `Results(trellis.Results)` |
| The shared-state hook | `prepare_shared(data, params)` |
| The run's id on a `Run` | `run.run_id`, as now |
| Filling a need | `DATASET.given(name=...)` |
| A pure function on an edge | `trellis.compute(fn, *inputs)` |
| The as-of date as a function's input | `trellis.AS_OF` |
| Failures | `trellis.NotReady`, `trellis.Unavailable`, `trellis.InvalidData` |
| An adapter's retryable error | `trellis.sources.Transient` |

### Results

```python
class Results(trellis.Results):
    targets = Table(Target, key=("item_id",))


Results(targets=frame, metrics=Metrics(...), reasons=["..."])
```

- `metrics` and `reasons` are reserved keywords of every `Results`; every other keyword is a declared table.
- A table not given is empty. An unknown keyword is a `TypeError` that names the tables the class declares.
- A result row model never has a `portfolio_id` field. `trellis` adds the column when it stacks portfolios' tables, and
  the stacked key is `("portfolio_id", *key)`.
- Each returned frame is validated against its row model in the worker, straight after `decide`: exactly the row's
  columns, a field with a default filled where its column is missing, the key unique. A failure rejects that
  portfolio alone, with a reason that names the table and the column.
- A model must export `Results`. It may declare no tables.
- `Decision`, `SolverStats` and `Stop` are deleted. `Metrics` stays as it is.

### The run and its snapshot

`Outcome` holds `portfolio_id`, `results` (the `Results`, or None when a hook raised), `reasons` and `seconds`.

`Run` has: `run_id` (None for an in-memory `trellis.decide`), `info` (the `RunInfo`, or None), `data` (the model's
`Data`), `status`, `reasons`, `metrics`, `tables`, `all` and `ok`. `tables.NAME` is a result table stacked across
accepted portfolios; `all.NAME` includes rejected ones. `run.summary()` prints the run's id, then a row per portfolio
with its status, seconds and metrics, then each reason.

```text
RUN_ID/
  run.json
  inputs/NAME.parquet        each dataset as loaded
  dropped/NAME.parquet       only for a dataset that dropped rows: the rows as text, plus `reason`
  portfolios.parquet         portfolio_id, status ("accepted" or "rejected"), seconds
  reasons.parquet            portfolio_id, reason
  metrics.parquet            portfolio_id, metric, value
  results/NAME.parquet       portfolio_id and the table's columns, for every decided portfolio
  outputs/NAME.EXT           each output, rendered
  outputs/status.json
```

A run is saved in two phases. After loading: `inputs/`, `dropped/` and `run.json` with `state: "loaded"`. After
deciding: the rest, then `run.json` again with `state: "decided"`. Each file is written atomically, and `run.json`
last in each phase. A listing, `regress` and `"latest"` skip a run that is not `"decided"`; `replay` accepts either.

`RunInfo` changes: `state`, `finished_at` optional, `params_file` optional (None when params came as a dict),
`environment`, `patches`, and per dataset `layer`, `rows`, `dropped`, `seconds` and `retries` in place of the cache
fields. Fields added keep defaults, so the rule that older snapshots load still holds for `run.json`; result tables from
0.2 are not readable, and need not be.

### Deciding in turn

- A model that exports `order` must give `decide` four parameters, `(portfolio, shared, params, earlier)`. A model that
  does not must give it three. `models.read` checks the count and says which to write.
- `earlier` has one attribute per result table, each a frame with `portfolio_id`, holding the accepted portfolios
  decided before this one, in the order decided. It is the same type as `run.tables`.
- A full replay or a sweep of such a model decides every portfolio again, in order. A replay of some portfolios builds
  each one's `earlier` from the saved run's results and saved order, and decides only those.

### Datasets

```python
Dataset(
    name, row, *, source, query, key,
    needs={}, per=None,
    on_invalid="fail", max_invalid=0.01, allow_empty=None, check=None,
    batch_size=None, batch_on=None, timeout=None, max_rows=None,
)
```

- `source` is any string: the name of a source in the environment. `"file"` always exists.
- `needs` maps a name to `str`, `int`, `float`, `date`, `datetime`, or `list[...]` of one of them. `as_of_date` and
  `portfolios` are reserved: every query may bind `as_of_date`, and a dataset with `per` may bind `portfolios`.
- `allow_empty=None` means true for a dataset with `per` and false otherwise.
- `check` is called as `check(frame, as_of_date)`.
- `batch_on` is the list that is sent in batches: `"portfolios"` for a dataset with `per`, otherwise the dataset's only
  list need. A dataset with two list needs and no `per` must say which, or fail at import. `batch_size` defaults to the
  source's.
- The listing is still the attribute named `portfolios` on a model's `Data`. When a run is given portfolio ids, the
  listing's frame is cut to those ids after it loads, before anything refers to it. A model with no listing must be
  given ids; the fallback to "every portfolio in the holdings file" is deleted.
- `.file(path)` stays.

### The loading graph

- `DATASET["column"]` returns a `Column`; `Column | Column` returns a `Union`; both resolve datasets by `name` within
  the model's `Data`, so a dataset replaced with `.given(...)` or `.file(...)` still resolves.
- `trellis.compute(fn, *inputs)`: each input is a dataset of the same `Data` or `trellis.AS_OF`; `fn` receives their
  frames (and the date) positionally.
- A list value has nulls dropped and duplicates removed, first seen first.
- When the `batch_on` list is empty, no query is made, the frame is empty, and `allow_empty` is not consulted.
- Datasets with `per` from one source, with no needs of their own, keep today's behaviour: one read-only transaction
  per batch of portfolios. Every other dataset is its own call or calls.
- Checked when the `Data` class is defined, each with an error that names the dataset and what to write: a referenced
  column exists; a need's type matches what fills it; every need is filled and nothing extra is given; no cycle. The
  check that a SQL file's binds match its `needs` runs in the contract tests, since it reads files.

### Validation

- `validate_columns` returns the frame and the dropped rows. Every failure is collected: under `"fail"` the error lists
  the first 20 with the count, and carries all of them as a frame on `error.failures`.
- Under `"drop"`: a row with any bad value, a null in its key, or a key another row shares is dropped, with its
  reason. More than `max_invalid` of the rows dropped fails the load.
- A column the row model lacks is ignored. A column it has and the source lacks fails, whatever `on_invalid` says.
- Reading a snapshot keeps today's `saved=True` behaviour.

### Sources and environments

An adapter returns `pyarrow.Table`, or columns of Python values as now; validation takes either. The built-in adapters
keep returning columns. This relaxes the design page's "returns an Arrow table".

```python
class Source(Protocol):
    def fetch(self, query: str, binds: Mapping[str, Bind]) -> pa.Table | Columns: ...
    def read_only(self) -> AbstractContextManager[Source]: ...
```

Definitions are one TOML file with a section per environment:

```toml
[environments.prod.sources.positions_db]
kind = "mssql"
connection_string = "${POSITIONS_DB_CONNECTION_STRING}"
max_concurrent = 4
timeout_s = 120
max_rows = 5000000
batch_size = 1000
retries = 2

[environments.prod.destinations.order_staging]
kind = "mssql-table"
connection_string = "${ORDERS_CONNECTION_STRING}"
table = "staging.orders"
```

- `TRELLIS_ENVIRONMENTS` names the file, as a path or as `package:file.toml`. `TRELLIS_ENVIRONMENT` names the section.
  A run on files alone needs neither.
- `${VAR}` is replaced from the process's environment when a source or destination is first used, so an unused
  source's credentials need not be set. A missing variable fails, naming it.
- `kind` is `oracle`, `mssql`, `file`, `http` (today's `rest`), or `package.module:ClassName`. A class is opened with
  `ClassName.open(config)`, a context manager that yields a `Source`.
- `TRELLIS_ORACLE__*`, `TRELLIS_MSSQL__*`, `TRELLIS_REST__*` and `TRELLIS_ORDERS__*` are deleted.
- A retry waits 1, 2, 4 seconds and so on, to 30 at most, and applies only to `Transient`. When retries run out the
  load fails with `Unavailable`. The built-in adapters raise `Transient` for a failed connection and a timeout.
- `TRELLIS_LOAD_DEADLINE_S`, unset by default, bounds the whole load, and fails it with `Unavailable`.
- The e2e plugin's safeguards compare `TRELLIS_ENVIRONMENT` with the ini option `trellis_e2e_environment` (default
  `qa`), and the snapshot root with `trellis_e2e_writes`. The marker matching on connection strings is deleted.

Exit codes of `trellis run`, `replay` and `publish`:

| Code | Meaning |
|---|---|
| 0 | Every portfolio accepted, every output delivered or skipped |
| 1 | The run finished and some portfolios were rejected |
| 2 | Wrong usage, from `argparse` |
| 3 | `NotReady`: a dataset was empty and may not be, or a `check` raised `trellis.NotReady` |
| 4 | `Unavailable`: a source failed after its retries, or the load passed its deadline |
| 5 | `InvalidData`: validation failed, or a `check` raised `ValueError` |
| 6 | An output failed to render or to deliver |
| 70 | Anything else |

### Layers and patches

- `data=` takes one entry or a list. An entry is a folder of `NAME.csv` or `NAME.parquet` files, a snapshot's path, a
  run id, or `"latest"`. The first entry that has a dataset answers it; a dataset none has is read from its source.
- A layer answers a dataset whole, cut to the run's portfolios where the dataset has `per`. Its needs are not computed.
- With no `as_of`, the date is the first layer's: a folder's `fixture.json`, or a snapshot's. Otherwise today, in the
  timezone `TRELLIS_TIMEZONE` names (default `America/New_York`).
- `patches=` takes a folder or a list of them. `NAME.csv` or `NAME.parquet` upserts by the dataset's key: a matching
  row takes the file's columns and keeps its others; a new key is appended, with nulls where the file has no column.
  `NAME.delete.csv` lists keys to delete. The patched frame is validated again, always as `"fail"`. A patch applies
  as its dataset lands, so what depends on the dataset sees it patched.

### The Python API

```python
trellis.load(model, *, portfolios=None, as_of=None, env=".env", data=None, patches=None) -> Data
trellis.decide(model, data, params=None, *, portfolios=None, workers=None) -> Run
trellis.run(model, *, params=..., portfolios=None, as_of=None, env=".env", data=None, patches=None, workers=None, labels=..., snapshots=None) -> Run
trellis.replay(model, run, *, params=None, portfolios=None, data=None, patches=None, env=".env", workers=None, labels=..., snapshots=None) -> Run
trellis.sweep(model, run, *, params=(), grid=None, env=".env", workers=None, snapshots=None) -> pd.DataFrame
```

- `params` is a path, a mapping, or an instance of the model's `Params`. A mapping is the whole params, validated as a
  file is. For `decide`, None is the model's `params/default.json`.
- `sweep` takes params as paths or mappings, and `grid`, a mapping of field to values, whose every combination
  overrides the saved run's params. A variant from the grid is named for its overrides, such as `top=5,min_score=0.2`.
- The commands gain `trellis load MODEL` (load and save the inputs, decide nothing), `trellis runs [MODEL]` and
  `trellis publish RUN [--only NAME ...] [--again NAME ...]`; `run` and `replay` gain `--patches`, and `--data` may
  repeat.

### Outputs and destinations

- `Output(render, to="name")`, where `render(run)` returns a `pd.DataFrame`, a `trellis.Excel(sheets)`, a
  `trellis.Message(subject, body, attachments={})`, or JSON as a dict or a list.
- Rendered files: a frame as `NAME.parquet`; a workbook as `NAME.xlsx`, written with `openpyxl`; a message as
  `NAME.json` with its attachments beside it; JSON as `NAME.json`.
- A destination's adapter has `deliver(artifact)`. The artifact gives the output's name, its kind, its rendered file,
  the run's `RunInfo`, and readers for a frame, JSON and bytes. Delivery always reads the rendered file, so what is
  sent is what is saved.
- Kinds: `mssql-table` (a frame, appended in one transaction, its columns the table's), `file` (any kind, written to a
  path that may contain `{run_id}`, `{as_of_date}` and `{name}`), `http` (JSON, or a frame as records, posted), or
  `package.module:ClassName`. A kind given something it cannot send fails that output.
- `outputs/status.json` holds, per output, `state` (`rendered`, `delivered`, `failed` or `skipped`), `destination`,
  `at` and `error`. `skipped` means the environment defines no such destination.
- `trellis run` renders every output, then delivers those whose destination the environment defines. `trellis.run` and
  `trellis.replay` render and never deliver. `trellis publish` delivers what is `rendered` or `failed`, and what
  `--again` names.
- One output's failure does not stop the others.

### Research

- `sweep`'s table: `variant`, `portfolio_id`, `accepted`, `seconds`, a column per metric, `reasons`.
- `regress` compares every result table by `("portfolio_id", *key)`. Its table: `run_id`, `portfolio_id`,
  `status_before`, `status_after`, `table`, `key` (as JSON), `column`, `before`, `after`, with one row per changed
  value, and one row with null `column` for a row added or removed.
- `Trial` loses `problem`.
- `describe` gains each dataset's `needs`, what fills them and its rules, the result tables, and the outputs.

### The skeleton

The package's example becomes a neutral model that uses every part of the contract and nothing from finance. It stays
at `src/trellis/example/`, importable as `trellis.example`, so `trellis new` and the package's own tests use it as now.

- Datasets: `portfolios` (`portfolio_id`, `budget`), the listing; `positions` (`portfolio_id`, `item_id`, `amount`),
  with `per="portfolio_id"`; `scores` (`item_id`, `score`), which from step 6 needs `item_ids`, filled by
  `positions["item_id"]`.
- `Params`: `top: int = 3`, `min_score: float = 0.0`.
- `decide` splits the portfolio's budget across its `top` items by score, in proportion to score, among those scoring
  at least `min_score`. It gives the reason "no item scores at least MIN" when there are none.
- `Results`: `targets` (`item_id`, `amount`), key `("item_id",)`. `Metrics`: `items`, `allocated`.
- From step 8, one output, `targets`, to the destination `targets_file`.
- Its folder: `main.py`, `model.py`, `datasets/`, `outputs.py` (from step 8), `params/default.json`, `README.md`, and
  `tests/` with `builders.py`, `test_contract.py`, `test_model.py` and a fixture. No `rules/`, `optimizer/` or `prep.py`:
  those are the fixed income starter's conventions.

The test toys in `tests/toys/` are rewritten the same way: `basic` returns one row for a table `picks` and rejects the
portfolios its params name; `listed` lists its portfolios; `scarce` shares a supply through `earlier`.

### Templates

- `trellis new repo` and `trellis new model` take `--template`, a path or a git URL. A URL is cloned shallowly to a
  temporary folder.
- A template is a model repo whose `pyproject.toml` has `[tool.trellis.template]` with `model = "NAME"`, the model to
  copy. `new repo` copies the repo without `.git`, `.venv`, `snapshots`, `uv.lock` and caches, renames `models/NAME/`
  and `models.NAME` to the new model, sets the project's name and the entry point, and writes where `trellis` comes
  from. `new model` copies `models/NAME/` alone.
- Without `--template`, both use the package's skeleton, as now.

## Steps

### 1. Remove the cache

Delete `data/cache.py`, `Dataset.cache`, the loader's cache paths and `refresh`, `Loader.warm`, `trellis warm`,
`--no-cache`, `cache=` on `run`, `TRELLIS_CACHE_ROOT`, `open_cache`, the cache lines of `env.example` and the e2e
plugin, and `tests/test_cache.py`. `DatasetRead.read` becomes always `"live"`; step 7 replaces the field.

Done when: `grep -ri cache src/ tests/` finds nothing but unrelated uses (`functools.cache`, `__pycache__`, uv), and
the docs under `src/trellis/docs/` no longer mention a cache or `warm`.

### 2. The generic contract

The largest step. Work on it in this order, and run the tests only at the end.

1. `contract.py`: add `Table` and `Results`; delete `Decision`, `SolverStats`, `Stop`. `Datasets` declares no
   datasets. `trellis/__init__.py` exports `Table` and `Results`.
2. `models.py`: require `Results`; delete the `check` hook. `prepare_market` and `reserve` keep their names until
   step 3.
3. `decide.py`: no rounding, no review, no `check`; validate the returned `Results`; `Outcome` as above. `reserve`
   keeps working until step 3, taking `(market, results)`.
4. `snapshots.py`, `runs.py`: the result tables and `Run` as above, still saved in one phase; `summary()`.
5. `research.py`: `sweep`, `regress` and `trial` as above; `describe` lists result tables.
6. Delete `acceptance.py`, `cvxpy.py`, `datasets/`, `orders.py` with its settings and its line in `context.py`, the
   finance types in `schema.py` (keep `Model`, `Row`, `Id`, `RunId`), and the `BOND`, `CASH`, `HOLDING` and `DEFAULTS`
   rows in `testing.py` (`frame` then takes a default only when given one). Delete the fallback `portfolios_in`.
7. Remove `cvxpy`, `highspy`, `scipy`, `coptpy`, `scipy-stubs` and the `copt` extra from `pyproject.toml`; keep
   `numpy`. Update the import contract's module lists and the project's description.
8. Replace `src/trellis/example/` with the skeleton, without its `scores` need and its output for now, and rewrite
   `tests/toys/`.
9. Tests: delete `test_acceptance.py`, `test_cvxpy.py`, `test_orders.py`; rewrite the rest against the skeleton and
   the toys.
10. Delete the how-to guides `add-a-constraint`, `change-the-objective`, `write-a-rule` and `port-a-legacy-model`, and
    the skill `trellis-port-optimizer`. Cut the rest of `src/trellis/docs/`, `templates/` and the remaining skills down
    to what is still true; step 10 rewrites them properly. `tests/test_docs.py` must pass.
11. Add an import contract: no module under `trellis` but `trellis.new` and the example's own may import
    `trellis.example`.

Done when: `grep -rniwE 'holdings?|securit(y|ies)|cusip|isin|ratings?|turnover|solver|cvxpy' src/trellis` finds nothing,
and a generated repo passes its own checks (the commands under "Checks" in `AGENTS.md`).

### 3. Shared state and deciding in turn

Rename `prepare_market` to `prepare_shared` everywhere, the docs included. Delete `reserve`. Give in-turn models
`earlier`, with the parameter-count check, and replay of some portfolios from saved results. Rewrite `scarce` and
`tests/test_reserve.py` (rename it `test_in_turn.py`) and the guide `decide-portfolios-in-turn`.

Done when: a test replays the third portfolio of a saved in-turn run alone and gets the saved results, while a
change to the first portfolio's code path would not alter them.

### 4. Dataset rules and validation

`per`, `on_invalid`, `max_invalid`, `allow_empty`, `check(frame, as_of_date)`, ignored extra columns, duplicate
handling, full failure reports, `datetime` fields (dtype `datetime64[ms, UTC]`; a naive value is refused), `dropped/`
in the snapshot, and `trellis.InvalidData` and `trellis.NotReady` raised by the load. `per_portfolio` is deleted in
favour of `per`; the skeleton and toys declare it.

Done when: tests cover each cell of this table.

| Fixture change | Under `"fail"` | Under `"drop"` |
|---|---|---|
| An extra column | Loads | Loads |
| A bad value in one row | Fails, listing the row | That row is in `dropped/` |
| A duplicated key | Fails | Every row of that key is in `dropped/` |
| A missing column | Fails | Fails |
| No rows, `allow_empty` false | Fails with `NotReady` | Fails with `NotReady` |
| More than `max_invalid` bad | Fails | Fails |

### 5. Sources and environments

The environments file and `TRELLIS_ENVIRONMENT`; sources by name; `kind` and adapter classes; `http` in place of
`rest`; per-source `batch_size` and `retries`; `Transient`, `Unavailable` and the load deadline; the exit codes; the
e2e plugin by environment; `TRELLIS_TIMEZONE`. Rewrite `env.example` and add `environments.example.toml` to the repo
template. The loader accepts `pa.Table` from an adapter.

Done when: tests cover a retry that succeeds, retries that run out, a deadline, an adapter class named by path, an
unset `${VAR}` for a used and for an unused source, and each exit code from 3 to 5.

### 6. The loading graph

`needs`, `given`, `Column`, `Union`, `compute`, `AS_OF`; scheduling; `batch_on`; the definition-time checks; the
contract test that compares a SQL file's binds with `needs`; `describe`. The skeleton's `scores` gains its need.

Done when: tests cover a chain of three datasets, a union, a function, a function that takes the date, an empty list,
batches of 1, two datasets that load at once (assert on the fake source's recorded call order), and each
definition-time error.

### 7. Layers, patches and the public steps

`data=` as layers; `patches=`; `trellis.load`, `trellis.decide`; the two-phase save and `state`; the load record in
`run.json`; `"latest"` and `trellis runs`; `trellis load`; params as a mapping or an instance; `sweep`'s `grid`.
`ContractTests` uses `trellis.load` and `trellis.decide` and stops importing internals.

Done when: tests cover a folder layer over a source, a saved run as a layer with one new dataset read from its source,
an upsert, a delete, a patch that changes what a dependent dataset loads, a run that fails while deciding and then
replays, and `decide` on frames built with `trellis.testing`.

### 8. Outputs and destinations

`Outputs`, `Output`, `Excel`, `Message`; rendering; destinations and their kinds; `status.json`; delivery in
`trellis run`; `trellis publish`; exit code 6; the skeleton's output. Add `openpyxl` to the dependencies.

Done when: tests cover each rendered kind, a run from Python that delivers nothing, a destination the environment
lacks, a delivery that fails and is retried by `publish` alone, and `publish` refusing to send twice.

### 9. Templates

`--template` for `new repo` and `new model`, from a path and from a git URL (test the URL with a local bare repo).

Done when: a repo generated from a template repo passes its own checks.

### 10. Docs

Rewrite `src/trellis/docs/` for 0.3: the tutorial on the skeleton, the reference, the explanation, and guides for
adding a dataset, wiring a need, running on mock data, writing a patch, adding an output, deciding in turn, comparing
params with a sweep, finding out why a portfolio was rejected, running on live data, sharing code between models, and
the QA suite. Rewrite `templates/contract.md`, the skills, `README.md` and `AGENTS.md`. Fold `generic-core.md` into
`design.md` and `developer-experience.md`, delete this page and that one, and set the version to 0.3.0.

Done when: `tests/test_docs.py` passes and the tutorial's commands, run in a generated repo, print what it shows.

### 11. The starter repo

Needs Jacob's go-ahead, and his answers to "Open with Jacob" below. Make a model repo from the 0.3 skeleton, then port
the fixed income model into it from commit `0267ed5`: `src/trellis/example/`, and the finance code it used from the
package (`acceptance.py`, `cvxpy.py`, `datasets/`, the finance types of `schema.py`, the default rows of `testing.py`),
which goes in the starter's `models/shared/`. Rounding and review become functions its `decide` calls. Its orders
become an output. Bring the four deleted guides, `compare-a-model-with-history` (deleted in step 2: it is built on
holdings and the PMs' trades), and the porting skill with it. Mark it as a template.

Done when: the starter's own checks pass, and `trellis new repo X y --template STARTER` makes a repo that passes its.

## Open with Jacob

None of these blocks steps 1 to 10.

- The starter repo's name, where it lives, and whether it is public.
- The six items the design page lists as proposed and not confirmed. This plan builds all six as proposed.

## Not verified from here

- The Oracle and SQL Server adapters against real databases, after step 5's changes.
- The `mssql-table` destination against a real table.
- A run of the tests on Windows.

## Blocked

Nothing yet.
