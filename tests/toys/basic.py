"""A toy model for the core's tests: it buys 1,000 of a security in every portfolio, and fails, or does not solve,
for the portfolios its params name. Its check rejects a buy of `BAD`."""

from pydantic import Field

import trellis


class Params(trellis.Params):
    buy: str = "A"
    fail: list[str] = Field(default_factory=list)
    """Portfolios whose decision raises."""
    unsolved: list[str] = Field(default_factory=list)
    """Portfolios whose decision is not solved."""


class Data(trellis.Datasets):
    pass


class Metrics(trellis.Metrics):
    holdings: float
    """How many securities the portfolio holds."""


def decide(portfolio: Data, market: Data, params: Params) -> trellis.Decision:  # noqa: ARG001
    if portfolio.portfolio_id in params.fail:
        msg = f"cannot decide {portfolio.portfolio_id}"
        raise ValueError(msg)
    return trellis.Decision(buy={params.buy: 1000.0}, solved=portfolio.portfolio_id not in params.unsolved, metrics={"holdings": len(portfolio.holdings)})


def check(portfolio: Data, decision: trellis.Decision) -> list[str]:  # noqa: ARG001
    return ["buys BAD"] if "BAD" in decision.buy else []
