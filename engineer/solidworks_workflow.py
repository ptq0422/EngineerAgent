"""Build a confirmed radial part via the local SolidWorks MCP server."""

import logging
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic import BaseModel, Field, model_validator
from starlette.exceptions import HTTPException
from agent_activity import activity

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


async def build_radial_part(service, tool, target, plan, template, phase):
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="sw-", dir=target.parent, ignore_cleanup_errors=True) as folder:
        staged = Path(folder) / target.name
        async with service("solidworks") as client:
            async def call(name, /, **params):
                result = await tool(client, name, **({"input_data": params} if params else {}))
                if result.get("status") == "error" or result.get("success") is False or result.get("error"):
                    raise HTTPException(502, f"SolidWorks {name}：{result.get('message') or result.get('error') or '工具执行失败'}")
                return result

            document = None

            async def check_active():
                info = (await call("get_model_info"))["model_info"]
                active = Path(info.get("path") or info["title"])
                if active.stem.casefold() != document.stem.casefold() or (
                    document.is_absolute() and active != document
                ):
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
                    for x, y, radius in plan.circles():
                        await change("add_circle", center_x=x, center_y=y, radius=radius)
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
                    bodies = await call("list_bodies")
                    measured = await call("get_mass_properties")
                    volume = measured["mass_properties"]["volume"]["value"]
                    if bodies.get("count") != 1 or not math.isclose(volume, plan.volume(), rel_tol=0.001):
                        raise HTTPException(502, "重新打开零件后，实体数或体积与任务单不符。")
                    await change("close_model", save=False)
                    document = None
            finally:
                if document is not None:
                    try:
                        await change("close_model", save=False)
                    except HTTPException:
                        logger.warning("Could not close SolidWorks task document", exc_info=True)
        staged.replace(target)
    return {"workflow": "solidworks", "verified": True, "bodies": 1, "volumeMm3": volume}
