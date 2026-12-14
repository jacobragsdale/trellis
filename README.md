# trellis

The run loop that a firm's portfolio models share. A model is a folder of plain Python, whose `model.py` declares its
parameters, its datasets and how they depend on each other, the tables it returns and what its runs write where, and
solves each portfolio in a pure function, or groups of portfolios together, alone, at once or in the order its plan
says; `trellis` runs everything else the same way for every model: loading in the parent process, along the graph the
model declares, from sources the environment defines or from saved runs and files; solving in parallel worker
processes, preparing portfolios ahead of the solves that need them; checking each portfolio's results against the
tables it declares; snapshots that replay; outputs written to folders; sweeps and regression checks. It knows tables,
keys, params and portfolio ids, and nothing about finance, which lives in the repos that use it. Its data layer,
sources, storage, logging, exit codes and environments file are `fi-core`'s; `trellis` keeps the model contract,
planning, solving, snapshots, outputs and the command line.

When portfolios compete for a limited supply, solve them in order with a plan and model state: keep starting values in
`inputs` and current availability in `state`, and use `trellis.state_before` to inspect a saved decision without
calling the optimizer.

## Use it from Python

```python
import trellis
from models.bond_model import model

print(trellis.describe(model.Data.holdings))  # what a dataset reads, and its columns
data = trellis.load(model, data="tests/fixture")
run = trellis.solve(model, data, params={"top": 3})  # in memory: saves nothing
run.ok, run.tables.targets

run = trellis.run(model, as_of="2026-10-16", workers=8)  # live data; saves a snapshot
trellis.open_run(run.run_id).reasons  # why each rejected portfolio was
trellis.replay(model, run.run_id, workers=1)  # the same data, today's code
trellis.replay(model, run.run_id, params={"top": 1})  # ... or other params
trellis.sweep(model, run.run_id, params=["params/default.json", "params/tight.json"])
trellis.regress(model, last=30)  # every result today's code changes
```

## The command line

```sh
uv run trellis list
uv run trellis run income --fixture                     # dry run: renders outputs into the snapshot
uv run trellis run income --as-of 2026-10-16 --publish  # writes outputs to the environment's destinations
uv run trellis plan income --fixture
uv run trellis show latest
uv run trellis diff prev latest --atol 1e-6
uv run trellis replay RUN_ID --params models/income/params/wider.json
uv run trellis sweep RUN_ID models/income/params/sweep --out sweep.csv
uv run trellis regress income --last 30 --out changes.csv
```

`trellis --help` lists the exit codes. An output's destination is a folder (`kind = "file"`, with `root`, or a `path`
template of `{as_of_date}`, `{name}` and `{run_id}`) or nowhere on purpose (`kind = "noop"`).

## Documentation

Start with the [**Trellis overview (PDF)**](docs/trellis-overview.pdf), eight slides that follow a bond model through
data loading, optimization, automated testing, replay and a data feed migration.

- [The trellis framework](docs/design.md): the design this package implements, and the alternatives considered.
- [The developer experience](docs/developer-experience.md): how a quant works in a model repo.
- [Porting changelog](docs/porting-changelog.md): every change since 0.3.1, the baseline a work fork took.
- The skeleton, [`src/trellis/example/`](src/trellis/example/), uses every part of the contract.

## Develop trellis

```sh
uv sync
uv run pre-commit run --all-files   # ruff, ty, the lockfile and the import contracts
uv run pytest                        # the core's tests, which also run the skeleton's
```

[AGENTS.md](AGENTS.md) maps every module and lists the rules to keep.
