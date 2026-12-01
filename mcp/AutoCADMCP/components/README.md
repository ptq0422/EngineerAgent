# 组件库

AI 设计工程师可调用的标准件库。组件来自 AutoCAD 2026 自带的示例图块库（DesignCenter），已复制到本目录，**与 AutoCAD 安装目录完全独立**：改这里不会影响 CAD，删掉 CAD 也不影响这里。

## 目录

文件夹名就是组件分类。每个 DWG 是一组同类件，同名 `.components.json` 是这组件的说明文件。

| 分类（文件夹） | 文件 | 组件数 | 内容 |
| --- | --- | ---: | --- |
| 紧固件 | Fasteners - Metric.dwg | 20 | 公制螺栓、螺母、垫圈、螺钉 |
| 紧固件 | Fasteners - US.dwg | 20 | 英制螺栓、螺母、垫圈、螺钉 |
| 管件 | Pipe Fittings.dwg | 20 | 阀、弯头、三通、四通、法兰、渐缩管 |
| 管件 | Plant Process.dwg | 20 | 工艺管路件 |
| 焊接 | Welding.dwg | 19 | 焊接符号 |
| 电气 | Electrical Power.dwg | 20 | 电气元件 |
| 电气 | Basic Electronics.dwg | 24 | 基础电子元件 |
| 电子 | CMOS Integrated Circuits.dwg | 25 | CMOS 集成电路符号 |
| 电子 | Analog Integrated Circuits.dwg | 19 | 模拟集成电路符号 |
| 液压气动 | Hydraulic - Pneumatic.dwg | 20 | 液压、气动元件 |
| 暖通 | HVAC - Heating Ventilation Air Conditioning.dwg | 19 | 暖通设备 |
| 建筑 | House Designer.dwg | 20 | 建筑构件 |
| 建筑 | Kitchens.dwg | 21 | 厨房设备 |
| 建筑 | Landscaping.dwg | 17 | 景观构件 |
| 建筑 | Home - Space Planner.dwg | 20 | 空间布置件 |
| | **合计** | **304** | |

分类只看文件夹名：同一文件夹下的所有 DWG 共用一个分类。元数据里的 `category` 字段是可选的覆盖项，一般不用写。

## 一个组件长什么样

`管件/Pipe Fittings.components.json` 的片段。键是 DWG 里真实的块名，不能改：

```json
{
  "阀 - 门法兰连接": {
    "name": "闸阀",
    "spec": "DN50",
    "category": "管件",
    "unit": "inch",
    "base_point": [0, 0],
    "size": [1.1, 0.3],
    "ports": { "end_a": [0, 0], "end_b": [1.1, 0] }
  }
}
```

| 字段 | 作用 | 谁来用 |
| --- | --- | --- |
| 键（块名） | 定位 DWG 里的块定义，必须与块名完全一致 | 机器 |
| `name` | 显示名，中文 | 人、AI 搜索 |
| `spec` | 规格，如 DN50、M10×20 | 人、AI 搜索 |
| `category` | 分类，默认取文件夹名 | 人、AI 筛选 |
| `unit` | 源块单位（inch / mm） | 插入时换算 |
| `base_point` | 块基点，插入点对的就是这个点 | 定位 |
| `size` | 包围盒尺寸 | 判断占位、排布 |
| `ports` | 接口坐标，以基点为原点的局部坐标 | 相邻件对接 |

## 怎么加新组件

三种情况，按顺序试：

1. **整组加**：把一个 DWG 拷进对应的分类文件夹，然后跑一次刷新命令生成说明骨架。
2. **单个件加**：在分类文件夹里新建 `闸阀.dwg`（WBLOCK 出来），再建同名 `闸阀.components.json`。
3. **只补说明**：DWG 已经在，直接在 JSON 里改 `name`、`spec`、`ports`。

刷新说明骨架（不会覆盖你已填的内容，只补缺失字段）：

```powershell
cd E:\AutoCad\AutoCADMCP
.\.venv\Scripts\python.exe tools\build_component_sidecar.py --library "E:\AutoCad\AutoCADMCP\components" --recursive
```

需要 AutoCAD 正在运行（脚本通过 ObjectDBX 读 DWG 里的块名和尺寸）。

## 检查组件库

组件资料允许不完整。单位、规格、尺寸和接口坐标缺失时会作为警告显示，不阻止组件检索和插入。JSON 格式错误会作为错误显示；跨文件同名块也会提示，因为它可能导致插入冲突。

不启动 AutoCAD 即可检查项目库：

```powershell
.\.venv\Scripts\python.exe tools\validate_components.py
```

也可以在 MCP 服务中调用 `component_validate`。结果包含组件数量、`errors` 和 `warnings`。

几何审计需要 AutoCAD 运行，会读取 DWG 中每个命名块的实际包围盒，检查 JSON 的 `size` 和 `ports` 是否与几何范围一致。它只报告问题，不会自动改写 JSON：

```powershell
.\.venv\Scripts\python.exe tools\audit_components.py --output .workbuddy\component-geometry-audit.json
```

也可以用 `--library` 指定单个 DWG 或其他组件库目录，用 `--include-clean` 输出没有问题的块。审计报告中的 `size_mismatch`、`port_outside_bounds` 和 `zero_size` 需要结合 CAD 画面人工确认，尤其是三通、四通、弯头等多接口件。

组件插入到目标图档时会使用 `ACM_<component_id>` 作为目标图中的块定义名，避免不同源 DWG 的同名块互相冲突。工具结果中的 `block_name` 仍是源 DWG 块名；`destination_block_name` 是目标图中的实际定义名。

## 命名约定

- 文件夹 = 分类。新建分类就新建文件夹，名字用中文。
- DWG 文件名 = 一组件的名字。要拆细就拆成多个 DWG。
- JSON 文件必须与 DWG 同名同目录，否则读不到。
- 不要改 DWG 内的块名，改了 JSON 的键就对不上。

## 已知限制

- `ports` 是**按包围盒自动推导**的两个端点。直的件（螺栓、直管、阀）基本可用；**四通、三通、弯头这类多口件必须人工改成真实接口位置**，否则 AI 对接会错位。
- 插入时服务自动按单位换算，不用手填 `scale`。管件库源块单位是英寸，插进毫米图会自动 ×25.4。
- 组件里没有材质、标准号、厂商料号，需要时在 JSON 里加字段，AI 会一并读到。
