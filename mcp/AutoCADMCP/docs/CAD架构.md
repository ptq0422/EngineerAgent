# 二维 CAD 架构与联调

本文覆盖 EngineerAgent 的二维 CAD 创建链路。下文 Python 文件默认位于 [engineer](../../../engineer)，AutoCAD 适配层位于 [autocad_mcp](../src/autocad_mcp)。同一版本的前端、Python 后端和 MCP 要一起更新，尤其是直径标注参数。

## 从输入到交付

```mermaid
flowchart TD
    U[工作台对话和附件] --> R[需求契约和参数来源]
    R --> P[模型提交 plan_version=2]
    P --> N[归一化和契约校验]
    N --> C[编译成调用序列和验收规则]
    C --> T[持久化任务单]
    T -->|确认任务版本| X[工作流经 stdio 调用 AutoCAD MCP]
    X --> D[暂存 DWG 并读取实际实体]
    D --> V[尺寸、关系、需求覆盖及排版检查]
    R --> V
    V -->|满足交付条件| A[发布 DWG 并保留归档]
    A -->|按需| I[打印归档副本和视觉评审]
    A -->|独立任务| W[WPS 报告或 Excel 修订]
```

### 1. 需求和参数

- 工作台经 `app/api/chat-attachments/route.js` 和 `document_sources.py` 处理附件。Excel 可保留工作表和单元格地址。PDF 文字、页面图像和模型识别结果的证据强度不同。
- `workflow_intent.py` 和 `agent_backend.py` 区分新建、修改与资料任务。`cad_request_contract.py`、`cad_request_dimensions.py`、`cad_request_semantics.py` 记录可识别要求和来源。`engineering_parameters.py` 负责绑定、单位转换和数量类型。缺少来源、冲突、假设和可自由设计部分要分别处理。
- 候选方案仅在支持的领域使用。`cad_candidate_review.py` 与 `cad_request_decisions.py` 比较候选并核对选择依据。普通文档复绘无需先生成多个方案。

### 2. 计划、编译和任务

1. 模型通过 `create_drawing` 提交计划。`cad_plan.py::normalize_plan` 是统一入口。`cad_plan_normalize.py` 处理别名和参数化特征展开，`cad_plan_contract.py` 检查 ID、引用、视图、依赖和操作参数。草稿修正发生在真实执行之前。
2. `cad_plan_compile.py` 把视图局部坐标变换为图面坐标。`cad_presentation.py` 负责视图占位、标注和文字避让。`cad_relations.py`、`cad_spatial_relations.py`、`cad_derivations.py` 生成或绑定关系，并用编译几何预检。涉及来源参数、编译缺失与真实绘制失败时，应分别排查对应阶段。
3. 任务保留 `planV2`、`calls`、`callOutputs`、`callViews`、`viewFrames`、`requirements` 和资料证据。前三组调用相关数组以索引对应。逻辑输出 ID 连接计划与验收，DWG handle 连接输出与某份文件中的实际实体。
4. `engineering_tasks.py::TaskStore` 用 SQLite 保存任务、修订号和活动记录。用户确认指定版本后，`engineering_runtime.py` 分派执行。`cad_create_workflow.py` 调用 MCP、记录实体句柄、暂存并验收。修改已有图纸另走 `cad_modify_workflow.py`，还需验证原图和保留项。

### 3. 实际文件的证据

| 问题 | 证据与位置 | 能证明的范围 |
| --- | --- | --- |
| 是否首次建单 | planning 中第一次 create_drawing 的状态 | 后续补交成功不能抹掉首稿退回 |
| 文件画出了什么 | `cad_coverage.py` 调用 `read-dwg-geometry.mjs` 按 handle 读取已保存 DWG | 可读实体的几何、尺寸端点、测量值及标注图形 |
| 是否符合关系 | `cad_relations.py::evaluate_relation` 与 `relation_outputs` | 已绑定的约束。由同一计划生成的规则可能漏掉原文未被提取的要求 |
| 需求是否覆盖 | `cad_request_trace.py`、`cad_request_evidence.py`、`cad_trace_report.py` | 逐项区分可验证证据、待核对和缺失项 |
| 是否清晰 | `cad_presentation.py::check_saved_annotations`、`cad_dimension_layout.py` | 部分图面冲突可警告或修正。任务 completed 仍可能有排版警告 |
| 是否需看图 | `cad_visual_review.py` 和 `app/components/cad-visual-review.js` | 按需将归档副本交给 Core Console 打印，核对摘要，可查看局部和对照资料。模型意见不改原图 |

**跟踪一个剖面直径。** 在剖视图使用 `anchored_dimension`，`inputs.anchors` 引用本视图的两侧轮廓点，`inputs.diameter_source` 指向母视圆，`parameters.axis` 平行于剖切线。两个视图沿测量轴共享局部原点与正方向，允许不同图面位置和比例。系统同时检查母视圆、实际剖切线、剖面两端及原生尺寸，MCP 用 TextPrefix 加直径符号。测试见 [test_cad_section_diameter.py](../../../engineer/tests/test_cad_section_diameter.py)。该关联保存在工程任务中，直接编辑 DWG 后不会自动联动。

**资料闭环。** Excel 修订由 `cad_excel_revision.py` 处理已支持的绑定，WPS 报告由 `cad_wps_report.py` 依据已确认来源生成。新建 DWG 无需自动生成报告。手工改过的文件与归档版本应分别复核。

## 在 Windows 拉取和运行

在仓库根目录执行，使用 Node.js 24、uv、Python 3.12 和能运行 AutoCAD 的桌面账户。已有环境先保存自己的本地修改。配置参见 [根目录说明](../../../README.md) 与 [MCP 安装说明](../../README.md)，密钥只放本机。视觉打印还需要 AutoCAD Core Console 和 PDF 打印设备。

```powershell
git pull --ff-only origin main
git submodule update --init -- agent-core
uv --directory agent-core sync --locked --no-dev --python 3.12
uv --directory mcp/AutoCADMCP sync --locked --python 3.12
uv --directory mcp/WpsMCP sync --locked --python 3.12
npm --prefix engineer ci
$python = '.\agent-core\.venv\Scripts\python.exe'
uv pip install --python $python pypdfium2 pdfplumber pillow openpyxl python-docx pywin32 python-dotenv uvicorn starlette pytest
.\start-local.ps1
```

根启动器默认网页 32621、后端 32624。以启动输出为准。前端单独运行不能替代任务后端。MCP 由工作流按需启动。模型、桌面应用和本机路径不会随 Git 同步。补装包使用当前可解析版本，后续重新同步 SDK 环境可能需要重新补装。

## 验证与维护

```powershell
$python = '.\agent-core\.venv\Scripts\python.exe'
& $python -m pytest (Get-ChildItem engineer/tests/test_cad*.py).FullName -q
node --test (Get-ChildItem engineer/tests/*.test.mjs).FullName
& .\mcp\AutoCADMCP\.venv\Scripts\python.exe -m unittest discover -s mcp/AutoCADMCP/tests
$audit = '.\engineer\cad_plan_audit.py'
$start = & $python $audit --checkpoint
# 此处在工作台新建一份独立任务，确认并等到保存完成
& $python $audit --after $start --expected 1 --verify-dwg
```

回放固定输入、模型首次规划、真实存盘验收和独立原文复核要分开记录。新增能力需要给出失败反例及不应改变的相邻场景。先定位信息在哪一层丢失，再改负责该语义的模块。禁止在生产分支按测试图号分派逻辑。

历史记录见 [路线图](CAD开发进度与路线图.md) 和 [首稿验收](CAD首稿验收.md)。文中本地 result 路径是实验记录。工作区图纸、原始附件、数据库和模型日志不随本次提交分发。
