"""FastMCP contract tests. No desktop connection."""

import asyncio
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

from fastmcp import FastMCP

from solidworks_mcp.adapters.base import AdapterResult, AdapterResultStatus
from solidworks_mcp.adapters.solidworks import mechanism as native
from solidworks_mcp.adapters.solidworks import io
from solidworks_mcp.adapters.solidworks.face_selection import FaceEdgeSelector, FaceInfo
from solidworks_mcp.tools.modeling import AddMateInput, register_modeling_tools
from solidworks_mcp.tools.tool_boundary import ToolRegistrar


class Probe:
    async def list_open_documents(self, active_only=False):
        return AdapterResult(status=AdapterResultStatus.SUCCESS, data=[{"is_active": True, "path": "C:/work.sldasm"}])

    async def mechanism(self, request):
        if request["action"] == "add_lock_mates":
            assert len(request["mates"]) in (3, 50) and request["assembly_path"] == "C:/work.sldasm"
            return AdapterResult(status=AdapterResultStatus.SUCCESS, data={
                "mates": [{"components": [m["component_a"], m["component_b"]]} for m in request["mates"]]})
        return AdapterResult(status=AdapterResultStatus.SUCCESS, data={"received": request})

    async def add_mate(self, *args, **kw):
        if args[0] == "reject":
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error='MATE_FAILURE {"code":"MATE_PARAMETER_MISMATCH","rollback":"restored","expected":5,"actual":1} mismatch',
            )
        return AdapterResult(status=AdapterResultStatus.SUCCESS, data={"received": kw})


async def main():
    mcp = FastMCP("probe")
    await register_modeling_tools(ToolRegistrar.of(mcp), Probe(), NS())
    tools = {t.name: t for t in await mcp.list_tools()}
    for t, data in {
        "list_mates": None,
        "inspect_mate": {"name": "limit"},
        "get_component_dof": {"component": "a"},
        "set_component_pose": {
            "component": "a",
            "assembly_path": "a.sldasm",
            "limit_drive": {"kind": "limit_distance", "name": "limit", "reference": "b", "value": 12.5},
            "transform": [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0],
        },
        "component_clearance": {"assembly_path": "a.sldasm", "component": "a", "other": "b"},
    }.items():
        result = await tools[t].run({"input_data": data} if data else {})
        assert result.structured_content["received"]["action"] == t
        if t == "set_component_pose":
            assert result.structured_content["received"]["limit_drive"] == data["limit_drive"]

    angular = dict(reference="base", mate="drive", axis="Y", follower="out", follower_limit="stop")
    pose = dict(
        component="shaft",
        assembly_path="a.sldasm",
        angular_drive=angular,
        transform=[1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0],
    )
    solved = await tools["set_component_pose"].run({"input_data": pose})
    assert solved.structured_content["received"]["angular_drive"] == angular

    failure = await tools["add_mate"].run(
        {"input_data": dict(component_a="reject", component_b="b", mate_type="screw", travel_per_rev_mm=5)}
    )
    assert failure.structured_content["status"] == "error"
    assert failure.structured_content["failure"]["rollback"] == "restored"

    batch = {"assembly_path": "C:/work.sldasm", "mates": [
        {"component_a": name, "component_b": "b", "mate_type": "lock"} for name in ["a", "reject", "never"]
    ]}
    locks = (await tools["add_mates"].run({"input_data": batch})).structured_content
    assert locks["count"] == 3 and locks["results"][1]["mate"]["components"] == ["reject", "b"]
    full = {**batch, "mates": [dict(component_a="base", component_b=f"part-{i}", mate_type="lock")
                               for i in range(50)]}
    large = (await tools["add_mates"].run({"input_data": full})).structured_content
    assert large["count"] == 50 and large["results"][-1]["mate"]["components"] == ["base", "part-49"]
    # Mixed batches still use the ordered single-mate path.
    batch["mates"][2]["mate_type"] = "coincident"
    failed = (await tools["add_mates"].run({"input_data": batch})).structured_content
    assert failed["failed_index"] == 1 and len(failed["results"]) == 1
    assert failed["failure"]["code"] == "MATE_PARAMETER_MISMATCH"
    batch["assembly_path"] = "C:/other.sldasm"
    wrong = (await tools["add_mates"].run({"input_data": batch})).structured_content
    assert wrong["failed_index"] == 0 and not wrong["results"]

    for kind, args in [
        ("limit_distance", {"minimum": 0, "maximum": 100, "distance": 25}),
        ("limit_angle", {"minimum": 0, "maximum": 90, "angle": 10}),
        ("gear", {"numerator": 2, "denominator": 1}),
        ("screw", {"travel_per_rev_mm": 5}),
        ("rack_pinion", {"travel_per_rev_mm": 100}),
    ]:
        result = await tools["add_mate"].run(
            {"input_data": dict(component_a="a", component_b="b", mate_type=kind, **args)}
        )
        payload = result.structured_content["mate"]["received"]["mechanical"]
        assert all(payload["initial" if k in ("distance", "angle") else k] == v for k, v in args.items())


class MechanismContract(unittest.TestCase):
    def test_gear_ratio_belongs_to_ordered_components(self):
        names = ["small", "large"]
        params = dict(numerator=40, denominator=80, reverse=False)
        result = dict(type="gear", suppressed=False, components=names, **params)
        for order, num, den in [(names, 1, 2), (names[::-1], 80, 40), (names[::-1], 2, 1)]:
            read = dict(result, components=order, numerator=num, denominator=den)
            self.assertIsNone(native.mate_difference("gear", names, params, read))
            self.assertIsNone(native.reciprocal_gear_write(names, params, read))
        wrong = dict(result, numerator=80, denominator=40)
        diff = native.mate_difference("gear", names, params, wrong)
        self.assertEqual((diff["field"], diff["expected"], diff["actual"]), ("ratio", .5, 2))
        self.assertEqual(diff["readPair"], [80, 40])
        for change in ({"reverse": True}, {"denominator": 0}, {"numerator": 53},
                       {"components": ["other", "large"]}, {"suppressed": True}):
            read = {**wrong, **change}
            self.assertIsNotNone(native.mate_difference("gear", names, params, read))
            self.assertIsNone(native.reciprocal_gear_write(names, params, read))

    def test_reciprocal_write_requires_full_rollback_and_matching_second_read(self):
        adapter = io.SolidWorksIOMixin()
        adapter._attempt = lambda fn, default=None: fn()
        adapter._handle_com_operation = lambda op, fn: fn()
        model = NS(SelectionManager=NS(GetSelectedObjectCount2=lambda mark: 2),
                   ClearSelection2=lambda flag: True, EditRebuild3=lambda: True, ForceRebuild3=lambda flag: True)
        adapter.currentModel = model
        params = dict(numerator=40, denominator=80, reverse=False)
        read = dict(type="gear", components=["A", "B"], suppressed=False, **params)
        swapped = dict(read, numerator=80, denominator=40)
        for restored, second in [(False, read), (True, swapped), (True, read)]:
            with (patch.object(io, "_active_assembly_inventory", return_value=(model, NS(), "assembly", [])),
                  patch.object(io, "resolve_component", side_effect=lambda name, *_: (name, name, NS())),
                  patch.object(io, "_select_component_face", return_value=None),
                  patch.object(io, "_component_transforms", return_value={"A": [1], "B": [2]}),
                  patch.object(io, "_assembly_mate_features", side_effect=[{}, {"gear": 1}, {"gear": 1}] * 2),
                  patch.object(io, "_remove_rejected_mate", return_value=restored),
                  patch("solidworks_mcp.adapters.solidworks.rebuild_inspector.collect_rebuild_issues", return_value=[]),
                  patch.object(native, "create_mechanical") as create,
                  patch.object(native, "describe_mate", side_effect=[swapped, second])):
                call = adapter.add_mate("A", "B", mate_type="gear", mechanical=params,
                                        face_a=[1, 0, 0], face_b=[2, 0, 0])
                if restored and second == read:
                    result = asyncio.run(call)
                    self.assertEqual(result["native"]["correction"]["writtenPair"], [80, 40])
                else:
                    with self.assertRaisesRegex(RuntimeError, "MATE_FAILURE"):
                        asyncio.run(call)
                self.assertEqual(create.call_count, 2 if restored else 1)
                self.assertEqual(create.call_args.args[-1]["numerator"], 80 if restored else 40)

    def test_axis_recovery_requires_unique_wall_at_same_station(self):
        selector = FaceEdgeSelector(NS(_attempt=lambda fn, default=None: fn()))

        def cylinder(radius, along=2, end=.03):
            direction = [int(i == along) for i in range(3)]
            surface = NS(Identity=lambda: 4002, CylinderParams=[0, 0, 0, *direction, radius])

            def closest(*point):
                xyz = [0, 0, 0]
                xyz[along] = min(end, max(.01, point[along]))
                xyz[1 if along == 0 else 0] = radius
                return xyz

            return FaceInfo(0, (0, 0, 0), (0,) * 6, 1, NS(GetSurface=lambda: surface, GetClosestPointOn=closest))

        for along in range(3):
            wall = cylinder(.006, along)
            point = [20 if i == along else 0 for i in range(3)]
            faces = [wall, cylinder(.008, along, end=.015)]
            face, picked = selector.mate_face(faces, point, True)
            self.assertIs(face, wall)
            self.assertEqual(sorted(picked), [0, 6, 20])
            self.assertEqual(selector.mate_face(faces, picked, True), (wall, None))
            with self.assertRaisesRegex(LookupError, "found 2"):
                selector.mate_face([wall, cylinder(.007, along)], point, True)
            with self.assertRaises(LookupError):
                selector.mate_face(faces, point, False)
        for bad in [[1, 0, 20], [0, 0, 40]]:
            with self.assertRaises(LookupError):
                selector.mate_face([cylinder(.006)], bad, True)

    def test_mechanical_mismatch_contract(self):
        expected = {"travel_per_rev_mm": 6.0, "reverse": True}
        native_reading = {"type": "screw", "components": ["b", "a"], "suppressed": False, **expected}
        self.assertIsNone(native.mate_difference("screw", ["a", "b"], expected, native_reading))
        diff = native.mate_difference(
            "screw", ["a", "b"], expected, {**native_reading, "travel_per_rev_mm": 1.0}
        )
        self.assertEqual(
            (diff["field"], diff["unit"], diff["expected"], diff["actual"]),
            ("travel_per_rev_mm", "mm/rev", 6, 1),
        )
        self.assertEqual(
            native.mate_difference("screw", ["a", "b"], expected, None)["code"], "MATE_READBACK_FAILED"
        )

    def test_angular_planes_all_axes(self):
        import math

        identity = [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0]
        for index, axis in enumerate("XYZ"):

            def rotated(deg):
                a, b = (index + 1) % 3, (index + 2) % 3
                c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
                v = identity.copy()
                v[4 * a] = v[4 * b] = c
                v[3 * a + b], v[3 * b + a] = s, -s
                return v

            for pos in range(0, 360, 15):
                for delta in (5, 45, 60, -60):
                    _, _, start, end = native.angular_planes(
                        identity, rotated(pos), rotated(pos + delta), axis
                    )
                    self.assertAlmostEqual(abs(end - start), abs(delta), places=6)
                    self.assertTrue(5 < start < 175 and 5 < end < 175)
            with self.assertRaises(ValueError):
                native.angular_planes(identity, identity, rotated(180), axis)

    def test_reengaged_limit_must_be_identical_and_in_range(self):
        limit = dict(
            type="limit_distance",
            name="limit",
            minimum=0,
            maximum=20,
            value=12,
            components=["fixed", "out"],
            suppressed=False,
            reverse=False,
        )
        native._verify_passive_limit(limit, {**limit, "value": 17})
        for change in (
            {"value": 21},
            {"maximum": 25},
            {"reverse": True},
            {"suppressed": True},
            {"value": float("nan")},
        ):
            with self.assertRaises(ValueError):
                native._verify_passive_limit(limit, {**limit, **change})

    def test_registered_tools(self):
        asyncio.run(main())

    @patch.object(native, "dispatch_array", lambda v: v)
    def test_native_limit_readback(self):
        sel = NS(GetSelectedObject6=lambda a, b: a)
        assembly = NS(CreateMateData=lambda n: NS(), CreateMate=lambda m: m)
        data = native.create_mechanical(
            assembly,
            sel,
            "limit_distance",
            0,
            {"minimum": 0, "maximum": 100, "initial": 20, "reverse": False},
        )
        assert data.IsAdvancedMate and data.MaximumDistance == 0.1 and data.Distance == 0.02
        specific = NS(
            Type=5,
            Alignment=0,
            GetMateEntityCount=lambda: 2,
            MateEntity=lambda i: NS(ReferenceComponent=NS(Name2=["a", "b"][i])),
        )
        feature = NS(
            GetSpecificFeature2=lambda: specific, GetDefinition=lambda: data, IsSuppressed=lambda: False
        )
        adapter = NS(_attempt=lambda func, default: func())
        read = native.describe_mate(adapter, feature, "stroke")
        assert read["maximum"] == 100 and read["components"] == ["a", "b"] and read["value"] == 20
        native._verify_limit(read, {**read, "value": 50}, 50)
        for invalid in [{"type": "distance"}, {"maximum": 50}, {"reverse": True}, {"value": 25}]:
            with self.assertRaises(ValueError):
                native._verify_limit(read, {**read, "value": 50, **invalid}, 50)
        assert not native.rigid([1] * 16)

    def test_reject_ambiguous_or_unbounded_mates(self):
        for bad in [
            {"mate_type": "gear", "numerator": 1, "denominator": 0},
            {"mate_type": "distance", "minimum": 0, "maximum": 100},
            {"mate_type": "limit_angle", "minimum": 0, "maximum": 45, "angle": 90},
            {"mate_type": "screw"},
            {"mate_type": "lock", "entity_a": "Front Plane"},
        ]:
            with self.assertRaises(ValueError):
                AddMateInput(component_a="a", component_b="b", **bad)


if __name__ == "__main__":
    unittest.main()
