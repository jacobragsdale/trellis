# How to share code between models

Use one copy of the code two or more of a repo's models need, such as a dataset or a function their hooks call. It
goes in `models/shared/`, which is laid out like a model's folder, without `model.py`, `main.py` or `params/`, and the
models import from it.

Prerequisites:

- A repo with two models. `uv run trellis new model NAME` adds the second, copied from trellis's skeleton, with its
  entry point and its row in the README, and creates `models/shared/` with a README.

Move code there when a second model needs it, not before: a repo with one model keeps everything in the model's
folder. When a second repo needs the same code, it belongs in a library both depend on.

To share a dataset:

1. Move its module and its SQL from the model's `datasets/` to `models/shared/datasets/`, with `git mv`, and add an
   empty `__init__.py` there:

   ```sh
   mkdir -p models/shared/datasets/sql
   touch models/shared/datasets/__init__.py
   git mv models/income/datasets/scores.py models/shared/datasets/scores.py
   git mv models/income/datasets/sql/scores.sql models/shared/datasets/sql/scores.sql
   ```

   Delete the other model's copy, if it has one. The module finds its SQL beside it, as
   `SQL = Path(__file__).parent / "sql"`, so it needs no change.
2. Import it from there in each model's `model.py`, and in their tests:

   ```python
   from models.shared.datasets.scores import SCORES
   ```

3. Keep the dataset's file in each model's fixture, `tests/fixture/scores.csv`: each model's contract test loads every
   dataset it reads from its own fixture.

To share a function:

1. Write it in a module of `models/shared/`, such as `models/shared/allocate.py`, with an empty `__init__.py`, as a
   function of frames and values, not of a model's own classes: each model has its own `Portfolio`, and shared code
   imports no model.

   ```python
   """Splitting a budget across items in proportion to their scores, as every model of the repo does."""

   import pandas as pd


   def by_score(budget: float, scores: pd.Series) -> pd.Series:
       """Each item's part of `budget`, in proportion to its score, by item id."""
       return budget * scores / scores.sum()
   ```

2. Call it from each model's hook, which keeps its signature:

   ```python
   from models.shared import allocate


   def solve(portfolio: Portfolio, inputs: RunInputs, params: Params) -> Results:
       chosen = portfolio.candidates.nlargest(params.top, "score").set_index("item_id")["score"]
       amounts = allocate.by_score(portfolio.budget, chosen)
       return Results(targets=amounts.rename("amount").reset_index())
   ```

3. Test the shared function where it lives, in `models/shared/tests/`, or through each model's tests, which still pass
   the same rows through it.

A model never imports another model: what two share goes in `models/shared/`, so either can change or be deleted on its
own.

To confirm it worked, run `uv run pytest`: both models' contract tests solve their fixtures, and their import checks
follow the models' imports into `models/shared/`, so shared code that reaches I/O fails both:

```text
models.income.model -> models.shared.allocate -> httpx
```

Then run `uv run ruff check .` and `uv run ty check`, which find an import still pointing at the old place.
