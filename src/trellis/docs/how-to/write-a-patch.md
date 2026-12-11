# How to write a patch

Change a few rows of a run's data by key, such as adding cash to one portfolio of yesterday's run, to see what the model
would decide. A patch is a folder of small files, laid over the data as each dataset lands, so a dataset that needs the
patched one loads what the patch says.

Prerequisites:

- A model repo, and the data to patch: a saved run, the fixture, or the sources.

To write a patch:

1. Make a folder, such as `models/income/whatif/`.
2. To change or add rows, write `NAME.csv` or `NAME.parquet`, named as the dataset, with the key's columns and the
   columns to set. A row whose key matches takes the file's columns and keeps its others; a new key is appended, with
   nulls where the file has no column. To give portfolio P2 a budget of 900:

   ```text
   portfolio_id,budget
   P2,900
   ```

   as `whatif/portfolios.csv`.
3. To delete rows, write `NAME.delete.csv` with the key's columns of the rows to delete:

   ```text
   portfolio_id,item_id
   P1,D
   ```

   as `whatif/positions.delete.csv`.
4. Run with the patch, over yesterday's run, in `main.py`:

   ```python
       results = run(model, params="params/default.json", data="latest", patches="whatif")
   ```

   or from the command line, `trellis run income --data latest --patches models/income/whatif`. `patches` takes a list of folders too, applied in order. To patch one saved run exactly as
   it was, `trellis replay RUN_ID --patches models/income/whatif` reads only its snapshot.

A run with patches is a what-if, never a real run. `trellis run` is dry-run by default and refuses `--publish` with
`--patches`: use `trellis publish RUN_ID` if you mean to deliver non-`reviewed` outputs on purpose. Nor is it ever
`latest` or `prev`, as a `--data` entry or a run id, nor replayed by `trellis regress`, so the next what-if builds on
real data, not on this one. The same holds for any run given data, `--fixture` or a `--data` entry, and for blotters:
`trellis runs` lists each run's `kind`, `run`, `what-if`, `replay` or `blotter`.

A patched frame is validated again, always as if the dataset said `on_invalid="fail"`: a value of the wrong type, or a
key two rows now share, fails the load, naming the row. A file that names no dataset the model reads is refused, so a
misspelled file cannot patch nothing. The run's `run.json` lists each patch that applied under `patches`, with the
rows it changed and deleted. `trellis diff latest RUN_ID --model income` compares the what-if's results with the real
run's, table by table.

A patch changes what a dependent dataset loads: patch the positions to hold an item, and the scores the model needs are
read for that item too. To replace a whole dataset rather than a few rows, give a folder with its file as `data`
instead (see [how to run on mock data](run-on-mock-data.md)).
