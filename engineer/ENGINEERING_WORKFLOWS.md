# 工程工作台工作流

## 启动与选择

在项目根目录运行 `./engineer/start-local.ps1`。默认网页端口为 3047，后台端口为 3048。工作台根据当前消息、文件引用和活动 DWG 选择工作流。左下角选定的模型负责理解需求和生成任务单。已确认的 CAD、WPS、SolidWorks 任务由后端直接执行。

## AutoCAD 新建

1. `agent_backend.py` 的 `create_drawing` 解析单位、图元、组件、绘制阶段和默认建议。适用时把确认过的共享数据绑定到几何字段。
2. 任务单固定对话模板的快照与组件资源摘要。复杂图按阶段确认，清楚的常规新建可以把建议值列到同一份任务单。
3. `cad_create_workflow.py` 启动或连接 AutoCAD，在空白图或任务模板副本中设定单位、按阶段创建图元并保存临时 DWG。
4. 校验 DWG 文件头、单位、图元与模板图层后发布。AutoCAD 工具按序执行，常用操作在访问图档前等待 COM 就绪。

用厂家图复绘时，图像识读按视图保留外轮廓、开口、部件位置和出处。任务单的「原图识读记录」展示模型读到的内容，便于和规划几何及保存后的 DWG 对照。未标尺寸的形状可用示意几何表达，并在图中注明待核对项。

圆头槽可用同一轮廓生成薄边投影、长轴中心线及关联尺寸。`plate_edge_view` 按 `top`、`bottom`、`left` 或 `right` 投影正视图的闭合开孔。上下边视保留 X 坐标，左右边视保留 Y 坐标。槽中心间距用 `:bounds_center`，板厚可量到派生轮廓的两个顶点。`anchored_dimension` 会自动生成保存后验收。额外的线性尺寸规则用尺寸 ID 作 `target`，用 `anchors` 引用轮廓或圆孔。

独立的图元验收可直接使用 `feature_count`（目标阵列与 `expected.count`）、`feature_diameter`（目标圆与 `expected.value`）和 `feature_dimension`（目标轮廓、`expected.axis` 与 `expected.value`）。长度支持指定 `unit` 和 `tolerance`。建单时检查计划几何，保存后从 DWG 回读同一组对象。

同视图的中心线、孔尺寸、关联尺寸、填充可从对象引用取得视图，派生轮廓的引用也决定编译顺序。任务计划保留原始引用，加载时重新解析归属。投影仍明确指定目标视图，来源视图可由被投影的轮廓确定。显式视图和引用冲突时，任务单会指出冲突对象。

关联尺寸的 `position` 可留空、填 `auto` 或给二维坐标。水平尺寸可用 `top` 或 `bottom`，垂直尺寸可用 `left` 或 `right`。方位只影响标注位置，测量点由原引用确定。自动排版先为已定位的文字留空间，再安排视图标题、图名和技术说明。

自动排版时，线性尺寸按数字、箭头和引线占用的范围选择标注位置。保存后从 DWG 的原生尺寸图形回读文字边界和线段。尺寸数字叠压以及引线穿过文字会出现在排版验收中。

二维平面中的 `wall` 用 `geometry.points` 的两个中心线点和 `thickness` 定义直墙。`door_opening` 和 `window_opening` 用同视图的 `geometry.wall`、`offset`、`width` 引用墙段和洞口尺寸。门的 `hinge` 为 `start` 或 `end`，`swing` 为面向墙终点时的 `left` 或 `right`。`properties.name` 用于任务单和后续文字修改。墙、门、窗使用各自的图层，并由开口生成实际断墙、门窗符号和可选宽度标注。门默认生成宽度标注，窗可用 `dimension=true` 开启。总尺寸和定位尺寸可通过 `.start_cap`、`.end_cap`、`.start_jamb`、`.end_jamb` 的 `:start` 或 `:end` 端点关联。

在当前对话打开已完成的关联图纸后，可用 `resize_hosted_opening` 调整洞口宽度。默认固定门铰链或窗中心。任务单显示修改前后的宽度，确认后发布新 DWG。保存后检查墙面、洞口边、门窗符号和相关尺寸的实际几何。

多视图可用 `direction` 表达朝向，视图局部几何按实际边界错开摆放。指定了 `origin` 的视图保持该位置。与主视图关联的薄边投影沿用同一 X 基准。视图包含不能从计划求出边界的图块时，需明确给出各视图的图纸位置。

绘制安装示意时，用 `search_components` 的名称和 `spec` 查找与资料、视向相符的图块。`component_insert` 通过 `inputs.anchors` 引用同一视图的孔心或其他已有基准，使用 `parameters.component_id` 指定组件。默认图层为 `COMPONENTS`。保存后核对图块引用和插入点，原有安装孔继续作为可测几何保留。

用户另要一张库组件安装示意时，新建任务会引用本对话已完成的零件计划。如果当前打开的是修改结果，工作台沿其已登记的来源找到零件计划。模型从孔组摘要选择组件和孔径，`create_catalog_assembly` 在本地从同一组孔生成孔形、标注和图块位置。任务单显示装配依据。用户要求图中使用库组件时，只有实际检索并插入图块的计划可以提交确认；缺少适用规格可通过确认单核对替代方案。

### 从 Excel 验收二维图纸

上传 Excel 时，可在 `CAD 验收` 工作表首行使用下表列名。视图和对象 ID 与绘制计划对应，`名称` 可填写便于核对的说明。同一视图中的圆心、线段端点和多段线顶点可直接作为尺寸测量点。顶点序号从 0 开始，方向使用 `x`、`y` 或 `aligned`，尺寸在 1:1 模型视图中核对。

| 要求类型 | 视图 ID | 对象 ID | 图元类型 | 起点 | 终点 | 方向 | 数值 | 单位 | 名称 |
| --- | --- | --- | --- | --- | --- | --- | ---: | --- | --- |
| 必画图元 | front | profile | polyline | | | | | | 外轮廓 |
| 线性尺寸 | front | edge_to_hole | | profile:vertex.0 | hole:center | x | 32 | mm | 板边到孔心 |

必画图元支持 `line`、`polyline`、`circle`，验收核对指定视图中的实体是否存在及类型是否一致。线性尺寸测量点可引用圆心 `:center`、线段两端 `:start` 与 `:end`、多段线顶点 `:vertex.序号`、轮廓极值 `:min_x`、`:max_x`、`:min_y` 或 `:max_y`。使用 `anchored_dimension` 时提交测量点引用即可由编译器取坐标和摆放标注。对不在同一水平或垂直线上的测量点，明确指定 `axis`。模型计划可通过 `linear_dimension_relation` 和 `feature_presence_relation` 增加同类验收。Excel 公式值应在保存前完成计算。

单个来源参数可绑定半径或验收尺寸等标量。绑定二维点时，按 X/Y 顺序提供两个坐标参数 ID，也可用 `.0` 或 `.1` 指定一个分量。混合轮廓可通过 `geometry.circular_reliefs` 指定基线段 `segment`、同视图圆 `circle`、间隙 `clearance` 和方向 `side`。闭合轮廓默认向内，开放轮廓使用明确的 `left` 或 `right`。编译器计算圆与基线交点并生成可编辑圆弧。版面默认使用实际几何范围，明确的包络验收可用 `nominal_envelope` 指定 `width` 或 `height`，并可用 `view` 限定视图。

任务单固定附件摘要、单元格和规则。提交草稿时检查计划，保存后独立读取 DWG 再检查图元和尺寸端点。必验规则必须有可执行的检查，待人工核对的项目在验收结果中显示为未检查。普通 Excel 可继续作为图纸参数来源。自由文字写成的视图清单需要先整理为可执行规则。

## AutoCAD 修改

1. `inspect_drawing` 从用户指定图纸或活动 DWG 核对源图、单位、图层、句柄及原属性。
2. `modify_drawing` 保存目标、修改前后值和影响范围。前端可高亮目标。范围支持已选实体、同半径圆、单个图块参照；改变范围要确认新版本。
3. `cad_modify_workflow.py` 核对来源摘要，在副本上执行修改和新增，另存并复验属性、单位与文件格式。

来源是已有 DWG 时，可通过 `inspect_drawing.handles` 一次核对多个目标。成组几何修改在同一 `modify_drawing.edits` 提交 `line_endpoints`、`polyline_vertices` 和 `dimension_witnesses`。轻量多段线支持按零起始索引修改已有顶点与凸度。尺寸修改适用于标准 XY 平面上无外部关联的原生对齐或旋转尺寸。系统重新计算尺寸值并保留原有句柄和样式。

成组修改按完整任务单确认。系统从另存的 DWG 独立回读端点、顶点、凸度、测量点和尺寸读数，校验通过后才发布副本。来源版本变化或任一成员校验失败时，需要重新核对后提交。

修改线性尺寸后，系统按保存后的尺寸文字、尺寸线和室名等文字范围检查碰撞，需要时调整本次修改标注的摆放。指定 `repair_dimension_layout=true` 可提交纯排版任务，对整张图的线性尺寸做同样检查。排版保留测量点与实测尺寸，最后回读图面并报告仍待处理的碰撞。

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
