# Datasets

One module per dataset this model reads: its row model, a pydantic model whose fields are the columns, and its
`Dataset`, which says where it comes from. A database's query is a file in `sql/`. Every query takes only the as-of
date, `%(as_of_date)s`; a dataset read per portfolio, declared with `per="portfolio_id"`, also takes the batch's ids,
`%(portfolios)s`; and a dataset with `needs` takes their values, which `Data` in `model.py` fills from other datasets,
as `scores` takes `%(item_ids)s`, the ids of the items the positions hold:
`scores = SCORES.given(item_ids=positions["item_id"])`.

To add one:

1. Copy the module nearest to it, such as `positions.py`, and its SQL, and change the row model, the query and the key.
2. Add it to `Data` in `model.py`: `limits = LIMITS`.
3. Add a CSV of a few rows to `tests/fixture/`, named as the dataset, with a header row of its fields.
4. Read it in a hook: `data.limits`.

`uv run trellis docs how-to/add-a-dataset` says more.
