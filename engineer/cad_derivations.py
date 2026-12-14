"""Reconstruct dimension chains and repeated center spacings from anchored geometry."""

import itertools
import math
from collections import defaultdict

from cad_geometry_checks import anchor_point, parse_anchor

KIND = "dimension_chain_relation"
EPS = 1e-6


def close(a, b):
    return math.isclose(a, b, abs_tol=EPS, rel_tol=0)


def span(edge, facts, axis):
    return sorted(anchor_point(a, facts)[axis] for a in edge["expected"]["anchors"])


def unique_path(total, edges):
    # A dimension spanning the same endpoints is not a subdivision. Internal
    # joins require the same geometric reference, not just equal projections.
    start, end = total[:2]
    paths = {}
    for left, right, a, b, rule in edges:
        if left < start - EPS or right > end + EPS or (close(left, start) and close(right, end)):
            continue
        if close(left, start):
            path = [rule]
        elif a in paths:
            path = paths[a] and paths[a] + [rule]
        else:
            continue
        key = None if close(right, end) else b
        paths[key] = None if key in paths else path
    return paths.get(None)


def signature(shape):
    if "center" in shape and "radius" in shape:
        return ("circle", round(shape["radius"], 6))
    if shape.get("closed") and shape.get("vertices"):
        vertices = shape["vertices"]
        base = vertices[0]
        return (
            "outline",
            tuple((round(x - base[0], 6), round(y - base[1], 6)) for x, y in vertices),
            tuple(shape.get("bulges") or [0] * len(vertices)),
        )


def center_rows(group, facts, owners, view, axis):
    for _, _, first, last, rule in group:
        a, mode = parse_anchor(first)
        b, other = parse_anchor(last)
        if mode not in ("center", "bounds_center") or mode != other:
            continue
        kind = signature(facts[a])
        if not kind or (mode == "center" and kind[0] != "circle") or kind != signature(facts[b]):
            continue
        cross = anchor_point(first, facts)[1 - axis]
        members = []
        for key, item in facts.items():
            if not key or owners.get(key) != view or signature(item) != kind:
                continue
            ref = f"{key}:{mode}"
            point = anchor_point(ref, facts)
            if close(point[1 - axis], cross):
                members.append((point[axis], ref))
        members.sort()
        if len(members) < 3 or (first, last) not in [
            (p[1], q[1]) for p, q in itertools.pairwise(members)
        ]:
            continue
        pitch = members[1][0] - members[0][0]
        if pitch > EPS and all(close(q[0] - p[0], pitch) for p, q in itertools.pairwise(members)):
            yield rule, [r for _, r in members]


def build(group, facts, mode, dims, members):
    view, i, scale, unit = group
    ids = [
        k for r in dims for k in [r["target"], *(parse_anchor(a)[0] for a in r["expected"]["anchors"])]
    ]
    ids.extend(parse_anchor(a)[0] for a in members)
    expected = {
        "mode": mode,
        "ids": list(dict.fromkeys(ids)),
        "axis": i,
        "scale": scale,
        "unit": unit,
        "dimensions": dims,
        "members": members,
        "lengths": [facts[r["target"]]["measurement"] for r in dims],
    }
    return {
        "kind": KIND,
        "id": f"{mode}:{dims[0]['target']}",
        "view": view,
        "severity": "error",
        "expected": expected,
    }


def derive(rules, facts, owners):
    groups = defaultdict(list)
    seen = set()
    for rule in rules:
        if rule["kind"] != "linear_dimension_relation" or rule.get("severity") != "error":
            continue
        exp = rule["expected"]
        axis = exp.get("axis")
        if axis not in ("x", "y") or rule["target"] in seen or rule.get("reference_geometry"):
            continue
        refs = exp.get("anchors", [])
        view = rule.get("view")
        if len(refs) != 2 or not view:
            continue
        if any(owners.get(parse_anchor(ref)[0]) != view for ref in refs):
            continue
        i = int(axis == "y")
        (left, a), (right, b) = sorted((anchor_point(ref, facts)[i], ref) for ref in refs)
        if right - left > EPS:
            groups[view, i, exp.get("view_scale", 1), exp.get("unit", "")].append(
                (left, right, a, b, rule)
            )
            seen.add(rule["target"])
    for group, edges in groups.items():
        view, i, _, _ = group
        edges.sort(key=lambda e: e[:4])

        for edge in edges:
            path = unique_path(edge, edges)
            if path and len(path) > 1:
                yield build(group, facts, "sum", [edge[-1], *path], [])
        emitted = set()
        for rule, members in center_rows(edges, facts, owners, view, i):
            if tuple(members) not in emitted:
                yield build(group, facts, "spacing", [rule], members)
                emitted.add(tuple(members))


def verify(expected, facts):
    from cad_relations import evaluate_relation

    i, scale, unit = expected["axis"], expected["scale"], expected["unit"]
    dims = expected["dimensions"]
    try:
        for key in expected["ids"]:
            if not facts.get(key):
                return False, f"缺少图元 {key}"
        for r, length in zip(dims, expected["lengths"], strict=True):
            ok, detail = evaluate_relation(r, facts)
            if not ok:
                return False, f"{r['target']} · {detail}"
            left, right = span(r, facts, i)
            if not close((right - left) / scale, length) or not close(
                facts[r["target"]]["measurement"], length
            ):
                return False, f"{r['target']} 与原定分段长度 {length:g} {unit} 不符"
        if expected["mode"] == "sum":
            (start, end), *parts = [span(r, facts, i) for r in dims]
            cursor = start
            values = []
            for left, right in parts:
                if not close(cursor, left) or right <= left:
                    return False, "分段存在间隙、重叠或次序变化"
                values.append((right - left) / scale)
                cursor = right
            total = (end - start) / scale
            if not close(cursor, end) or not close(math.fsum(values), total):
                return False, "分段合计与总尺寸不符"
            if "equal_count" in expected:
                count = expected["equal_count"]
                if len(values) != count or any(not close(v, total / count) for v in values):
                    return False, f"要求 {count} 等份，实际分段 {values} {unit}"
            if "ordered" in expected:
                wanted = expected["ordered"]
                if len(values) != len(wanted) or any(not close(a, b) for a, b in zip(values, wanted)):
                    return False, f"要求依次为 {wanted}，实际分段 {values} {unit}"
            return True, " + ".join(f"{v:g}" for v in values) + f" = {total:g} {unit}"
        points = [anchor_point(ref, facts) for ref in expected["members"]]
        (pitch,) = expected["lengths"]
        for n, (a, b) in enumerate(itertools.pairwise(points), 1):
            delta = (b[i] - a[i]) / scale
            if not close(delta, pitch) or not close(b[1 - i], points[0][1 - i]):
                return False, f"第 {n} 至 {n + 1} 个中心未对齐或间距不符，实测 {delta:g} {unit}"
        return (
            True,
            f"{len(points)} 个中心，{len(points) - 1} × {pitch:g} = {(len(points) - 1) * pitch:g} {unit}（首末中心距）",
        )
    except (KeyError, ValueError, IndexError, TypeError, ArithmeticError):
        return False, "缺少有效的尺寸链读数"
