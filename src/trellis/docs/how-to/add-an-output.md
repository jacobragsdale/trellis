# How to add an output

Send what a model's runs decide somewhere: a table of orders to a staging database, a workbook to a share, a message to
a desk. An output is a function of the run, which returns a value; the model names where it goes, and the environment
says what and where that is.

Prerequisites:

- A model repo, with the model's tests passing.
- For delivery, a destination in the environments file: its kind, `mssql-table`, `file`, `http` or an import path, and
  its fields (see the [reference](../reference.md#destinations)).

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

   `run.tables` holds the accepted portfolios' rows; `run.all` holds every decided portfolio's, for an output that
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
       orders = Output(outputs.orders, to="order_staging")
       desk_note = Output(outputs.desk_note, to="desk_mail")
   ```

3. Define the destination in the environments file, in each environment that delivers it:

   ```toml
   [environments.prod.destinations.order_staging]
   kind = "mssql-table"
   server = "sql.contoso.com"
   database = "orders"
   user = "orders_writer"
   password = "${ORDERS_WRITE_PWD}"
   table = "staging.orders"
   ```

   An environment that leaves a destination out skips the output: on a laptop, `dev` may define none.

To confirm it worked, run the model from `main.py`, on its fixture: the run renders every output into its snapshot's
`outputs/`, such as `outputs/orders.parquet`, and delivers none; `results.outputs` holds each one's state, and
`outputs/status.json` the same. `trellis run` renders them, then delivers each whose destination the environment
defines, and exits 6 if one fails to render or deliver.

To deliver a saved run's outputs, or to try again after a destination was down:

```sh
uv run --env-file .env.prod trellis publish RUN_ID
```

`publish` delivers what has not been delivered, the outputs that are `rendered` or `failed`, and never sends one twice;
`--again NAME` sends one again on purpose, and `--only NAME` delivers that one alone. A name the run has no output for
is wrong usage, exit 2. Each output's line says what this command did, such as `output book: delivered now`, or what an
earlier one did, as `output orders: delivered before, at 2026-10-16T20:08:09+00:00: not sent again`.

A run with patches, a what-if, renders its outputs and `trellis run` delivers none of them: publish it to send them on
purpose. A `file` destination writes a message's attachments to a folder beside its file, named as the file without
its suffix, such as `desk_note-RUN_ID/reasons.csv` beside `desk_note-RUN_ID.json`, so no two runs' attachments
overwrite each other. Review, compliance and submission
happen downstream: an output only delivers what the run decided.
