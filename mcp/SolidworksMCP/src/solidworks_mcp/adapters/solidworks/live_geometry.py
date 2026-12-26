"""Live part tessellation and verified picks, always in native model coordinates."""
from array import array
from base64 import b64decode, b64encode
from math import dist
from pathlib import PureWindowsPath

from ..topology_rules import face_type
from .com_utils import as_list, byte_array, long_ref
from .part_features import _to_sketch
from .topology import TopologyReader


def read_live(adapter, model, mode, document, reference=None, point=None):
    if PureWindowsPath(str(model.GetPathName())) != PureWindowsPath(document):
        raise ValueError("活动文档已改变")
    if mode == "sketch":
        sketch = model.SketchManager.ActiveSketch
        if sketch is None:
            raise ValueError("未找到活动草图")
        return {"point": [v * 1000 for v in _to_sketch(adapter, sketch, [s / 1000 for s in point])]}
    reader = TopologyReader(adapter)
    if mode == "mesh":
        vertices = array("f")
        faces = []
        for name, body in reader.bodies():
            for face in reader.entities("face", body):
                triangles = as_list(face.GetTessTriangles(True))
                if not triangles or len(triangles) % 9:
                    raise ValueError("当前面没有有效三角网格")
                vertices.extend(v * 1000 for v in triangles)
                if len(vertices) > 3_000_000 or len(faces) >= 5000:
                    raise ValueError("超出交互预览大小限制")
                faces.append({"end": len(vertices) // 9, "body": name,
                              "ref": b64encode(reader.refs.reference(face)).decode("ascii")})
        if not faces:
            raise ValueError("未找到实体")
        # Share the same COM call with the preview; avoid a full tree walk on each edit.
        latest = adapter._attempt(lambda: model.FeatureByPositionReverse(0))
        dimensions = adapter._attempt(
            lambda: adapter._read_display_dimensions(latest, str(latest.Name), set(), ""),
            default=[]) if latest is not None else []
        return {"vertices": b64encode(vertices).decode("ascii"), "faces": faces,
                "last_dimensions": dimensions}
    face = reader.refs.extension.GetObjectByPersistReference3(
        byte_array(b64decode(reference, validate=True)), long_ref(0))
    if face is None:
        raise ValueError("所选面已失效，请重新选择")
    reader.refs.flagged("face", face)
    xyz = [v / 1000 for v in point]
    entity = face
    if mode == "edge":
        candidates = []
        for edge in as_list(face.GetEdges()):
            reader.refs.flagged("edge", edge)
            closest = edge.GetClosestPointOn(*xyz)
            if closest is not None:
                candidates.append((dist(xyz, closest[:3]), edge))
        candidates.sort(key=lambda row: row[0])
        if not candidates or candidates[0][0] > 0.00015 or (
                len(candidates) > 1 and candidates[1][0] - candidates[0][0] < 1e-6):
            raise ValueError("请在边的中段重新选择")
        entity = candidates[0][1]
    actual = entity.GetClosestPointOn(*xyz)[:3]
    if dist(actual, xyz) > 0.00015:
        raise ValueError("当前几何与选点不匹配，请重新选择")
    return {"id": reader.entity_id(mode, entity), "point": [v * 1000 for v in actual],
            "surface": face_type(reader.refs.support("face", face).Identity()),
            "feature": reader.refs.feature_name(face)}
