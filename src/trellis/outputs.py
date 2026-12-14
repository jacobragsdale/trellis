"""Outputs: what a run sends where, declared on a model's `Outputs`. An output is a pure function of a saved run that
returns a value, and the name of a destination the environment defines:

    def orders(run: trellis.Run) -> pd.DataFrame:
        return run.tables.trades.assign(run_id=run.run_id)


    class Outputs(trellis.Outputs):
        orders = Output(outputs.orders, to="order_staging")

A value is a frame (saved as Parquet, or as CSV when the output names `suffix="csv"`), JSON (a dict or a list), text
(a str) or bytes. Every run renders every output into its snapshot's `outputs/`, and `trellis run --publish` delivers
them to the folder the environment defines for their destination (`trellis.publish`). The tables an output receives
hold the accepted portfolios' rows; `run.all` holds every solved one's. Pure: model code declares outputs, and the
parent renders them."""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import ClassVar, Literal

import pandas as pd

__all__ = ["Kind", "Output", "Outputs", "When", "kind_of"]

type Kind = Literal["frame", "json", "text", "bytes"]
type When = Literal["any_accepted", "always"]


@dataclass(frozen=True)
class Output:
    """One output: `render(run)` returns its value, and `to` names the destination it is delivered to. `when` says
    which runs deliver it: `any_accepted`, those that accepted a portfolio, so a run that rejected every one sends
    nothing downstream; `always`, every run. `suffix` names its file's extension: `parquet` or `csv` for a frame,
    `json` for JSON, `txt` for text and `bin` for bytes unless given."""

    render: Callable[..., object]
    to: str
    """The name of a destination the environment defines, in the environments file's `destinations`."""
    when: When = field(default="any_accepted", kw_only=True)
    suffix: str | None = field(default=None, kw_only=True)
    name: str = field(default="", compare=False)
    """The attribute it is declared as, which names its file and its status."""

    def __set_name__(self, owner: type, name: str) -> None:
        object.__setattr__(self, "name", name)


class Outputs:
    """Base for a model's optional `Outputs`: each class attribute that is an `Output` is one the model's runs render."""

    _declared: ClassVar[dict[str, Output]] = {}

    def __init_subclass__(cls, **kwargs: object) -> None:
        super().__init_subclass__(**kwargs)
        cls._declared = {name: value for klass in reversed(cls.__mro__) for name, value in vars(klass).items() if isinstance(value, Output)}

    @classmethod
    def declared(cls) -> dict[str, Output]:
        """The outputs the class declares, by name, its base classes' included."""
        return dict(cls._declared)


def kind_of(value: object) -> Kind:
    """What kind of value an output rendered; a value of none of the kinds is a `TypeError`."""
    match value:
        case pd.DataFrame():
            return "frame"
        case dict() | list():
            return "json"
        case str():
            return "text"
        case bytes():
            return "bytes"
        case _:
            msg = f"an output returns a DataFrame, JSON as a dict or a list, a str or bytes, not {type(value).__name__}"
            raise TypeError(msg)
