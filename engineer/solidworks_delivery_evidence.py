"""Version-bound SolidWorks measurements shared by part, assembly and delivery checks."""

from collections import defaultdict
import json
from pathlib import Path
import re

from engineering_tasks import digest
from solidworks_tools import inspect_saved_models, same_document


def normalize(value):
    return re.sub(r"[\s_-]", "", value or "").casefold()


def part_targets(job):
    return [job["id"], job["filename"], Path(job["filename"]).stem, *job.get("targets", ())]


def motion_interface_parts(assembly):
    """Only interface measurements need local part geometry at a sampled pose."""
    return {binding[side]["part"] for binding in assembly.get("interfaces", ())
            for side in ("left", "right") if binding.get(side)}


def full_sections(assembly=False):
    return ["geometry", "dimensions", "features", "mass", "properties",
            "interference" if assembly else "material"]


def required_sections(rules, assembly=False):
    ops = {rule["op"] for rule in rules}
    sections = ["geometry", "dimensions"]
    if "mass" in ops or assembly and "volume_mm3" in ops:
        sections.append("mass")
    if assembly and "interference" in ops:
        sections.append("interference")
    if not assembly and "material" in ops:
        sections.append("material")
    return sections


def inventory_request(reference, sections, *, full_part=False, components=False, complete=False):
    extra = {("identity", None): ("get_model_info", {}, (), None)}
    if complete:
        # Stage previews normally stop at 70 features. Collect the full saved tree for acceptance.
        extra["features", None] = ("list_features", {"input_data": {"max_assembly_depth": 0}}, ("features",), None)
    if complete and full_part:
        extra["topology", None] = ("inspect_geometry", {"input_data": {
            "bodies": True, "faces": {"limit": 2000}, "edges": {"limit": 2000}}}, (), None)
    elif full_part:
        extra["topology", None] = ("inspect_geometry", {"input_data": {
            "bodies": False, "faces": {"type": "cylinder", "limit": 2000},
            "edges": {"curve": "circle", "limit": 2000}}}, (), None)
        extra["planes", None] = ("list_faces", {"input_data": {"type": "plane", "limit": 2000}}, (), None)
    if components:
        extra["assembly", None] = ("list_components", {}, (), None)
    return {"reference": reference, "sections": sections, "persist": False, "isolated": True,
            "dimension_features": [], "extra_queries": extra}


def native_cache(reference, checks):
    """Only import measured values from a successful, version-matched saved-copy query."""
    for check in checks:
        receipt = check.get("evidence") or {}
        result = check.get("result") or {}
        if (receipt.get("method") != "saved_copy" or receipt.get("digest") != reference["digest"]
                or not same_document(receipt.get("path"), reference["path"]) or result.get("status") != "success"):
            continue
        if reference.get("dependencies") and receipt.get("dependencies") != reference["dependencies"]:
            continue
        geometry = result.get("measured") or {}
        if not geometry:
            continue
        cache = {("geometry", None): (geometry, len(geometry))}
        interference = geometry.get("interference") or {}
        if interference.get("scope") == "whole assembly" and interference.get("interference_count") is not None:
            cache["interference", None] = (interference, len(interference))
        return cache
    return {}


def _feature_shapes(raw):
    """Ignore transient face IDs and ordering. Never compare against a nominal dimension."""
    topology = raw.get("topology") or {}
    shapes = defaultdict(list)
    for section in (topology.get("faces"), raw.get("planes")):
        if not section or section.get("truncated"):
            return {}
        for face in section.get("faces", ()):
            name = face.get("feature")
            if not name:
                continue
            if face.get("fitted"):
                shapes[name].append(None)
                continue
            keys = ("role", "radius_mm", "axis", "axis_point_mm", "normal", "point_mm", "box_mm", "area_mm2")
            if not face.get("box_mm") or not (face.get("axis") or face.get("normal")):
                shapes[name].append(None)
                continue
            shapes[name].append(json.dumps([face.get(k) for k in keys], sort_keys=True))
    return {k: sorted(v) for k, v in shapes.items() if None not in v}


def bind_features(reference, raw, hints, previous):
    locators, changes = defaultdict(list), []
    current, original = {}, {}
    if previous and previous["digest"] != reference["digest"]:
        old = previous["raw"]
        config = (raw.get("identity") or {}).get("model_info", {}).get("configuration")
        if (not raw.get("error") and not old.get("error") and config
                and config == (old.get("identity") or {}).get("model_info", {}).get("configuration")):
            current, original = _feature_shapes(raw), _feature_shapes(old)
    for hint in hints:
        if not same_document(hint["path"], reference["path"]):
            continue
        feature = hint["feature"]
        if hint["digest"] != reference["digest"]:
            signature = original.get(feature)
            matches = []
            if (signature and previous and hint["digest"] == previous["digest"]
                    and sum(shape == signature for shape in original.values()) == 1):
                matches = [name for name, shape in current.items() if shape == signature]
            rebound = matches[0] if len(matches) == 1 else None
            changes.append({"node": hint.get("node"), "previous": feature, "current": rebound,
                            "previousDigest": hint["digest"], "requirements": hint["requirements"]})
            if not rebound:
                continue
            feature = rebound
        for key in hint["requirements"]:
            if feature not in locators[key]:
                locators[key].append(feature)
    return dict(locators), changes


def select_part_rows(job, parameters, hints, interfaces):
    keys = {key for hint in hints for key in hint["requirements"]}
    names = {normalize(name) for name in part_targets(job)}
    return [row for row in parameters if row.get("frame") not in {"assembly", "motion"}
            and not row.get("criteria") and row.get("id") not in interfaces
            and (row.get("id") in keys or normalize(row.get("target")) in names)
            and (row.get("rule") or {}).get("op") not in {"component_count", "mate_count", "interference"}
            and not re.search("装配|总装|全局|缩回|伸出|行程|极限位置", row["parameter"])]


async def collect_part_snapshot(job, output, parameters, service, tool, folder):
    reference = {"path": output["path"], "digest": output["digest"]}
    sections = (full_sections() if any(row.get("checklist") for row in parameters)
                else required_sections([row["rule"] for row in parameters if row.get("rule")]))
    request = inventory_request(reference, sections, full_part=True, complete="properties" in sections)
    raw, = await inspect_saved_models([request], service, tool, inventory_folder=folder)
    return {**reference, "id": job["id"], "raw": raw, "targets": part_targets(job), "sections": sections}


def save_part_snapshot(folder, snapshot, rows):
    file = folder / (snapshot["id"] + ".inspection.json")
    pending = file.with_suffix(".pending")
    pending.write_text(json.dumps({**snapshot, "checks": rows}, ensure_ascii=False), encoding="utf-8")
    pending.replace(file)
    return digest(file)


def load_part_snapshots(artifact, parts):
    snapshots = {}
    for part in parts:
        if not part.get("inspectionDigest") or not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]{0,31}", part["id"]):
            continue
        file = artifact.with_suffix(".units") / (part["id"] + ".inspection.json")
        try:
            if file.is_symlink() or digest(file) != part["inspectionDigest"]:
                continue
            data = json.loads(file.read_bytes())
            if (data["id"] == part["id"] and same_document(data["path"], part["path"])
                    and same_document(data["raw"]["model_path"], part["path"])):
                snapshots[str(Path(part["path"]).resolve())] = data
        except (OSError, ValueError, KeyError, TypeError):
            continue  # Unavailable cache entries always fall back to a new inspection.
    return snapshots
