"""Normalize model payloads and expand supported parametric features."""

import math
from copy import deepcopy

from cad_axis_layout import expand_axis_layouts
from cad_geometry_checks import DECLARED_RELATIONS, rounded_rectangle_geometry
from cad_spatial_relations import SPATIAL_RULES
from cad_plan_contract import (
    MAX_PLAN_FEATURES, OPERATION_CONTRACTS, VIEW_BOUND_OPERATION_KINDS, CadPlanV2, _CENTERLINE_KINDS, _CIRCLE_FEATURE_KINDS, _DIMENSION_KINDS, _POLYLINE_FEATURE_KINDS,
    _TEXT_KINDS, pattern_members, collect_requirement_fields, _TEXT_KIND_BY_ROLE, _as_list, _finite_point, _reference_list,
)


def _append_unique(values, additions):
    for item in additions:
        if isinstance(item, str) and item and item not in values:
            values.append(item)


def _pattern_locations(geometry, feature_id, point_field):
    if "grid" not in geometry:
        points = geometry.get(point_field)
        if not isinstance(points, list) or not 0 < len(points) < MAX_PLAN_FEATURES or not all(map(_finite_point, points)):
            raise ValueError(f"阵列 {feature_id} 的 {point_field} 必须是有效二维坐标列表。")
        return points
    if point_field in geometry:
        raise ValueError(f"阵列 {feature_id} 只能使用 grid 或 {point_field} 中的一种定位。")
    grid = geometry["grid"]
    if not isinstance(grid, dict) or set(grid) != {"x", "y"}:
        raise ValueError(f"阵列 {feature_id} 的 grid 必须包含 x 和 y 坐标列表。")
    xs, ys = grid["x"], grid["y"]
    if any(not isinstance(axis, list) or not axis for axis in (xs, ys)):
        raise ValueError(f"阵列 {feature_id} 的 grid 坐标列表不能为空。")
    if len(xs) * len(ys) >= MAX_PLAN_FEATURES:
        raise ValueError(f"阵列 {feature_id} 的展开实体数超出计划容量。")
    for axis in (xs, ys):
        if not all(_finite_point([value, 0]) for value in axis) or len(set(axis)) != len(axis):
            raise ValueError(f"阵列 {feature_id} 的 grid 坐标必须为不重复的有限数值。")
    return [[x, y] for y in ys for x in xs]


def _notched_plate_geometry(geometry, feature_id):
    origin = geometry.get("origin", [0, 0])
    width, height = geometry.get("width"), geometry.get("height")
    if not _finite_point(origin) or not _finite_point([width, height]) or min(width, height) <= 0:
        raise ValueError(f"阶梯板 {feature_id} 必须提供有效 origin、width 和 height。")
    edges = {
        "bottom": (width, height, False, lambda s, d: (s, d)),
        "right": (height, width, False, lambda s, d: (width - d, s)),
        "top": (width, height, True, lambda s, d: (s, height - d)),
        "left": (height, width, True, lambda s, d: (d, s)),
    }
    notches = geometry.get("notches", [])
    if not isinstance(notches, list):
        raise ValueError(f"阶梯板 {feature_id} 的 notches 必须为列表。")
    cuts = {edge: [] for edge in edges}
    boxes = []
    for notch in notches:
        edge = notch.get("edge") if isinstance(notch, dict) else None
        if not isinstance(edge, str) or edge not in edges:
            raise ValueError(f"阶梯板 {feature_id} 的缺口必须指定 bottom、right、top 或 left。")
        start, span, depth = notch.get("start"), notch.get("width"), notch.get("depth")
        length, max_depth, _, point_at = edges[edge]
        if not _finite_point([start, span]) or not _finite_point([depth, 0]) or not (
            span > 0 and 0 < start < start + span < length and 0 < depth < max_depth
        ):
            raise ValueError(f"阶梯板 {feature_id} 的 {edge} 缺口必须位于边内，且深度不能穿透对边。")
        end = start + span
        x1, y1 = point_at(start, 0)
        x2, y2 = point_at(end, depth)
        left, right = sorted((x1, x2))
        bottom, top = sorted((y1, y2))
        if any(left <= r and l <= right and bottom <= t and b <= top for l, b, r, t in boxes):
            raise ValueError(f"阶梯板 {feature_id} 的缺口彼此相交或相接。")
        boxes.append((left, bottom, right, top))
        cuts[edge].append((start, end, depth))
    points = []
    for edge, (length, _, reverse, point_at) in edges.items():
        points.append(point_at(length if reverse else 0, 0))
        for start, end, depth in sorted(cuts[edge], reverse=reverse):
            first, last = (end, start) if reverse else (start, end)
            points.extend((point_at(first, 0), point_at(first, depth), point_at(last, depth), point_at(last, 0)))
    return {"points": [[origin[0] + x, origin[1] + y] for x, y in points],
            "closed": True, "layer": geometry.get("layer"),
            **({"line_style": geometry["line_style"]} if "line_style" in geometry else {})}


def _normalize_features(data, warnings):
    features = []
    for raw in data.get("features", []):
        item = dict(raw)
        feature_kind = str(item.get("kind", "")).casefold()
        geometry = dict(item.get("geometry") or {})
        if "linetype" in geometry:
            alias = geometry.pop("linetype")
            style = geometry.get("line_style", alias)
            if (not isinstance(alias, str) or not alias.strip() or not isinstance(style, str)
                    or alias.strip().casefold() != style.strip().casefold()):
                raise ValueError(f"特征 {item['id']} 的 linetype 与 line_style 不一致或无效。")
            geometry["line_style"] = style.strip()
        if "layer" in item:
            layer = item.pop("layer")
            configured = geometry.get("layer") or (item.get("properties") or {}).get("layer")
            if configured is not None and configured != layer:
                raise ValueError(f"特征 {item['id']} 的 layer 与已有图层不一致。")
            if layer is not None:
                geometry["layer"] = layer
        if feature_kind in _CENTERLINE_KINDS:
            properties = item.get("properties") or {}
            if properties.get("layer"):
                geometry.setdefault("layer", properties["layer"])
            data.setdefault("operations", []).append({
                "id": item["id"], "kind": "centerline", "inputs": {"view": item.get("view")}, "parameters": geometry,
            })
            warnings.append(f"特征 {item['id']} 的中心线已改用同一视图和端点的中心线操作。")
            continue
        if feature_kind == "notched_plate":
            geometry = _notched_plate_geometry(geometry, item["id"])
            item["kind"] = "plate"
        elif feature_kind in {"rectangle", "rectangular_plate"}:
            if feature_kind == "rectangle":
                unknown = geometry.keys() - {"origin", "width", "height", "layer", "hatch_pattern", "line_style"}
                if unknown:
                    raise ValueError(f"矩形 {item['id']} 不支持字段：{', '.join(sorted(unknown))}。")
                sizes = [geometry.get(key) for key in ("width", "height")]
                if not _finite_point(geometry.get("origin", [0, 0])) or not all(
                    _finite_point([value, 0]) and value > 0 for value in sizes
                ):
                    raise ValueError(f"矩形 {item['id']} 需要有效的原点和正的宽、高。")
            vertices = geometry.pop("face_vertices", None)
            if vertices is not None:
                geometry["points"] = vertices
                geometry["closed"] = True
            else:
                origin = geometry.get("origin", [0, 0])
                width, height = geometry.get("width"), geometry.get("height")
                if _finite_point(origin) and isinstance(width, (int, float)) and isinstance(height, (int, float)):
                    x, y = origin
                    geometry["points"] = [[x, y], [x + width, y], [x + width, y + height], [x, y + height]]
                    geometry["closed"] = True
            item["kind"] = "polyline" if feature_kind == "rectangle" else "plate"
            warnings.append(f"特征 {item.get('id', '')} 的 {feature_kind} 已映射为二维闭合多段线。")
        elif feature_kind == "rounded_rectangle":
            origin = geometry.get("origin", [0, 0])
            width, height, radius = (geometry.get(key) for key in ("width", "height", "radius"))
            if not _finite_point(origin) or not all(_finite_point([value, 0]) for value in (width, height, radius)):
                raise ValueError(f"圆角矩形 {item['id']} 需要有效的 origin、width、height 和 radius。")
            points, bulges = rounded_rectangle_geometry(origin, width, height, radius)
            unknown = geometry.keys() - {"origin", "width", "height", "radius", "layer", "hatch_pattern", "line_style"}
            if unknown:
                raise ValueError(f"圆角矩形 {item['id']} 不支持字段：{', '.join(sorted(unknown))}。")
            options = {key: geometry[key] for key in ("layer", "hatch_pattern", "line_style") if key in geometry}
            geometry = {"points": points, "closed": True, "bulges": bulges, **options}
            item["kind"] = "profile"
        elif feature_kind == "through_hole":
            item["kind"] = "hole"
            warnings.append(f"特征 {item.get('id', '')} 的 through_hole 已映射为二维圆。")
        elif feature_kind in {"hole_pattern", "slot_pattern", "obround_slot_pattern"}:
            original_id = item["id"]
            is_hole = feature_kind == "hole_pattern"
            points = _pattern_locations(geometry, original_id, "centers" if is_hole else "origins")
            properties = {**(item.get("properties") or {}), "pattern": original_id}
            obround = feature_kind == "obround_slot_pattern" or properties.get("role") == "obround_slot"
            if (feature_kind == "slot_pattern" and properties.get("role") == "original_slot"
                    and str(properties.get("note", "")).startswith("原图长圆槽")):
                obround = True
                warnings.append(f"阵列 {original_id} 声明为原图长圆槽，使用两端相切半圆。")
            layer = geometry.get("layer") or properties.get("layer")
            if is_hole:
                diameter = geometry.get("diameter")
                if not _finite_point([diameter, 0]) or diameter <= 0:
                    raise ValueError(f"孔阵列 {original_id} 的 diameter 必须为正数。")
            else:
                width, height = geometry.get("width"), geometry.get("height")
                if not _finite_point([width, height]) or min(width, height) <= 0:
                    raise ValueError(f"槽阵列 {original_id} 的 width 和 height 必须为正数。")
            item["kind"] = "feature_group"
            item["geometry"] = {}
            features.append(item)
            for index, (x, y) in enumerate(points, 1):
                if is_hole:
                    member_geometry = {"center": [x, y], "radius": diameter / 2, "layer": layer}
                elif obround:
                    vertices, bulges = rounded_rectangle_geometry([x, y], width, height, min(width, height) / 2)
                    member_geometry = {"points": vertices, "bulges": bulges, "closed": True, "layer": layer}
                else:
                    member_geometry = {"points": [[x, y], [x + width, y], [x + width, y + height], [x, y + height]],
                                       "closed": True, "layer": layer}
                if "line_style" in geometry:
                    member_geometry["line_style"] = geometry["line_style"]
                features.append({
                    "id": f"{original_id}_{index}",
                    "kind": "hole" if is_hole else "polyline",
                    "view": item.get("view"),
                    "geometry": member_geometry,
                    "properties": properties if is_hole else {**properties, "role": "obround_slot" if obround else "rectangular_slot"},
                })
            warnings.append(f"阵列特征 {original_id} 已展开为 {len(points)} 个二维实体。")
            continue
        elif feature_kind == "section_path":
            line = geometry.pop("line", None)
            item["kind"] = "reference"
            if isinstance(line, list) and len(line) == 2:
                geometry["hidden_segments"] = [line]
            warnings.append(f"剖切路径 {item.get('id', '')} 保留为参考信息，剖视轮廓未生成。")
        if "diameter" in geometry:
            diameter = geometry.pop("diameter")
            if not _finite_point([diameter, geometry.get("radius", 0)]) or diameter <= 0:
                raise ValueError(f"特征 {item['id']} 的 diameter 需要有效正数，radius 需要有限数值。")
            if "radius" in geometry and not math.isclose(geometry["radius"] * 2, diameter, rel_tol=0, abs_tol=1e-7):
                raise ValueError(f"特征 {item.get('id', '')} 的 diameter 与 radius 不一致。")
            geometry.setdefault("radius", float(diameter) / 2)
            warnings.append(f"特征 {item.get('id', '')} 的 diameter 已换算为半径供二维圆编译。")
        if item.get("kind", "").casefold() == "hole_projection":
            item["kind"] = "reference"
            item.setdefault("properties", {}).setdefault("layer", "HIDDEN")
            warnings.append(f"特征 {item.get('id', '')} 的 hole_projection 已按 hidden_segments 编译为二维线段。")
        if item.get("kind", "").casefold() in _POLYLINE_FEATURE_KINDS:
            key = "points" if "points" in geometry else "vertices"
            points, bulges = geometry.get(key), geometry.get("bulges")
            closed = geometry.get("closed", item["kind"].casefold() != "polyline")
            if isinstance(points, list) and len(points) >= 2:
                repeated = closed and points[0] == points[-1]
                redundant_bulge = isinstance(bulges, list) and len(bulges) == len(points) and bulges[-1] == 0
                if repeated and (bulges is None or (isinstance(bulges, list) and len(bulges) == len(points) - 1) or redundant_bulge):
                    geometry[key] = points[:-1]
                    warnings.append(f"闭合特征 {item['id']} 的重复末点已去除，保留实际闭合边。")
                if redundant_bulge and (not closed or repeated):
                    geometry["bulges"] = bulges[:-1]
                if closed and not repeated and isinstance(bulges, list) and len(bulges) == len(points) - 1:
                    geometry["bulges"] = [*bulges, 0]
                    warnings.append(f"闭合特征 {item['id']} 的末点至首点未指定凸度，按直线闭合。")
        item["geometry"] = geometry
        features.append(item)
    return features


def _sheet_text(raw, *, infer=True):
    parameters = raw.get("parameters") or {}
    inputs = raw.get("inputs") or {}
    kind = str(raw.get("kind", "")).casefold()
    if inputs.get("coordinate_space") == "sheet" or parameters.get("coordinate_space") == "sheet":
        return True
    role = parameters.get("role")
    return (infer and kind in _TEXT_KINDS and not inputs.get("view")
            and (_TEXT_KIND_BY_ROLE.get(role, kind) if isinstance(role, str) else kind) in {"technical_note", "title_block"})


def _referenced_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from _referenced_strings(item)
    elif isinstance(value, dict):
        for item in value.values():
            yield from _referenced_strings(item)


def _normalize_operations(data, features, feature_ids, warnings, sheet_view):
    operations = []
    raw_operations = [*data.get("operations", []), *data.get("annotations", [])]
    output_references = set(_referenced_strings(data.get("requirements", [])))
    for raw in raw_operations:
        output_references.update(_referenced_strings([raw.get("inputs"), raw.get("depends_on")]))
    features_by_id = {feature["id"]: feature for feature in features}
    patterns = pattern_members(features)
    for raw in raw_operations:
        item = dict(raw)
        kind = str(item.get("kind", "")).casefold()
        inputs = dict(item.get("inputs") or {})
        parameters = dict(item.get("parameters") or {})
        description = parameters.pop("description", None)
        if isinstance(description, str) and description:
            data.setdefault("presentation", {}).setdefault("operation_descriptions", {})[item["id"]] = description
        targets = _as_list(inputs.get("targets"))
        if targets:
            refs = []
            _append_unique(refs, _as_list(inputs.get("feature")))
            _append_unique(refs, targets)
            inputs["feature_refs"] = refs
            inputs.pop("feature", None)
            inputs.pop("targets", None)
            warnings.append(f"操作 {item.get('id', '')} 的 targets 已作为引用关系保留；当前编译器不据此推导投影几何。")
        kind_aliases = {
            "aligned": "aligned_dimension", "rotated": "rotated_dimension", "angular": "angular_dimension",
            "radial": "radial_dimension", "diametric": "diametric_dimension",
            "sheet_title": "title_block", "sheet_note": "technical_note",
        }
        if kind == "linear_dimension":
            points = parameters.get("points") or inputs.get("points")
            if (not isinstance(points, list) or len(points) != 3 or not all(map(_finite_point, points))
                    or (points[0][0] != points[1][0] and points[0][1] != points[1][1])):
                raise ValueError(f"尺寸 {item['id']} 请用 aligned_dimension，或用 rotated_dimension 指定测量方向。")
            item["kind"] = kind = "aligned_dimension"
        if kind in kind_aliases:
            item["kind"] = kind_aliases[kind]
            kind = item["kind"]
            warnings.append(f"操作 {item.get('id', '')} 的 {raw.get('kind')} 已映射为 {kind}。")
        # Route only fields with a single declared owner. Leave aliases to their adapters.
        contract = OPERATION_CONTRACTS.get(kind)
        if contract:
            # Shorthand fields are consumed below before strict contract validation.
            shorthand = {"axis", "position"} if kind in _DIMENSION_KINDS else set()
            for name, dest, fields, other in (
                ("inputs", inputs, contract.inputs - contract.parameters, parameters),
                ("parameters", parameters, (contract.parameters | shorthand) - contract.inputs, inputs),
            ):
                for source in (other, item):
                    for key in sorted(fields.intersection(source) - {"kind"}):
                        value = source.pop(key)
                        if key in dest and dest[key] != value:
                            label = "文字插入点" if key == "insertion_point" else key
                            where = f"操作顶层与 {name}" if source is item else "inputs 与 parameters"
                            raise ValueError(f"操作 {item.get('id', '')} 的 {label}在 {where} 中不一致。")
                        dest[key] = value
                        warnings.append(f"操作 {item.get('id', '')} 的 {key} 已归一化为 {name}.{key}。")
        refs = []
        for key in ("feature_refs", "feature", "features", "related_features"):
            _append_unique(refs, _as_list(inputs.get(key)))
        if any(key in inputs for key in ("feature", "features", "related_features")):
            warnings.append(f"操作 {item.get('id', '')} 的 feature 引用字段已归一化为 feature_refs。")
        if refs and kind not in {"hatch"}:
            inputs["feature_refs"] = refs
        for key in ("feature", "features", "related_features"):
            if key in inputs and kind != "hatch":
                inputs.pop(key, None)
                warnings.append(f"操作 {item.get('id', '')} 的输入别名 {key} 已移除，引用统一保留在 feature_refs。")
        if kind == "hatch":
            boundaries = _as_list(inputs.get("boundaries"))
            _append_unique(boundaries, _as_list(inputs.get("feature")))
            _append_unique(boundaries, _as_list(inputs.get("boundary")))
            inputs["boundaries"] = boundaries
            inputs.pop("boundary", None)
        if kind == "cutting_line":
            if "source_view" in inputs and "view" not in inputs:
                inputs["view"] = inputs["source_view"]
            inputs.pop("source_view", None)
            inputs.pop("outline", None)
            if "section_view" in inputs:
                item["kind"] = kind = "section_mark"
                if "source_line" in parameters:
                    if "cutting_line" in parameters and parameters["cutting_line"] != parameters["source_line"]:
                        raise ValueError(f"操作 {item['id']} 的两条剖切线不一致。")
                    parameters["cutting_line"] = parameters.pop("source_line")
        if kind in {"text", "view_label", "technical_note", "title_block"}:
            inputs.pop("arrow", None)
            inputs.pop("coordinate_space", None)
            parameters.pop("coordinate_space", None)
            if sheet_view and _sheet_text(raw):
                inputs.setdefault("view", sheet_view)
        if kind in {"hidden_line", "hidden_lines"} and "segments" in parameters:
            segments = parameters.pop("segments")
            lines = [
                {"start": segment[0], "end": segment[1]}
                if isinstance(segment, (list, tuple)) and len(segment) == 2 else segment
                for segment in segments
            ] if isinstance(segments, list) else segments
            if "lines" in parameters and parameters["lines"] != lines:
                raise ValueError(f"隐藏线操作 {item['id']} 的 lines 与 segments 不一致。")
            parameters["lines"] = lines
            warnings.append(f"操作 {item.get('id', '')} 的 segments 已归一化为 lines。")
        if kind == "section_mark" and "cutting_line" in parameters:
            cut = parameters.pop("cutting_line")
            if not isinstance(cut, list) or len(cut) != 2 or not all(_finite_point(p) for p in cut):
                raise ValueError(f"操作 {item['id']} 的 cutting_line 需要两个有限坐标点。")
            if "lines" in parameters and parameters["lines"] != [{"start": cut[0], "end": cut[1]}]:
                raise ValueError(f"操作 {item['id']} 的 cutting_line 与 lines 不一致。")
            for key, point in zip(("start", "end"), cut):
                if parameters.setdefault(key, point) != point:
                    raise ValueError(f"操作 {item['id']} 的 cutting_line 与 {key} 不一致。")
        if kind == "cutting_line":
            item["kind"] = "section_mark"
            kind = "section_mark"
            cutting_line = parameters.pop("cutting_line", None)
            cutting_line = cutting_line or parameters.pop("source_line", None)
            display_segments = parameters.pop("display_segments", None)
            if display_segments:
                parameters["lines"] = display_segments
            elif cutting_line and len(cutting_line) == 2:
                parameters["lines"] = [{"start": cutting_line[0], "end": cutting_line[1]}]
            if cutting_line and len(cutting_line) == 2:
                parameters["label_start"], parameters["label_end"] = cutting_line
            end_labels = parameters.pop("end_labels", None)
            parameters["label"] = parameters.get("label") or ("-".join(end_labels) if end_labels else None)
            parameters.pop("viewing_direction", None)
            parameters.pop("arrows", None)
            parameters.pop("reuse_section_definition", None)
            if item.get("outputs"):
                item["outputs"] = []
                warnings.append(f"操作 {item.get('id', '')} 的剖切符号输出由编译器生成，已忽略模型声明的扁平 output 列表。")
            warnings.append(f"操作 {item.get('id', '')} 的 cutting_line 已映射到 section_mark。")
        if kind in {"dimensions", "texts"}:
            entries = parameters.get(kind, [])
            generated = []
            for index, entry in enumerate(entries, 1):
                entry = dict(entry)
                if kind == "dimensions":
                    points = entry.get("points")
                    if entry.get("status") == "proposed":
                        warnings.append(f"标注 {item.get('id', '')}_{index} 依赖提议的孔位，保留为待确认标注。")
                    elif isinstance(points, list) and len(points) in {2, 3, 4} and all(_finite_point(point) for point in points):
                        dimension_kind = entry.get("kind", "aligned")
                        generated.append({"id": f"{item['id']}_{index}", "kind": f"{dimension_kind}_dimension",
                                          "inputs": {"view": inputs.get("view")},
                                          "parameters": {"kind": dimension_kind, "points": points,
                                                         "layer": entry.get("layer", parameters.get("layer"))}})
                    else:
                        warnings.append(f"標注 {item.get('id', '')}_{index} 缺少已確認的二维坐标，已保留为待处理标注。")
                else:
                    point = entry.get("insertion_point")
                    if _finite_point(point) and isinstance(entry.get("content"), str) and isinstance(entry.get("height"), (int, float)):
                        generated.append({"id": f"{item['id']}_{index}", "kind": _TEXT_KIND_BY_ROLE.get(entry.get("role"), "text"),
                                          "inputs": {"view": "sheet_space" if parameters.get("coordinate_space") == "sheet" else inputs.get("view")},
                                          "parameters": {key: entry[key] for key in ("content", "insertion_point", "height", "layer", "style") if key in entry}})
            operations.extend(generated)
            if kind == "dimensions" and len(generated) < len(entries):
                data.setdefault("presentation", {}).setdefault("deferred_annotations", []).append(
                    {"operation_id": item.get("id"), "kind": kind,
                     "items": [entry for entry in entries if entry.get("status") == "proposed"
                               or not isinstance(entry.get("points"), list)]}
                )
            warnings.append(f"操作 {item.get('id', '')} 的 {kind} 已拆分为可单独校验的标注操作。")
            continue
        if kind == "draw_features":
            item["kind"] = "feature_group"
            inputs = {"view": inputs.get("view"), "features": _as_list(inputs.get("features"))}
            parameters = {key: parameters[key] for key in ("layer", "linetype") if key in parameters}
            warnings.append(f"操作 {item.get('id', '')} 的 draw_features 作为任务依赖组处理，实际几何来自 features。")
        unsupported_dependency_kinds = {
            "closed_polyline", "circles_from_features", "project_outline", "section_outline", "centerlines",
            "project_visible", "project_section", "section_line",
        }
        if kind in unsupported_dependency_kinds:
            refs = []
            for key in ("feature", "features", "feature_refs"):
                _append_unique(refs, _as_list(inputs.get(key)))
            item["kind"] = "feature_group"
            kind = "feature_group"
            inputs = {"features": [ref for ref in refs if ref in feature_ids]}
            parameters = {}
            warnings.append(f"操作 {item.get('id', '')} 的 {raw.get('kind')} 暂无独立投影编译，保留为依赖记录。")
        if kind in _CENTERLINE_KINDS and "points" in parameters:
            segments = [parameters.pop("points")]
            if "segments" in parameters and parameters["segments"] != segments:
                raise ValueError(f"中心线操作 {item.get('id', '')} 的 points 与 segments 不一致。")
            parameters["segments"] = segments
            warnings.append(f"操作 {item.get('id', '')} 的 points 已按原坐标归一化为 segments。")
        if kind in _CENTERLINE_KINDS and inputs.get("feature_refs"):
            # Keep declared groups symbolic. Older drafts sometimes only tagged their members.
            expanded_refs = []
            for ref in inputs["feature_refs"]:
                _append_unique(expanded_refs, [ref] if ref in feature_ids else patterns.get(ref, [ref]))
            inputs["feature_refs"] = expanded_refs
            targets = _as_list((raw.get("inputs") or {}).get("targets"))
            unresolved_refs = [ref for ref in expanded_refs if ref not in feature_ids]
            if (targets or unresolved_refs) and not parameters.get("segments"):
                item["kind"] = "feature_group"
                kind = "feature_group"
                inputs = {"features": [ref for ref in expanded_refs if ref in feature_ids]}
                parameters = {}
                warnings.append(f"操作 {item.get('id', '')} 的中心线引用已保留为依赖；未生成未验证的轴线。")
        outputs = item.get("outputs")
        if kind in _CENTERLINE_KINDS and isinstance(outputs, list) and outputs and all(isinstance(output, str) for output in outputs):
            segments = parameters.get("segments")
            count = len(segments) if isinstance(segments, list) and segments else 2 * len(_as_list(inputs.get("feature_refs")))
            if len(outputs) != count and not output_references.intersection(outputs):
                item["outputs"] = []
                warnings.append(f"中心线 {item['id']} 生成 {count} 条线段，逐段输出编号由编译器生成。")
        if kind in _DIMENSION_KINDS:
            input_points = inputs.get("points")
            if input_points is not None:
                if "points" in parameters and parameters["points"] != input_points:
                    raise ValueError(f"尺寸 {item['id']} 的 inputs.points 与 parameters.points 不一致。")
                parameters.setdefault("points", input_points)
            dimension_type = parameters.pop("type", None)
            if dimension_type:
                if ("kind" in parameters and parameters["kind"] != dimension_type
                        or kind != "dimension" and kind != f"{dimension_type}_dimension"):
                    raise ValueError(f"尺寸 {item['id']} 的 type 与 kind 不一致。")
                parameters.setdefault("kind", dimension_type)
            display_label = parameters.pop("label", None)
            display_text = parameters.pop("text", None)
            if display_label is not None or display_text is not None:
                warnings.append(f"尺寸 {item['id']} 使用 AutoCAD 根据几何点计算的测量值。")
            dimension_kind = parameters.get("kind", kind.removesuffix("_dimension"))
            points = parameters.get("points")
            if dimension_kind in {"radial", "diametric"} and (points is None or
                    isinstance(points, list) and len(points) == 1 and _finite_point(points[0])):
                candidates = []
                for feature in features:
                    if feature["kind"].casefold() not in _CIRCLE_FEATURE_KINDS or (
                            inputs.get("view") and feature.get("view") != inputs["view"]):
                        continue
                    shape = feature["geometry"]
                    center = shape.get("center") or (shape.get("points") or [None])[0]
                    radius = shape.get("radius")
                    if (_finite_point(center) and _finite_point([radius, 0]) and radius > 0
                            and (feature["id"] in refs if refs else points and center == points[0])):
                        candidates.append((center, radius))
                if len(candidates) == 1:
                    (x, y), radius = candidates[0]
                    parameters["points"] = [[x - radius if dimension_kind == "diametric" else x, y], [x + radius, y]]
                elif refs or points:
                    raise ValueError(f"尺寸 {item['id']} 无法唯一匹配本视图的圆，请引用一个圆形特征或提供两个有效测量点。")
            inputs = {key: value for key, value in inputs.items() if key == "view"}
            points = parameters.get("points")
            default_kind = "aligned" if kind == "dimension" else kind.removesuffix("_dimension")
            if "type" in parameters:
                alias = parameters.pop("type")
                if alias not in ("aligned", "rotated", "angular", "radial", "diametric"):
                    raise ValueError(f"尺寸操作 {item.get('id', '')} 的 type 无效。")
                if (("kind" in parameters and parameters["kind"] != alias)
                        or (kind != "dimension" and default_kind != alias)):
                    raise ValueError(f"尺寸操作 {item.get('id', '')} 的 type 与 kind 不一致。")
                parameters["kind"] = alias
                warnings.append(f"操作 {item.get('id', '')} 的尺寸 type 已归一化为 kind。")
            dimension_kind = parameters.get("kind", default_kind)
            if "axis" in parameters and dimension_kind in ("aligned", "rotated"):
                axis = parameters.pop("axis")
                if axis not in ("x", "y", "horizontal", "vertical"):
                    raise ValueError(f"尺寸操作 {item.get('id', '')} 的 axis 必须是 x、y、horizontal 或 vertical。")
                expected_rotation = 0 if axis in ("x", "horizontal") else math.pi / 2
                rotation = parameters.get("rotation", expected_rotation)
                if (not _finite_point([rotation, 0])
                        or not math.isclose(math.remainder(rotation - expected_rotation, math.pi), 0, abs_tol=1e-9)):
                    raise ValueError(f"尺寸操作 {item.get('id', '')} 的 axis 与 rotation 不一致。")
                parameters.update(kind="rotated", rotation=rotation)
                dimension_kind = "rotated"
                warnings.append(f"操作 {item.get('id', '')} 的 axis 已归一化为旋转尺寸的 rotation。")
            if "position" in parameters and dimension_kind in ("aligned", "rotated"):
                position = parameters.pop("position")
                if (not isinstance(points, list) or len(points) not in (2, 3)
                        or not all(_finite_point(point) for point in points) or not _finite_point(position)):
                    raise ValueError(f"尺寸操作 {item.get('id', '')} 需要两个有效测量点和尺寸线位置。")
                if len(points) == 3 and points[2] != position:
                    raise ValueError(f"尺寸操作 {item.get('id', '')} 的第三点与 position 不一致。")
                points = parameters["points"] = [*points[:2], position]
                warnings.append(f"操作 {item.get('id', '')} 的 position 已归一化为 points 的第三个点。")
        if kind == "hole_diameter_dimension" or (
                kind in _DIMENSION_KINDS and dimension_kind in ("diametric", "radial")):
            positions = []
            if "position" in parameters:
                positions.append(parameters.pop("position"))
            if kind != "hole_diameter_dimension" and isinstance(points, list) and len(points) == 3:
                positions.append(points[2])
                points = parameters["points"] = points[:2]
            if positions:
                position = positions[0]
                if not _finite_point(position) or any(candidate != position for candidate in positions[1:]) or (
                        "text_position" in parameters and parameters["text_position"] != position):
                    raise ValueError(f"尺寸操作 {item.get('id', '')} 的文字位置不一致或坐标无效。")
                parameters["text_position"] = position
                warnings.append(f"操作 {item.get('id', '')} 的尺寸文字位置已保留，测量点保持不变。")
        if kind in _DIMENSION_KINDS:
            # Prefer the explicitly referenced circle when the witnesses are rounded.
            target = features_by_id.get(refs[0]) if len(refs) == 1 else None
            if dimension_kind == "diametric" and target and target["kind"].casefold() in _CIRCLE_FEATURE_KINDS:
                circle = target["geometry"]
                center = circle.get("center") or (circle.get("points") or [None])[0]
                radius = circle.get("radius")
                if points is not None and _finite_point(center) and _finite_point([radius, 0]):
                    if (not isinstance(points, list) or len(points) != 2 or not all(_finite_point(point) for point in points)):
                        raise ValueError(f"尺寸操作 {item['id']} 的直径测量点必须是两个二维点。")
                    first, second = points
                    midpoint = [(a + b) / 2 for a, b in zip(first, second)]
                    if math.dist(center, midpoint) > 0.01 or abs(math.dist(first, second) / 2 - radius) > 0.01:
                        raise ValueError(f"尺寸操作 {item['id']} 的测量点与引用圆 {target['id']} 不一致。")
                item["kind"] = kind = "hole_diameter_dimension"
                inputs["feature_refs"] = [target["id"]]
                parameters.pop("points", None)
                parameters.pop("kind", None)
                warnings.append(f"操作 {item['id']} 的直径按引用圆 {target['id']} 的几何测量。")
        if kind in _DIMENSION_KINDS:
            if not isinstance(points, list) or any(not _finite_point(point) for point in points):
                raise ValueError(f"尺寸操作 {item.get('id', '')} 需要有效的 parameters.points 二维坐标列表。"
                                 "已有几何可用 anchored_dimension 和 inputs.anchors 引用测量点。")
            for key in ("expected_value", "text_prefix", "status"):
                if key in parameters:
                    parameters.pop(key)
                    warnings.append(f"操作 {item.get('id', '')} 的 {key} 不属于尺寸创建参数，验收信息保留在 requirements。")
        if kind in {"text", "view_label", "technical_note", "title_block"}:
            if "point" in parameters:
                if "insertion_point" in parameters and parameters["point"] != parameters["insertion_point"]:
                    raise ValueError(f"操作 {item.get('id', '')} 的 point 与 insertion_point 不一致。")
                parameters["insertion_point"] = parameters.pop("point")
                warnings.append(f"操作 {item.get('id', '')} 的 point 已映射为 insertion_point。")
            elif "point" in parameters:
                parameters.pop("point", None)
            role = parameters.pop("role", None)
            if role:
                item["kind"] = _TEXT_KIND_BY_ROLE.get(role, kind)
                kind = item["kind"]
                warnings.append(f"操作 {item.get('id', '')} 的文字 role={role} 已映射到 {kind}。")
            if kind == "text":
                layer = str(parameters.get("layer", "")).strip().upper()
                if layer in {"TITLE", "TITLE_BLOCK"}:
                    item["kind"] = "title_block"
                elif layer in {"NOTE", "TECHNICAL_NOTE"}:
                    item["kind"] = "technical_note"
                elif layer == "VIEW_LABEL":
                    item["kind"] = "view_label"
            if parameters.pop("alignment", None) is not None:
                warnings.append(f"操作 {item.get('id', '')} 的 alignment 暂无 AutoCAD 文字对齐编译，按 insertion_point 创建。")
        if kind in {"centerline", "center_line"}:
            if "linetype" in parameters:
                parameters.pop("linetype")
                warnings.append(f"操作 {item.get('id', '')} 的 linetype 属性尚未编译，几何仍按 layer 创建。")
        if kind in {"hidden_line", "hidden_lines"} and "linetype" in parameters:
            parameters.pop("linetype")
            warnings.append(f"操作 {item.get('id', '')} 的 linetype 属性尚未编译，几何仍按 layer 创建。")
        if kind in {"hidden_line", "hidden_lines"}:
            if inputs.get("feature_refs") and not parameters.get("lines"):
                item["kind"] = "feature_group"
                kind = "feature_group"
                inputs = {"features": [ref for ref in _reference_list(inputs.get("feature_refs", [])) if ref in feature_ids]}
                parameters = {}
                warnings.append(f"操作 {item.get('id', '')} 的 hidden_lines 暂无特征投影编译，保留为依赖记录。")

            for key in ("extent", "x_positions", "merge_coincident", "draw_above_hatch"):
                if key in parameters:
                    parameters.pop(key, None)
                    warnings.append(f"操作 {item.get('id', '')} 的 {key} 尚未接入二维线段编译。")
            inputs.pop("outline", None)
            inputs.pop("target", None)
            inputs.pop("align_with", None)
        if kind in {"aligned_dimension", "angular_dimension", "radial_dimension", "diametric_dimension"}:
            inputs = {key: value for key, value in inputs.items() if key in {"view", "feature_refs"}}
            for key in ("leader_end", "prefix", "suffix", "reference", "avoid", "measure_axis", "extension_reference", "extension_reference_projection", "defer_until_parameter_confirmed"):
                parameters.pop(key, None)

        if kind == "hatch":
            for key in ("scale", "angle", "angle_deg", "spacing", "associative", "islands", "exclude_voids"):
                if key in parameters:
                    parameters.pop(key)
                    warnings.append(f"操作 {item.get('id', '')} 的 hatch 参数 {key} 尚未接入 AutoCADMCP。")
        item["inputs"] = {key: value for key, value in inputs.items() if value is not None}
        item["parameters"] = parameters
        operations.append(item)
    return operations


def _normalize_requirements(data, warnings):
    requirements = []
    for raw in data.get("requirements", []):
        item = collect_requirement_fields(raw)
        kind = str(item.get("kind", "")).casefold()
        item["kind"] = kind
        expected = item["expected"]
        if kind == "circle":
            if "diameter" not in expected and "expected_value" in item:
                expected["diameter"] = item["expected_value"]
            item["kind"] = "feature_geometry"
            if "expected_value" in item:
                item.pop("expected_value")
            warnings.append(f"验收规则 {item.get('id', '')} 的 circle 已转为 feature_geometry。")
        elif kind in {"centerline", "hidden_line", "cutting_line", "hatch", "projection_alignment",
                      "projection_check", "section_check", "linework_check", "annotation_check",
                      "geometry_check", "confirmation_gate"}:
            original_kind = kind
            item["kind"] = "deferred"
            item.setdefault("severity", "warning")
            expected = {"deferred_check": original_kind, **expected}
            warnings.append(f"验收规则 {item.get('id', '')} 的 {original_kind} 尚未执行验证，已保留为待处理项。")
        elif kind == "text":
            expected.setdefault("content", expected.get("value", ""))
            item["kind"] = "text"
        elif kind in DECLARED_RELATIONS or kind in SPATIAL_RULES:
            item["kind"] = kind
            if kind == "linear_dimension_relation" and "anchors" not in expected and {"start", "end"} <= expected.keys():
                expected["anchors"] = [expected.pop("start"), expected.pop("end")]
            if kind == "feature_presence_relation" and "entity_type" not in expected and "type" in expected:
                expected["entity_type"] = expected.pop("type")
        elif kind not in {"entity_exists", "text", "dimension", "feature_geometry", "layer_exists", "view_exists", "projection_alignment", "deferred"}:
            original_kind = item["kind"]
            item["kind"] = "deferred"
            expected = {"deferred_check": original_kind, **expected}
            item.setdefault("severity", "warning")
            warnings.append(f"验收规则 {item.get('id', '')} 的 {original_kind} 尚未实现，已标记为 deferred。")
        if item["kind"] == "deferred":
            item.setdefault("severity", "warning")
        if item["kind"] == "dimension" and "value" not in expected:
            if "diameter" in expected:
                expected["value"] = expected["diameter"]
            elif "expected_value" in expected:
                expected["value"] = expected.pop("expected_value")
        item["expected"] = expected
        requirements.append(item)
    return requirements


def _check_draft_structure(data):
    """Validate containers before aliases, expansion and derived IDs access their members."""
    problems = []
    for section, fields in (("features", ("geometry", "properties")), ("views", ()),
                            ("operations", ("inputs", "parameters")), ("annotations", ("inputs", "parameters")),
                            ("requirements", ("expected",))):
        rows = data.get(section, [])
        if not isinstance(rows, list):
            problems.append(f"{section} 需要对象列表")
            continue
        for index, row in enumerate(rows):
            path = f"{section}.{index}"
            if not isinstance(row, dict):
                problems.append(f"{path} 需要对象")
                continue
            for key in (("kind",) if section == "requirements" else ("id", "kind")):
                if not isinstance(row.get(key), str) or not row[key].strip():
                    problems.append(f"{path}.{key} 需要非空字符串")
            for key in fields:
                if key in row and not isinstance(row[key], dict):
                    problems.append(f"{path}.{key} 需要对象")
    for key in ("coordinate_system", "presentation"):
        if key in data and not isinstance(data[key], dict):
            problems.append(f"{key} 需要对象")
    if problems:
        raise ValueError("计划结构需要修正：\n" + "\n".join(problems[:20]))


def normalize_plan_payload(value, warnings=None, *, axis_checks=None):
    """Normalize common model aliases into the executable v2 vocabulary."""
    warnings = warnings if warnings is not None else []
    if isinstance(value, CadPlanV2):
        return value
    data = deepcopy(value or {})
    if not isinstance(data, dict):
        return data
    _check_draft_structure(data)
    expand_axis_layouts(data, axis_checks if axis_checks is not None else [])
    coordinates = data.get("coordinate_system") or {}
    if coordinates:
        identity_axes = coordinates.get("model_axes") in (None, [], [[1, 0], [0, 1]]) and coordinates.get("view_axes") in (None, [], [[1, 0], [0, 1]]) and coordinates.get("sheet_axes") in (None, [], [[1, 0], [0, 1]])
        zero_origins = all(coordinates.get(key, [0, 0]) == [0, 0] for key in ("model_origin", "view_origin", "sheet_origin"))
        if not identity_axes or not zero_origins:
            raise ValueError("当前仅支持默认二维坐标变换；计划包含非默认坐标系，需用户确认转换后再提交。")
        coordinates.pop("model_axes", None)
        coordinates.pop("view_axes", None)
        coordinates.pop("sheet_axes", None)
        data["coordinate_system"] = coordinates
        warnings.append("坐标系标签已保留，单位轴已归一化为默认二维图纸坐标。")
    source_operations = [*data.get("operations", []), *data.get("annotations", [])]
    for view in data.get("views", []):
        if isinstance(view, dict) and view.get("coordinate_space") == "sheet":
            if view.get("origin") == [0, 0]:
                view.pop("origin")
            if type(view.get("scale")) in (int, float) and view["scale"] == 1:
                view.pop("scale")
    if any((raw.get("inputs") or {}).get("coordinate_space") == "sheet"
            or (raw.get("parameters") or {}).get("coordinate_space") == "sheet"
            for raw in source_operations):
        if not any(view.get("coordinate_space") == "sheet" for view in data.get("views", [])):
            data.setdefault("views", []).append({"id": "sheet_space", "kind": "sheet", "coordinate_space": "sheet"})
            warnings.append("图纸坐标文字已绑定到自动补充的 sheet_space 视图，坐标值保持不变。")
    sheet_view = None
    if any(_sheet_text(raw, infer=bool(data.get("views"))) for raw in source_operations):
        views = data.setdefault("views", [])
        sheet_view = next((view["id"] for view in views if view.get("coordinate_space") == "sheet"), None)
        if not sheet_view:
            used = {view.get("id") for view in views}
            sheet_view = "sheet_space"
            while sheet_view in used:
                sheet_view += "_"
            views.append({"id": sheet_view, "kind": "sheet", "coordinate_space": "sheet"})
            warnings.append("未绑定视图的图纸级说明和标题使用图纸坐标，保持原标注位置。")
    features = _normalize_features(data, warnings)
    data["features"] = features
    feature_ids = {item.get("id") for item in features}
    view_ids = [view.get("id") for view in data.get("views", []) if isinstance(view, dict) and view.get("id")]
    model_views = [view["id"] for view in data.get("views", []) if isinstance(view, dict)
                   and view.get("id") and view.get("coordinate_space") != "sheet" and view.get("kind") != "sheet"]
    if view_ids:
        default_view = (model_views or view_ids)[0]
        for item in features:
            if not item.get("view"):
                item["view"] = default_view

    operations = _normalize_operations(data, features, feature_ids, warnings, sheet_view)
    if len(view_ids) == 1:
        for item in operations:
            if item["kind"].casefold() in VIEW_BOUND_OPERATION_KINDS and not item["inputs"].get("view"):
                item["inputs"]["view"] = default_view
    data["operations"] = operations
    data["annotations"] = []

    requirements = _normalize_requirements(data, warnings)
    data["requirements"] = requirements
    if warnings:
        data.setdefault("presentation", {})["normalization_warnings"] = list(dict.fromkeys(warnings))
    return data
