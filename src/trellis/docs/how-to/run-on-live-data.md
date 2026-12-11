# How to run a model on live data

Decide portfolios with what the firm's databases and APIs hold now, from a model's `main.py`, in your machine's
environment, QA's or production's. Each dataset names its source; the environments file says what and where each
source is, in each environment; a settings file says which environment to use, and holds the credentials.

Prerequisites:

- A model repo with `uv sync` run, and your editor's Python interpreter set to the repo's `.venv`.
- Read access to every source the model reads. `uv run trellis describe MODEL` lists each dataset with its `source`;
  the skeleton reads `portfolios`, `positions` and `scores` from `warehouse`.
- The environments file that defines those sources. The firm's usually ships in a package, named as
  `package:file.toml`; the repo's `environments.example.toml` shows the layout, with a `warehouse` source in `dev`,
  `qa` and `prod`.
- The credentials each source names as `${VAR}`, from the environment's owner.

To run a model on live data:

1. Copy `.env.example`, at the repo's root, to `.env`. In the copy, set `FI_ENVIRONMENTS` to the environments file,
   and `FI_ENVIRONMENT` to the section to use, such as `dev`, and set any local credential the sources the model reads
   name, such as `WAREHOUSE_PASSWORD`; a source that signs in with `auth = "entra"` or reads secrets from Azure Key
   Vault uses your `ficore auth login` / `az login` session and names none. For QA's data and production's, make
   `.env.qa` and `.env.prod` the same way, with `FI_ENVIRONMENT=qa` and `prod` and each environment's read-only
   credentials. Git ignores all three files. `job-framework` reads the same two variables, and the `trellis` CLI
   auto-loads `.env` at the repo root when present (use `--env-file .env.qa` to pick another); `TRELLIS_ENVIRONMENTS`
   and `TRELLIS_ENVIRONMENT`, their names before 0.5, still work where they are not set.
2. In `models/MODEL/main.py`, drop `data="tests/fixture"`, which `trellis new` writes, and name the settings file
   with `env_file`, and the portfolios to decide:

   ```python
       results = run(model, params="params/default.json", portfolios=["P1", "P2"], env_file=".env.qa")
   ```

   - `portfolios=None` decides every portfolio the model lists in its `portfolios` dataset, as the skeleton does. A
     model without that dataset must be given its portfolios' ids. A portfolio given that the model does not list is
     rejected with `not one of the portfolios the model lists on 2026-10-16`.
   - `as_of`, a date or `"2026-10-16"`, is the as-of date every query takes. Without it, the run decides as of today
     in `TRELLIS_TIMEZONE`, New York unless the settings file says otherwise.
3. Run the file: press Run in your editor, or `uv run python models/MODEL/main.py` from a terminal. The run prints a
   row per portfolio, as `trellis run` does, and `results` holds its status, reasons, metrics and result tables.

The settings file is found in the model's folder or a folder above it, up to the repo's root, wherever your editor
runs the file from. Its variables are read into an explicit mapping for the call alone (never mutating `os.environ`,
with `os.environ` always winning), so two calls with different settings files in one session do not mix. An explicit
non-default `env_file` that does not exist raises `FileNotFoundError` at once; a run using the default `".env"` that
reads a source without any environment selector stops before it loads anything:

```text
FileNotFoundError: env_file=.env.qa: there is no .env.qa in /home/you/sma-optimizer/models/income or a folder above it
```

A source opens when the first dataset that reads it loads, and a credential it names that the settings file leaves out
stops the run, naming the variable:

```text
LookupError: environments.example.toml [environments.dev.sources.warehouse] needs ${WAREHOUSE_PASSWORD}, which is not set in the environment
```

So does an environment the file lacks, naming those it has:

```text
LookupError: environments.example.toml has no environment 'staging': it has ['dev', 'prod', 'qa']; set FI_ENVIRONMENT to one of them
```

A source that fails to connect, or a call that times out, is retried, as its `retries` in the environments file says;
when they run out, the run fails as unavailable. A connection string the driver cannot parse is not retried: connecting
again cannot fix it, so the run fails at once, naming the error. A relative `FI_ENVIRONMENTS` is the settings
file's folder's. `uv run trellis doctor MODEL` (which auto-loads `.env`, or `--env-file .env.qa`) checks all of this
without loading anything: the environment, that it defines every source and destination the model uses, that every
`${VAR}` they name is set, and that the snapshot root takes a file.

A dataset read from a dated file, whose path holds `{as_of_date}`, fails as not ready when the file is not there yet,
as when a feed has not landed: the scheduler waits and tries again. A missing file at a fixed path fails at once, since
waiting will not bring it.

A run never falls back from a source to the fixture: it reads the fixture only with `data="tests/fixture"`. A folder
given as `data` that holds only some datasets, as `NAME.csv` or `NAME.parquet`, replaces those alone, and the run reads
the rest from their sources (see [how to run on mock data](run-on-mock-data.md)); a patch changes a few rows of any
of them (see [how to write a patch](write-a-patch.md)).

## Where the run goes

- A run from `main.py` saves its snapshot in the repo's `snapshots/`, whichever settings file it reads; git ignores
  the folder, and you may delete it whenever you like. `snapshots="PATH"` saves elsewhere, a path or a URL.
- It decides in `workers` processes: `TRELLIS_WORKERS`, or 1 when neither says. With one, the run decides in this
  process, where a breakpoint in a hook stops. A run of hundreds of portfolios is faster with more, such as
  `workers=8`.
- It reads every dataset from its source.

To confirm it read live data, open the run's `snapshots/RUN_ID/run.json`: `datasets` records where each dataset came
from: `"layer": "source"` and `"source": "warehouse"` for one read from its source (`"file:PATH"` for the source
named `file`), or a `layer` such as `"folder:mock"` or `"run:RUN_ID"` for one a data folder or a saved run answered.
`portfolios` lists the portfolios it decided.

## Run it in production

Airflow runs the repo's image, which runs `trellis`, under `tini`, with the arguments it is given and the production
environment's variables:

```sh
trellis run income --publish --params models/income/params/default.json --as-of 2026-10-16 --label run_kind=scheduled --label schedule=income
```

`trellis run` decides as a run from `main.py` does, through the same code, with these differences: it reads the
process's environment (auto-loading `<repo_root>/.env` locally when present, or `--env-file PATH`); its paths are the
working directory's; it saves its snapshot under the snapshot root (`--snapshot-root`, else `TRELLIS_SNAPSHOT_ROOT`,
else the environment's `snapshot_root`); it is dry-run by default and delivers non-`reviewed` outputs only when given
`--publish`; and it exits 0 only when every portfolio was accepted and every output rendered (and delivered when
publishing), and otherwise with a code that says what failed: 3 when a dataset's data is not ready, 4 when a source is
unavailable, 5 when its data is invalid or no portfolio was accepted, 6 when an output failed, and 7 when some
portfolios were rejected and the rest delivered, so the scheduler can wait and try again on 3 and alert on the rest. The
[reference](../reference.md#exit-codes) lists them all. `--portfolios P1 P2`, or `--portfolios @FILE` with one id per
line, names the portfolios; without it, it decides every portfolio the model lists.

`trellis manifest` writes the jobs a scheduler runs, from each model's `Meta`, with these arguments. `trellis show
latest` prints the newest run in brief, and `trellis diff prev latest` what changed since the run before it.

For QA, see [how to run the QA suite](run-the-qa-suite.md). To find out why a live run rejected a portfolio, see
[how to find out why a portfolio was rejected](find-out-why-a-portfolio-was-rejected.md).
