"""Read-only, bounded 2D previews of named DWG definitions for the library browser."""

from collections import defaultdict
from math import degrees, dist, isfinite, pi, tau
from time import monotonic


def _n(value):
    value = float(value)
    if not isfinite(value):
        raise ValueError("invalid coordinate")
    return f"{value:.12g}"


def _xy(point):
    return f"{_n(point[0])} {_n(point[1])}"


def _polyline(entity, stride):
    raw = entity.Coordinates
    if len(raw) > 512 * stride:
        raise ValueError("polyline too large")
    points = [raw[i:i+2] for i in range(0, len(raw), stride)]
    if entity.Closed:
        points.append(points[0])
    path = ["M" + _xy(points[0])]
    for i, (a, b) in enumerate(zip(points, points[1:])):
        bulge = float(entity.GetBulge(i)) if stride == 2 else 0
        if abs(bulge) < 1e-10:
            path.append("L" + _xy(b))
        else:
            r = _n(dist(a, b) * (1 + bulge**2) / (4 * abs(bulge)))
            path.append(f"A{r} {r} 0 {int(abs(bulge) > 1)} {int(bulge > 0)} {_xy(b)}")
    return "".join(path)


def _shape(entity, kind):
    if kind == "AcDbLine":
        return f"M{_xy(entity.StartPoint)}L{_xy(entity.EndPoint)}"
    if kind == "AcDbCircle":
        x, y = entity.Center[:2]
        radius = entity.Radius
        r = _n(radius)
        return (f"M{_xy((x-radius, y))}A{r} {r} 0 1 1 {_xy((x+radius, y))}"
                f"A{r} {r} 0 1 1 {_xy((x-radius, y))}")
    if kind == "AcDbArc":
        r = _n(entity.Radius)
        large = int((entity.EndAngle - entity.StartAngle) % tau > pi)
        sweep = int(entity.Normal[2] >= 0)
        return f"M{_xy(entity.StartPoint)}A{r} {r} 0 {large} {sweep} {_xy(entity.EndPoint)}"
    if kind in ("AcDbPolyline", "AcDb3dPolyline"):
        return _polyline(entity, 2 if kind == "AcDbPolyline" else 3)
    if kind in ("AcDbSolid", "AcDbTrace"):
        raw = entity.Coordinates
        return "M" + "L".join(_xy(raw[i:i+2]) for i in (0, 3, 9, 6)) + "Z"
    return None


def block_preview(block, deadline):
    lines, fills, labels = [], [], []
    partial = False
    length = 0
    for index, entity in enumerate(block):
        if index >= 600 or length > 60000 or monotonic() > deadline:
            partial = True
            break
        try:
            kind = entity.ObjectName
            if not entity.Visible or kind == "AcDbPoint":
                continue
            if kind == "AcDbText":
                alignment = int(entity.Alignment)
                point = entity.TextAlignmentPoint if alignment else entity.InsertionPoint
                labels.append(dict(x=_n(point[0]), y=_n(point[1]), height=_n(entity.Height),
                                   rotation=_n(degrees(entity.Rotation)), text=str(entity.TextString)[:128],
                                   anchor={1: "middle", 2: "end", 4: "middle", 7: "middle", 8: "end",
                                           10: "middle", 11: "end", 13: "middle", 14: "end"}.get(alignment, "start")))
                continue
            path = _shape(entity, kind)
            if path:
                length += len(path)
                (fills if kind in ("AcDbSolid", "AcDbTrace") else lines).append(path)
            else:
                partial = True
        except Exception:
            # An unsupported COM property must not hide the rest of the definition.
            partial = True
    if lines or fills or labels:
        return dict(lines="".join(lines), fills="".join(fills), labels=labels, partial=partial)


def add_previews(app, rows, open_db):
    # Open each source once, exclusively from catalog results, never a client path.
    groups = defaultdict(list)
    for row in rows:
        groups[row["source"]].append(row)
    deadline = monotonic() + 15
    for source, group in groups.items():
        if monotonic() > deadline:
            break
        try:
            db = open_db(app, source)
        except Exception:
            continue
        for row in group:
            if monotonic() > deadline:
                break
            try:
                row["preview"] = block_preview(db.Blocks.Item(row["block_name"]), deadline)
            except Exception:
                continue
