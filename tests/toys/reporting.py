"""A toy model for the core's tests of outputs: `toys.basic`, with an output of each kind, all to the destination
`inbox`, and one that fails to render when it picks `BROKEN`."""

import pandas as pd
from toys.basic import Data, Metrics, Params, Results, decide

import trellis

__all__ = ["Data", "Metrics", "Outputs", "Params", "Results", "decide"]


def picks(run: trellis.Run) -> pd.DataFrame:
    return run.tables.picks


def book(run: trellis.Run) -> trellis.Excel:
    return trellis.Excel({"picks": run.tables.picks, "status": run.status})


def note(run: trellis.Run) -> trellis.Message:
    return trellis.Message(subject=f"run {run.run_id}", body=f"{len(run.tables.picks)} picks", attachments={"picks.csv": run.tables.picks})


def summary(run: trellis.Run) -> dict[str, object]:
    return {"accepted": int(run.status["status"].eq("accepted").sum()), "run_id": run.run_id}


def broken(run: trellis.Run) -> pd.DataFrame:
    if "BROKEN" in set(run.all.picks["item_id"]):
        msg = "a broken pick"
        raise ValueError(msg)
    return run.all.picks


class Outputs(trellis.Outputs):
    picks = trellis.Output(picks, to="inbox")
    book = trellis.Output(book, to="inbox")
    note = trellis.Output(note, to="inbox")
    summary = trellis.Output(summary, to="inbox")
    broken = trellis.Output(broken, to="inbox")
