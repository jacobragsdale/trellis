"""A run's id and model are on every record the run logs, and a portfolio's id on every record logged while it is
solved, worker processes' records included."""

import json
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import override

import pyarrow as pa
import pytest
from builders import Rows, loader
from fi_core import logs
from fi_core.data.dataset import FileQuery
from fi_core.data.source import Bind as Param
from fi_core.storage import Root
from toys.basic import ITEMS, POSITIONS

from trellis import models
from trellis.runs import run_model
from trellis.testing import AS_OF, frame


def test_workers_log_the_run_the_model_and_the_portfolio(capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("TRELLIS_LOG_FORMAT", "json")
    monkeypatch.setattr(logs, "_bound", {})
    logs.setup()
    (tmp_path / "params.json").write_text('{"fail": ["P1", "P2"]}')
    source = Rows({POSITIONS: frame(POSITIONS, {"portfolio_id": "P1"}, {"portfolio_id": "P2"}, default={"item_id": "A", "amount": 1.0}), ITEMS: frame(ITEMS, {"item_id": "A", "score": 1.0})})

    ran = run_model(loader(source), Root.at(tmp_path), models.load("toys.basic"), tmp_path / "params.json", as_of_date=AS_OF, portfolio_ids=["P1", "P2"], workers=2)

    records = [json.loads(line) for line in capfd.readouterr().err.splitlines()]
    failed = [r for r in records if r["message"].startswith("could not solve")]
    assert {r["portfolio_id"] for r in failed} == {"P1", "P2"}  # each logged once, where its traceback is whole
    assert all(r["run_id"] == ran.run_id and r["model"] == "toys.basic" for r in records)


def test_an_adapter_in_the_models_package_logs_at_the_configured_level_while_the_run_loads(capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """`toys.adapter` stands in for a repo's `models.adapters`, a package beside the model's own."""
    monkeypatch.setenv("TRELLIS_LOG_FORMAT", "json")
    monkeypatch.setattr(logs, "_included", [])
    logging.getLogger("toys").setLevel(logging.NOTSET)  # as a fresh process has it, before any run included it
    logs.setup()

    class Loud(Rows):
        @override
        def fetch(self, query: str | FileQuery, params: Mapping[str, Param], /) -> pa.Table:
            logging.getLogger("toys.adapter").info("the API answered", extra={"query": query})
            return super().fetch(query, params)

    loud = Loud({POSITIONS: frame(POSITIONS, {"portfolio_id": "P1"}, default={"item_id": "A", "amount": 1.0}), ITEMS: frame(ITEMS, {"item_id": "A", "score": 1.0})})
    run_model(loader(loud), Root.at(tmp_path), models.load("toys.basic"), {}, as_of_date=AS_OF, portfolio_ids=["P1"])

    records = [json.loads(line) for line in capfd.readouterr().err.splitlines()]
    assert [r["query"] for r in records if r["message"] == "the API answered"] == ["positions.sql", "items.sql"]
