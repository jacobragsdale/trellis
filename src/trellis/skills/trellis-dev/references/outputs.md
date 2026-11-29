# Outputs

An output is a function of the saved run, in the model's `outputs.py`, and the name of a destination the environment
defines. Every run renders every output into its snapshot's `outputs/`; `trellis run` delivers it, unless the run has
patches, a what-if, and a run from Python never does.

## Add one

1. Write the function. It returns a frame, a `trellis.Excel({"sheet": frame})`, a
   `trellis.Message(subject, body, attachments={"file.csv": frame})`, or JSON as a dict or a list:

   ```python
   def orders(run: trellis.Run) -> pd.DataFrame:
       """Every accepted portfolio's targets, as the staging table's rows."""
       return run.tables.targets.assign(run_id=run.run_id)
   ```

   `run.tables` holds the accepted portfolios' rows, `run.all` every decided one's, and `run.status`, `run.reasons`
   and `run.metrics` the rest. It reads nothing else. To read a dataset as loaded, annotate the run
   `trellis.Run[Data]`, importing `Data` from the model's `model.py` under `if TYPE_CHECKING:`, since `model.py`
   imports `outputs.py`; then `run.data.prices` is typed.
2. Declare it on `Outputs` in `model.py`, naming its destination:

   ```python
   class Outputs(trellis.Outputs):
       orders = Output(outputs.orders, to="order_staging")
   ```

3. Define the destination in the environments file, in each environment that delivers it:

   ```toml
   [environments.prod.destinations.order_staging]
   kind = "mssql-table"
   connection_string = "${ORDERS_CONNECTION_STRING}"
   table = "staging.orders"
   ```

   Kinds: `mssql-table` (a frame, appended), `file` (`path`, which may hold `{run_id}`, `{as_of_date}` and `{name}`;
   a message's attachments go in a folder beside it, named as its file without the suffix),
   `http` (JSON posted to `url`), or an import path, `package.module:name`, kept out of `model.py`'s imports. An
   environment without the destination skips the output.

## Check

Run on the fixture from Python: `results.outputs` holds each output's state, and the snapshot's `outputs/` its file.
`trellis run` exits 6 when an output fails to render or deliver; `uv run trellis publish RUN_ID` delivers what has not
been, and never sends one twice unless told `--again NAME`; its lines say `delivered now` or `delivered before, at
TIME: not sent again`. Note the output in the model's `README.md`. More:
`uv run trellis docs how-to/add-an-output`.
