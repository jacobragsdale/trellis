# The generic core

Status: proposed on 2026-11-29, for `trellis` 0.3.0. Nothing here is implemented. [The trellis framework](design.md)
and [The developer experience](developer-experience.md) describe the code as it is; this page replaces their sections
on the model contract, data, acceptance, orders and the example once it is built. Names in the sketches may change
while it is built.

## What changes, and why

`trellis` 0.2 knows fixed income: it ships the holdings and securities datasets, rounds trades to increments, checks
cash, reads solver statuses and writes an orders table. That put investment logic in the package, where every desk must
agree with it and every change needs a release.

From 0.3, `trellis` is structure for one shape of program and nothing more: load many datasets for a date and a set of
portfolios, compute per portfolio in parallel with no I/O, save everything so it replays, and send the outputs
somewhere. It knows tables, keys, params and portfolio ids. It does not know what a security, a trade, a price or a
solver is. Finance code lives in the repos that use `trellis`.

The people it is for write code almost entirely through agents and read it themselves. So boilerplate is cheap,
explicit declarations beat inference, and a rule is worth more when it cannot be worked around than when it is
documented.

| | 0.2 | 0.3 |
|---|---|---|
| Shared datasets | `HOLDINGS` and `SECURITIES` in the package, inherited by every `Data` | None. A model declares every dataset it reads |
| Field types | `Cusip`, `Isin`, `Currency`, `Price`, `Rating` and others | `Model`, `Row` and `Id` only |
| Results | `Decision`: `buy`, `sell`, `solved`, `objective`, solver statistics | Tables the model declares, metrics and reasons |
| Acceptance | The core rounds and reviews every decision | Accepted means the model gave no reasons |
| Solver | `trellis.cvxpy` | Not in the package |
| Orders | One SQL Server table, written by `trellis run` | An output like any other |
| Loading | By date and portfolio ids only | A declared graph: a dataset's query may take values from other datasets |
| Sources | Four kinds, one of each | Named, any number, with adapters |
| Cache | A file cache with a lifetime per dataset, and `trellis warm` | Removed |
| Example | A fixed income model in the package | A neutral skeleton; the fixed income starter is a repo of its own |

## The model contract

A model is a module that exports `Params`, `Data`, `Results` and `decide`, plus optional hooks.

| Name | Runs | What it is for |
|---|---|---|
| `Params` | Validated once per run | The model's parameters. Strict, as now. Params never change what is loaded |
| `Data` | Loaded once per run | The datasets the model reads, and how each one's needs are filled |
| `Results` | Checked once per decision | The tables a decision returns, each with a row model and a key |
| `prepare_shared(data, params)` | Once per run, optional | What every portfolio shares. Replaces `prepare_market` |
| `prepare_portfolio(data, shared, params)` | Once per portfolio, optional | One portfolio's inputs, from its slice of the data |
| `decide(portfolio, shared, params)` | Once per portfolio | Returns the portfolio's `Results`: its tables, its metrics, and any reasons to reject |
| `order(portfolios, shared, params)` | Once, optional | The portfolio ids in the order they decide. Defining it makes portfolios decide in turn |
| `Outputs` | After the run is saved, optional | What is sent where |

`check` and `reserve` are gone. `check` existed because the core rounded a decision between `decide` and `check`; with
no rounding, `decide` returns its own reasons. `reserve` is replaced by [deciding in turn](#deciding-in-turn).

```python
class Results(trellis.Results):
    trades = Table(Trade, key=("security_id", "side"))  # Trade is the model's own row model


def decide(portfolio: Portfolio, shared: Shared, params: Params) -> Results:
    trades, reasons = solve.solve(portfolio, params)  # the model's own code, rounding included
    return Results(trades=trades, metrics=Metrics(...), reasons=reasons)
```

A portfolio is accepted when its hooks raised nothing and its `Results` carry no reasons. A hook's error rejects its
portfolio alone, with a reason that names the line, as now. A rejected portfolio never stops the others: infeasible
portfolios are ordinary.

## Datasets

A dataset is declared once, with what the data is and the rules it must meet:

```python
PRICES = Dataset("prices", Price, key=("security_id",), source="pricing_db", query=SQL / "prices.sql", needs={"security_ids": list[str]}, on_invalid="drop", max_invalid=0.01)
```

| Field | Meaning | Default |
|---|---|---|
| `name`, row model, `key` | As now | Required |
| `source` | The name of a source the environment defines | Required |
| `query` | A SQL file, or whatever the source's adapter takes | Required |
| `needs` | The values its query takes beyond the as-of date, each with a type | None |
| `per` | The column that slices it per portfolio, such as `"portfolio_id"`. Replaces the inference from a field's name | Not sliced |
| `on_invalid` | `"fail"`, or `"drop"`: rows that fail validation are left out and saved, with their reasons, in the run | `"fail"` |
| `max_invalid` | With `"drop"`, the share of rows that may be dropped before the load fails | 0.01 |
| `allow_empty` | Whether no rows is acceptable | False, but true for a dataset with `per` |
| `check` | A function of the frame and the as-of date, for rules across rows, such as staleness | None |
| `batch`, `timeout`, `max_rows` | Overrides of the source's defaults | The source's |

Rules that hold for every dataset:

- A column the row model does not have is ignored. A column it has and the source lacks fails the load.
- A validation failure lists every bad row, not the first and a count.
- Under `"drop"`, every row that shares a duplicated key is dropped and recorded. `trellis` never picks a winner:
  choosing between two rows is the query's or the model's logic. Under `"fail"`, a duplicate fails the load.
- `"fail"` stays the default because a dropped row in a table of restrictions is worse than a failed run.
- A dataset that fails to load fails the run. There are no optional datasets.
- Row models gain `datetime`. Every number is still a float or an int.
- Data is loaded whole into memory. Data larger than memory is out of scope.

## The loading graph

A model's `Data` class says where each dataset's needs come from. That class is the whole graph, read top to bottom:

```python
class Data(trellis.Datasets):
    portfolios = PORTFOLIOS
    holdings = HOLDINGS
    securities = SECURITIES.given(security_ids=holdings["security_id"])
    members = BENCHMARK_MEMBERS.given(benchmark_ids=portfolios["benchmark_id"])
    prices = PRICES.given(security_ids=holdings["security_id"] | members["security_id"])
    ratings = RATINGS.given(issuers=trellis.compute(bond_issuers, holdings, securities))
```

A need is filled in one of three ways:

| Form | Written as | Value |
|---|---|---|
| A column of another dataset | `holdings["security_id"]` | Its distinct values, nulls dropped, in first-seen order |
| A union of columns | `a["x"] \| b["y"]` | The distinct values across all of them |
| A pure function | `trellis.compute(fn, holdings, securities)` | What `fn` returns from those datasets' frames: a list of plain values, or one value |

Nobody writes an order or a loop. `trellis` starts each dataset as soon as what it needs has loaded, runs independent
ones at once, and holds to each source's limit on concurrent calls.

- The as-of date is always available to a query, and a dataset with `per` receives the run's portfolios without saying
  so. A function may list the as-of date as an input.
- A reference covers the whole run: loading happens once, before any portfolio is decided.
- A list is sent in batches of the dataset's `batch` size, 1 for an API that takes one id per call. The results are
  joined and the key is checked across batches.
- An empty list means no query and an empty frame.
- Each dataset loads once per run. A model that wants one dataset for two sets of keys unions them.
- A function receives frames and returns values. It is model code, so it cannot reach a driver or an HTTP client, and
  it is tested like any function. Its failure fails the load.
- The wiring is on the model's `Data`, not on the dataset, so two models can fill the same dataset's needs differently.

What is checked before anything runs: a referenced column exists in its row model; a need's type matches what fills
it; every need is filled; a SQL file's binds match the dataset's `needs`; the graph has no cycle. `trellis describe`
prints the graph.

What the graph cannot express: a loop until a condition, or a load decided by another call. Those go inside a source
adapter, which may make any number of calls behind one fetch. Filters on a reference and pairs of columns are left
out; a function covers the first, and the second waits for a case.

## Sources

A source is named, and a dataset refers to it by name. Its kind, address, credentials and limits belong to the
environment, never to a model repo.

- `trellis` ships kinds for Oracle, SQL Server, files, and JSON over HTTP. Anything else, such as an API with its own
  paging or an internal client library, is an adapter: a class with a `fetch`, named by its import path and loaded only
  in the parent process.
- An adapter returns an Arrow table, or columns of Python values as the built-in ones do now.
- Source definitions live in one shared file, with a section per environment, kept in a package or a repo of the
  firm's. A repo's `.env` holds only credentials and which environment to use. Each source and destination states its
  environment, so the QA safeguards compare a declared value and stop guessing from connection strings.
- Each source sets its concurrency, its timeout per call, its row limit, its default batch size and its retries.
- A retry applies only to an error the adapter marks as transient, never to a validation failure. Each one is counted
  in the run's record.
- The load as a whole has a deadline.
- A failed load says which kind of failure it is: data not ready, source unavailable, or invalid data. Each has its own
  exit code, so a scheduler can wait on the first and alert on the others.

There is no cache. A run reads every dataset from its source. Work that reuses data, such as iterating on code, reads
a saved run instead.

## Test data and what-ifs

Each dataset of a run is answered by the first layer that has it:

1. a folder of files, one per dataset, such as a model's fixture;
2. a saved run;
3. its source.

On top, a patch folder holds small files that upsert or delete rows by key. Together they cover fixtures, replaying a
saved run after the model gains a dataset (only that dataset loads, with its needs worked out from the saved frames),
and what-ifs on production data, such as adding cash to one portfolio of yesterday's run. The run's record says which
layer answered each dataset and which patches applied.

`run` is two public steps and a save:

- `trellis.load(model, ...)` returns the model's `Data`, for a notebook or a data check, and is what a load-only command
  runs.
- `trellis.decide(model, data, params)` decides frames in memory.
- `trellis.run` composes them, and saves the inputs as soon as they have loaded, so a run that fails while deciding
  still replays.

## Deciding in turn

A model that defines `order` decides one portfolio at a time, in the list it returns. Its `decide` takes one more
argument, `earlier`: the accepted results of the portfolios before it, as the model's own result tables with a
portfolio id. The model works out what is left from those rows.

- `order` returns one flat list. Groups, where one must finish before the next starts, are how a model builds the list.
- Priorities that another program computes arrive as a dataset.
- Only an accepted portfolio's results are seen by the next.
- Because the state is saved results, one portfolio of a saved run replays alone, against exactly what it saw.
- Preparation still runs in parallel.

## Outputs

An output is a pure function of a saved run that returns a value, and a declaration of where it goes:

```python
def orders(run: trellis.Run) -> pd.DataFrame:
    return run.tables.trades.assign(run_id=run.run_id)


class Outputs(trellis.Outputs):
    orders = Output(outputs.orders, to="order_staging")
    pm_report = Output(outputs.pm_report, to="pm_mail")
```

- An output returns a frame, a workbook (`trellis.Excel`), a message (`trellis.Message`) or a JSON payload.
- Every run renders every output into its snapshot folder, as files. Nothing is sent by rendering.
- A destination is named and defined by the environment, as a source is. `trellis` ships kinds for a SQL table, a file
  and HTTP; others are plug-ins. One kind is a function of the repo's that receives the rendered value and sends it,
  kept in a module `model.py` does not import.
- Delivery happens only where the environment defines the destination, and never in a run from Python.
- The run records a status per output. `trellis publish RUN` delivers what has not been delivered, and never sends
  twice.
- The tables an output receives hold accepted portfolios' rows. One that reports on rejected portfolios asks for them.
- Orders are an ordinary output. Review, compliance and submission happen downstream and are out of scope.

## Snapshots and research

A snapshot holds the run's record, each dataset as loaded, the rows each dataset dropped, the result tables, the
rendered outputs and their delivery status. The record gains one row per dataset: its source or layer, rows, rows
dropped, seconds and retries.

- `replay` and `sweep` work as now, from the snapshot alone.
- `sweep` reports each variant's status, metrics and reasons. From Python it takes params as files, dicts or a grid.
- `regress` diffs any result table by its key.
- `trial` returns what one portfolio was prepared with and what it decided. Capturing a solver's problem is the model's
  affair.
- A run can be named by `"latest"`, and a command lists saved runs.

## The starter

`trellis new` copies a neutral skeleton by default and takes `--template`, a path or a git URL. The fixed income model
that is the example today moves, nearly as it is, to a starter repo the firm owns, with the guides and skills about
rules, constraints, objectives and porting. The skeleton serves the package's tests and tutorial.

Copied code does not update: a fix in the starter reaches new repos only. Code that must be fixed everywhere at once
belongs in a library the starter depends on, which `trellis` neither provides nor needs to know about.

## Decided against

| Option | Why not |
|---|---|
| A `load` function a model writes | Order, parallelism and failure handling become each author's; a failed feed can be swallowed; nothing is known without running it. It can be added later as an escape hatch without breaking the graph |
| Wiring on the dataset | A shared dataset would be tied to one upstream |
| Columns and unions only, no functions | Filtering would be pushed into SQL or an adapter |
| Rounding, cash or holdings checks in the core | Investment logic |
| A solver helper in the core | Optimization logic |
| A finance package beside `trellis` | Finance code belongs to the repos that use it |
| A cache | Removed outright. A saved run serves reuse |
| Serving stale data when a source is down | It hides an outage |
| Optional datasets | Deciding without a declared dataset is how a restricted list gets skipped. Additive later, given a real case |
| Keeping the first or last of a duplicated key | Which row wins becomes an accident of order |
| Parallel waves, or rounds that re-decide | The engines this replaces decide strictly one at a time and never re-decide |
| Params that reach a load | A sweep could fail on the variant that differs. A model-declared request field can be added later |
| Decimals and nested columns | Floats stay; adapters flatten |

## Not yet settled

- **Same-moment reads.** A batch's `per` datasets from one source share a read-only transaction, as now. Whether
  datasets wired by needs can share one is open, and waits for a model that needs it.
- **Worker memory.** Each worker holds a full copy of the data. It is internal, and can change without touching the
  contract.
- **Confirmation.** Jacob has agreed the scope, the graph, results as typed tables, deciding in turn, the shape of
  outputs, and removing the cache. These were proposed and not objected to, but not explicitly confirmed: the shared
  file of source definitions, retries per source, a failed dataset always failing the run, dropping every row of a
  duplicated key, the starter repo, and keeping params out of loading.

## Getting there

Each step leaves the checks passing.

1. Cut finance out of the core's imports. `Datasets` declares no datasets; the run loop neither rounds nor reviews;
   `acceptance`, `cvxpy`, `datasets`, `orders`, the finance field types and the default test rows move into the
   example. An import contract keeps the core from importing the example.
2. Results: `Results` with typed tables, metrics and reasons; drop `check`; rework the snapshot's tables, the run's
   summary, `sweep`, `regress` and `trial` to be generic.
3. Rename `prepare_market` to `prepare_shared`, and replace `reserve` with `earlier`.
4. Remove the cache, `trellis warm` and their settings.
5. Sources: names, the shared definitions file with environments, adapters that return Arrow, retries, the load
   deadline, and typed failures with exit codes.
6. Dataset rules: `per`, `on_invalid`, `max_invalid`, `allow_empty`, ignored extra columns, duplicate handling, full
   failure reports, `datetime`, and `check` with the as-of date.
7. The loading graph: `needs`, `given`, column references, unions and `compute`; batching; the checks before a run;
   `describe`.
8. `trellis.load` and `trellis.decide`; inputs saved after loading; data layers and patches; the load record.
9. Outputs and destinations, rendering into the snapshot, `trellis publish`, and delivery status.
10. The neutral skeleton and `--template`; move the example and the finance guides and skills to the starter repo.
11. Rewrite the docs for quants, `AGENTS.md` and the contract block, and fold this page into `design.md`.
