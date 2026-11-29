# Datasets

A dataset is one module in the model's `datasets/`: its row model, and a `Dataset` that says where the rows come from
and the rules they must meet. `Data` in `model.py` lists every dataset the model reads; none is inherited.

## Add one

1. Copy the module nearest to it: `datasets/scores.py` for a table every portfolio shares, `datasets/positions.py` for
   one read per portfolio. Name the module, the row model and the dataset for what it holds.
2. Write the row model. Field names are the query's column names; a field is `str`, `int`, `float`, `bool`, `date`,
   plain `datetime` (trellis requires its timezone; pydantic's `AwareDatetime` is refused), `Literal[...]`, or one of
   them `| None`. Put every rule in the annotation, such as
   `Annotated[float, Field(gt=0)]`; a `@field_validator` is refused. Document each field with a docstring under it.
3. Declare the `Dataset`:

   ```python
   CATEGORIES = Dataset("categories", Category, source="warehouse", query=SQL / "categories.sql", key=("item_id",))
   ```

   - `source` names a source the environments file defines, or `"file"`. A source of the `file` kind reads its whole
     file in one call: a need fills `{NAME}` in its path and filters nothing.
   - `key`: the columns no two rows share; none may be null.
   - `per="portfolio_id"` for a dataset read per portfolio: read in batches of portfolios, and sliced to each one.
   - `on_invalid="drop"` leaves out a row that fails validation, saving it in the run's `dropped/`, up to
     `max_invalid` of the rows; the default, `"fail"`, fails the load. Keep `"fail"` for restrictions.
   - `allow_empty=True` where no rows is acceptable; otherwise an empty dataset read whole fails as not ready.
   - `check=fn`, `fn(frame, as_of_date)`, for rules across rows: raise `ValueError` for bad data, or
     `trellis.NotReady` for data that has not landed.
4. Write its SQL in `datasets/sql/`, aliasing each column to its field. It binds `%(as_of_date)s` (SQL Server) or
   `:as_of_date` (Oracle), `portfolios` for a dataset with `per`, and each need by name; for the SQL kinds a list is
   one JSON array (an adapter class gets a tuple):
   `IN (SELECT id FROM OPENJSON(%(item_ids)s) WITH (id VARCHAR(64) '$'))`.
5. Add it to `Data`, and a CSV of a few rows to `tests/fixture/`, named as the dataset, with a header of its fields.

## Take values from other datasets

Declare what the query needs, `needs={"item_ids": list[str]}`, and fill it on `Data` from a dataset above it:

```python
class Data(trellis.Datasets):
    positions = POSITIONS
    scores = SCORES.given(item_ids=positions["item_id"])
    prices = PRICES.given(item_ids=positions["item_id"] | watchlist["item_id"])
    ratings = RATINGS.given(issuers=trellis.compute(issuers_of, positions, scores))
```

A column gives its distinct values, a union the distinct values of all of them, and `trellis.compute(fn, *inputs)`
what `fn` returns from those frames, and the as-of date where `trellis.AS_OF` is an input. A list need is sent in
batches of the source's `batch_size`; a dataset with two list needs names the batched one with `batch_on=`.

## Rules to keep

- A query takes only the as-of date, its needs and the batch's portfolio ids, never a param: load a superset and
  select rows by the param after loading instead.
- A source the firm has no kind for is an adapter class, in `models/adapters/`, with its tests in
  `models/adapters/tests/`, named in the environments file as `models.adapters.MODULE:ClassName`.
- A dev environment serves SQL datasets from files with `data = ["mock/warehouse"]` in its section of the
  environments file.
- A field added to a row model gets a default, so runs saved before it still replay.
- Pass `validate=` to every merge of datasets, so a duplicated key fails instead of multiplying rows.

## Check

`uv run pytest`: the `Data` class refuses an unfilled need, a missing column and a cycle when it is defined, and the
contract tests load the fixture, decide every portfolio, and check each SQL file binds what its dataset takes.
`uv run trellis describe MODEL` shows the dataset, its needs and the load order. More: `uv run trellis docs
how-to/add-a-dataset` and `uv run trellis docs how-to/wire-a-need`.
