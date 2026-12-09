---
name: trellis-why-rejected
description: Find out why trellis rejected a portfolio, by reading its reasons and deciding it again on the run's data, and tell bad data from a model bug. Use when asked why a portfolio was rejected, did not trade, failed, or traded unexpectedly.
---

# Find out why a portfolio was rejected

Follow `uv run trellis docs how-to/find-out-why-a-portfolio-was-rejected`. In short:

1. Read its reasons: the run's summary, `results.reasons` from `main.py`, or the snapshot's `reasons.parquet`. A
   hook's error names the line of model code that raised; the run's log holds its traceback.
2. Decide it again on the run's data with the code you have now, in the model's `main.py`:
   `run(model, data=RUN_ID, portfolios=["P1"], workers=1, env=".env.prod")`, where `.env.prod` sets production's
   `TRELLIS_SNAPSHOT_ROOT`. The run saves in the repo's `snapshots/`, reads nothing live but a dataset the model has
   gained since the run, and delivers nothing. It plans P1 alone, afresh: for a model whose plan decides P1 after
   others or in a group, give `portfolios` those before it, or the rest of its group (`results.group_members` names
   it). `uv run trellis plan MODEL --data RUN_ID` prints the plan without deciding.
3. To look inside, put a breakpoint in a hook and debug `main.py`; with `workers=1` it stops there. A portfolio's
   reason may be its group's, when `decide_group` raised or returned something wrong as a whole
   (`uv run trellis docs how-to/decide-portfolios-together`).
4. Tell the data from the model: compare the portfolio's rows in the snapshot's `inputs/` with what the model assumed,
   and look in `dropped/` for rows a dataset left out. To try a fix to the data, run with a patch:
   `run(model, data=RUN_ID, patches="whatif")` (`uv run trellis docs how-to/write-a-patch`).

Report the reason, its cause and the fix. Never loosen a check to make a portfolio pass.
