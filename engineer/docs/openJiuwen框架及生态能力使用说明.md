# EngineerAgent｜openJiuwen 框架及生态能力使用说明

**核对范围**　主仓库以 `cc04663` 为基线，包含核对时工作区中的联网检索、实时建模等未提交修改。agent-core 子模块为本地提交 `33480bbdb`。本文按本地实现说明，公开仓库和竞赛附件可能仍保留旧版本。

## 1　架构与职责

EngineerAgent 以 openJiuwen Core 为智能体运行框架，通过 Harness 接入视觉问答与网页工具。团队把工程需求转成有参数、依赖和交付要求的任务单，调用桌面工程软件，最后依据成品读数、文件版本及检查记录向用户说明完成情况。

以“按 GB/T 96.2—2002 创建公称规格 10 的大垫圈”为例，规格 10 是选型条件。项目历史样例中，该行的公称内径为 11 mm，外径为 30 mm，厚度为 2.5 mm。智能体需要先定位标准和表格，再把同一行参数交给建模流程。验收时应从保存后的模型读取可核验尺寸。此例说明业务路径，样例值来自已有抽取结果，本次未重新核对标准原件或运行桌面建模。

```mermaid
flowchart TD
    A[工程工作台 · 用户要求与引用文件] --> B[工程语义路由与步骤校验]
    B --> C[EngineeringAgent · ReActAgent + Runner]
    C --> D[按场景注册工具 · ToolCard + LocalFunction]
    D --> E[SimpleKnowledgeBase · 规范原文]
    D --> F[GraphKnowledgeBase · 标准件关联检索]
    D --> G[Harness · 图片与网页]
    E & F & G --> H[汇总条件、证据和缺失项]
    H -->|缺少关键信息| I[请求澄清]
    I --> A
    H -->|条件充分| J[提交工程任务单并检查版本和依赖]
    J --> K[Core Workflow · CAD 与 WPS 模板流程]
    J --> L[自研执行引擎 · SolidWorks 等任务]
    K & L --> M[Core MCP 客户端 · 本地工程软件]
    M --> N[回读成果与展示验收证据]
    style C fill:#C00000,color:#fff
    style J fill:#FCE8E8,stroke:#C00000
```

## 2　框架能力与工程扩展对照

| 环节 | openJiuwen 原生接口 | EngineerAgent 的工程化实现 | 代码入口 |
|---|---|---|---|
| 模型接入 | ModelClientConfig、ModelRequestConfig、LLMApiMode | 配置模型、服务地址、接口模式和相应推理参数 | [agent_models.py](../agent_models.py#L78) |
| 智能体运行 | ReActAgent、AgentCard、ReActAgentConfig、Runner | 扩展 EngineeringAgent，组织工具观察、需求澄清、计划提交及普通或流式输出 | [agent_react.py](../agent_react.py#L182) |
| 运行控制 | AgentRail、模型与工具回调 | 两个自定义 Rail 控制当前模型步骤重试、重复参数修复及任务草稿提交后收尾 | [agent_react.py](../agent_react.py#L44) |
| 上下文 | set_final_request_check | 请求发出前估算消息与工具定义的输入规模，按预算压缩历史工具输出 | [context_budget.py](../context_budget.py) |
| 工具管理 | ToolCard、LocalFunction、Runner.resource_mgr | 从参数模型生成输入定义，按工作场景装配，部分工具执行严格类型检查，调用结束释放注册 | [agent_react.py](../agent_react.py#L144) |
| 工作流 | Workflow、WorkflowCard、WorkflowComponent、Start、End、create_workflow_session | 自定义 Step，封装工程操作，传递节点产物、追踪活动、设置会话超时 | [agent_workflows.py](../agent_workflows.py#L25) |
| 软件连接 | McpServerConfig、StdioClient、McpToolResult | 启动本地 MCP 服务，处理请求、错误和资源释放，适配 AutoCAD、SolidWorks、WPS | [agent_backend.py](../agent_backend.py) |
| 工程偏好 | VariableManager、VariableUnit、ShelveStore | 按用户保存绘图单位、CAD 模板、输出目录。项目任务另存 SQLite | [agent_memory.py](../agent_memory.py) |
| 文档检索 | Parser、Document、HybridChunker、TextChunker、SimpleKnowledgeBase | 按章节组织资料，分开管理工程规范与设计知识，命中后恢复章节 | [knowledge_parser.py](../knowledge_parser.py) |
| 向量索引 | OpenAIEmbedding、ChromaIndexer、ChromaVectorStore、VectorRetriever | 使用向量索引和余弦距离，按文件变化同步索引，每库初召回至多 30 个片段 | [knowledge_store.py](../knowledge_store.py) |
| 图谱管理 | GraphKnowledgeBase、Document、TextChunk、Triple | 将标准和零件生成文档、分块及三元组，维护替代关系和查询索引 | [core_graph.py](../engineering_kg/core_graph.py) |
| 图谱查询 | GraphRetriever、TripleBeamSearch、RRF | 扩展本地数据读取，沿关系扩展并融合结果，按源文件、标准号、零件和选型条件限制最终输出 | [part_tools.py](../engineering_kg/part_tools.py) |
| 视觉问答 | Harness VisionModelConfig、VisualQuestionAnsweringTool | 输入工程页面图像和文本，辅助恢复复杂表格及识读图示 | [visual_qa.py](../visual_qa.py) |
| 联网研究 | Harness create_web_tools、WebFreeSearchTool、WebFetchWebpageTool | 按配置检索及读取网页，管理来源与本轮可访问结果，供对话和实时建模使用 | [web_tools.py](../web_tools.py)、[online_research.py](../online_research.py) |

## 3　关键设计与限制

### 3.1　异常控制与上下文预算

- **ModelRetryRail** 在模型调用失败时判断异常和剩余时限。仅对符合条件的当前模型步骤请求重试，保留已完成的工具结果。已经输出用户可见内容或进入最终收尾时停止自动重试。
- **RepeatedToolArgumentsRail** 在调用工具前识别两个连续且完全相同的 JSON 参数对象，只保留一份。草稿提交成功后可请求结束当前规划。它不负责修复任意错误参数，不能替代工程写操作的幂等控制。
- **ContextBudget** 使用项目配置的 200K 估算触发阈值、180K 压缩目标与 250K 输入上限。必要内容仍超限时提示缩减输入。预算作用于本轮发送窗口，完整历史保留在请求的底层上下文。阈值属于项目配置，不能作为全部模型的官方窗口规格。

### 3.2　Core Workflow 与跨任务编排

| Core 工作流 ID | 主要节点 | 关注点 |
|---|---|---|
| engineering_cad_create | 准备 → 绘图步骤 → 保存 → 校验 | 先验证临时成果，再发布正式图纸 |
| engineering_cad_modify | 准备副本 → 修改 → 保存 → 修整标注 → 校验 | 保护源图，检查修改目标及受影响标注 |
| engineering_cad_inspect | 准备 → 扫描 → 校验 | 核对图层、实体句柄和检查结果 |
| engineering_wps | 替换或插入 → 保存 → 校验 | 核对 DOCX 内容与结构 |

项目的 [路由模型](../workflow_routing.py) 定义 22 种动作，其中 15 种可提交为工程任务，单次路由最多 8 步，每步至多一个显式前置步骤。独立步骤可用 [asyncio 并发规划](../chat_workflows.py)，写工作空间时保持顺序。SolidWorks 多实例建模、汇合装配、节点恢复与任务验收由项目执行引擎负责。主 ReAct 调用配置为 parallel_tool_calls=False。主体架构采用主智能体与业务执行模块协作，Hub 专家团资产另计。

### 3.3　知识图谱与正文检索

```mermaid
flowchart LR
    A[工程标准] --> B[章节与文本分块]
    B --> C[SimpleKnowledgeBase]
    C --> D[向量召回与原文定位]
    A --> E[轻量模型与可选页面图像]
    E --> F[工程字段和证据校验]
    F --> G[SQLite 快照与审核记录]
    G --> H[GraphKnowledgeBase 建索引]
    H --> I[GraphRetriever 关联扩展与融合]
    I --> J[按表号和规格精确选行]
    D & J --> K[工程方案与来源依据]
    style H fill:#C00000,color:#fff
    style I fill:#C00000,color:#fff
```

[零件抽取模块](../engineering_kg/parts.py) 默认配置 qwen3.8-flash，可通过 ENGINEER_PART_MODEL 切换。表格图像路径使用 Harness 视觉问答，纯文本路径通过项目 HTTP 客户端调用模型。项目负责证据块绑定、非表格规则数字来源检查、表格结构检查、去重和人工审核。待审核知识可能参与查询，已驳回规则会排除。关键尺寸仍应复核原表。

Core 负责组织图谱索引和执行关系扩展。项目提供内存索引、邻接查询、字符特征编码和精确筛选。Core 的 sparse 模式接入项目自定义召回器，图扩展评分使用本地字符特征。向量正文库独立使用 Chroma。通过 search_standard_part 发现候选，通过 get_standard_part 查规格，缺失的条款可用 search_standards 补查。相关零件不能代替用户指定的标准件。

## 4　生态使用、资产与公开贡献

本地竞赛材料中整理了 7 项资产。资产数量、工具数量与团队角色人数分别统计。

| 类型 | 数量 | 名称与贡献 |
|---|---:|---|
| Skill | 3 | SolidWorks 成品验收、二维 CAD 图纸需求追踪与验收、Excel 驱动的 CAD 参数化修改 |
| MCP 连接器 | 2 | AutoCAD 工程制图连接器自主开发，材料列出 68 项工具。SolidWorks 工程增强连接器基于开源项目扩展，材料重点列出 21 项增强接口 |
| Swarm Skill | 1 | 机械产品协同设计，包含接口规划、零件建模、总装及独立验收分工 |
| 专家团 | 1 | 工程设计变更专家团，覆盖变更管理、参数分析、图纸修订、独立审图和文档编制 |

**发布证据**　现有附件能支撑“已整理 7 项本地资产”。本次未独立核实 Hub 公开资产页面，也未找到可核验的团队上游 Issue 或 PR 链接。agent-core 本地提交 33480bbdb 涉及 Harness 视觉与网页工具。竞赛材料须将本地修改、上游提交和已合并贡献分别标注。公开证据应包括资产详情链接、发布账号与版本，以及上游 Issue/PR 编号、链接和实际状态。

## 5　验证记录

本次运行 10 个测试文件，pytest 报告 72 项测试通过、73 个子测试通过、13 条警告。子测试不与测试项相加。覆盖 ReAct 异常处理、上下文预算、网页工具、图谱与向量检索、工作流意图和提交、CAD 检查与修改。包含模拟模型、离线向量及样例数据，不代表真实工程任务的端到端通过率。未启动桌面软件进行全流程复验。

在 engineer 目录下使用项目 Python 环境复现：

```powershell
../agent-core/.venv/Scripts/python.exe -m pytest -q tests/test_core_part_graph.py tests/test_standard_graph.py tests/test_knowledge.py tests/test_context_budget.py tests/test_model_channel.py tests/test_web_tools.py tests/test_workflow_intent.py tests/test_workflow_submission.py tests/test_cad_inspect_workflow.py tests/test_cad_modify_workflow.py
```

## 6　答辩建议

第一页面向框架使用，展示 ReActAgent、AgentRail、Workflow、MCP、Retrieval 与 Harness 在一项工程任务中的调用关系。第二页面向团队扩展，展示图谱精确选型、异常恢复和成品验收证据。第三页面向生态贡献，展示 7 项资产清单与可核验的发布或上游贡献记录。若篇幅只有两页，将前两页合并，保留独立的贡献证据页。
