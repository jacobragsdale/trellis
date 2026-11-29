"""The model's hooks, on a few items each."""

import pytest

from trellis.example import model
from trellis.example.tests.builders import params, portfolio, shared

ITEMS = ({"item_id": "A", "score": 4.0}, {"item_id": "B", "score": 3.0}, {"item_id": "C", "score": 1.0})


def targets(results: model.Results) -> dict[str, float]:
    return dict(zip(results.targets["item_id"], results.targets["amount"], strict=True))


def test_the_budget_is_split_across_the_top_items_in_proportion_to_score() -> None:
    results = model.decide(portfolio(*ITEMS, budget=700.0), shared(*ITEMS), params(top=2))

    assert targets(results) == pytest.approx({"A": 400.0, "B": 300.0})
    assert results.metrics == {"items": 2.0, "allocated": pytest.approx(700.0)}
    assert results.reasons == []


def test_an_item_that_scores_less_than_the_minimum_gets_nothing() -> None:
    results = model.decide(portfolio(*ITEMS, budget=700.0), shared(*ITEMS), params(min_score=2.0))

    assert set(targets(results)) == {"A", "B"}


def test_an_item_without_a_score_is_left_out() -> None:
    items = ({"item_id": "A", "score": 4.0}, {"item_id": "B", "score": None})

    assert set(portfolio(*items).candidates["item_id"]) == {"A"}


def test_a_portfolio_with_no_item_scoring_the_minimum_is_rejected_saying_so() -> None:
    results = model.decide(portfolio(*ITEMS), shared(*ITEMS), params(min_score=5.0))

    assert results.reasons == ["no item scores at least 5.0"]
    assert results.targets.empty
