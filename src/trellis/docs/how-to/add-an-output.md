# How to add an output

Send what a model's runs solve somewhere: a table of orders to a staging database, a workbook to a share, a message to
a desk. An output is a function of the run, which returns a value; the model names where it goes, and the environment
says what and where that is.

Prerequisites:

- A model repo, with the model's tests passing.
- For delivery, a destination in the environments file: its kind, `mssql`, `oracle`, `parquet-table`, `file`, `http`,
  `noop` or an import path, and its fields (see the [reference](../reference.md#destinations)).

To add an output:

1. Write a function of the run in the model's `outputs.py`. It returns a frame, a `trellis.Excel` of a frame per sheet,
   a `trellis.Message` with a subject, a body and attachments, or JSON as a dict or a list:

   ```python
   def orders(run: trellis.Run) -> pd.DataFrame:
       """Every accepted portfolio's targets, as the staging table's rows."""
       return run.tables.targets.assign(run_id=run.run_id)


   def desk_note(run: trellis.Run) -> trellis.Message:
       rejected = run.status[run.status["status"] == "rejected"]
       return trellis.Message(subject=f"{len(rejected)} portfolios rejected", body=run.summary(), attachments={"reasons.csv": run.reasons})
   ```

   `run.tables` holds the accepted portfolios' rows; `run.all` holds every solved portfolio's, for an output that
   reports on the rejected ones. Keep it a pure function of the run: it reads nothing else. To read a dataset as the
   run loaded it, type the run with the model's `Data`, as `trellis.Run[Data]`, so `run.data.prices` is typed. Since
   `model.py` imports `outputs.py`, import `Data` for the type checker alone:

   ```python
   from typing import TYPE_CHECKING

   if TYPE_CHECKING:
       from models.income.model import Data


   def prices(run: trellis.Run[Data]) -> pd.DataFrame:
       return run.data.prices
   ```
2. Declare it on `Outputs` in `model.py`, with the name of its destination:

   ```python
   class Outputs(trellis.Outputs):
       targets = Output(outputs.targets, to="targets_file")
       orders = Output(outputs.orders, to="order_staging", reviewed=True)
       desk_note = Output(outputs.desk_note, to="desk_mail", when="always")
   ```

   An output is delivered only from a run that accepted a portfolio, unless it says `when="always"`, as a note about
   rejected portfolios should, since a run that rejects every one is when the desk most needs it. Pass `reviewed=True`
   for an output (such as OMS orders) that requires human blotter approval before delivery: `trellis run --publish`
   skips it and excludes its destination from preflight and `trellis manifest`, and `trellis publish` delivers it only
   from an assembled blotter snapshot (`trellis.publish.assemble_blotter`).

3. Define the destination in the environments file, in each environment that delivers it:

   ```toml
   [environments.prod.destinations.order_staging]
   kind = "mssql"
   server = "sql.contoso.com"
   database = "orders"
   user = "orders_writer"
   password = "${ORDERS_WRITE_PWD}"
   table = "staging.orders"
   mode = "replace_as_of"
   ```

   `mode = "replace_as_of"` deletes the date's rows before it writes them, so a run delivered again replaces what it
   sent, and the orchestrator may retry it; `"replace_batch"` replaces by batch id (`run_id`); `"replace_portfolios"`
   replaces rows for the run's date and every accepted portfolio (including portfolios that re-solved with 0 rows);
   `"append"`, the default, inserts. When `--publish` is passed, every environment that is set must define every
   non-`reviewed` output's destination, or `trellis run --publish` fails before it loads anything: an environment that
   should not deliver an output defines it as `kind = "noop"`, as QA does, and `dev` may write to a `parquet-table`,
   a folder of Parquet files standing in for the table. Check an environment with `trellis doctor MODEL`.

To confirm it worked, run the model from `main.py`, on its fixture: the run renders every output into its snapshot's
`outputs/`, such as `outputs/orders.parquet`, and delivers none; `results.outputs` holds each one's state, and
`outputs/status.json` the same. On the command line, `trellis run MODEL` is **dry-run by default** (renders outputs and
delivers nothing); pass `--publish` (`trellis run MODEL --publish`) to deliver non-`reviewed` outputs, exiting 6 if one
fails to render or deliver. `--publish` cannot be combined with `--fixture`, `--data`, or `--patches`. `trellis show
RUN_ID` prints each output's state and destination.

To deliver a saved run's outputs, or to try again after a destination was down:

```sh
uv run trellis --env-file .env.prod publish RUN_ID
```

`publish` delivers what has not been delivered, the outputs that are `rendered` or `failed`, and never sends one twice,
nor one left `delivering`: a process died while sending it, or its delivery raised part way to a destination that
sending it again is not safe for, an appending table, an `http` endpoint that is not `idempotent`, or an adapter. It
may have arrived: check the destination, then send it with `--again` if it did not. Both commands say which is which
on stderr. `--again NAME` sends one again on purpose, and `--only NAME` delivers that one alone. A name the run has no output for
is wrong usage, exit 2. Each output's line says what this command did, such as `output book: delivered now`, or what an
earlier one did, as `output orders: delivered before, at 2026-10-16T20:08:09+00:00: not sent again`.

A run with patches, a what-if, renders its outputs and refuses `--publish`: publish it explicitly with `trellis publish`
to send non-`reviewed` outputs on purpose. A `file` destination writes a message's attachments to a folder beside its file, named as the file without
its suffix, such as `desk_note-RUN_ID/reasons.csv` beside `desk_note-RUN_ID.json`, so no two runs' attachments
overwrite each other. Review, compliance and submission
happen downstream: an output only delivers the results the run saved.
