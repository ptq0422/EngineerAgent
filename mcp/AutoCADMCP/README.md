# AutoCADMCP

在 Windows 上通过本地 MCP 客户端操作 AutoCAD 2026。服务支持 stdio 和 Streamable HTTP，由 pywin32 调用 AutoCAD ActiveX。可用范围由 AutoCAD 2026 的 ActiveX 接口决定。项目实现了《功能列表.txt》列出的 23 个模块，提供 55 项工具。

## 安装和连接

环境要求为 Windows、已安装且可正常启动的完整版 AutoCAD 2026，以及 Python 3.11 或更高版本。客户端、Python 服务和 AutoCAD 须运行在同一个交互式 Windows 会话，并采用相同的权限级别。首次连接时建议只打开一个 AutoCAD 2026 实例，因为 COM 运行对象表可能返回其中任一已注册实例。

解压项目，并在项目目录执行：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
```

在支持本地 stdio 服务器的 MCP 客户端添加以下配置，将 `command` 改成项目中虚拟环境 Python 的绝对路径：

```json
{
  "mcpServers": {
    "AutoCADMCP": {
      "command": "C:/Projects/AutoCADMCP/.venv/Scripts/python.exe",
      "args": ["-m", "autocad_mcp.server"]
    }
  }
}
```

默认程序为 `E:\AutoCad\CAD2026\AutoCAD 2026\acad.exe`。在客户端的服务器环境中设置 `AUTOCAD_EXE` 即可覆盖。原生命令默认关闭，需要时可在同一个环境中设 `AUTOCAD_MCP_ENABLE_COMMAND=1`。原生命令继承当前 AutoCAD 的操作权限，请只对可信客户端启用。

## 作为独立的 Streamable HTTP 服务运行

激活项目目录中的 Python 环境后，在 AutoCAD 所在的交互式 Windows 会话内启动：

```powershell
.\.venv\Scripts\python.exe -m autocad_mcp.server --transport streamable-http
```

MCP 客户端使用 **Streamable HTTP** 连接 `http://127.0.0.1:8765/mcp`。服务作为独立进程运行，客户端断开后仍继续监听。前台运行时按 Ctrl+C 停止。可传入 `--port 9000` 更换端口，MCP 路径始终为 `/mcp`。

Codex 可通过以下命令添加 HTTP 连接：

```powershell
codex mcp add AutoCADMCP-HTTP --url http://127.0.0.1:8765/mcp
```

默认只监听本机回环地址。所有客户端共享同一个 Windows 会话和 AutoCAD 实例，COM 操作串行执行。多客户端编辑时应明确指定目标图档。原生命令开关智能体调用示例：

1. 调用 `component_list({"limit": 25})`，查看分类。需要完整清单时，保持筛选条件不变，把每次返回的 `next_offset` 传给下一次调用的 `offset`，直到返回 `null`。
2. 已知用户需要哪类图块时，可用 `component_list({"category": "管件"})`，或者按规格调用 `component_search`。
3. 选定一项后，把该条目的真实 `component_id`、目标图档名和插入点传给 `component_insert`。目录更新后如找不到 ID，重新浏览或搜索。

在启动 HTTP 服务的进程环境中设置。

### 允许局域网客户端连接

在运行 AutoCAD 的电脑上执行 `ipconfig`，找到活动网卡的 IPv4 地址。从项目根目录启动服务，把示例中的 `10.158.9.113` 换成该网卡的当前地址：

```powershell
.\.venv\Scripts\python.exe -m autocad_mcp.server --transport streamable-http --host 10.158.9.113 --port 8765
```

局域网客户端选择 **Streamable HTTP**，填写 `http://10.158.9.113:8765/mcp`。服务器本机的客户端也可以使用这个地址。服务要求 `--host` 使用具体的 IPv4 地址，`0.0.0.0` 不适用。如果原服务仍监听 `127.0.0.1`，请更新客户端配置，或保留独立的本机监听供原客户端使用。

服务没有 HTTP 身份验证。能访问端口的设备可以调用 AutoCAD 工具，因此请仅在可信局域网中使用。如 Windows 防火墙阻止连接，可按所在网络的管理要求将入站 TCP 8765 的来源限制为可信客户端 IP 或指定子网。请勿将该端口转发到互联网。

## 项目组件库和自定义组件库

组件库位于项目内的 `components` 目录，与 AutoCAD 安装目录无关。目录下的每个子文件夹是一个分类，文件夹名即分类名；每个 DWG 是一组同类组件，同名 `.components.json` 提供这组件的名称、规格、单位、尺寸和装配锚点。索引通过 ObjectDBX 读取 DWG，AutoCAD 界面无需打开源图档。

```text
components/
├─ 管件/Pipe Fittings.dwg + Pipe Fittings.components.json
├─ 紧固件/Fasteners - Metric.dwg + Fasteners - Metric.components.json
└─ …按业务分类
```

用环境变量 `AUTOCAD_MCP_COMPONENTS_DIR` 可指向别处的组件库；`components/README.md` 记录了分类清单、字段含义和新增组件的步骤。

组件、块、元数据、`component_id`、目标块名和各类验收的关系见 `docs/组件库处理说明.md`。

- `component_list` 可在不知道名称时浏览全部已配置的组件。无参数时返回第一页，包括 `categories` 分类及数量、`components` 组件、`total` 总数、`next_offset` 和 `warnings`。可从分类清单选择 `category`，也可按 `library` 限定来源（`components` 项目库、`custom` 外部目录、`designcenter` 安装目录中的示例）。每页最多 100 条。
- `component_search` 接受 `query`、`spec`、`category` 和可选的 `library`。返回组件 ID、原始块名、名称、规格、别名、源文件、单位、块基点和装配锚点 `ports`。例如，查找 `query="六角头螺钉"`、`spec="M10×20"`。
- `component_validate` 离线检查组件库的 DWG 与 JSON 配对、元数据格式、可选字段及跨文件同名块，不需要启动 AutoCAD。缺少规格、单位或接口数据只产生警告。
- `component_geometry_audit` 只读读取 DWG 中每个命名块的实际包围盒，检查 JSON 的 `size` 和 `ports` 是否落在实际几何范围内，并报告空几何、不可读实体和尺寸偏差。可传入组件库目录或单个 DWG 路径；需要 AutoCAD 运行。
- `component_insert` 接受搜索结果中的 `component_id`、目标 `drawing` 和插入点 `position`，还可指定 `scale`、弧度角 `angle` 和 `layer`。服务将选中的块定义复制到目标图档并在模型空间插入，返回块参照句柄。返回的 `ports` 是按插入参数换算后的世界坐标，可直接作为相邻组件的插入点，实现首尾串接。目标图中的块定义名使用 `ACM_<component_id>`，避免不同源 DWG 的同名顶层块互相冲突；返回的 `block_name` 是源块名，`destination_block_name` 是目标块名。相同来源和版本可重复插入并复用定义。
- 插入时按 AutoCAD 的单位规则自动换算：块单位与图档单位不一致会乘对应系数（英寸块插入毫米图 ×25.4），实际使用值见返回的 `scale` 与 `unit_factor`。`scale` 参数表示相对真实大小的倍数，默认 1。
- 规格优先取元数据，没有时从块名推断。标准号、公称通径和厂商料号应由组件库提供。

在启动 HTTP 服务的同一 PowerShell 中设置额外的外部目录。多个绝对路径用分号分隔，目录会递归扫描：

```powershell
$env:AUTOCAD_MCP_BLOCK_DIRS = 'D:\CAD\标准件;D:\CAD\工艺图库'
.\.venv\Scripts\python.exe -m autocad_mcp.server --transport streamable-http
```

自定义 DWG 应包含命名块定义。可在 `Valves.dwg` 同目录放置 UTF-8 文件 `Valves.components.json`，以 DWG 内的准确块名为键，补充中文名、别名、规格、尺寸和接口坐标。例如：

```json
{
  "GATE_VALVE_50": {
    "name": "闸阀",
    "spec": "DN50",
    "aliases": ["闸板阀", "gate valve"],
    "category": "管件",
    "size": [120, 60, 0],
    "ports": {
      "inlet": [-60, 0],
      "outlet": [60, 0]
    }
  }
}
```

`ports` 是以块基点为原点的局部坐标，单位与源块一致，三维锚点可写 `[x, y, z]`。`component_insert` 会按 `position`、`angle`、`scale` 把锚点换算成世界坐标返回，相邻组件可直接用上一个组件的出口坐标作为插入点。缺少锚点时该组件只返回空 `ports`，不影响插入。

可用 `tools/build_component_sidecar.py` 扫描 DWG 自动生成骨架：按包围盒推导 `size` 和 `end_a`/`end_b` 两个端点锚点，已存在的字段不会被覆盖，适合先批量生成再人工修正。

```powershell
.\.venv\Scripts\python.exe tools\build_component_sidecar.py --library "E:\CAD\标准件\Valves.dwg"
.\.venv\Scripts\python.exe tools\build_component_sidecar.py --library "E:\CAD\标准件" --recursive
```

## 工具

下列名称可在 MCP 客户端的工具列表中查看完整输入字段。带 `drawing` 的操作接受图名或绝对路径，省略时使用当前图档。多个图档同时打开时，建议传完整路径。工具返回的 `handle` 是当前图档中的实体句柄，可用于后续查询与编辑。

### 坐标参数格式

- 单个坐标点用 `[x, y]` 或 `[x, y, z]`，各分量为数字。二维点的 Z 值按 0 处理。
- 尺寸标注的 `points` 是点数组，每个点单独放入一个数组。直径标注示例为 `{"kind":"diametric","points":[[0,0],[80,0]],"leader_length":20}`。
- 轻量多段线的 `vertices` 是二维顶点数组，例如 `[[0,0],[80,0],[80,40]]`。开放线至少两个顶点，闭合线至少三个顶点。
- 三维实体的 `dimensions` 是尺寸数值列表。例如长方体传 `[80,40,20]`，分别表示长、宽、高。

### 应用、文件和制图

- **应用管理** · `acad_start` 启动或连接，`acad_connect` 仅连接并检查空闲状态，`acad_quit` 在所有图档已保存时正常退出。
- **图档管理** · `drawing_list`、`drawing_new`、`drawing_open`、`drawing_activate`、`drawing_save`、`drawing_close`。打开 DWG 默认只读，传入 `read_only: false` 请求可写打开。新图可选 `template_path`。另存传入未使用的 `new_path`。关闭未保存图纸须先保存或传入 `discard_changes: true`。
- **二维绘图** · `draw_line`、`draw_circle`、`draw_arc`、`draw_polyline`。坐标通常使用世界坐标及图档单位，二维坐标默认 Z 为 0。轻量多段线顶点是二维坐标，圆弧使用弧度。
- **三维绘图** · `draw_solid` 支持 `box`、`cylinder`、`sphere`。传入 `center` 及 `dimensions`，尺寸依次为长宽高、半径和高度、或半径。
- **实体编辑** · `entity_transform` 支持 `move`、`rotate`、`scale`、`mirror`、`offset`。移动与镜像用 `base`、`second`，旋转与缩放用 `base`、`value`，偏移只需有符号的 `value`。镜像和偏移返回新实体。
- **实体属性** · `entity_style` 每次修改 `color_index`、`lineweight`、`linetype`、`transparency` 或 `layer` 中一项。颜色为 ACI 索引，线宽为 AutoCAD 枚举，透明度用字符串。
- **图层** · `layer_list`、`layer_create`、`layer_activate`、`layer_update`、`layer_delete`。更新名称使用 `visible`、`frozen`、`locked` 或 `color_index`。当前、保留或被引用的图层由 AutoCAD 保护。

### 块、文字、尺寸和查询

- **块** · `block_create` 将指定实体复制进定义，`block_insert` 插入块，`block_edit` 重命名定义或分解块参照。分解保留原参照并返回新实体。
- **文字** · `text_create` 创建单行文字，`text_update` 修改内容或应用样式，`text_style_create` 创建指定 SHX 或 TTF 字体的样式。
- **标注** · `dimension_create` 支持 `aligned`、`angular`、`radial`、`diametric`。根据工具描述依次传入坐标点，半径和直径可指定引线长度。
- **边界** · `boundary_create` 从闭合共面边界创建 `hatch` 或 `region`。填充的句柄按外环顺序排列，图案默认 ANSI31。
- **查询** · `entity_find` 按图层或 ActiveX 类型筛选模型空间，分页读取。 `entity_inspect` 按句柄读取坐标、可用几何测量及样式。
- **选择集** · `selection_get` 获取当前选中的对象。 `selection_manage` 通过句柄设置命名选择集，读取或删除选择集。删除选择集会保留图档中的实体。

### 视图、输出和工程工具

- **视图与布局** · `view_zoom_extents`、`view_zoom_window`、`view_direction` 控制显示。 `layout_manage` 列出、创建或激活布局。 `viewport_create` 在指定图纸布局创建浮动视口。
- **导出** · `drawing_export` 支持 PDF、DXF 和 DWG。PDF 使用当前活动布局及 `pdf_device`，默认设备为 `DWG To PDF.pc3`。DXF 和 DWG 调用另存，并由 AutoCAD 更新活动文档状态。目标目录须存在且目标文件名未使用。
- **外部参照** · `xref_attach` 附加指定 DWG。 `xref_manage` 按块名执行 `reload`、`unload`、`bind` 或 `detach`。
- **变量和配置** · `system_variable` 读取或修改标量系统变量。 `application_display` 调整窗口可见性、十字光标大小。
- **原生命令** · `command_send` 启用后将单行命令提交给 AutoCAD。命令可能异步执行，返回的 `submitted` 仅确认提交。
- **事件** · `event_subscribe` 订阅一个已打开图档，`event_read` 以返回的游标增量读取，`event_unsubscribe` 释放订阅。每个订阅缓冲最近 512 条事件，超出时返回丢失数及中文提示。每个服务进程最多保留 16 个订阅，重启服务后需要重新订阅。图档关闭后仍可读取已采集事件，之后可取消订阅。
- **扩展数据** · `entity_xdata` 读写实体 XData。传入 `text` 时写入一个字符串并替换该注册应用名下的数据。省略时读取组码和值。
- **工程辅助** · `drawing_undo` 提交一次 AutoCAD 撤销。 `coordinate_translate` 进行 WCS、UCS、DCS 转换。 `geometry_measure` 计算距离和夹角，无需启动 AutoCAD。

## 调用示例

在客户端发送：“启动 AutoCAD，新建一张图，在 MCP_TEST 图层绘制一条从 [0,0] 到 [100,0] 的线和一个半径 20 的圆，缩放到全图，然后报告两个实体句柄。”

事件工作流先调用 `event_subscribe`，然后在桌面或 MCP 中操作该图档。调用 `event_read` 时传入 `subscription_id` 及上次返回的 `cursor`。事件时间戳为 Unix 秒，实体新增与修改事件只报告变更类型，可结合实体查询取得句柄。删除事件返回 AutoCAD 的内部对象 ID。

## 联调与排错

运行以下命令。完整验收会使用真实 AutoCAD，只编辑脚本创建的临时图档并输出临时成果。

```powershell
.\.venv\Scripts\python.exe .\tests\verify_2026.py --list-only
.\.venv\Scripts\python.exe .\tests\verify_2026.py
.\.venv\Scripts\python.exe .\tests\verify_components_http.py --stdio
python .\tools\audit_components.py --output .workbuddy\component-geometry-audit.json
```

`verify_components_http.py --stdio` 通过本地服务检查组件库结构、DWG 几何审计、同名组件检索、目标块定义、重复插入和插入点，最后丢弃它创建的临时图档。用 `--url` 可改为验证 Streamable HTTP 服务。`verify_2026.py` 可用 `--phase drawing` 或 `--phase events` 分开验证图档流程与事件。手工关闭所有已打开图档后，可用 `--phase lifecycle` 验证连接和退出。再次运行该模式可验证从进程未启动时开始的流程。
`audit_components.py` 通过 HTTP 调用 `component_geometry_audit`，默认只输出有问题的块；加 `--include-clean` 可输出全部块的几何摘要，`--library` 可指定单个 DWG 或其他组件库目录。审计是只读的，不会自动修改元数据。

已在 AutoCAD 2026（25.1）与 Python 3.14 上实测，通过 MCP stdio 验证二维与三维实体、图层、编辑、块、文字与标注、填充、布局、PDF／DXF／DWG 输出、外部参照、XData 重开回读和事件。

- 启动超时或 COM 调用被拒绝时，先处理 AutoCAD 窗口中的许可、恢复和插件对话框，并等到命令行空闲。更新操作报忙时，先查询图档状态，再决定是否重试。
- PDF 依赖 AutoCAD 可用的布局、纸张和 PC3。打印失败时先在桌面确认该布局能正常打印到文件。
- 服务串行执行 COM 调用。工程命令与桌面操作可以改变当前图档和撤销栈，连续修改时建议明确传入目标图档。
- 工具参数、业务错误和 COM 错误以中文返回，COM 错误附带 HRESULT。AutoCAD 自身弹窗和 Python、第三方组件的诊断日志取决于本机语言与组件。
- WPS 需要单独的自动化适配层，可复用本项目的 MCP 入口组织方式。

参考 [AutoCAD ActiveX 模型空间接口](https://help.autodesk.com/cloudhelp/2026/PTB/AutoCAD-LT-ActiveX-Reference/files/GUID-C541B6F2-1279-4D1C-8DC0-788F27F644EF.htm) 与 [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk)。

## 与 openJiuwen agent-core 的关系

当前 EngineerAgent 使用 openJiuwen agent-core 负责智能体、记忆、知识检索和业务工作流，AutoCADMCP 继续作为独立的 MCP 工具服务提供 AutoCAD 能力。对于本项目，从 Studio 原型转向代码化 agent-core 更适合控制请求参数、工作流校验和 Windows 本地 CAD/WPS 接入；Studio 仍可用于早期流程验证。

