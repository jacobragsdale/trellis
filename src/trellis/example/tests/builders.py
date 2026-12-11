"""Builders for this model's tests: a portfolio as `prepare_portfolio` makes it, from a few items, and the params from
`default.json` with changes, so a test states only what it is about.

    items = ({"item_id": "A", "score": 4.0}, {"item_id": "B", "score": 1.0})
    results = model.decide(portfolio(*items, budget=100.0), shared(*items), params(top=1))
"""

import json
from collections.abc import Mapping
from pathlib import Path

from trellis.testing import data, frame

from trellis.example import model
from trellis.example.datasets.portfolios import PORTFOLIOS
from trellis.example.datasets.positions import POSITIONS
from trellis.example.datasets.scores import SCORES

PARAMS = Path(__file__).parents[1] / "params" / "default.json"


def params(**changes: object) -> model.Params:
    """The default params, with `changes`, validated as a params file is."""
    return model.Params.model_validate_json(json.dumps(json.loads(PARAMS.read_text(encoding="utf-8")) | changes))


def portfolio_data(*items: Mapping[str, object], budget: float = 1000.0) -> model.Data:
    """Portfolio P1's slice of the data: its `budget`, and a position in each item, with the item's `score`, 1 unless
    given, or no score where it is None."""
    positions = [{"item_id": item["item_id"]} for item in items]
    scores = [{"item_id": item["item_id"], "score": item.get("score", 1.0)} for item in items if item.get("score", 1.0) is not None]
    return data(
        model.Data,
        portfolios=frame(PORTFOLIOS, {"portfolio_id": "P1", "budget": budget}),
        positions=frame(POSITIONS, *positions, default={"portfolio_id": "P1", "amount": 1.0}),
        scores=frame(SCORES, *scores),
        portfolio_id="P1",
    )


def portfolio(*items: Mapping[str, object], budget: float = 1000.0) -> model.Portfolio:
    """Portfolio P1 as `prepare_portfolio` makes it, with the default params."""
    found = portfolio_data(*items, budget=budget)
    return model.prepare_portfolio(found, model.prepare_shared(found, params()), params())


def shared(*items: Mapping[str, object]) -> model.Shared:
    """What every portfolio shares, for a run whose items are `items`."""
    return model.prepare_shared(portfolio_data(*items), params())
