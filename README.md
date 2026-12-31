# EngineerAgent · 面向机械装备制造企业的 AI 设计工程师

**Give Love 团队 · 湖南大学机械学院 · 基于 openJiuwen 的 Windows 工程工作台**

[系统架构](engineer/docs/Agent架构与技术方案.md) · [工程工作流](engineer/ENGINEERING_WORKFLOWS.md) · [快速部署](#setup) · [实时建模](engineer/docs/live-modeling.md) · [开发与验证](#dev)

EngineerAgent 将工程资料检索、设计任务规划、工业软件操作和成果验收集成到同一个本地工作台。工程师通过自然语言、参数表、参考图或选中的几何对象指定设计要求，工作台调用 AutoCAD、SolidWorks 和 WPS 生成原生工程文件，并将保存后的读数与原始要求逐项核对。

> **部署状态**　当前仓库锁定了包含项目修改的 `agent-core` 子模块。配置的 AtomGit 上游无法提供该提交。已有完整工作副本可以按下文安装，新环境需先取得包含该提交的团队副本。仅浏览文档或独立启动前端无需此子模块。

## 一、核心功能

| 模块 | 技术能力 | 主要成果 |
|---|---|---|
| 工程知识库 | 规范库与设计知识库分开管理，支持正文检索、章节恢复、工程图谱、标准件规格筛选与图示识读 | 原文出处、技术条件、规格参数及关联图表 |
| AutoCAD 二维设计 | 新建图纸、编辑副本、只读审图、Excel 参数联动、组件插入及原生标注处理 | DWG、图元读数、变更范围和条款检查结果 |
| SolidWorks 三维设计 | 单零件特征建模、多零件并行分派、装配与配合、追加运动任务、原生工程图与 BOM | SLDPRT、SLDASM、工程图、装配引用与测量记录 |
| 实时交互建模 | 三维旋转与缩放、点边面拾取、连续指令、撤销重做、空闲保存 | 可继续编辑的原生零件副本与版本预览 |
| 工程文档 | 项目资料筛选、模板填写、工程报告编制及 DOCX 结构检查 | 文档副本、来源信息及检查记录 |
| 任务管理与验收 | 参数快照、工作单确认、依赖调度、执行追踪、异常恢复与成品回读 | 任务历史、文件版本、分项判定及待复核项 |

### 设计与验收机制

- **需求可追溯。** 原始要求、附件来源、任务计划与实际读数分别保留。二维验收通过逻辑对象和 DWG 句柄关联保存后的实体，减少只核对计划产生的漏检。
- **修改范围可控。** 任务单记录计划修订和参数版本。确认与领取任务时分别核对版本。Excel 换版要求可追溯的原表和参数绑定，未绑定变化需要澄清。
- **装配按实例核验。** 相同零件定义可复用原生文件。不同安装位置的实例、配置、配合对象和间隙分别检查。
- **交付保留依据。** 报告引用对应版本的工程记录。缺少测量依据、来源已变化或尚未覆盖的条款需要补查。任务完成状态不能代替工程签审。

## 二、系统架构

```mermaid
flowchart TB
 U["工程师 · 自然语言、附件、工程对象"] --> UI["Next.js / React 工程工作台"]
 UI --> API["Python 本地服务 · 会话与项目上下文"]
 API --> A["openJiuwen · 意图识别、ReAct 推理与工具调用"]
 A <--> K["规范库、设计资料、工程知识图谱"]
 A --> T["结构化计划 · 参数快照、任务确认与依赖"]
 T --> R["工程任务运行时"]
 R --> C["AutoCAD · 制图与修订"]
 R --> S["SolidWorks · 零件、装配与运动"]
 R --> W["WPS · 模板与报告"]
 C & S & W --> M["MCP stdio · Windows 桌面软件"]
 M --> V["原生文件保存、回读与分项验收"]
 V --> UI
 UI <-->|SSE 与网格数据| L["实时建模会话"]
 L --> S
```

| 层级 | 核心职责 | 实现入口 |
|---|---|---|
| L6 应用交互层 | 对话、任务卡、二维图元映射和三维拾取 | [工作台](engineer/app/) · [实时视图](engineer/app/live/) |
| L5 工程业务工作流层 | 组织制图、建模、装配、验收与文档写入 | [二维流程](engineer/cad_create_workflow.py) · [多零件执行](engineer/solidworks_parallel.py) · [文档流程](engineer/wps_document_workflow.py) |
| L4 决策与编排层 | 拆解任务、检查依赖、分配资源与恢复执行 | [意图路由](engineer/chat_workflows.py) · [任务存储](engineer/engineering_tasks.py) · [运行时](engineer/engineering_runtime.py) |
| L3 工程知识与工具层 | 资料解析、规格查询、原生软件操作与工程技能 | [知识图谱](engineer/engineering_kg/) · [连接器](mcp/) · [技能](engineer/skills/) |
| L2 智能体能力层 | 多模型适配、动态工具装配、模型重试和上下文预算 | [智能体实现](engineer/agent_react.py) · [模型配置](engineer/agent_models.py) · [上下文管理](engineer/context_budget.py) |
| L1 基础框架层 | 智能体、Workflow、工具、记忆、检索和多模态能力 | [openJiuwen Core 接入说明](engineer/docs/openJiuwen-Core能力使用分析.md) |

**并发与依赖。** 一批最多提交 8 个工作流步骤，每步可通过 `after` 指向一个在先步骤。独立步骤可以并行规划。AutoCAD 与 WPS 分别管理应用队列，SolidWorks 按空闲实例分派零件任务，默认上限为 2，可配置为 1～4。总装依赖实际保存的零件文件。汇总多份独立成果的报告应在全部所需文件完成后再发起。

<a id="setup"></a>

## 三、快速部署

### 3.1 环境要求

| 组件 | 配置要求 |
|---|---|
| 操作系统 | Windows 交互式桌面。启动器使用当前用户的计划任务，桌面应用须在可访问的会话中运行 |
| 基础工具 | Git、Node.js 24、npm、uv、PowerShell |
| Python | 主服务、AutoCADMCP 和 WpsMCP 可使用 3.12，SolidworksMCP 需要 3.13 或以上。各项目使用独立虚拟环境 |
| 工程软件 | 按功能安装并授权 AutoCAD、SolidWorks、WPS 文字。先确认相应软件能新建、保存并重开文件 |
| 模型服务 | 自建智能体需要可访问的模型和对应凭据。向量化、图谱抽取、视觉识读及联网检索按需配置 |

### 3.2 获取源码与核对子模块

新工作副本先克隆主仓库。已有完整工作副本直接进入仓库根目录，跳过克隆。

```powershell
git clone https://github.com/ptq0422/EngineerAgent.git
Set-Location EngineerAgent
```

```powershell
git ls-tree HEAD agent-core
git submodule status -- agent-core
```

当前锁定提交为 `33480bbdb479acd30d609a5598c6469969211212`。`git submodule status` 中前缀 `-` 表示未初始化，`+` 表示检出版本与主仓库记录不符。

- **已有匹配版本**　保留该子模块，继续安装依赖。
- **团队提供了包含锁定提交的 Git 仓库或本机完整副本**　可在当前克隆中覆盖子模块来源，再按主仓库锁定版本检出。下面的路径由实际来源决定。

```powershell
$coreSource = Read-Host '输入包含锁定提交的 agent-core 仓库地址或本机仓库绝对路径'
git config --local submodule.agent-core.url "$coreSource"
git submodule update --init -- agent-core
git -C agent-core rev-parse HEAD
```

若出现 `not our ref`，检查来源是否包含上述提交。直接切换到上游最新版本可能改变 Harness 工具和智能体运行行为。

### 3.3 安装项目依赖

在源码仓库根目录执行。仅使用二维与文档功能时，可跳过最后一行 SolidWorks 环境安装。

```powershell
npm --prefix engineer ci
uv --directory agent-core sync --locked --no-dev --python 3.12 --extra chromadb
uv --directory mcp/AutoCADMCP sync --locked --python 3.12
uv --directory mcp/WpsMCP sync --locked --python 3.12
uv --directory mcp/SolidworksMCP sync --locked --no-dev --python 3.13
```

使用 MinerU 处理复杂文档时，可另行执行 [setup-mineru.ps1](engineer/setup-mineru.ps1)。基础本机方案使用 SQLite、Chroma 和本地文件，无需单独启动数据库容器。

### 3.4 配置模型

```powershell
if (-not (Test-Path -LiteralPath .\engineer\.env.agent.local)) {
    Copy-Item .\engineer\.env.agent.example .\engineer\.env.agent.local
}
notepad.exe .\engineer\.env.agent.local
```

以 [Python 服务配置样例](engineer/.env.agent.example) 和 [模型档案](engineer/agent_models.py) 为准，设置 `ENGINEER_AGENT_MODEL` 并填写所选通道的密钥。

| 配置项 | 用途 |
|---|---|
| `DEEPSEEK_API_KEY` | `deepseek-flash` |
| `DASHSCOPE_API_KEY` | `qwen3.8-flash` 及资料库的百炼向量服务 |
| `ENGINEER_GATEWAY_API_KEY` | `gpt-6.1-sol`、`gpt-6.2-sol` 对应网关 |
| `ENGINEER_CLAUDE_GATEWAY_API_KEY` | `claude-opus-5-5`、`claude-sonnet-5-5` 对应网关 |
| `ENGINEER_PART_MODEL` | 零件图谱抽取模型，`rules` 使用规则处理路径 |
| `ENGINEER_SOLIDWORKS_WORKERS` | SolidWorks 实例上限，首次联调建议设为 1 |

**工程资料与凭据。** 桌面操作和项目文件位于本机，模型推理、向量化、视觉识读与联网工具可能向配置的服务发送数据。使用企业资料前核对服务地址、授权与数据范围。密钥只保存在本机配置中，勿提交到仓库。

### 3.5 启动与访问

```powershell
.\start-local.ps1
Invoke-RestMethod -Uri http://127.0.0.1:32624/health
```

| 默认入口 | 功能 |
|---|---|
| [工程工作台](http://127.0.0.1:32621) | 选择「自建智能体」，管理项目、任务和工程成果 |
| [实时建模](http://127.0.0.1:32621/live) | 新建原生零件会话，连续编辑与预览 |
| [WPS 模板库](http://127.0.0.1:32621/templates) | 上传和选用 DOCX 模板 |
| [后端健康检查](http://127.0.0.1:32624/health) | 查看 `status`、`model` 及 `models` |

按需要分别执行以下管理命令。自定义端口后按启动器输出的地址访问。

```powershell
# 修改配置后重启
.\start-local.ps1 -Restart

# 以自定义端口重启
.\start-local.ps1 -Restart -WebPort 3147 -AgentPort 3148

# 查看停止目标并关闭工作台
.\stop-local.ps1 -WhatIf
.\stop-local.ps1
```

<details>
<summary>独立启动前端</summary>

前端开发可参考 [网页配置样例](engineer/.env.example) 创建 `engineer/.env.local`。在源码根目录执行下列命令后，访问 [前端开发页](http://127.0.0.1:3047)。该方式仅启动 Next.js，完整工程工作流仍需 Python 服务及对应 MCP 环境。

```powershell
npm --prefix engineer ci
npm --prefix engineer run dev -- --port 3047
```

</details>

## 四、工程资源与数据管理

| 资源 | 默认位置或入口 | 设置方式 |
|---|---|---|
| 工程资料 | `engineer/.data/standards/standards/`、`engineer/.data/standards/design/` | `ENGINEER_STANDARDS_ROOT` 指定父目录 |
| 资料索引 | `engineer/.data/knowledge-chroma/` | 通过 `text-embedding-v2` 向量化，按资料修订与章节批次增量同步 |
| CAD 组件 | `engineer/.data/cad-components/` | 「设置 → CAD 资源」或 `CAD_COMPONENT_ROOT` |
| CAD 制图模板 | `engineer/.data/cad-templates/` | 「工程资料库 → CAD 模板库」，可用 `CAD_TEMPLATE_ROOT` 指定目录 |
| WPS 模板 | `engineer/.data/wps-shared/templates/` | 模板库上传或 `WPS_TEMPLATE_ROOT` |
| 实时建模成果 | `%USERPROFILE%\Documents\EngineerAgentTemp` | 优先使用当前对话的工程文件夹，可在设置中调整 |
| 启动状态与日志 | `engineer/.data/` | `workbench-startup.json`、`workbench-agent.log`、`workbench-web.log` |

**资料与偏好。** 规范库和设计知识库支持文本 PDF、DOCX、XLSX、Markdown 及常用文本格式。首次检索可能需要生成索引。绘图单位、默认模板与输出位置按用户身份保存，修改现有图纸时仍需核对文件单位和坐标系。

**CAD 资源。** 支持 DWG 组件、PAT 填充和 LIN 线型目录。项目组件目录沿用源码中的拼写 `compenent`。DWG 可配套同名 `.components.json`。DWT 用于新建图纸，DWG 模板通过工作副本使用。

**成果管理。** 在工作台选择工作区或项目输出目录。通过任务卡打开实际成品并核对版本。移交总装时保留被引用零件及相对目录关系。备份前等待当前写入完成，停止工作台后再复制任务数据与项目文件。

<a id="dev"></a>

## 五、开发与验证

### 5.1 功能联调

| 验证范围 | 操作 | 验收标准 |
|---|---|---|
| 基础服务 | 检查健康接口，再用自建智能体发起文本查询 | 后端返回正常状态，模型实际完成请求 |
| 工程资料 | 上传[安装板规范测试资料](engineer/docs/安装板规范示例.md)，检索相关条款 | 可回到原文并核对适用条件及单位 |
| 二维制图 | 提交带明确单位、原点、尺寸和位置的绘图任务 | 保存 DWG，重新打开后实体及尺寸符合已确认要求 |
| 三维与实时建模 | 新建零件，选面编辑，执行撤销和重做 | 预览与原生文件一致，工作副本可重开 |
| 工程文档 | 选取 DOCX 模板，执行正文替换 | 生成独立文档，正文正确，原模板保留 |

### 5.2 规则与接口测试

以下命令从仓库根目录执行，使用已安装 pytest 的 agent-core 开发环境。测试覆盖路由、上下文、图谱、二维修订和三维调度中的部分逻辑。真实桌面授权、COM 调用与原生文件交付需单独联调。

```powershell
Push-Location engineer
try {
    $tests = @(
        'tests/test_workflow_intent.py'
        'tests/test_context_budget.py'
        'tests/test_core_part_graph.py'
        'tests/test_cad_array_spacing.py'
        'tests/test_cad_excel_revision.py'
        'tests/test_solidworks_parallel.py'
    )
    ..\agent-core\.venv\Scripts\python.exe -m pytest -q @tests --tb=short
} finally {
    Pop-Location
}
```

### 5.3 故障定位

| 现象 | 优先检查 |
|---|---|
| 无法初始化子模块 | 核对仓库是否包含锁定提交，参见第 3.2 节 |
| 启动失败 | Git 工作副本、解释器路径、计划任务 `EngineerAgent.Workbench`、端口及启动日志 |
| 页面可开但聊天失败 | 健康接口、实际模型通道、密钥与网络，修改配置后重启 |
| 正文检索无结果 | 所选资料库、原文解析状态、向量凭据和首次索引进度 |
| 工程任务停在执行阶段 | 桌面授权、模板选择、文件占用弹窗和当前活动文档，先确认写入结果再重试 |
| 实时建模无法继续编辑 | 入口支持已保存的 SLDPRT 工作副本，装配体、STEP 和临时预览网格不能直接在此编辑 |
| 运动任务无法读取装配 | 检查实例名、配置、抑制状态和未保存修改。当前选中总装入口要求 2～160 个可读取的直接零件实例，不支持嵌套总装 |

## 六、项目文档

| 方向 | 文档 |
|---|---|
| 系统设计 | [Agent 架构与技术方案](engineer/docs/Agent架构与技术方案.md) · [工作流与任务管理](engineer/ENGINEERING_WORKFLOWS.md) |
| 二维 CAD | [CAD 架构与联调](mcp/AutoCADMCP/docs/CAD架构.md) · [二维工作流](engineer/AUTOCAD_WORKFLOWS.md) · [组件库处理](mcp/AutoCADMCP/docs/组件库处理说明.md) |
| 三维与交互 | [实时建模使用说明](engineer/docs/live-modeling.md) · [SolidWorks MCP](mcp/SolidworksMCP/README.md) |
| 知识与文档 | [资料库章节与工程对象](engineer/docs/资料库章节与工程对象.md) · [WPS MCP](mcp/WpsMCP/README.md) |
| 框架与生态 | [agent-core 开发指南](agent-core-开发指南.md) · [openJiuwen 框架及生态能力使用说明](engineer/docs/openJiuwen框架及生态能力使用说明.md) |
