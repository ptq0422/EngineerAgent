"""Repair collisions using annotations read from the saved DWG."""

import math

from cad_presentation import _boxes_intersect, _cuts, _line_crosses_label, circle_intersections


def caption_shifts(inspected, targets):
    """Keep each auto caption centered under its view, within six text heights."""
    boxes = {key: (*info["bounds"][0][:2], *info["bounds"][1][:2])
             for key, info in inspected.items() if info.get("bounds")}
    moves = {}
    for key in sorted(targets & boxes.keys()):
        left, bottom, right, top = box = boxes[key]
        height = top - bottom
        obstacles = [area for other, area in boxes.items()
                     if other != key and area[0] < right and left < area[2]]
        if height <= 0 or not any(_boxes_intersect(box, area) for area in obstacles):
            continue
        for edge in sorted({area[1] for area in obstacles if area[1] < top}, reverse=True):
            dy = edge - top - height * 0.35
            if dy < -6 * height:
                break
            proposed = (left, bottom + dy, right, top + dy)
            if not any(_boxes_intersect(proposed, area) for area in obstacles):
                moves[key] = dy
                boxes[key] = proposed
                break
    return moves


def note_shifts(calls, outputs, inspected, geometry, moves):
    """Find nearby whitespace for ordinary horizontal notes in automatic layouts."""
    from cad_presentation import LAYOUT_TEXT_LAYERS, straight_edges

    boxes, lines, circles, notes = {}, [], [], []
    for key, (kind, args) in zip(outputs, calls):
        shape = geometry.get(key, {})
        lines.extend(straight_edges(kind, shape))
        lines.extend(shape.get("annotation_lines", []))
        for i, box in enumerate(shape.get("label_boxes", [])):
            boxes[key, i] = box
        if kind == "draw_circle" and shape.get("radius") and shape.get("center"):
            circles.append((shape["center"][:2], shape["radius"]))
        if kind != "text_create" or not (bounds := inspected.get(key, {}).get("bounds")):
            continue
        dx, dy = moves.get(key, (0, 0))
        boxes[key] = tuple(v + (dx, dy)[i] for point in bounds for i, v in enumerate(point[:2]))
        if (len(args.get("content", "").strip()) > 3 and shape.get("text_origin")
                and shape.get("text") == args["content"] and not args.get("width")
                and not args.get("rotation") and not args.get("alignment")
                and str(args.get("layer")).upper() not in LAYOUT_TEXT_LAYERS):
            notes.append(key)

    def blocked(key, box):
        return (any(other != key and _boxes_intersect(box, area) for other, area in boxes.items())
                or any(_line_crosses_label(line, box) for line in lines)
                or any(_crosses_circle(box, c, r) for c, r in circles))

    # Allow long notes to clear a dense chain by moving above or below it.
    offsets = sorted(((x, y) for x in range(-12, 13) for y in range(-30, 31) if 0 < x*x+y*y <= 900),
                     key=lambda p: (p[0]**2 + p[1]**2, abs(p[0])))
    for key in notes:
        left, bottom, right, top = boxes[key]
        height = top - bottom
        if height <= 0 or not blocked(key, boxes[key]):
            continue
        gap = height * .18
        for x, y in offsets:
            dx, dy = x * height, y * height
            padded = (left+dx-gap, bottom+dy-gap, right+dx+gap, top+dy+gap)
            if not blocked(key, padded):
                moves[key] = (dx, dy)
                boxes[key] = padded
                break
    return moves


def inset_label_shifts(calls, outputs, inspected, geometry):
    """Move a short centered legend only within its enclosing circle.

    Use measured text and dimension graphics. A center witness or diameter line
    cannot be cleared by simply moving the dimension farther from the view.
    """
    from cad_presentation import LAYOUT_TEXT_LAYERS

    circles, lines, boxes, legends = [], [], {}, {}
    for key, (kind, args) in zip(outputs, calls):
        shape = geometry.get(key, {})
        if kind == "draw_circle" and shape.get("radius") and shape.get("center"):
            circles.append((tuple(shape["center"][:2]), shape["radius"]))
        elif kind == "dimension_create":
            lines.extend(shape.get("annotation_lines", []))
            for i, box in enumerate(shape.get("label_boxes", [])):
                boxes[key, i] = box
        elif kind == "text_create" and (bounds := inspected.get(key, {}).get("bounds")):
            boxes[key] = (*bounds[0][:2], *bounds[1][:2])
            if (shape.get("text_origin") and shape.get("text") == args.get("content")
                    and str(args.get("layer")).upper() not in LAYOUT_TEXT_LAYERS
                    and 0 < len(args.get("content","").strip()) <= 3
                    and not args.get("rotation") and not args.get("width")):
                legends[key] = boxes[key]
    moves = {}
    if not lines or not circles:
        return moves
    for key, box in legends.items():
        x, y, right, top = box
        height = top - y
        if height <= 0 or not any(_line_crosses_label(line, box) for line in lines):
            continue
        center = ((x+right)/2, (y+top)/2)
        near = [(r,c) for c,r in circles if math.dist(c,center) <= height*.45
                and height <= r <= 3*height and _inside(box,c,r)]
        if not near:
            continue
        radius, origin = min(near)
        gap = height*.08
        # Search nearest positions first. Never leave the original circular host.
        for step in range(1,9):
            found = False
            for direction in range(8):
                angle = math.pi/2 + direction*math.pi/4
                dx,dy = (step*height/8*f(angle) for f in (math.cos,math.sin))
                proposed = (x+dx,y+dy,right+dx,top+dy)
                padded = (x+dx-gap,y+dy-gap,right+dx+gap,top+dy+gap)
                if (not _inside(padded,origin,radius)
                        or any(_line_crosses_label(line,padded) for line in lines)
                        or any(other!=key and _boxes_intersect(padded,b) for other,b in boxes.items())
                        or any(_crosses_circle(padded,c,r) for c,r in circles)):
                    continue
                boxes[key] = proposed
                moves[key] = (dx,dy)
                found = True
                break
            if found:
                break
    return moves


def _inside(box, center, radius):
    return all(math.dist(center,(x,y)) < radius for x in box[::2] for y in box[1::2])


def _crosses_circle(box, center, radius):
    nearest = [max(box[i],min(center[i],box[i+2])) for i in (0,1)]
    return math.dist(center,nearest) <= radius and not _inside(box,center,radius)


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



def _shaft(fact, line):
    axis = _normal_axis(fact)
    point = fact.get("dimension_point")
    return (axis is not None and point and
            all(abs(p[axis] - point[axis]) < 1e-6 for p in line))


def chain_cost(dimensions, targets):
    """Count overlaps, shaft crossings and extension-only crossings separately."""
    overlaps = crossings = extensions = 0
    seen = set()
    for key in targets:
        seen.add(key)
        fact = dimensions[key]
        axis = _normal_axis(fact)
        if axis is None:
            continue
        for other, peer in dimensions.items():
            if other in seen or _normal_axis(peer) is None:
                continue
            for line in fact.get("annotation_lines", []):
                for edge in peer.get("annotation_lines", []):
                    if _cuts(line, edge):
                        if _shaft(fact, line) or _shaft(peer, edge):
                            crossings += 1
                        else:
                            extensions += 1
                    elif (axis == _normal_axis(peer) and _shaft(fact, line) and _shaft(peer, edge)
                          and abs(line[0][axis] - edge[0][axis]) < 1e-6):
                        a, b = sorted(p[1-axis] for p in line)
                        c, d = sorted(p[1-axis] for p in edge)
                        overlaps += min(b, d) - max(a, c) > 1e-6
    return overlaps, crossings, extensions


def clear_lane_obstacles(original, proposed, keys, edges, circles):
    for key in keys:
        fact = proposed.get(key, {})
        if not fact.get("annotation_lines") or not fact.get("label_boxes"):
            return False
        if any(_crosses_circle(box, c["center"], c["radius"])
               for box in fact["label_boxes"] for c in circles):
            return False
        for edge in edges:
            if (any(_cuts(line, edge) for line in fact["annotation_lines"])
                    and not any(_cuts(line, edge) for line in original[key]["annotation_lines"])):
                return False
    return True


def exchange_lanes(dimensions, texts, groups, circles=()):
    """Exchange existing exterior offsets within one view. Never change a witness."""
    working = dict(dimensions)
    moves = {}
    buckets = {}
    for key in sorted(groups):
        fact = dimensions.get(key, {})
        axis = _normal_axis(fact)
        view, frame = groups[key]
        if (axis is None or not frame or fact.get("plane_z") != 0 or not fact.get("dimension_point")
                or not fact.get("label_boxes") or len(fact.get("witnesses", [])) != 2
                or not fact.get("annotation_lines")):
            continue
        level = fact["dimension_point"][axis]
        if frame[axis] <= level <= frame[axis+2]:
            continue
        buckets.setdefault((view, axis, level < frame[axis]), []).append(key)

    for (_, axis, _), keys in buckets.items():
        for i, key in enumerate(keys):
            if key in moves:
                continue
            for other in keys[i+1:]:
                if other in moves:
                    continue
                a, b = working[key], working[other]
                x, y = a["dimension_point"][axis], b["dimension_point"][axis]
                if abs(x-y) < 1e-6 or not chain_cost({key: a, other: b}, [key])[1]:
                    continue
                pair = (key, other)
                before = chain_cost(working, pair)
                working[key], working[other] = _candidate(a, axis, y), _candidate(b, axis, x)
                after = chain_cost(working, pair)
                if (after[0] <= before[0] and after[1] < before[1] and after[2] <= before[2]
                        and not conflicts(working, texts, pair)
                        and clear_lane_obstacles(dimensions, working, pair,
                                                 dimensions.get("geometry", {}).get("annotation_lines", ()), circles)):
                    for k in pair:
                        point = list(dimensions[k]["dimension_point"])
                        point[axis] = working[k]["dimension_point"][axis]
                        moves[k] = point
                    break
                working[key], working[other] = a, b
    return moves


def diameter_text_anchor(fact):
    """Project the actual label center onto its diameter, removing the style's text gap."""
    points, boxes = fact.get("witnesses", []), fact.get("label_boxes", [])
    if len(points) != 2 or len(boxes) != 1:
        return None
    a, b = points
    length = math.dist(a, b)
    if length <= 1e-7:
        return None
    axis = [(b[i] - a[i]) / length for i in range(2)]
    box = boxes[0]
    along = sum(((box[i] + box[i + 2]) / 2 - a[i]) * axis[i] for i in range(2))
    return [a[i] + along * axis[i] for i in range(2)]


def _diameter_move(working, texts, handle, baseline):
    fact = working[handle]
    anchor = diameter_text_anchor(fact)
    if anchor is None or fact.get("plane_z") != 0:
        return None
    a, b = fact["witnesses"]
    length = math.dist(a, b)
    axis = [(b[i] - a[i]) / length for i in range(2)]
    box = fact["label_boxes"][0]
    width, height = box[2] - box[0], box[3] - box[1]
    clearance = min(width, height)
    span = abs(axis[0]) * width + abs(axis[1]) * height
    if clearance <= 1e-7:
        return None
    choices = []
    for lane in range(5):
        reach = span / 2 + 2 * clearance + lane * (span + clearance)
        for end, sign in ((a, -1), (b, 1)):
            point = [end[i] + sign * reach * axis[i] for i in range(2)]
            shift = [point[i] - anchor[i] for i in range(2)]
            moved = [value + shift[i % 2] for i, value in enumerate(box)]
            candidate = {**fact, "label_boxes": [moved], "annotation_lines": [[end, point], [a, b]]}
            working[handle] = candidate
            count = len(conflicts(working, texts, [handle]))
            if count < baseline:
                choices.append(((count, lane, math.dist(point, anchor)), point, candidate))
        if any(rank[0] == 0 for rank, _, _ in choices):
            break
    working[handle] = fact
    if choices:
        _, point, working[handle] = min(choices, key=lambda entry: entry[0])
        return point
    return None


def linear_slides(dimensions, texts, targets, circles, *, outside=False):
    """Try internal shifts first. Reserve short external leaders for narrow spans."""
    work = dict(dimensions)
    shifts = {}
    for key in sorted(targets):
        fact = work.get(key, {})
        normal = _normal_axis(fact)
        if (normal is None or fact.get("plane_z") != 0 or len(fact.get("label_boxes", [])) != 1
                or len(fact.get("witnesses", [])) != 2 or not conflicts(work, texts, [key])):
            continue
        axis = 1 - normal
        lo, hi = sorted(p[axis] for p in fact["witnesses"])
        box = fact["label_boxes"][0]
        step = box[normal+2] - box[normal]
        if step <= 1e-7:
            continue
        width = box[axis+2] - box[axis]
        if outside and hi - lo >= width + 4 * step:
            continue
        for n in range(1, 13):
            for sign in (-1, 1):
                delta = [0., 0.]
                delta[axis] = sign * n * step
                moved = [v + delta[i % 2] for i, v in enumerate(box)]
                if outside:
                    gap = lo - moved[axis+2] if sign < 0 else moved[axis] - hi
                    if not step <= gap <= 3 * step:
                        continue
                elif moved[axis] < lo + 2*step or moved[axis+2] > hi - 2*step:
                    continue
                if any(_crosses_circle(moved, c["center"], c["radius"]) for c in circles):
                    continue
                work[key] = {**fact, "label_boxes": [moved]}
                if not conflicts(work, texts, [key]):
                    shifts[key] = delta
                    break
                work[key] = fact
            if key in shifts:
                break
    return shifts


def choose_positions(dimensions, texts, targets, circles=(), *, bounds=None):
    working = dict(dimensions)
    positions = {}
    for handle in sorted(targets, key=lambda key: (-len(conflicts(working, texts, [key])),
                                                   working.get(key, {}).get("measurement", 0), key)):
        fact = working.get(handle, {})
        baseline = len(conflicts(working, texts, [handle]))
        if not baseline:
            continue
        if fact.get("axis") == "diametric":
            if point := _diameter_move(working, texts, handle, baseline):
                positions[handle] = point
            continue
        axis = _normal_axis(fact)
        if axis is None or fact.get("plane_z") != 0 or not fact.get("dimension_point") or not fact.get("label_boxes"):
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
        span = sorted(p[1 - axis] for p in fact["witnesses"])
        best = (baseline, float("inf"), float("inf"), True, float("inf"), current)
        move = None
        if bounds and (frame := bounds.get(handle)):
            # Last resort for crowded chains: lanes beyond this view's outline.
            levels = {edge + sign * step * lane for lane in (1, 2, 3, 4)
                      for edge, sign in ((frame[axis], -1), (frame[axis+2], 1))}
            levels.update(point + direction * step * lane for lane in range(5, 10)
                          for point, direction in ((a, -1), (b, 1)))
        for level in sorted(levels):
            if a <= level <= b:
                continue
            working[handle] = candidate = _candidate(fact, axis, level)
            count = len(conflicts(working, texts, [handle]))
            same_side = (current - mid) * (level - mid) > 0
            hits = circle_intersections(circles, axis, level, span, step / 3)
            edges = working.get("geometry", {}).get("annotation_lines", ())
            crossings = sum(_cuts(line, edge) for line in candidate["annotation_lines"] for edge in edges)
            rank = (count, hits, round(abs(level - mid) + crossings * step, 8),
                    crosses_text and same_side, abs(level - current), level)
            if count < baseline and rank < best:
                best, move = rank, candidate
        working[handle] = move or fact
        if move:
            positions[handle] = move["dimension_point"]
    return positions
