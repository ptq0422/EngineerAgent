# 工程工作台工作流

## 启动与选择

在项目根目录运行 `./engineer/start-local.ps1`。默认网页端口为 3047，后台端口为 3048。工作台根据当前消息、文件引用和活动 DWG 选择工作流。左下角选定的模型负责理解需求和生成任务单。已确认的 CAD、WPS、SolidWorks 任务由后端直接执行。

## AutoCAD 新建

1. `agent_backend.py` 的 `create_drawing` 解析单位、图元、组件、绘制阶段和默认建议。适用时把确认过的共享数据绑定到几何字段。
2. 任务单固定对话模板的快照与组件资源摘要。复杂图按阶段确认，清楚的常规新建可以把建议值列到同一份任务单。
3. `cad_create_workflow.py` 启动或连接 AutoCAD，在空白图或任务模板副本中设定单位、按阶段创建图元并保存临时 DWG。
4. 校验 DWG 文件头、单位、图元与模板图层后发布。AutoCAD 工具按序执行，常用操作在访问图档前等待 COM 就绪。

## AutoCAD 修改

1. `inspect_drawing` 从用户指定图纸或活动 DWG 核对源图、单位、图层、句柄及原属性。
2. `modify_drawing` 保存目标、修改前后值和影响范围。前端可高亮目标。范围支持已选实体、同半径圆、单个图块参照；改变范围要确认新版本。
3. `cad_modify_workflow.py` 核对来源摘要，在副本上执行修改和新增，另存并复验属性、单位与文件格式。

## AutoCAD 只读分析

`cad_inspect_workflow.py` 通过只读副本提取来源摘要、单位、图层、模型空间实体、标注读数及包围框。分析记录按用户和对话保存，可导出 Excel，包含概览、图层、图元、修改记录和问题。浏览器图元定位用于交互，报告以桌面 MCP 读取为准。

## SolidWorks 新建零件

1. 在当前对话明确要求 SolidWorks 或 SLDPRT。初版支持圆盘、圆环和带均布通孔的轮毂或法兰，参数包括外径、厚度、可选中心通孔与孔圈（孔数、分度圆直径、孔径），统一使用毫米。任务单拒绝相切或重叠的孔、超出外轮廓的孔和不合理尺寸。
2. `create_solidworks_part` 固定本机零件模板快照，并在「工程任务」显示参数。确认前不启动桌面建模。
3. `solidworks_workflow.py` 启动本地 MCP stdio 会话，串行执行 `create_part`、`create_sketch`、`add_circle`、`exit_sketch`、`create_extrusion`。写入前核对当前活动文档，避免切换窗口后继续操作其他零件。
4. `save_file` 保存暂存 SLDPRT。关闭并重开后，用 `list_bodies` 和 `get_mass_properties` 核对单实体及体积（与任务参数的理论体积相差最多 0.1%）。通过才发布文件，保存检查点。
5. 「成果 → 预览」显示根据已确认几何生成的正视示意、尺寸和复验信息，提供原生 SLDPRT。原生三维查看和后续编辑在 SolidWorks 完成。

### SolidWorks MCP 配置

Windows 上使用桌面 SolidWorks。上游 2.2.0 运行源码、MIT 许可证和依赖锁文件位于 `mcp/SolidworksMCP`。先在该目录执行 `uv sync --locked --no-dev`（Python 3.13 或以上）。工作台默认启动该目录下的 `.venv/Scripts/solidworks-mcp.exe`，无需相邻项目。通过以下可选环境变量覆盖本机配置：

```powershell
$env:SOLIDWORKS_MCP_EXE = 'C:\path\to\SolidworksMCP-python\.venv\Scripts\solidworks-mcp.exe'
$env:SOLIDWORKS_MCP_YEAR = '2026'
$env:SOLIDWORKS_PART_TEMPLATE = 'C:\ProgramData\SOLIDWORKS\SOLIDWORKS 2026\templates\gb_part.prtdot'
.\engineer\start-local.ps1
```

工作台与 SolidWorks 应在同一桌面账户运行。初版暂不接管任意原生零件修改、装配体和工程图。

实际联调使用 SolidWorks 2026 和 SolidWorks MCP 2.2.0，通过工作台规划并确认轮毂，外径 150 mm、厚 20 mm、中心通孔 ⌀60 mm、5 个 ⌀12 mm 通孔均布在 ⌀100 mm 分度圆上。关闭并重开 SLDPRT 后核对到 1 个实体，体积 285,570.77 mm³，下载文件与交付文件一致。

## WPS 文档

模板库的「编制设计文档」入口优先检索当前项目绑定目录。独立对话使用当前工作区。检索覆盖 UTF-8 文本、DOCX、含文本层的 PDF、XLSX 等，会把相关段落、出处和共享参数提供给模型。文档可填写模板中的章节位置，或在末尾追加缺失的章节。各章可附实际采用的相对路径及章节来源，资料缺失或冲突的内容列为待确认。

任务单固定模板摘要、检索来源和章节草稿。用户核对后，`agent_workflows.py` 在独立副本中调用 WPS MCP 写入并保存，检查生成的 DOCX 是否包含已确认的章节内容，并按可用性导出 PDF。一个模板可以生成多份独立成果。

任务单内的「工作流步骤」展示规划和执行阶段。CAD 多阶段绘制、SolidWorks 草图与拉伸、WPS 资料查找与章节写入按各自流程展开。前端从任务记录读取阶段的完成、进行中、失败或中断状态。

## 共用的确认、执行和交付

- `engineering_tasks.py` 按用户和对话保存任务、修订、参数快照、确认状态及事件。`engineering_runtime.py` 在 `/tasks` 接收确认，分别为 AutoCAD、WPS、SolidWorks 排队。
- 任务通常经过待确认、排队、执行、校验和完成。失败后先检查摘要检查点和成果状态，符合条件时自动重试一次，之后可手动重试。参数或模板变化时须重新规划。服务重启会恢复排队任务，核对已完成的检查点，中断且结果不明确的任务等待人工核对。
- 发布名称来自任务单。已绑定的工作区优先，否则在默认保存位置下为当前对话创建子目录。任务成果保存后，前端刷新工作区。对话和任务卡都可查看模型或工具调用。
- 公共资料优先用本地知识库。打开联网搜索后，模型可调用 DeepSeek 按需检索公开参数和标准。启用官方推荐时，用户可预览节选，选择收录或跳过；包含该推荐的 CAD 新建任务须在选择后确认执行。
