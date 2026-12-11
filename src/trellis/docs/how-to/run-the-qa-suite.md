# How to run the QA suite

Run each model of a repo against the QA environment, through the deployed image's `trellis`, and triage what fails. The
e2e suite in `tests/e2e/` does it, and `trellis`'s `trellis_qa` fixture refuses to run it anywhere but QA.

Prerequisites:

- The repo's image, which the pipeline builds from its `Dockerfile` and deploys to QA, or a checkout of the repo with
  `uv sync` run. A laptop counts as QA when its settings name QA's environment.
- QA's settings in `.env.qa` at the repo's root, which git ignores: `FI_ENVIRONMENTS`, the environments file,
  `FI_ENVIRONMENT=qa`, whose sources are QA's, and the read-only credentials they name. The suite's runs save under
  the snapshot root: the QA environment's `snapshot_root`, or `TRELLIS_SNAPSHOT_ROOT`, which wins over it. QA's
  environment defines each output's destination as `kind = "noop"`, so the suite's runs deliver nothing. Copy `.env.example` to start it; the [settings reference](../reference.md#settings)
  names each variable, and the environment's owner has their values.

To run the e2e suite:

1. In `pyproject.toml`'s `[tool.pytest.ini_options]`, which the repo already has, list what the suite may write to,
   exactly as QA's settings resolve it: the snapshot root.

   ```toml
   [tool.pytest.ini_options]
   trellis_e2e_environment = "qa"
   trellis_e2e_writes = ["//qa-share/trellis/snapshots"]
   ```

   `trellis_e2e_environment` is the environment the suite runs against: `FI_ENVIRONMENT` must name it, so every
   source is the one the environments file defines for it. Change it if the file calls QA otherwise.
2. Check which portfolios each model decides. `tests/e2e/test_smoke.py`, which the repo already has, decides the first
   three portfolios each model lists in its `portfolios` dataset, read from QA, so the cases follow QA's data rather
   than fixed ids, which drift. For a model that lists none, pick its portfolios with a `SELECT` that returns
   `portfolio_id`, in a SQL file such as `tests/e2e/sql/portfolios.sql`, and pass
   `trellis_qa.portfolios(Path(__file__).parent / "sql" / "portfolios.sql", source="warehouse")` instead of
   `trellis_qa.listed(model)`, naming the source it reads. It runs in a read-only transaction.
3. Point the suite at the deployed image: set `trellis_e2e_command`, in the same table, to the command that runs its
   `trellis`, such as `["docker", "run", "--rm", "--env-file", ".env.qa", "IMAGE"]`; the image runs `trellis`, under `tini`, with the arguments it is given.
   The suite appends `run MODEL --params models/MODEL/params/default.json --portfolios ... --label purpose=e2e`, and
   later `replay RUN_ID --label purpose=e2e`, and runs the command from the repo's root, so the relative params path
   resolves in the image too, whose workdir holds the repo. Without the setting, the suite runs this checkout's
   `trellis`.
4. Run the suite with QA's settings:

   ```sh
   uv run --env-file .env.qa pytest -m e2e
   ```

You write no test code: `tests/e2e/test_smoke.py` gives every model the repo lists a smoke case. The run completes,
each portfolio is accepted or rejected with reasons, and replaying the snapshot gives the same status and result
tables. The suite passes when every case does, with one passed test per model. A plain
`uv run pytest` leaves the suite out.

If the suite reports `refusing to run the e2e suite outside QA`, `FI_ENVIRONMENT` is not QA's, or a write is not on
`trellis_e2e_writes`. The message names each one, such as `FI_ENVIRONMENT (prod) is not qa, which
trellis_e2e_environment names` or `the snapshot root, TRELLIS_SNAPSHOT_ROOT or the environment's snapshot_root
(//qa-share/trellis/snapshots), is not in trellis_e2e_writes []`.
Fix the settings, never the safeguard.

## How to triage an e2e failure

Sort the failure before changing anything:

1. **Refused to run.** The environment is not QA's, or writes outside the allowlist. Fix the environment.
2. **The run did not complete.** The failure message ends with the run's stderr, its JSON log lines; every line
   carries the run's `run_id`. The `error` record names the root cause, the notes added on the way up, and `where` it
   surfaced. The run's exit code says which kind of failure it was: 3, data not ready, as when a feed has not landed;
   4, a source unavailable after its retries, which is a QA outage, so rerun once QA is back; 5, invalid data, which
   is data drift, or every portfolio rejected; 6, an output that failed, though QA's are `noop`; and 1, anything else.
   `trellis show RUN_ID`, with `.env.qa`'s settings, prints the run in brief.
3. **A portfolio was rejected without reasons.** That is a bug in the model or in `trellis`: report it with the run id.
4. **A portfolio was rejected with reasons**, which the smoke case accepts. Its reasons are in the snapshot's
   `reasons.parquet`, under QA's snapshot root; a hook's error names the line of model code that raised it, as
   in `KeyError: 'score', at models/income/model.py:84 in decide`. To look inside, decide the
   portfolio again on the run's data from the model's `main.py`, with `.env.qa`, which tells `run` where QA's snapshots
   are:

   ```python
   results = run(model, data="RUN_ID", portfolios=["PORTFOLIO_ID"], workers=1, env_file=".env.qa")
   ```

   Replace `RUN_ID` and `PORTFOLIO_ID`. The run reads only the snapshot, saves in the repo's `snapshots/`, delivers
   nothing, and stops at any breakpoint you put in a hook.
   [How to find out why a portfolio was rejected](find-out-why-a-portfolio-was-rejected.md) goes further. If the data
   is wrong, as when QA's data is stale, it is data drift: report it to QA's owner. If the model is wrong, fix it,
   with a behaviour test that reproduces the case first.
5. **The replay differs.** The model reads something outside its snapshot, such as the clock or a random number
   without a seed, or a search stopped at a time limit at a different point: make it read the run's `as_of_date`, a
   seed from its params, or a limit that does not depend on time.

Report the run id, the portfolios and their reasons. Never weaken a check or an assertion to make the suite pass.

For the ini options and the `trellis_qa` fixture's methods, see the [reference](../reference.md#the-pytest-plugin).
