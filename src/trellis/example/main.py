"""Decide portfolios with this model: press Run, or Debug to stop at a breakpoint in a hook. The run prints a row per
portfolio and saves its snapshot in the repo's `snapshots/`; `results` holds its status, reasons, metrics and result
tables. Paths are this folder's.

As generated, it runs on the fixture, `data="tests/fixture"`, with no database. To run on live data, drop `data` and
name the settings file, at the repo's root, that says where each dataset comes from: `.env`, `.env.qa` or `.env.prod`
(copy `.env.example` to start one):

    results = run(model, params="params/default.json", env_file=".env")

To decide a portfolio of a saved run again with the code you have now, as when it was rejected, run it on that run's
data, which delivers nothing:

    run(model, data="0193f2...", portfolios=["P1"], workers=1, env_file=".env.prod")

To decide every portfolio of a saved run again, `replay(model, "0193f2...")`. To compare params files on one saved run,
`table = sweep(model, "0193f2...", params=["params/default.json", ...])`. `replay` and `sweep` come from `trellis`, as
`run` does."""

from trellis import run

from trellis.example import model

if __name__ == "__main__":  # each worker process the run starts imports this file, and must not start a run itself
    results = run(model, params="params/default.json", portfolios=None, data="tests/fixture")
