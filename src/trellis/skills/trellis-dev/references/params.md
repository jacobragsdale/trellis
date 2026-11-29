# Params

A run's settings: fields of `Params` in `model.py`, with their values in `params/default.json` and variants beside it.
`Params` is strict: an unknown key, or a number written as a string, fails before anything loads.

## Add one

1. Add a field, with a type, a default, its rules in the annotation, and a docstring under it, which `trellis
   describe` prints:

   ```python
   class Params(trellis.Params):
       min_budget: Annotated[float, Field(ge=0)] = 0.0
       """The least budget worth splitting: a portfolio with less is rejected."""
   ```

   Group related fields in a nested `trellis.Params` subclass, and give a field that varies by portfolio a dataset
   instead, or a mapping keyed by portfolio.
2. Read it in a hook: `params.min_budget`.
3. Add it to `params/default.json`. The default params must accept every portfolio of the fixture, or the contract
   tests fail.

## Rules to keep

- A field always has a default. A replay takes the params a run saved, and a saved run without the new field reads
  its default: one with no default stops every older run from replaying.
- A param never changes what is loaded, so a sweep can run every variant from one snapshot. A choice that depends on
  params, such as a rating threshold, loads a superset, every row any value could need, and selects rows by the param
  after loading, in `prepare_shared` or `prepare_portfolio`. A threshold that decides what a `trellis.compute` fill
  asks for is a constant of the model's code, not a param.
- A variant is a whole params file beside `default.json`, such as `params/strict.json`.

## Check

`uv run pytest` validates `default.json`. To compare values on a saved run without touching live data,
`sweep(model, RUN_ID, params=["params/default.json", "params/strict.json"])` or `sweep(model, RUN_ID,
grid={"min_budget": [0, 600]})` returns a row per variant and portfolio. A grid names a field of a nested group by its
path, `grid={"limits.cap": [0.05, 0.1]}`, and every field it leaves out keeps the saved run's value. More: `uv run trellis docs
how-to/compare-params-with-a-sweep`.
