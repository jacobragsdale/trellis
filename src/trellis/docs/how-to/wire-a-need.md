# How to wire a need

Make a dataset's query take values from datasets loaded before it, such as the ids of the items the portfolios hold,
so it reads only the rows the run needs. Declare what the query needs on the dataset, and say where each value comes
from on the model's `Data`.

Prerequisites:

- A model repo, with the model's tests passing, and the dataset to wire (see [how to add a dataset](add-a-dataset.md)).

To wire a need:

1. Declare the need on the dataset, by name and type: `str`, `int`, `float`, `date`, `datetime`, or `list[...]` of one.
   The skeleton's `datasets/scores.py` reads only the scores of the items held:

   ```python
   SCORES = Dataset("scores", Score, source="warehouse", query=SQL / "scores.sql", key=("item_id",), needs={"item_ids": list[str]})
   ```

   A list need is sent in batches of the source's `batch_size`, 1 for an API that takes one id per call; set
   `batch_size=` on the dataset to override it. A dataset with two list needs, and no `per`, names the one sent in
   batches with `batch_on=`. A source of the `file` kind is the exception: a file holds every row whatever a call
   asks, so it is read in one call, never in batches, and a need fills `{NAME}` in its path, if the path has one, and
   filters nothing.
2. Bind it in the query, by its name. For the SQL kinds a list is one JSON array:

   ```sql
   WHERE s.item_id IN (SELECT id FROM OPENJSON(%(item_ids)s) WITH (id VARCHAR(64) '$'))
   ```

   On Oracle, `IN (SELECT id FROM JSON_TABLE(:item_ids, '$[*]' COLUMNS (id VARCHAR2(64) PATH '$')))`. An adapter
   class receives the list as a Python tuple (see the [reference](../reference.md)).
3. Fill it on the model's `Data`, in `model.py`, from a dataset declared above it:

   ```python
   class Data(trellis.Datasets):
       portfolios = PORTFOLIOS
       positions = POSITIONS
       scores = SCORES.given(item_ids=positions["item_id"])
   ```

   A need is filled in one of three ways:

   - A column, `positions["item_id"]`: its distinct values, nulls dropped, first seen first.
   - A union, `positions["item_id"] | watchlist["item_id"]`: the distinct values across them.
   - A function, `trellis.compute(fn, positions, scores)`: what `fn` returns from those datasets' frames, as a list
     or one value. Put `trellis.AS_OF` among the inputs to receive the as-of date there. Write `fn` in the model's
     code, as a pure function of frames, and test it like any other.

4. Add a row for each value to the fixture, in the dataset's file: a run on the fixture reads the whole file, whatever
   the need's values, as a `file` source does.

To confirm it worked, run `uv run pytest`: the `Data` class refuses, when it is defined, a need left unfilled, a fill
from a dataset it does not read or a column that does not exist, a column of the wrong type, and a cycle, each naming
the dataset and what to write; and the contract test `test_its_queries_bind_what_its_datasets_take` fails a SQL file
that does not bind the need. `uv run trellis describe MODEL` then shows the dataset's `needs`, what fills them under
`filled_by`, and `load_order`, the order the datasets load in.

At run time, `trellis` starts the dataset as soon as the datasets its needs read have loaded, and loads datasets that
need nothing of each other at once. An empty list makes no call: the dataset's frame is empty, and the run goes on.
