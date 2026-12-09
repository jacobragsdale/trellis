# How to run a model on mock data

Run a model on data you make, with no database: a folder of files, one per dataset, such as the model's fixture, or a
folder that replaces only some datasets and leaves the rest to their sources. Each dataset is read from the first
folder or saved run you give that has it, and otherwise from its source.

Prerequisites:

- A model repo, with the model's tests passing.
- For a folder that replaces only some datasets, the settings for the rest (see
  [how to run on live data](run-on-live-data.md)).

To run on mock data:

1. Make a folder of files, one per dataset, each named as the dataset, `NAME.csv` or `NAME.parquet`, with a header row
   of the row model's field names. A CSV's values are text until the row model types them, and an empty cell is null.
   The model's `tests/fixture/` is such a folder. Add `fixture.json`, `{"as_of_date": "2026-10-16"}`, to give the
   folder a date.
2. In `main.py`, give the folder as `data`, relative to the model's folder:

   ```python
       results = run(model, params="params/default.json", data="mock")
   ```

   `data` takes a list too, such as `data=["mock", "tests/fixture"]`: each dataset is read from the first entry that
   has it. An entry may also be a saved run, by its path, its id, `"latest"`, the model's newest run that decided, or
   `"prev"`, the one before it.
3. Run the file. A dataset no entry has is read from its source, so a folder of one file is a what-if on that dataset
   alone. The run's date is the first entry's, `fixture.json`'s or the saved run's, unless you give `as_of`.

From the command line, `--data` may repeat:

```sh
uv run --env-file .env trellis run income --data mock --data latest
```

`--params` defaults to the model's `params/default.json`. A run given data is a what-if, never `latest`, `prev` or
replayed by `regress`; one on a saved run's data also delivers nothing. To run on the fixture alone, with no settings at all, `uv run trellis run income --fixture`.

A folder answers a dataset whole: a dataset read per portfolio is cut to the run's portfolios, and a dataset's needs
are not computed, since its file is what it holds. A dataset read from its source after it works out its needs from
the frames the entries gave. To confirm where each dataset came from, open the run's `run.json`: each dataset's
`layer` is `folder:PATH`, `run:RUN_ID` or `source`.

## Serve a SQL dataset from files in an environment

A dataset has one source and one query, so an environment cannot point a SQL dataset at a file. To run a whole
environment, such as a laptop's `dev`, on files for its SQL datasets, give the environment data folders in the
environments file:

```toml
[environments.dev]
data = ["mock/warehouse"]
```

Each folder is laid out as a `--data` folder is, a file per dataset, and answers a dataset after the layers a run is
given and before its source, so `dev` needs no warehouse defined at all. A relative path is the environments file's
folder's. Each dataset a folder answered is recorded in `run.json` with `layer` `folder:PATH`.

To load the data without deciding, as a check of a mock folder, call `trellis.load(model, data="mock")`, which returns
the model's `Data`, and `trellis.decide(model, data)` to decide it in memory. To change a few rows of real data
rather than make a whole file, write a patch instead (see [how to write a patch](write-a-patch.md)).
