"""Native boundary sheets, knitting, zebra capture and sampled seam checks."""

from math import acos, degrees, dist, isfinite, sqrt
from pathlib import Path
from tempfile import TemporaryDirectory

from .. import sw_type_info as sw
from ..component_identity import ComponentReference, resolve_component
from ..topology_rules import surface_sample
from .com_utils import as_list, double_array
from .edge_circles import edge_at
from .entity_refs import EntityRefs
from .features import _contour_pick, _null_callout
from .io import _active_assembly_inventory, _byref_bool, _doc_type


def seam_errors(first, second):
    """Compare curvature tensors with consistently oriented normals (1/mm)."""
    dot = sum(a * b for a, b in zip(first.normal, second.normal, strict=True))
    orientation = 1 if dot >= 0 else -1
    angle = degrees(acos(min(1.0, abs(dot))))

    def tensor(sample, i, j):
        return sum(k * direction[i] * direction[j]
                   for k, direction in zip(sample.curvatures, sample.directions, strict=True))

    delta = sqrt(sum((tensor(first, i, j) - orientation * tensor(second, i, j)) ** 2
                     for i in range(3) for j in range(3)))
    return dist(first.point, second.point), angle, delta


class SolidWorksSurfacesMixin:
    async def surface_operation(self, action, arguments):
        operations = {"transform_points": self._transform_points,
                      "create_boundary_surface": self._boundary_surface,
                      "knit_surfaces": self._knit_surfaces,
                      "export_zebra_stripes": self._zebra_stripes,
                      "check_surface_g2": self._surface_g2}

        def run():
            model = self._sync_current_model_from_active()
            supported = {1, 2} if action in {"export_zebra_stripes", "transform_points"} else {1}
            if model is None or _doc_type(self) not in supported:
                raise ValueError("Activate a supported SolidWorks part before using this tool.")
            if action == "live_geometry":
                from .live_geometry import read_live
                return read_live(self, model, **arguments)
            return operations[action](model, **arguments)

        return self._handle_com_operation(action, run)

    def _transform_points(self, model, source, target, points_mm, sketch=None, component=None):
        part = model
        frames = {source, target}
        details = {}
        transforms = []
        if _doc_type(self) == 2:
            if not component:
                raise ValueError("Specify a part instance in the active assembly.")
            _, _, identity, inventory = _active_assembly_inventory(self)
            reference = ComponentReference.model_validate(component) if isinstance(component, dict) else component
            name, path, instance = resolve_component(reference, inventory, identity)
            sw.flag_members(instance, "GetModelDoc2", "IsSuppressed")
            if instance.IsSuppressed():
                raise ValueError(f"Component {name} is suppressed.")
            part = sw.flagged(instance.GetModelDoc2(), "IModelDoc2")
            if part is None or part.GetType() != 1:
                raise ValueError(f"Resolve a loaded part instance for {name}.")
            details["component"] = {"name": name, "file_path": path}
            if sketch and part.ConfigurationManager.ActiveConfiguration.Name != instance.ReferencedConfiguration:
                raise ValueError("Part and instance configurations differ. Activate the referenced configuration first.")
            if "assembly" in frames:
                placement = sw.flagged(instance.Transform2, "IMathTransform")
                if placement is None:
                    raise ValueError(f"Missing assembly transform for {name}.")
                if source == "assembly":
                    transforms.append(placement.Inverse())
        elif component or "assembly" in frames:
            raise ValueError("Activate the assembly to convert component coordinates.")

        if sketch:
            feature = sw.flagged(part.FeatureByName(sketch), "IFeature")
            if feature is None:
                raise ValueError(f"Sketch {sketch!r} was not found in the target part. "
                                 "An empty sketch may disappear on exit. Verify its name or add construction geometry.")
            if feature.GetTypeName2() != "ProfileFeature" or feature.IsSuppressed():
                raise ValueError(f"Sketch {sketch!r} must be planar and unsuppressed in the active configuration.")
            plane = sw.flagged(feature.GetSpecificFeature2().ModelToSketchTransform, "IMathTransform")
            transforms.append(plane.Inverse() if source == "sketch" else plane)
            details["sketch"] = str(feature.Name)
        if target == "assembly":
            transforms.append(placement)

        math = sw.flagged(self.swApp.GetMathUtility(), "IMathUtility")
        converted = []
        for xyz in points_mm:
            point = math.CreatePoint(double_array([v / 1000 for v in xyz]))
            for transform in transforms:
                sw.flag_members(point, "MultiplyTransform")
                point = point.MultiplyTransform(transform)
            values = [v * 1000 for v in point.ArrayData]
            if len(values) != 3 or not all(isfinite(v) for v in values):
                raise RuntimeError("Invalid transformed point returned by SolidWorks.")
            converted.append(values)
        return {"source": source, "target": target, "points_mm": converted, "count": len(converted), **details}

    def _boundary_surface(self, model, direction_1, direction_2):
        refs = EntityRefs(self)
        manager = sw.flagged(model.FeatureManager, "IFeatureManager")
        selection = sw.flagged(model.SelectionManager, "ISelectionMgr")
        part = sw.flagged(model, "IPartDoc")
        # Finish newly exited equation sketches before resolving their endpoints.
        model.ForceRebuild3(True)
        before = self._surface_body_names(part)
        model.ClearSelection2(True)
        model.ViewZoomtofit2()
        previous_command = self.swApp.CommandInProgress
        try:
            self.swApp.CommandInProgress = True
            for index, curves in enumerate((direction_1, direction_2)):
                for order, reference in enumerate(curves):
                    # SolidWorks encodes the one-based curve order above the direction bits.
                    mark = (order + 1) * 8192 + index + 1
                    if reference.get("edge_id"):
                        edge = refs.resolve(reference["edge_id"], "edge")
                        data = selection.CreateSelectData()
                        data.Mark = mark
                        data.X, data.Y, data.Z = edge_at(edge, 0.5)[:3]
                        selected = sw.flagged(edge, "IEntity").Select4(True, data)
                    else:
                        feature = model.FeatureByName(reference["sketch"])
                        if feature is None or self._get_attr_or_call(feature, "GetTypeName2") not in {"ProfileFeature", "3DProfileFeature"}:
                            raise ValueError(f"Cannot find a sketch named {reference['sketch']!r}.")
                        point = reference.get("point_mm")
                        pick = tuple(value / 1000 for value in point) if point is not None else None
                        if pick is None and self._get_attr_or_call(feature, "GetTypeName2") == "ProfileFeature":
                            sw.flag_members(feature, "GetSpecificFeature2")
                            sketch = feature.GetSpecificFeature2()
                            pick = _contour_pick(self, sketch, sketch)
                        if pick is not None and not all(isfinite(value) for value in pick):
                            raise ValueError("Sketch pick coordinates must be finite.")
                        selected = model.Extension.SelectByID2(reference["sketch"], "SKETCH", *(pick or (0, 0, 0)),
                                                               bool(index or order), mark, _null_callout(), 0)
                    if not selected:
                        raise ValueError(f"Could not select direction {index + 1} curve {order + 1}: {reference}.")
            if selection.GetSelectedObjectCount2(-1) != len(direction_1) + len(direction_2):
                raise ValueError("Incomplete boundary selection. Check for duplicate curves.")
            for index, curves in enumerate((direction_1, direction_2)):
                for order in range(len(curves)):
                    manager.SetNetBlendCurveData(index, order, 0, 0.0, 1.0, True)
                # NetBlend requires both direction records even with zero guide curves.
                manager.SetNetBlendDirectionData(index, 32, 0, False, False)
            feature = manager.InsertNetBlend2(2, len(direction_1), len(direction_2), False, 0.0001,
                                              False, True, True, True, False, -1, -1, False, -1,
                                              False, False, -1, False, -1, True, False)
            # SW 2026 can return Nothing after successfully committing NetBlend.
            # Recover only from a new sheet and its owning feature; never retry the write.
            added = [name for name in self._surface_body_names(part) if name not in before]
            if feature is None and len(added) == 1:
                feature = model.FeatureByName(added[0])
            if not added or feature is None or self._get_attr_or_call(feature, "GetTypeName2") != "NetBlend":
                raise RuntimeError(f"Could not verify the new NetBlend for {len(direction_1)} and "
                                   f"{len(direction_2)} curves. New sheets: {added!r}. Inspect the tree before retrying.")
            warning = _byref_bool()
            code = feature.GetErrorCode2(warning)
            if code and not warning.value:
                raise RuntimeError(f"NetBlend {feature.Name} has rebuild error {code}.")
            return {**self._surface_feature_result(model, feature), "created_bodies": added,
                    "rebuild_warning": int(code or 0)}
        finally:
            self._attempt(lambda: model.ClearSelection2(True), default=None)
            self.swApp.CommandInProgress = previous_command

    @staticmethod
    def _surface_body_names(part):
        return [str(sw.flagged(body, "IBody2").Name) for body in as_list(part.GetBodies2(1, False))]

    def _surface_feature_result(self, model, feature):
        if feature is None:
            raise RuntimeError("SolidWorks did not create the requested surface feature.")
        part = sw.flagged(model, "IPartDoc")
        return {"feature_name": str(feature.Name),
                "surface_bodies": self._surface_body_names(part),
                "solid_body_count": len(as_list(part.GetBodies2(0, False)))}

    def _knit_surfaces(self, model, bodies, tolerance_mm, form_solid, merge_entities):
        part = sw.flagged(model, "IPartDoc")
        surfaces = [sw.flagged(body, "IBody2") for body in as_list(part.GetBodies2(1, False))]
        selected = []
        for name in bodies:
            matches = [body for body in surfaces if str(body.Name).casefold() == name.casefold()]
            if len(matches) != 1:
                raise ValueError(f"Surface body {name!r} matched {len(matches)} times. Available: {[b.Name for b in surfaces]!r}.")
            selected.append(matches[0])
        before_solids = len(as_list(part.GetBodies2(0, False)))
        manager = sw.flagged(model.FeatureManager, "IFeatureManager")
        self._select_bodies(selected, mark=1)
        try:
            tolerance = tolerance_mm / 1000
            feature = manager.InsertSewRefSurface(False, form_solid, merge_entities, tolerance, tolerance)
            result = self._surface_feature_result(model, feature)
            return {**result, "formed_solid": result["solid_body_count"] > before_solids, "tolerance_mm": tolerance_mm}
        finally:
            model.ClearSelection2(True)

    def _zebra_stripes(self, model, file_path, width, height):
        target = Path(file_path)
        if not target.is_absolute() or target.suffix.lower() != ".png" or target.exists():
            raise ValueError("Give a new absolute PNG output path.")
        view = sw.flagged(model.ActiveView, "IModelView")
        original = bool(view.DisplayZebraStripes)
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            view.DisplayZebraStripes = True
            model.GraphicsRedraw2()
            if not view.DisplayZebraStripes:
                raise RuntimeError("SolidWorks did not enable zebra stripes on the active view.")
            with TemporaryDirectory(dir=target.parent) as folder:
                image = Path(folder) / "zebra.png"
                if not self._save_screenshot_sized(model, str(image), width, height) or not image.is_file():
                    raise RuntimeError("SolidWorks did not export the zebra display.")
                with image.open("rb") as source, target.open("xb") as destination:
                    destination.write(source.read())
        finally:
            view.DisplayZebraStripes = original
            model.GraphicsRedraw2()
        return {"file_path": str(target), "width": width, "height": height}

    def _surface_g2(self, model, edge_id, samples, gap_mm, angle_deg, curvature_per_mm):
        refs = EntityRefs(self)
        edge = refs.resolve(edge_id, "edge")
        faces = [refs.flagged("face", face) for face in as_list(edge.GetTwoAdjacentFaces2()) if face is not None]
        if len(faces) != 2:
            raise ValueError("G2 sampling requires a shared edge between two faces. Knit free edges first.")
        surfaces = [refs.support("face", face) for face in faces]
        maxima = [0.0, 0.0, 0.0]
        limits = (gap_mm, angle_deg, curvature_per_mm)
        details = []
        for index in range(1, samples + 1):
            position = edge_at(edge, index / (samples + 1))[:3]
            measurements = []
            for face, surface in zip(faces, surfaces, strict=True):
                point = as_list(face.GetClosestPointOn(*position))[:3]
                values = as_list(surface.EvaluateAtPoint(*point)) if len(point) == 3 else []
                if len(values) < 11 or not all(isfinite(v) for v in [*point, *values[:11]]):
                    raise RuntimeError(f"Could not evaluate both surface curvatures at sample {index}.")
                measurements.append(surface_sample(point, values, bool(face.FaceInSurfaceSense())))
            errors = seam_errors(*measurements)
            maxima = [max(a, b) for a, b in zip(maxima, errors, strict=True)]
            details.append({"fraction": index / (samples + 1), "gap_mm": errors[0], "angle_deg": errors[1], "curvature_per_mm": errors[2]})
        return {"edge_id": edge_id, "passed": all(a <= b for a, b in zip(maxima, limits, strict=True)),
                "max_gap_mm": maxima[0], "max_angle_deg": maxima[1], "max_curvature_per_mm": maxima[2],
                "tolerances": {"gap_mm": gap_mm, "angle_deg": angle_deg, "curvature_per_mm": curvature_per_mm},
                "samples": details}
