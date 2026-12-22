"""FastMCP contract tests. No desktop connection."""

import asyncio
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

from fastmcp import FastMCP

from solidworks_mcp.adapters.base import AdapterResult, AdapterResultStatus
from solidworks_mcp.adapters.solidworks import mechanism as native
from solidworks_mcp.tools.modeling import AddMateInput, register_modeling_tools
from solidworks_mcp.tools.tool_boundary import ToolRegistrar


class Probe:
    async def mechanism(self, request):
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
        ]:
            with self.assertRaises(ValueError):
                AddMateInput(component_a="a", component_b="b", **bad)


if __name__ == "__main__":
    unittest.main()
