"""Build a confirmed radial part via the local SolidWorks MCP server."""

import logging
import math
import os
from contextlib import AsyncExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic import BaseModel, Field, model_validator
from starlette.exceptions import HTTPException
from agent_activity import activity
from engineering_tasks import digest
from solidworks_evidence import acceptance_verdict, expectation_result, read_bound_expectations
from solidworks_snapshot import capture_model_snapshot

logger = logging.getLogger(__name__)


class BoltPattern(BaseModel):
    count: int = Field(ge=2, le=24)
    pitch_diameter: float = Field(gt=0, le=10000)
    hole_diameter: float = Field(gt=0, le=10000)


class RadialPart(BaseModel):
    output_title: str = Field(min_length=1, max_length=120)
    outer_diameter: float = Field(gt=0, le=10000)
    thickness: float = Field(gt=0, le=10000)
    bore_diameter: float = Field(default=0, ge=0, le=10000)
    bolt_pattern: BoltPattern | None = None

    @model_validator(mode="after")
    def validate_profile(self):
        if self.bore_diameter >= self.outer_diameter:
            raise ValueError("中心孔必须小于零件外径。")
        bolt = self.bolt_pattern
        if bolt and (bolt.pitch_diameter + bolt.hole_diameter >= self.outer_diameter
                     or bolt.pitch_diameter - bolt.hole_diameter <= self.bore_diameter
                     or bolt.pitch_diameter * math.sin(math.pi / bolt.count) <= bolt.hole_diameter):
            raise ValueError("安装孔相互重叠，或碰到外轮廓或中心孔。")
        return self

    def circles(self):
        yield 0, 0, self.outer_diameter / 2
        if self.bore_diameter:
            yield 0, 0, self.bore_diameter / 2
        if self.bolt_pattern:
            bolt = self.bolt_pattern
            for index in range(bolt.count):
                angle = math.tau * index / bolt.count
                yield bolt.pitch_diameter / 2 * math.cos(angle), bolt.pitch_diameter / 2 * math.sin(angle), bolt.hole_diameter / 2

    def volume(self):
        outer, *holes = self.circles()
        return math.pi * self.thickness * (outer[2] ** 2 - sum(radius ** 2 for _, _, radius in holes))


def server_config(engineer):
    default = engineer.parent / "mcp" / "SolidworksMCP" / ".venv/Scripts/solidworks-mcp.exe"
    exe = Path(os.getenv("SOLIDWORKS_MCP_EXE") or default)
    year = os.getenv("SOLIDWORKS_MCP_YEAR", "2026")
    return exe, ["--year", year, "--mode", "local"]


def part_template():
    year = os.getenv("SOLIDWORKS_MCP_YEAR", "2026")
    default = Path(os.getenv("PROGRAMDATA", r"C:\ProgramData")) / "SOLIDWORKS" / f"SOLIDWORKS {year}" / "templates" / "gb_part.prtdot"
    template = Path(os.getenv("SOLIDWORKS_PART_TEMPLATE") or default)
    if not template.is_absolute() or template.suffix.lower() != ".prtdot" or not template.is_file():
        raise HTTPException(422, "请在工作台服务端配置可用的 SOLIDWORKS_PART_TEMPLATE（.prtdot）。")
    return template


def measured_profile(plan, faces):
    """Match the saved part's full-depth cylindrical faces to the sketch."""
    expected = list(plan.circles())
    remaining = list(faces)
    profile = []
    for index, circle in enumerate(expected):
        role = "boss" if index == 0 else "hole"
        for face in remaining:
            x, y, _ = face["axis_point_mm"]
            radius = face["radius_mm"]
            box = face["box_mm"]
            if (face["role"] == role
                    and abs(face["axis"][2]) >= 0.999
                    and math.isclose(box[5] - box[2], plan.thickness, abs_tol=0.001)
                    and all(math.isclose(actual, nominal, abs_tol=0.001)
                            for actual, nominal in zip((x, y, radius), circle))):
                profile.append({"x": x, "y": y, "radius": radius})
                remaining.remove(face)
                break
        else:
            raise HTTPException(502, "重新打开零件后，外轮廓或通孔的位置、尺寸或贯通深度与任务单不符。")
    if remaining:
        raise HTTPException(502, "重新打开零件后，检测到任务单以外的圆柱面。")
    return profile


async def build_radial_part(service, tool, target, plan, template, phase, *, snapshot=False, acceptance_rules=()):
    target.parent.mkdir(parents=True, exist_ok=True)
    snapshot_digest = None
    with TemporaryDirectory(prefix="sw-", dir=target.parent, ignore_cleanup_errors=True) as folder:
        staged = Path(folder) / target.name
        async with AsyncExitStack() as stack:
            with activity("step", "connect"):
                client = await stack.enter_async_context(service("solidworks"))

            async def call(name, /, **params):
                result = await tool(client, name, **({"input_data": params} if params else {}))
                if result.get("error_type") == "active_document_changed":
                    raise HTTPException(409, "SolidWorks 活动文档已切换；请回到任务创建的零件。")
                if result.get("status") == "error" or result.get("success") is False or result.get("error"):
                    raise HTTPException(502, f"SolidWorks {name}：{result.get('message') or result.get('error') or '工具执行失败'}")
                return result

            document = None

            async def check_active():
                info = (await call("get_model_info"))["model_info"]
                active = Path(info.get("path") or info["title"])
                if (active.is_absolute() != document.is_absolute()
                        or active.stem.casefold() != document.stem.casefold()
                        or (document.is_absolute() and active != document)):
                    raise HTTPException(409, "SolidWorks 活动文档已切换；请回到任务创建的零件。")

            async def change(name, /, **params):
                await check_active()
                return await call(name, **params)

            try:
                with activity("step", "prepare"):
                    created = await call("create_part", name=f"EngineerAgent-{target.stem}", template=str(template), units="mm")
                    document = Path(created["part"]["name"])
                with activity("step", "sketch"):
                    await change("create_sketch", plane="Front", sketch_name="Radial profile")
                    await call("add_circles", document=str(document), circles=[
                        {"center_x": x, "center_y": y, "radius": radius} for x, y, radius in plan.circles()
                    ])
                    await change("exit_sketch")
                with activity("step", "extrude"):
                    await change("create_extrusion", depth=plan.thickness)
                with activity("step", "save"):
                    await change("save_file", file_path=str(staged))
                    document = staged
                    await change("close_model", save=False)
                    document = None

                await phase("verifying")
                with activity("step", "validate"):
                    if not staged.is_file() or not staged.stat().st_size:
                        raise HTTPException(502, "SolidWorks 未生成可复验的零件文件。")
                    await call("open_model", file_path=str(staged))
                    document = staged
                    await check_active()
                    measured = await call("verify_model", solid_body_count=1, volume_mm3=plan.volume(),
                                          bounding_box_mm=[plan.outer_diameter, plan.outer_diameter, plan.thickness],
                                          relative_tolerance=0.001, length_tolerance_mm=0.001)
                    if measured.get("verdict") != "pass":
                        raise HTTPException(502, "重新打开零件后，实体数、体积或外形尺寸与任务单不符。")
                    geometry = measured["measured"]
                    faces = await call("list_faces", type="cylinder")
                    profile = measured_profile(plan, faces["faces"])

                    async def read_saved_model(name, arguments):
                        await check_active()
                        return await call(name, **arguments.get("input_data", arguments))

                    try:
                        shared_checks = await read_bound_expectations(acceptance_rules, read_saved_model, geometry)
                    except HTTPException as exc:
                        shared_checks = [expectation_result(rule, detail=str(exc.detail)) for rule in acceptance_rules]
                    if snapshot:
                        checksum = digest(staged)

                        async def export_snapshot(inputs):
                            await check_active()
                            result = await tool(client, "export_image", wait_seconds=15, input_data=inputs)
                            if result.get("status") != "success":
                                raise RuntimeError("SolidWorks 未导出模型快照。")
                            await check_active()

                        if await capture_model_snapshot(target, checksum, export_snapshot):
                            snapshot_digest = checksum
                    await change("close_model", save=False)
                    document = None
            finally:
                if document is not None:
                    try:
                        await change("close_model", save=False)
                    except HTTPException:
                        logger.warning("Could not close SolidWorks task document", exc_info=True)
        staged.replace(target)
    checks = [*measured.get("checks", []), *shared_checks]
    for index, (actual, expected) in enumerate(zip(profile, plan.circles(), strict=True)):
        label = ("外轮廓" if index == 0 else "中心通孔" if index == 1 and plan.bore_diameter
                 else f"安装孔 {index - int(bool(plan.bore_diameter))}")
        checks.append({"name": f"{label}直径", "expected": 2 * expected[2], "actual": 2 * actual["radius"],
                       "tolerance": 0.002, "unit": "mm", "passed": True})
        if index:
            checks.append({"name": f"{label}圆心 X / Y", "expected": expected[:2],
                           "actual": [actual["x"], actual["y"]], "tolerance": 0.001, "unit": "mm", "passed": True})
    return {"workflow": "solidworks", "verified": True, "bodies": geometry["solid_body_count"],
            "volumeMm3": geometry["volume_mm3"], "boundingBoxMm": geometry["bounding_box_mm"]["size"],
            "measuredProfile": profile,
            "modelChecks": [{"step": "最终验收", "tool": "verify_model",
                             "result": {"verdict": acceptance_verdict(checks, "pass"), "checks": checks}}],
            **({"snapshotDigest": snapshot_digest} if snapshot_digest else {})}
