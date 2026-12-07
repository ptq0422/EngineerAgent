import logging
from typing import Annotated

from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult, TextContent
from pydantic import Field, ValidationError

logger = logging.getLogger(__name__)

Point = Annotated[list[float], Field(
    min_length=2, max_length=3,
    description="单个坐标点：[x, y] 或 [x, y, z]。省略 z 时按 0 处理。",
    examples=[[80, 0], [80, 0, 5]],
)]
Point2D = Annotated[list[float], Field(
    min_length=2, max_length=2, description="单个二维顶点：[x, y]。"
)]
DimensionPoints = Annotated[list[Point], Field(
    min_length=2, max_length=4,
    description="坐标点数组，每个点为 [x, y] 或 [x, y, z]。直径示例：[[0, 0], [80, 0]]。",
    examples=[[[0, 0], [80, 0]]],
)]
PolylineVertices = Annotated[list[Point2D], Field(
    min_length=2, description="二维顶点数组，每个顶点为 [x, y]。闭合时至少三个顶点。",
    examples=[[[0, 0], [80, 0], [80, 40]]],
)]


class CadError(ValueError):
    """可向 MCP 客户端显示的中文错误。"""


class ChineseMCP(FastMCP):
    async def call_tool(self, name, arguments):
        try:
            return await super().call_tool(name, arguments)
        except Exception as error:
            message = f"执行工具 {name} 失败。请检查工具名、参数和 AutoCAD 当前状态。"
            cause = error
            while cause is not None:
                if isinstance(cause, CadError):
                    message = str(cause)
                    break
                if isinstance(cause, ValidationError):
                    errors = cause.errors(include_input=False)
                    fields = [".".join(map(str, item["loc"])) or "参数"
                              for item in errors]
                    message = "参数缺失或类型不正确：" + "、".join(fields)
                    roots = {item["loc"][0] for item in errors if item["loc"]}
                    if name == "dimension_create" and "kind" in roots:
                        message += "。kind 可用值为 aligned、rotated（水平或垂直定位）、angular、radial、diametric（直径）"
                    if "points" in roots:
                        message += "。points 应为坐标点数组，例如 [[0, 0], [80, 0]]"
                    if "vertices" in roots:
                        message += "。vertices 应为二维顶点数组，例如 [[0, 0], [80, 0], [80, 40]]"
                    break
                cause = cause.__cause__
            else:
                logger.exception("Unhandled AutoCAD MCP tool error: %s", name)
            return CallToolResult(isError=True, content=[TextContent(type="text", text=message)])


mcp = ChineseMCP("AutoCADMCP")
