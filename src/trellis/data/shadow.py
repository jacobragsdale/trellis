"""Shadow-diff reconciliation between two providers of the same dataset: pure key-aligned comparison with configurable
numeric tolerances, producing a structured `ShadowReport` whose `diffs` frame saves directly to Parquet. Pure: zero I/O,
so model code and tests can import its types."""

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from types import MappingProxyType

import pandas as pd

DIFF_COLUMNS = ("key", "kind", "column", "primary", "shadow")
"""Columns of `ShadowReport.diffs`: `key` (JSON), `kind` (`only_in_primary`, `only_in_shadow`, or `value_diff`),
`column` (None for missing/extra rows), and `primary` / `shadow` values as JSON."""

type Tolerance = float | Mapping[str, float]


@dataclass(frozen=True)
class ShadowRoute:
    """Route a multi-provider dataset to fetch `primary` and `shadow` together, returning `primary`'s validated rows
    while reconciling `shadow` against them by key."""

    primary: str
    """Provider name whose validated frame is returned to the caller."""
    shadow: str
    """Candidate provider name fetched alongside `primary` and compared against it."""
    tolerance: Tolerance = 0.0
    """Numeric tolerance (absolute or relative) for float comparisons: one number for every float column, or a mapping
    of column name to tolerance (unlisted columns require exact equality)."""

    def __post_init__(self) -> None:
        if not self.primary or not self.shadow:
            msg = "ShadowRoute requires non-empty primary and shadow provider names"
            raise ValueError(msg)
        if self.primary == self.shadow:
            msg = f"ShadowRoute primary and shadow must differ, both are {self.primary!r}"
            raise ValueError(msg)
        if isinstance(self.tolerance, int | float):
            if not math.isfinite(self.tolerance) or self.tolerance < 0:
                msg = f"ShadowRoute tolerance must be finite and >= 0, got {self.tolerance}"
                raise ValueError(msg)
        else:
            bad = {col: val for col, val in self.tolerance.items() if not math.isfinite(val) or val < 0}
            if bad:
                msg = f"ShadowRoute tolerance values must be finite and >= 0, got {bad}"
                raise ValueError(msg)
            object.__setattr__(self, "tolerance", MappingProxyType(dict(self.tolerance)))


@dataclass(frozen=True)
class ShadowReport:
    """Reconciliation result of comparing a dataset's `primary` and `shadow` providers."""

    dataset: str
    """The dataset's name."""
    primary: str
    """Primary provider name."""
    shadow: str
    """Shadow provider name."""
    as_of_date: date | None
    """Business date of the load, or None for an undated load."""
    primary_rows: int
    """Row count returned by `primary`."""
    shadow_rows: int
    """Row count returned by `shadow` (0 if `error` is set)."""
    matched_rows: int
    """Rows present in both providers whose columns all match within tolerance."""
    only_in_primary: int
    """Rows whose key appeared only in `primary`."""
    only_in_shadow: int
    """Rows whose key appeared only in `shadow`."""
    value_diffs: int
    """Total differing column values across rows present in both providers."""
    diffs: pd.DataFrame = field(repr=False)
    """Row- and column-level differences with columns `DIFF_COLUMNS`, ready to save as Parquet."""
    error: str | None = None
    """Error message when the shadow fetch or validation failed; None when both sides loaded."""

    @property
    def ok(self) -> bool:
        """Both providers succeeded and matched with zero differences."""
        return self.error is None and len(self.diffs) == 0


def empty_diffs() -> pd.DataFrame:
    """An empty reconciliation diff frame with `DIFF_COLUMNS`."""
    return pd.DataFrame(columns=pd.Index(DIFF_COLUMNS), dtype=object)


def diff_frames(
    primary_frame: pd.DataFrame, shadow_frame: pd.DataFrame, *, dataset: str, primary: str, shadow: str, key: tuple[str, ...], as_of_date: date | None = None, tolerance: Tolerance = 0.0
) -> ShadowReport:
    """Compare two validated frames of `dataset` aligned on `key`, applying `tolerance` to float columns."""
    left, right = _by_key(primary_frame, key), _by_key(shadow_frame, key)
    columns = [column for column in primary_frame.columns if column not in key]
    rows: list[dict[str, object]] = []
    matched = only_primary = only_shadow = value_diffs = 0
    for found in sorted(left.keys() | right.keys(), key=lambda k: json.dumps(k, default=str)):
        key_json = _json(dict(zip(key, found, strict=True)) if key else {"row": found[0]})
        if found not in right:
            only_primary += 1
            rows.append({"key": key_json, "kind": "only_in_primary", "column": None, "primary": _json(_payload(left[found], key)), "shadow": None})
            continue
        if found not in left:
            only_shadow += 1
            rows.append({"key": key_json, "kind": "only_in_shadow", "column": None, "primary": None, "shadow": _json(_payload(right[found], key))})
            continue
        row_diffs = 0
        for column in columns:
            tol = float(tolerance) if isinstance(tolerance, int | float) else tolerance.get(column, 0.0)
            old, new = left[found].get(column), right[found].get(column)
            if not _same(old, new, tol):
                row_diffs += 1
                value_diffs += 1
                rows.append({"key": key_json, "kind": "value_diff", "column": column, "primary": _json(old), "shadow": _json(new)})
        if row_diffs == 0:
            matched += 1
    diffs = pd.DataFrame(rows, columns=pd.Index(DIFF_COLUMNS), dtype=object) if rows else empty_diffs()
    return ShadowReport(
        dataset=dataset,
        primary=primary,
        shadow=shadow,
        as_of_date=as_of_date,
        primary_rows=len(primary_frame),
        shadow_rows=len(shadow_frame),
        matched_rows=matched,
        only_in_primary=only_primary,
        only_in_shadow=only_shadow,
        value_diffs=value_diffs,
        diffs=diffs,
    )


def _by_key(frame: pd.DataFrame, key: tuple[str, ...]) -> dict[tuple[object, ...], dict[str, object]]:
    records = frame.astype(object).where(frame.notna(), None).to_dict("records")
    if not key:
        return {(i,): {str(column): value for column, value in record.items()} for i, record in enumerate(records)}
    return {tuple(record[k] for k in key): {str(column): value for column, value in record.items()} for record in records}


def _payload(record: Mapping[str, object], key: tuple[str, ...]) -> dict[str, object]:
    return {column: value for column, value in record.items() if column not in key}


def _same(old: object, new: object, tolerance: float) -> bool:
    if isinstance(old, bool) or isinstance(new, bool):
        return type(old) is type(new) and old == new
    if isinstance(old, float) and isinstance(new, float):
        if math.isnan(old) or math.isnan(new):
            return math.isnan(old) and math.isnan(new)
        return math.isclose(old, new, rel_tol=tolerance, abs_tol=tolerance) if tolerance else old == new
    return old == new


def _json(value: object) -> str | None:
    return None if value is None else json.dumps(value, default=str)
