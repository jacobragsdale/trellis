"""`trellis.Plan`: how a run's portfolios solve, as a series-parallel tree, which a model's `plan(data, inputs, params)`
hook returns before per-portfolio preparation begins.

A leaf is a portfolio's id, which solves alone with `solve`, or a named group of portfolios, `Plan.group(id, ids)`,
which solves in one call of `solve_group`. A `series` solves its steps one after another, advancing model state
with accepted results; a `parallel` solves its steps at once, none seeing another's. Every
listed portfolio is in exactly one leaf.

    Plan.series(["P1", "P3", "P2"])                         # one at a time, in that order
    Plan.groups({"S1": ["P1", "P2"], "S2": ["P3"]})         # each sleeve in one call, the sleeves at once
    Plan.waves([{"T1": tier1}, ["P9"]])                     # tier 1's groups, then P9, given what tier 1 took

A plan is normalized as it is built, so the saved plan is the one that ran: an empty `series` or `parallel` is dropped
from whatever holds it, a `series` in a `series`, or a `parallel` in a `parallel`, is flattened into it, and a container
of one step is that step. A tree cannot hold a cycle, and its JSON grows with its leaves. Pure, with no I/O."""

from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Literal, cast, overload, override

type Kind = Literal["portfolio", "group", "series", "parallel"]
type PlanJson = str | dict[str, object]
"""A plan as `run.json` holds it: a portfolio's id; `{"group": ID, "portfolios": [...]}`; or `{"series": [...]}` or
`{"parallel": [...]}`, of plans."""

ID_LENGTH = 64
"""The longest id a snapshot holds, as `trellis.schema.Id` allows."""
SHOWN = 8
"""Ids a summary line shows before it says how many more there are."""
STEPS_SHOWN = 12
"""Steps a summary shows of one series or parallel before it says how many more there are."""


@dataclass(frozen=True, eq=True, slots=True)
class Plan:
    """How ready portfolios solve: a portfolio's id, a group, or a series or parallel of plans. Build one with the
    classmethods; it is frozen and normalized, and `run.json` saves it."""

    kind: Kind
    id: str = ""
    """A portfolio's id, or a group's; empty for a series or parallel."""
    portfolio_ids: tuple[str, ...] = ()
    """A group's portfolios, in the order its `solve_group` is given them."""
    steps: tuple[Plan, ...] = ()
    """A series' or parallel's steps, in order."""

    def __post_init__(self) -> None:
        raw_id: object = self.id
        if self.kind == "portfolio":
            if not isinstance(raw_id, str) or not raw_id:
                msg = f"Plan('portfolio', ...): portfolio id must be a non-empty str, got {raw_id!r}"
                raise ValueError(msg)
            if self.portfolio_ids or self.steps:
                msg = "Plan('portfolio', ...): a portfolio leaf must not set portfolio_ids or steps"
                raise ValueError(msg)
        elif self.kind == "group":
            if not isinstance(raw_id, str) or not 1 <= len(raw_id) <= ID_LENGTH:
                msg = f"Plan('group', ...): group id {raw_id!r} must be a str of 1 to {ID_LENGTH} characters"
                raise ValueError(msg)
            if not self.portfolio_ids or _non_instances(self.portfolio_ids, str) or any(not pid for pid in self.portfolio_ids):
                msg = f"Plan('group', {raw_id!r}, ...): portfolio_ids must be non-empty strings"
                raise ValueError(msg)
            if self.steps:
                msg = "Plan('group', ...): a group leaf must not set steps"
                raise ValueError(msg)
        elif self.kind in ("series", "parallel"):
            if raw_id or self.portfolio_ids:
                msg = f"Plan({self.kind!r}, ...): a {self.kind} container must not set id or portfolio_ids"
                raise ValueError(msg)
            if _non_instances(self.steps, Plan):
                msg = f"Plan({self.kind!r}, ...): every step must be a Plan"
                raise TypeError(msg)
        else:
            msg = f"Plan: unknown kind {self.kind!r}"
            raise ValueError(msg)

    # the three primitives

    # A list of ids first, so a type checker reads `sorted(ids, key=...)` as ids, not steps.
    @overload
    @classmethod
    def series(cls, steps: Iterable[str]) -> Plan: ...
    @overload
    @classmethod
    def series(cls, steps: Iterable[Plan | str]) -> Plan: ...
    @classmethod
    def series(cls, steps: Iterable[Plan | str]) -> Plan:
        """`steps` one after another, advancing state with accepted results."""
        return cls._container("series", _steps("Plan.series", steps))

    @overload
    @classmethod
    def parallel(cls, steps: Iterable[str]) -> Plan: ...
    @overload
    @classmethod
    def parallel(cls, steps: Iterable[Plan | str]) -> Plan: ...
    @classmethod
    def parallel(cls, steps: Iterable[Plan | str]) -> Plan:
        """`steps` at once: none sees another's results."""
        return cls._container("parallel", _steps("Plan.parallel", steps))

    @classmethod
    def group(cls, id: str, portfolio_ids: Iterable[str]) -> Plan:  # noqa: A002 -- the name a group's id has everywhere
        """Portfolios solved together, in one call of `solve_group`. A group with no portfolios is a mistake, and
        raises."""
        if not isinstance(id, str):
            msg = f"Plan.group: a group's id is a str, not {type(id).__name__} {id!r}: use str(key) of a groupby by a column that is not one"
            raise TypeError(msg)
        if not 1 <= len(id) <= ID_LENGTH:
            msg = f"Plan.group: group id {id!r} is not 1 to {ID_LENGTH} characters"
            raise ValueError(msg)
        members = _ids(f"Plan.group({id!r}, ...)", portfolio_ids)
        if not members:
            msg = f"Plan.group({id!r}, ...) has no portfolios: leave the group out"
            raise ValueError(msg)
        return cls("group", id, members)

    # three named shapes, built from the primitives

    @classmethod
    def groups(cls, groups: Mapping[str, Iterable[str]], *, solo: Iterable[str] = ()) -> Plan:
        """Each group in one call, and each of `solo` alone with `solve`, all at once."""
        if not isinstance(groups, Mapping):
            msg = f"Plan.groups takes a mapping of each group's id to its portfolio ids, not {type(groups).__name__}"
            raise TypeError(msg)
        built: list[Plan | str] = [cls.group(group_id, members) for group_id, members in groups.items()]
        return cls.parallel([*built, *_ids("Plan.groups(solo=...)", solo)])

    @classmethod
    def waves(cls, waves: Iterable[Mapping[str, Iterable[str]] | Iterable[Plan | str] | Plan]) -> Plan:
        """Waves one after another, the steps of each at once: a wave is a mapping of groups, as `Plan.groups` takes, a
        list of steps (portfolio ids or plans), or a plan. A wave that is empty, as a tier with no portfolios on a date,
        is dropped."""
        if isinstance(waves, str | bytes | Mapping) or not isinstance(waves, Iterable):
            msg = f"Plan.waves takes a list of waves, not {type(waves).__name__} {waves!r:.40}"
            raise TypeError(msg)
        return cls.series([_wave(wave) for wave in waves])

    @classmethod
    def chains(cls, chains: Mapping[str, Iterable[str]] | Iterable[Iterable[str]]) -> Plan:
        """Chains at once, each a series of portfolio ids, one at a time: a mapping of each chain's name to its ids, or
        a list of lists. A chain's name is for the reader alone, and is not saved."""
        if isinstance(chains, str | bytes) or not isinstance(chains, Iterable):
            msg = f"Plan.chains takes a mapping or a list of chains, each a list of portfolio ids, not {type(chains).__name__}"
            raise TypeError(msg)
        found = cast("Iterable[Iterable[str]]", chains.values() if isinstance(chains, Mapping) else chains)
        return cls.parallel([cls.series(_ids("Plan.chains: a chain", chain)) for chain in found])

    @classmethod
    def _container(cls, kind: Literal["series", "parallel"], steps: Iterable[Plan]) -> Plan:
        flat: list[Plan] = []
        for step in steps:
            if step.kind == kind:
                flat.extend(step.steps)  # already normalized: none of its steps is empty, or of its kind
            elif step.kind in ("series", "parallel") and not step.steps:
                continue
            else:
                flat.append(step)
        return flat[0] if len(flat) == 1 else cls(kind, steps=tuple(flat))

    @classmethod
    def _normalize(cls, plan: Plan) -> Plan:
        if plan.kind in ("portfolio", "group"):
            return plan
        return cls._container(plan.kind, (cls._normalize(step) for step in plan.steps))

    # reading a plan

    @property
    def empty(self) -> bool:
        return self.kind in ("series", "parallel") and not self.steps

    def leaves(self) -> Iterator[Plan]:
        """Each portfolio and group, in the plan's order."""
        if self.kind in ("portfolio", "group"):
            yield self
            return
        for step in self.steps:
            yield from step.leaves()

    def portfolios(self) -> list[str]:
        """Every portfolio, in the plan's order."""
        return [portfolio_id for leaf in self.leaves() for portfolio_id in (leaf.portfolio_ids if leaf.kind == "group" else (leaf.id,))]

    @property
    def has_groups(self) -> bool:
        return any(leaf.kind == "group" for leaf in self.leaves())

    def predecessors(self, target: Plan) -> list[Plan]:
        """Leaves visible at entry to a leaf of this plan. A parallel sibling contributes only after the join."""

        def path(node: Plan) -> list[Plan] | None:
            if node == target:
                return []
            for i, step in enumerate(node.steps):
                if (prior := path(step)) is not None:
                    if node.kind == "series":
                        return [leaf for completed in node.steps[:i] for leaf in completed.leaves()] + prior
                    return prior
            return None

        if (prior := path(self)) is None:
            msg = f"{target} is outside the plan"
            raise ValueError(msg)
        return prior

    def after_something(self) -> Iterator[Plan]:
        """Each leaf with a step before it in a series that holds it, which is given that step's results."""
        yield from self._after(preceded=False)

    def _after(self, *, preceded: bool) -> Iterator[Plan]:
        if self.kind in ("portfolio", "group"):
            if preceded:
                yield self
            return
        for i, step in enumerate(self.steps):
            yield from step._after(preceded=preceded or (self.kind == "series" and i > 0))  # noqa: SLF001 -- the same class

    def check(self, portfolios: Iterable[str], *, where: str = "plan") -> None:
        """Raise unless the plan places every one of `portfolios` exactly once and names no other portfolio, and its
        groups' ids are unique."""
        found = Counter(self.portfolios())
        expected = list(portfolios)
        if twice := sorted(portfolio_id for portfolio_id, count in found.items() if count > 1):
            msg = f"{where} places portfolios {twice[:5]} more than once: each portfolio solves in exactly one step"
            raise ValueError(msg)
        known = set(expected)
        if unknown := sorted(portfolio_id for portfolio_id in found if portfolio_id not in known):
            msg = f"{where} places portfolios {unknown[:5]}, which are not among the run's portfolios: plan data.portfolio_ids alone"
            raise ValueError(msg)
        if missing := [portfolio_id for portfolio_id in expected if portfolio_id not in found]:
            msg = f"{where} leaves out portfolios {missing[:5]}: each portfolio solves in exactly one step"
            raise ValueError(msg)
        if repeated := sorted(group_id for group_id, count in Counter(leaf.id for leaf in self.leaves() if leaf.kind == "group").items() if count > 1):
            msg = f"{where} names groups {repeated[:5]} more than once: each group's id is its own"
            raise ValueError(msg)

    # saving it

    def to_json(self) -> PlanJson:
        """The plan as `run.json` saves it, linear in its leaves."""
        match self.kind:
            case "portfolio":
                return self.id
            case "group":
                return {"group": self.id, "portfolios": list(self.portfolio_ids)}
            case _:
                return {self.kind: [step.to_json() for step in self.steps]}

    @classmethod
    def from_json(cls, value: object) -> Plan:
        """A plan `to_json` saved, normalized again."""
        if isinstance(value, Plan):
            return cls._normalize(value)
        if isinstance(value, str):
            if not value:
                msg = "not a saved plan: portfolio id must not be empty"
                raise ValueError(msg)
            return cls("portfolio", value)
        if isinstance(value, dict):
            saved = cast("dict[str, object]", value)
            keys = set(saved)
            if keys == {"group", "portfolios"}:
                group_id, members = saved["group"], saved["portfolios"]
                if isinstance(group_id, str) and isinstance(members, list) and all(isinstance(pid, str) and pid for pid in members):
                    return cls.group(group_id, cast("list[str]", members))
                msg = f"not a saved plan: {value!r:.80}"
                raise ValueError(msg)
            if keys == {"series"} and isinstance(steps := saved["series"], list):
                return cls._container("series", (cls.from_json(step) for step in cast("list[object]", steps)))
            if keys == {"parallel"} and isinstance(steps := saved["parallel"], list):
                return cls._container("parallel", (cls.from_json(step) for step in cast("list[object]", steps)))
        msg = f"not a saved plan: {value!r:.80}"
        raise ValueError(msg)

    # showing it

    def summary(self) -> str:
        """The plan's shape, a line per step, for `trellis plan` and a run's summary: a long list of ids is cut short."""
        return "\n".join(self._lines(0))

    def _lines(self, depth: int) -> list[str]:
        pad = "  " * depth
        match self.kind:
            case "portfolio":
                return [f"{pad}{self.id}"]
            case "group":
                return [f"{pad}group {self.id}: {_shown(self.portfolio_ids)}"]
        if not self.steps:
            return [f"{pad}{self.kind}: (empty)"]
        if all(step.kind == "portfolio" for step in self.steps):
            return [f"{pad}{self.kind}: {_shown([step.id for step in self.steps])}"]
        lines: list[str] = [f"{pad}{self.kind}:"]
        for step in self.steps[:STEPS_SHOWN]:
            lines += step._lines(depth + 1)  # noqa: SLF001 -- the same class
        if len(self.steps) > STEPS_SHOWN:
            lines.append(f"{pad}  ... and {len(self.steps) - STEPS_SHOWN} more steps")
        return lines

    @override
    def __repr__(self) -> str:
        match self.kind:
            case "portfolio":
                return f"Plan.series([{self.id!r}])"
            case "group":
                return f"Plan.group({self.id!r}, {list(self.portfolio_ids)!r})"
            case _:
                return f"Plan.{self.kind}([{', '.join(repr(step.id) if step.kind == 'portfolio' else repr(step) for step in self.steps)}])"


def _steps(where: str, steps: Iterable[Plan | str]) -> list[Plan]:
    if isinstance(steps, Mapping):
        msg = f"{where} takes a list of steps, not {type(steps).__name__}: for named groups, use Plan.groups(...)"
        raise TypeError(msg)
    if isinstance(steps, str | bytes) or not isinstance(steps, Iterable):
        msg = f"{where} takes a list of steps, each a portfolio id or a Plan, not {type(steps).__name__} {steps!r:.40}: write {where}([{steps!r:.40}])"
        raise TypeError(msg)
    found = []
    for step in steps:
        if isinstance(step, str):
            if not step:
                msg = f"{where}: a portfolio id must not be empty"
                raise ValueError(msg)
            found.append(Plan("portfolio", step))
        elif isinstance(step, Plan):
            found.append(step)
        else:
            msg = f"{where}: a step is a portfolio id or a Plan, not {type(step).__name__} {step!r:.40}"
            raise TypeError(msg)
    return found


def _non_instances(items: Iterable[object], kind: type) -> list[object]:
    return [item for item in items if not isinstance(item, kind)]


def _ids(where: str, ids: Iterable[str]) -> tuple[str, ...]:
    if isinstance(ids, Mapping):
        msg = f"{where} takes a list of portfolio ids, not {type(ids).__name__}: for named groups, use Plan.groups(...)"
        raise TypeError(msg)
    if isinstance(ids, str | bytes) or not isinstance(ids, Iterable):
        msg = f"{where} takes a list of portfolio ids, not {type(ids).__name__} {ids!r:.40}: write [{ids!r:.40}]"
        raise TypeError(msg)
    found = tuple(ids)
    if wrong := _non_instances(found, str):
        msg = f"{where}: a portfolio id is a str, not {type(wrong[0]).__name__} {wrong[0]!r}"
        raise TypeError(msg)
    if any(not portfolio_id for portfolio_id in found):
        msg = f"{where}: a portfolio id must not be empty"
        raise ValueError(msg)
    return found


def _wave(wave: object) -> Plan:
    if isinstance(wave, Plan):
        return wave
    if isinstance(wave, Mapping):
        return Plan.groups(wave)  # ty: ignore[invalid-argument-type] -- each value is checked by Plan.group
    return Plan._container("parallel", _steps("Plan.waves: a wave", wave))  # noqa: SLF001 -- same module  # ty: ignore[invalid-argument-type] -- checked by _steps


def _shown(ids: Iterable[str]) -> str:
    found = list(ids)
    return ", ".join(found) if len(found) <= SHOWN else f"{', '.join(found[:SHOWN])}, ... ({len(found)} in all)"
