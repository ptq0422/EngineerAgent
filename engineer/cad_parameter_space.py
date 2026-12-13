"""Exact projection of small linear length systems from explicit request clauses."""
from collections import defaultdict
from fractions import Fraction
import math
import re

from engineering_parameters import FACTORS


def relation_groups(contract, facts, bound, structures=()):
    labels = defaultdict(list)
    for key, fact in facts.items():
        labels[fact["label"]].append(key)
    groups = []
    constraints = list(structures)
    for row in contract["clauses"]:
        if row.get("withdrawnBy") or row.get("withdraws"):
            continue
        if "lengthEquation" not in row:
            continue
        sides = re.split("[=＝]", row["lengthEquation"])
        if len(sides) != 2:
            raise ValueError("参数关系需要一个等号。")
        terms = defaultdict(int)
        for side, sign in zip(sides, (1, -1)):
            for term in re.split("[+＋]", side):
                part = re.fullmatch(r"(?:(\d{1,5})\s*[*×]\s*)?([^*×=+]+)", term.strip())
                if not part or not int(part[1] or 1):
                    raise ValueError("参数关系仅支持长度参数相加和正整数倍。")
                ids = labels[part[2].strip()]
                if len(ids) != 1 or facts[ids[0]]["unit"] not in FACTORS:
                    raise ValueError(f"参数关系中的 {part[2]} 需要唯一的资料长度参数。")
                terms[ids[0]] += sign * int(part[1] or 1)
        if len(terms) < 2 or not all(terms.values()):
            raise ValueError("参数关系需要至少两个参数，请先消去两边相同的项。")
        constraints.append(dict(clause=row["id"], equation=row["lengthEquation"], terms=dict(terms)))
    for constraint in constraints:
        keys = set(constraint["variables"].values() if "variables" in constraint else constraint["terms"])
        rows = [constraint]
        for group in groups.copy():
            if keys.intersection(group[0]):
                keys.update(group[0])
                rows.extend(group[1])
                groups.remove(group)
        if len(keys) > 8 or len(rows) > 12:
            raise ValueError("每组参数关系最多支持 8 个参数、12 条等式。")
        groups.append((keys, rows))
    for keys, rows in groups:
        if not keys.intersection(bound):
            raise ValueError("参数关系需要关联至少一个实际绑定的参数。")
        yield sorted(keys), sorted(rows, key=lambda r: r["clause"])


def _add(system, coefficients, limit, strict=False):
    """Store a.x <= b, merging parallel inequalities by strongest bound."""
    scale = next((abs(n) for n in coefficients if n), None)
    if scale is None:
        if limit < 0 or (strict and not limit):
            raise ValueError("参数关系与资料范围或采用值冲突，无可行解。")
        return
    key = tuple(n / scale for n in coefficients)
    limit /= scale
    # A strict upper bound wins ties. Elimination preserves strictness on either side.
    bound = (limit, -int(strict))
    system[key] = min(bound, system.get(key, bound))


def _project(system, index):
    # Fourier–Motzkin elimination. Pair every lower bound with every upper
    # bound. One-sided restrictions impose no condition after elimination.
    result, pos, neg = {}, [], []
    for a, b in system.items():
        if not a[index]:
            result[a] = b
        else:
            (pos if a[index] > 0 else neg).append((a, b))
    if len(pos) * len(neg) + len(result) > 1500:
        raise ValueError("参数关系过于复杂，请拆分约束组。")
    for a, (b, left) in pos:
        for c, (d, right) in neg:
            _add(result, tuple(y*a[index] - x*c[index] for x, y in zip(a, c)),
                 d*a[index] - b*c[index], bool(left or right))
    return result


def _number(value):
    return Fraction(str(value))


def axis_constraints(repeats, centered, names):
    """Express a hosted span in local variables or their bound parameter IDs."""
    def terms(**coefficients):
        result = defaultdict(int)
        for name, coefficient in coefficients.items():
            result[names[name]] += coefficient
        return result

    equations = [terms(total=1, first=-1, step=-repeats, last=-1)]
    if centered:
        equations.append(terms(first=1, last=-1))
    # Strictly positive gaps on both ends and between adjacent circles.
    return equations, [terms(diameter=1, first=-2), terms(diameter=1, last=-2),
                       terms(diameter=1, step=-1)]


def ranges(keys, rows, facts, fixed, excluded=None):
    """Return tight marginal bounds, in each parameter's own units."""
    restrictions = {}
    for key in keys:
        fact = facts[key]
        # Convert original readings as rationals. A round trip through a
        # decimal approximation (e.g. 1 mm expressed in inches) loses equality.
        readings = [(e["qualifier"], _number(e["value"]) * _number(FACTORS[e["unit"]])
                     / _number(FACTORS[fact["unit"]])) for e in fact.get("evidence", [])
                    if e["value"] is not None]
        if not readings:
            readings = [(name, _number(n)) for name, n in fact["bounds"].items()]
        if key in fixed and (not fact.get("evidence") or fact["origin"] in {"confirmed", "design"}):
            readings.append(("exact", _number(fixed[key])))
        restrictions[key] = readings
    factors = {key: FACTORS[facts[key]["unit"]] for key in keys}
    equations, strict = [], []
    for index, row in enumerate(rows):
        if "variables" not in row:
            equations.append(row["terms"])
            continue
        names = dict(row["variables"])
        for name, value in row["values"].items():
            if name in names:
                continue
            local = names[name] = (index, name)
            factors[local] = FACTORS[row["unit"]]
            restrictions[local] = [] if value is None else [("exact", value)]
        eq, gaps = axis_constraints(row["repeats"], row["centered"], names)
        equations.extend(eq)
        strict.extend(gaps)
        if row["columns"]:
            strict.append({names["diameter"]: -1})
    return project_lengths(equations, restrictions, factors, strict, excluded, keys)


def project_lengths(equations, restrictions, factors=None, strict=(), excluded=None, targets=None):
    """Project homogeneous equations and bounds in declared or common units."""
    keys = list(restrictions)
    system = {}
    for terms in equations:
        for sign in (1, -1):
            _add(system, tuple(sign * terms.get(k, 0) * _number(factors[k] if factors else 1)
                               for k in keys), Fraction(0))
    for terms in strict:
        _add(system, tuple(terms.get(k, 0) * _number(factors[k] if factors else 1)
                           for k in keys), Fraction(0), True)
    for key, readings in restrictions.items():
        for name, value in readings:
            for sign in {"minimum": (-1,), "maximum": (1,), "exact": (-1, 1)}[name]:
                _add(system, tuple(Fraction(sign if k == key else 0) for k in keys), sign * _number(value))
    output = {}
    for i, key in enumerate(keys):
        if targets is not None and key not in targets:
            continue
        current = system
        remaining = set(range(len(keys))) - {i}
        while remaining:
            def cost(j):
                return sum(a[j] > 0 for a in current) * sum(a[j] < 0 for a in current)
            j = min(remaining, key=cost)
            current = _project(current, j)
            remaining.remove(j)
        bounds, opened = {}, []
        for a, (b, is_open) in current.items():
            side = "maximum" if a[i] > 0 else "minimum"
            bounds[side] = b/a[i]
            if is_open:
                opened.append(side)
        if excluded is not None and opened:
            excluded[key] = sorted(opened)
        if (bounds.get("minimum", -math.inf) > bounds.get("maximum", math.inf)
                or (opened and bounds.get("minimum") == bounds.get("maximum"))):
            raise ValueError("参数关系与资料范围或采用值冲突，无可行解。")
        output[key] = bounds
    return output
