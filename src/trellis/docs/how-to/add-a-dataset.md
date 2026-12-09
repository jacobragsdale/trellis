# How to add a dataset

Give a model another table to read, such as each item's category from Oracle or a per-portfolio list of restrictions
from SQL Server. A dataset is one module in the model's `datasets/` folder, with its row model, source, query and key,
and the model reads it as a typed attribute of its `Data`.

Prerequisites:

- A model repo, with the model's tests passing.
- The query, and, for a run on live data, read access to the source and its `TRELLIS_*` settings in `.env` (see
  [how to run on live data](run-on-live-data.md)). The fixture lets you develop without them.

To add a dataset:

1. Decide whose it is. A dataset one model reads goes in that model's `datasets/`. One that two models of the repo read
   goes in `models/shared/datasets/` (see [how to share code between models](share-code-between-models.md)), and one
   that two repos read belongs in a library both depend on.
2. Copy the module nearest to it in `datasets/`, such as `scores.py` for a table every portfolio shares or
   `positions.py` for one read per portfolio, to a module named for the dataset, such as `datasets/categories.py`.
   Write its row model: field names are the column names the query returns. Document each field with a docstring under
   it, and put every rule in the annotation: rows are validated a column at a time, so a row model with a
   `@field_validator` is refused.

   ```python
   """Each item's category, from Oracle: one table that every portfolio shares."""

   from pathlib import Path
   from typing import Literal

   from trellis import Dataset, Row
   from trellis.schema import Id

   SQL = Path(__file__).parent / "sql"


   class Category(Row):
       item_id: Id
       category: Literal["core", "satellite", "cash"]
       """The bucket the item belongs to."""


   CATEGORIES = Dataset("categories", Category, source="oracle", query=SQL / "categories.sql", key=("item_id",))
   ```

   A field is a `float`, `int`, `str`, `bool`, `date`, `datetime` or `Literal[...]`, or any of them `| None` where a
   value may be missing. Use plain `datetime` for a moment: `trellis` refuses one without a timezone, so pydantic's
   `AwareDatetime` is not needed, and is refused, with any other type a frame cannot hold, when the `Dataset` is
   defined. Every number is a float or an int: a driver's `Decimal` becomes a float as rows are validated.
   `trellis.schema.Id` is a non-empty string of at most 64 characters.
3. Declare where it comes from in the `Dataset`. `source` names a source the environments file defines, such as
   `"warehouse"`, or `"file"`, which always exists (see [how to run on live data](run-on-live-data.md)). The source's
   kind decides what `query` is: a SQL file's path for `oracle` and `mssql`; the API's path, such as `"/v1/categories"`,
   for `http`; and a file's path or URL for `file`, in which `{as_of_date}` is replaced by the as-of date, as in
   `"//share/categories/{as_of_date}.parquet"`. The `key` columns must be unique and never null. Then decide its
   rules:

   - `per="portfolio_id"` for a dataset read per portfolio, by the column that holds each row's portfolio id.
   - `on_invalid="drop"` leaves out a row that fails validation, and saves it in the run's `dropped/`, up to
     `max_invalid` of the rows, 1% unless you say; the default, `"fail"`, fails the load. Keep `"fail"` for a table of
     restrictions, where a dropped row is worse than a failed run.
   - `empty=` says what no rows means: `"allow"` where it is acceptable; `"not_ready"`, the default for a dataset
     read whole, fails the run as not ready, exit 3, as when a feed has not landed; and `"error"` fails it as invalid
     data, exit 5, for a table that is never empty once it has landed. A dataset with `per` allows no rows unless it
     says otherwise. `allow_empty=True`, the spelling before 0.5, still works, as `empty="allow"`.
   - `check=` takes a function of the frame and the as-of date, for rules across rows, such as weights that must sum to
     1, which raises `ValueError`, or a staleness rule, which raises `trellis.NotReady`.
4. Write a database's SQL in `datasets/sql/`, as `categories.sql`, aliasing each column to its field name. Every query
   takes the as-of date, its needs (see [how to wire a need](wire-a-need.md)), and, for a dataset read per portfolio,
   the batch's portfolio ids, bound as one JSON array, as every list is for the SQL kinds:

   | Source | Date | Portfolio ids |
   |---|---|---|
   | Oracle | `:as_of_date` | `IN (SELECT id FROM JSON_TABLE(:portfolios, '$[*]' COLUMNS (id VARCHAR2(64) PATH '$')))` |
   | SQL Server | `%(as_of_date)s` | `IN (SELECT id FROM OPENJSON(%(portfolios)s) WITH (id VARCHAR(64) '$'))` |

   ```sql
   -- Oracle. Each item's category on the as-of date.
   SELECT c.item_id,
          c.category
   FROM   contoso.item_categories c
   WHERE  c.valid_from <= :as_of_date
     AND  (c.valid_to IS NULL OR c.valid_to > :as_of_date)
   ```

   A dataset declared with `per="portfolio_id"` is read per portfolio: in batches of portfolio ids, and sliced to each
   portfolio, by that column, before its hooks see it. Its key includes the column. Oracle refuses a bind its SQL does not use, so
   an Oracle query must use `:as_of_date`, and a per-portfolio one `:portfolios` too. Never let a param change the
   query: select rows after loading instead, so a sweep can run every variant from one snapshot.
5. Add it to `Data` in `model.py`, importing it beside the others:

   ```python
   from models.income.datasets.categories import CATEGORIES


   class Data(trellis.Datasets):
       portfolios = PORTFOLIOS
       positions = POSITIONS
       scores = SCORES.given(item_ids=positions["item_id"])
       categories = CATEGORIES
   ```

6. Add a CSV file of a few rows to the model's fixture, `tests/fixture/categories.csv`, named as the dataset, with a
   header row of the field names; an empty cell is null:

   ```text
   item_id,category
   A,core
   B,satellite
   ```

   Until it exists, the contract test fails with `has no file for ['categories']`.
7. Read it in a hook. What every portfolio shares goes in `prepare_shared`, joined once:

   ```python
   def prepare_shared(data: Data, params: Params) -> Shared:
       scored = data.scores.merge(data.categories, on="item_id", how="left", validate="one_to_one")
       return Shared(scores=scored.set_index("item_id")["score"], categories=scored.set_index("item_id")["category"])
   ```

   `prepare_portfolio` reads a dataset from the portfolio's slice of the data instead: whole for a dataset read whole,
   and the portfolio's own rows for one read per portfolio, as the skeleton reads `data.positions`. Pass `validate=` to
   every merge, so a duplicated key fails instead of multiplying rows.
8. Test what reads it on a few rows, built with `trellis.testing.frame` and `trellis.testing.data`, as
   `tests/builders.py` does.

To confirm it worked, run `uv run pytest`: the contract test loads the new file through the row model and decides every
portfolio of the fixture with it. `uv run trellis describe MODEL` then lists `categories` under `datasets`, with its
source and columns. A snapshot saved before the dataset existed has no file for it, so it cannot be replayed with the
new code.

A dataset declared as `portfolios` is special: its query takes only the as-of date, it lists the portfolios the model
manages, one row each, and a run given no portfolios decides every one it lists. The skeleton's
`datasets/portfolios.py` is one. Each portfolio's hooks see only its own row, so a hook reads a column of it, such as
the portfolio's budget, from `data.portfolios`.

To try a dataset that no system holds yet, or a what-if, give `run` a folder with `data=`: each dataset that has a file
there, such as `categories.csv`, is read from it, and the others from their sources. For every field of `Dataset`, see
the [reference](../reference.md).

## Add a column to a dataset

To read another column of a dataset the model already has, add the column to its query and to its file in
`tests/fixture/`, add a field to its row model, and give the field a default, such as `| None = None` for a value that
may be missing:

```python
    region: str | None = None
    """Where the item is from, where the source says."""
```

The default is what keeps the runs you saved readable: a replay or a sweep of a snapshot saved before the column
existed reads it as the default in every row, and a column you remove from a row model is ignored in older snapshots.
A field with no default makes those snapshots fail to open, naming the dataset and the column:

```text
ValueError: categories: the saved frame has no region column, and Category.region has no default: give the field a default, or run the date again
```

A load from a source is stricter: the query, or the file, must return every field's column, default or not.
