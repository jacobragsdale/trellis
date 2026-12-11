"""Outputs: what a run sends where, declared on a model's `Outputs`. An output is a pure function of a saved run that
returns a value, and the name of a destination the environment defines:

    def orders(run: trellis.Run) -> pd.DataFrame:
        return run.tables.trades.assign(run_id=run.run_id)


    class Outputs(trellis.Outputs):
        orders = Output(outputs.orders, to="order_staging")

A value is a frame, a workbook (`Excel`), a message (`Message`), or JSON, a dict or a list. Every run renders every
output into its snapshot's `outputs/`, as files, and `trellis run --publish` and `trellis publish` deliver them where
the environment defines their destination (`trellis.publish`). The tables an output receives hold the accepted
portfolios' rows; `run.all` holds every decided one's. Pure: model code declares outputs, and the parent renders them."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import ClassVar, Literal

import pandas as pd

type Kind = Literal["frame", "workbook", "message", "json"]
type JsonValue = dict[str, object] | list[object]
type Attachment = pd.DataFrame | Excel | bytes | str
"""What a message attaches: a frame, written as its file name's suffix says, `.csv`, `.parquet` or `.xlsx`; a workbook;
bytes; or text."""


@dataclass(frozen=True)
class Excel:
    """A workbook, a sheet per frame, by the sheet's name, rendered as `NAME.xlsx`."""

    sheets: Mapping[str, pd.DataFrame]

    def __post_init__(self) -> None:
        if not self.sheets:
            msg = "Excel requires at least one sheet"
            raise ValueError(msg)


@dataclass(frozen=True)
class Message:
    """A message, such as an email to a desk, rendered as `NAME.json` with its attachments beside it, in `NAME/`."""

    subject: str
    body: str
    attachments: Mapping[str, Attachment] = field(default_factory=dict)
    """Each attachment, by its file name, such as `{"targets.csv": frame}`."""

    def __post_init__(self) -> None:
        for name in self.attachments:
            if not name or not name.strip() or "/" in name or "\\" in name or ".." in name or name in {".", ".."} or "\x00" in name:
                msg = f"attachment name {name!r} must be a plain file name without path separators or '..'"
                raise ValueError(msg)


type When = Literal["any_accepted", "always"]


@dataclass(frozen=True)
class Output:
    """One output: `render(run)` returns its value, and `to` names the destination it is delivered to. `when` says
    which runs deliver it: `any_accepted`, those that accepted a portfolio, so a run that rejected every one (exit 5)
    sends nothing downstream; `always`, every run, as an alert to a desk that every portfolio was rejected."""

    render: Callable[..., object]
    to: str
    """The name of a destination the environment defines, in the environments file's `destinations`."""
    when: When = field(default="any_accepted", kw_only=True)
    reviewed: bool = field(default=False, kw_only=True)
    """When True, `trellis run` never delivers this output and `trellis publish` refuses any snapshot without blotter
    approval provenance (`run.json`'s `blotter`)."""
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
        case Excel():
            return "workbook"
        case Message():
            return "message"
        case dict() | list():
            return "json"
        case _:
            msg = f"an output returns a DataFrame, a trellis.Excel, a trellis.Message, or JSON as a dict or a list, not {type(value).__name__}"
            raise TypeError(msg)
