# EngineerAgent 对 openJiuwen 的使用分析

本分析依据当前工作区业务代码与项目虚拟环境。agent-core 子模块基线为 `c9c080478197`，工作区另有 Harness 改动。统计范围为 engineer 下非测试 Python 业务代码。直接导入 `openjiuwen.core` 的文件有 8 个，直接导入 `openjiuwen.harness` 的文件有 2 个。实时建模、工程验收等模块还会通过业务封装间接使用这些能力。代码接入情况不能推算生产调用频率。

## 1. Core 提供的能力与项目实现

| 能力 | 实际使用的框架接口 | 工程项目如何使用 | 实现入口 |
| --- | --- | --- | --- |
| 模型接入 | ModelClientConfig、ModelRequestConfig、LLMApiMode | 配置提供方、模型、超时和接口模式。特定模型通道使用 Responses。部分 SolidWorks 需求和检查单规划传入结构化输出约束 | [模型配置](../agent_models.py#L87)、[检查单](../solidworks_checklist.py#L151) |
| 单智能体推理 | ReActAgent、AgentCard、ReActAgentConfig | EngineeringAgent 继承 ReActAgent。每次运行按阶段传入提示、工具和迭代上限。默认上限 20 轮，扩展上限 30 轮，意图路由只给 1 轮 | [推理入口](../agent_react.py#L63)、[意图路由](../chat_workflows.py#L145) |
| 运行与流式输出 | Runner.run_agent、Runner.run_agent_streaming | 普通调用取最终结果，流式调用分别消费模型文本增量和最终答案。工作台心跳、活动卡片和业务事件由项目封装 | [运行与输出](../agent_react.py#L242)、[聊天流](../agent_backend.py#L4365) |
| 动态工具管理 | ToolCard、LocalFunction、Runner.resource_mgr、ability_manager | 把业务函数及 Pydantic 参数结构变成模型可选工具。按运行注册并在结束时移除。实时建模根据是否选中几何开放不同的编辑工具 | [工具封装](../agent_react.py#L143)、[实时建模](../live_modeling/agent.py#L182) |
| 模型和工具调用控制 | AgentRail、register_rail、request_retry、request_force_finish | 模型异常时按项目策略重试当前模型步骤，保留已完成的工具结果。已有可见输出或进入最终收尾时限制重试。处理流式参数重复拼接，在已确认草稿提交成功后结束推理 | [两类 Rail](../agent_react.py#L43)、[重试策略](../model_retry.py) |
| 上下文控制 | set_final_request_check | 每次向模型发送前估算输入，必要时压缩工具结果等内容。仅调整本次模型可见窗口，仍超限则拦截。预算策略由项目实现 | [发送前检查](../agent_react.py#L204)、[预算算法](../context_budget.py) |
| MCP 客户端 | McpServerConfig、StdioClient、McpToolResult | 建立本机 stdio 连接，调用服务工具、处理结果、断开连接。项目负责进程选择、实例锁、超时和业务结果解释 | [桌面服务](../agent_backend.py#L636)、[MCP 调用](../agent_backend.py#L769) |
| 工作流和会话 | Workflow、WorkflowCard、WorkflowComponent、Start、End、create_workflow_session | 将异步业务函数封装为 Step，按顺序连接节点。每次调用新建工作流会话，设置 180 秒执行超时并检查完成状态 | [工作流封装](../agent_workflows.py#L24) |
| 用户变量记忆 | VariableManager、VariableUnit、MemoryType.VARIABLE、ShelveStore | 用用户 ID 和 engineer 作用域区分偏好，持久化绘图单位、CAD 模板和输出目录。会话历史和工程任务另行管理 | [偏好记忆](../agent_memory.py#L22) |
| 文档处理和向量检索 | Parser、Document、HybridChunker、TextChunker、OpenAIEmbedding、SimpleKnowledgeBase、ChromaIndexer、ChromaVectorStore | 分开管理规范库与设计资料库，按文档变化同步索引，按章节恢复命中文本和出处。项目使用百炼兼容接口向量化，向量检索需配置密钥并安装 Chroma 依赖 | [解析](../knowledge_parser.py#L56)、[索引](../knowledge_store.py#L22)、[检索](../agent_knowledge.py#L54) |

## 2. 一个需求如何经过这些组件

以“查规范，画安装板二维图，再按图纸编写报告”为例。以下是典型调用路径，实际分派取决于输入和现有资料。

1. **识别意图。** 主对话调用一次受限的 ReAct 推理，项目校验动作、用户原文和前置依赖。路由超时或结果无效时由主对话继续判断。
2. **查证和规划。** Runner 注册当前阶段可用的检索、绘制和澄清工具。若调用资料库，检索器每库最多召回 30 条候选，恢复章节后合并排序，最终最多返回 5 条结果。模型可据此生成草稿或追问缺失尺寸。
3. **确认及调度。** 工程任务单保存参数、版本和依赖。新建 DWG 需要确认。若报告依赖已完成的图纸，调度器等待图纸任务完成。此处由项目的 [TaskStore](../engineering_tasks.py) 和 [运行时](../engineering_runtime.py) 管理。
4. **执行与核验。** CAD Workflow 组织准备、绘制、保存和校验。MCP 客户端调用本机工具。报告任务按文档类型走对应写入流程。文件是否可用、尺寸是否符合要求、报告是否覆盖检测项分别判断。

### 哪些工作实际经过 Core Workflow

| 工作流标识 | 主要步骤 | 调用位置 |
| --- | --- | --- |
| engineering_cad_create | 准备、分阶段绘制、保存、校验 | [CAD 新建](../cad_create_workflow.py#L739) |
| engineering_cad_modify | 准备、应用修改、保存及校验 | [CAD 修改](../cad_modify_workflow.py#L173) |
| engineering_cad_inspect | 准备、扫描、校验 | [CAD 检查](../cad_inspect_workflow.py#L90) |
| engineering_wps | 替换、保存、校验 | [WPS 替换流程](../agent_workflows.py#L293) |

SolidWorks 的操作图、多实例调度和验收主要由 [操作图](../solidworks_graph.py)、[并行任务](../solidworks_parallel.py) 和 [验收模块](../solidworks_acceptance.py) 实现。WPS 新建及模板文档另有[专门流程](../wps_document_workflow.py)。不能用上面四条链路概括全部工程执行方式。

## 3. 同仓库 Harness 的两类扩展

- **联网搜索与网页读取。** [web_tools.py](../web_tools.py) 调用 create_web_tools、WebFreeSearchTool、WebFetchWebpageTool。业务层控制联网开关、候选来源及正文读取范围。实际可用性取决于搜索源和网络。
- **多模态视觉问答。** [visual_qa.py](../visual_qa.py) 封装 VisionModelConfig 和 VisualQuestionAnsweringTool，供[文档图片分析](../document_sources.py#L422)和[零部件资料提取](../engineering_kg/parts.py#L65)使用。可按顺序提交多张图片联合提问。该调用关闭工具内置 OCR，视觉回答不能代替 CAD 几何测量。

当前子模块有 5 个未提交修改文件，涉及视觉配置、视觉问答和网页搜索读取。复现部署时应同时记录这些改动，单独检出上述提交可能缺少所用接口。

## 4. 答辩时应明确的分工

| 容易混淆的概念 | 当前实现 |
| --- | --- |
| 并行规划、并行工具调用、多智能体 | 主流程使用请求级 ReAct 单智能体。配置关闭同轮并行工具调用。独立工作流由项目按依赖并行规划，多零件并行执行还取决于桌面实例 |
| 模型重试和工程恢复 | Rail 处理当前模型步骤。项目在重启后核对任务、文件和检查点。桌面写入状态不明时保留中断，等待复核 |
| 向量检索与工程知识图谱 | Core 检索组件支持按语义找资料。工程实体、关系、图谱查询和审核由 [engineering_kg](../engineering_kg/graph_api.py) 实现 |
| 偏好记忆和任务记忆 | VariableManager 保存三个明确偏好。任务版本、参数快照与执行事件进入 SQLite，不能据此宣称启用了框架完整长期记忆或自动学习 |
| MCP 接入与专业能力 | 框架提供客户端。按项目方说明，AutoCAD MCP 完全自主开发，SolidWorks MCP 基于开源项目二次开发。专业几何规则和验收逻辑属于项目实现 |
| Skills 与框架技能机制 | 项目按阶段读取专业技能文档并提供工具。未发现主业务链直接接入 Core 的技能自演进、多智能体团队或通用 Checkpointer |

## 5. 验证范围

在 agent-core 虚拟环境执行 test_model_channel、test_context_budget、test_knowledge、test_web_tools 四组测试，31 项通过，另有 7 个子测试通过、8 条警告。测试包含模拟模型、离线向量及受控网络场景，未对真实模型服务、外网搜索和桌面软件做端到端验收。
