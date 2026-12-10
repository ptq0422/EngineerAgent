"""Repair collisions using annotations read from the saved DWG."""

from cad_presentation import _boxes_intersect, _line_crosses_label


def annotation_boxes(dimensions, texts):
    return {**texts, **{handle: fact.get("label_boxes", []) for handle, fact in dimensions.items()}}


def conflicts(dimensions, texts, targets):
    labels = annotation_boxes(dimensions, texts)
    found = set()
    for handle in targets:
        source = dimensions.get(handle, {})
        own = labels.get(handle, [])
        for other, areas in labels.items():
            if other == handle:
                continue
            if any(_boxes_intersect(a, b) for a in own for b in areas):
                found.add(f"#{min(handle, other)} 与 #{max(handle, other)} 的文字重叠")
            if any(_line_crosses_label(line, box) for line in source.get("annotation_lines", []) for box in areas):
                found.add(f"#{handle} 的尺寸线穿过 #{other} 的文字")
            other_lines = dimensions.get(other, {}).get("annotation_lines", [])
            if any(_line_crosses_label(line, box) for line in other_lines for box in own):
                found.add(f"#{other} 的尺寸线穿过 #{handle} 的文字")
    return sorted(found)


def _normal_axis(fact):
    if fact.get("axis") in ("x", "y"):
        return 1 if fact["axis"] == "x" else 0
    if fact.get("axis") == "aligned" and (points := fact.get("witnesses")):
        a, b = points
        if abs(a[1] - b[1]) <= 1e-7:
            return 1
        if abs(a[0] - b[0]) <= 1e-7:
            return 0
    return None


def _candidate(fact, axis, level):
    old = fact["dimension_point"][axis]
    delta = level - old
    boxes = [[coordinate + (delta if i % 2 == axis else 0) for i, coordinate in enumerate(box)]
             for box in fact["label_boxes"]]
    witnesses = fact["witnesses"]
    ends = [list(point) for point in witnesses]
    for point in ends:
        point[axis] = level
    lines = [[a, b] for a, b in zip(witnesses, ends)] + [ends]
    return {**fact, "dimension_point": ends[1], "label_boxes": boxes, "annotation_lines": lines}


def choose_positions(dimensions, texts, targets):
    working = dict(dimensions)
    positions = {}
    for handle in sorted(targets, key=lambda key: (-len(conflicts(working, texts, [key])),
                                                   working.get(key, {}).get("measurement", 0), key)):
        fact = working.get(handle, {})
        axis = _normal_axis(fact)
        if axis is None or fact.get("plane_z") != 0 or not fact.get("dimension_point") or not fact.get("label_boxes"):
            continue
        baseline = len(conflicts(working, texts, [handle]))
        if not baseline:
            continue
        current = fact["dimension_point"][axis]
        a, b = sorted(point[axis] for point in fact["witnesses"])
        mid = (a + b) / 2
        step = max(box[axis + 2] - box[axis] for box in fact["label_boxes"]) * 2.8
        if step <= 1e-7:
            continue
        levels = {point + direction * step * lane for lane in range(1, 5)
                  for point, direction in ((a, -1), (b, 1), (current, -1), (current, 1))}
        labels = annotation_boxes(working, texts)
        crosses_text = any(_line_crosses_label(line, box) for line in fact.get("annotation_lines", [])
                           for other, boxes in labels.items() if other != handle for box in boxes)
        best = (baseline, float("inf"), True, float("inf"), current)
        move = None
        for level in sorted(levels):
            if a <= level <= b:
                continue
            working[handle] = candidate = _candidate(fact, axis, level)
            count = len(conflicts(working, texts, [handle]))
            same_side = (current - mid) * (level - mid) > 0
            rank = (count, round(abs(level - mid), 8), crosses_text and same_side, abs(level - current), level)
            if count < baseline and rank < best:
                best, move = rank, candidate
        working[handle] = move or fact
        if move:
            positions[handle] = move["dimension_point"]
    return positions
