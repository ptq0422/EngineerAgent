"""Solve positions along a directed axis in drawing units."""
from dataclasses import dataclass
import math

from cad_relations import TOLERANCE


@dataclass(frozen=True)
class Interval:
    start: float
    end: float

    @property
    def length(self):
        return self.end - self.start

    @property
    def center(self):
        return (self.start + self.end) / 2


class PositionQuestion(ValueError):
    """A user decision is needed before the drawing can be revised."""


class IntervalConflict(ValueError):
    def __init__(self, field, requested, derived, basis):
        self.field, self.requested, self.derived = field, requested, derived
        self.basis = basis
        terms = "、".join(f"{name} {value:.12g}" for name, value in basis.items())
        super().__init__(f"定位条件冲突，按{terms}推得{field} {derived:.12g}，要求为 {requested:.12g}。")


def solve_interval(*, start=None, end=None, center=None, length=None):
    """Two independent inputs determine the endpoints. Check every redundant input."""
    supplied = {"起点": start, "终点": end, "中心": center, "跨度": length}
    if any(not math.isfinite(v) for v in supplied.values() if v is not None):
        raise ValueError("定位条件必须为有限数值。")
    if sum(v is not None for v in supplied.values()) < 2:
        raise PositionQuestion("定位依据不足，请在起点、终点、中心、跨度中至少指定两项。")
    # Prefer explicit endpoints. Record only the two constraints actually used.
    order = ("起点", "终点", "跨度", "中心")
    basis = dict([(k, supplied[k]) for k in order if supplied[k] is not None][:2])
    if start is not None and end is not None:
        length = end - start
    elif length is None:
        length = 2 * (center - start if start is not None else end - center)
    if length <= TOLERANCE:
        raise ValueError("定位条件冲突，终点必须在起点之后。")
    if start is None:
        start = end - length if end is not None else center - length / 2
    result = Interval(start, start + length)
    for (label, expected), actual in zip(supplied.items(), (result.start, result.end, result.center, result.length)):
        if not math.isfinite(actual):
            raise ValueError("定位结果超出数值范围。")
        if expected is not None and abs(expected - actual) > TOLERANCE:
            raise IntervalConflict(label, expected, actual, basis)
    return result
