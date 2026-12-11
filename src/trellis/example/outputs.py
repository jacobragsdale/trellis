"""What the model's runs send where: each output a function of the saved run, which returns a frame, a workbook, a
message or JSON. `Outputs` in `model.py` names each one's destination, which the environment defines. Every run
renders every output into its snapshot's `outputs/`; `trellis run --publish` delivers them, and a run from `main.py`
never does.

To add an output, write a function of the run here, and add an `Output` of it to `Outputs` in `model.py`."""

import pandas as pd
import trellis


def targets(run: trellis.Run) -> pd.DataFrame:
    """Every accepted portfolio's targets, with the run's id and date, for whoever acts on them."""
    return run.tables.targets.assign(run_id=run.run_id, as_of_date=run.data.as_of_date)
