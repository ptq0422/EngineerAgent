# EngineerAgent 的 agent-core 开发指南

建议按「模型 → 记忆 → 知识库 → MCP → 智能体 → 工作流 → 发布」逐项验证。第一条完整业务链路可以选 WPS 模板生成，再把同样的接入方式用到 CAD。

当前工程由网页调用本机 Python 服务，agent-core 的 `ReActAgent` 理解请求并选择工具，再由 `StdioClient` 驱动 Windows 上的 AutoCAD 和 WPS。默认图纸单位和规范检索已接到网页。先按根目录说明准备 Python 3.12 和各项目依赖。[项目启动说明](README.md) · [ReActAgent 接入](engineer/agent_react.py) · [现有 Python 服务](engineer/agent_backend.py)

## 1 配置模型 API

本项目从 `engineer/.env.agent.local` 读取服务端模型密钥，并通过 `ENGINEER_AGENT_MODEL` 选择模型。配置示例和供应商映射见 [本机配置模板](engineer/.env.agent.example) 与 [模型配置实现](engineer/agent_models.py)。如果独立编写 SDK 示例，可以用以下环境变量构建模型，TLS 验证保持开启。

```python
import os
from openjiuwen.core.foundation.llm import Model, ModelClientConfig, ModelRequestConfig

client_config = ModelClientConfig(
    client_provider=os.environ["MODEL_PROVIDER"],  # 例如 OpenAI
    api_base=os.environ["MODEL_BASE_URL"],         # OpenAI 兼容服务通常为 /v1 基础地址
    api_key=os.environ["MODEL_API_KEY"],
    verify_ssl=True,
)
model_config = ModelRequestConfig(model=os.environ["MODEL_NAME"])
model = Model(model_client_config=client_config, model_config=model_config)
```

先用 `await model.invoke(messages=[{"role": "user", "content": "请回复 OK"}])` 验证连接。`AGENT_API_KEY` 用于网页调用 Python 智能体服务。Python 服务向模型供应商请求时使用所选模型对应的密钥。[接入大模型](agent-core-develop-docs-zh/docs/zh/2.开发指南/基础功能/接入大模型.md) · [本机启动脚本](engineer/start-local.ps1)

## 2 配置长期记忆

当前默认单位使用 agent-core 的 `VariableManager` 和本机 `ShelveStore`，按网页身份保存用户变量。下文的 `LongTermMemory` 初始化步骤适用于扩展到会话消息、画像和语义记忆。[项目记忆实现](engineer/agent_memory.py)

长期记忆用于保存用户偏好，例如默认图纸单位。先创建 `LongTermMemory`，用 `await register_store(kv_store=...)` 注册 KV 存储，再用 `set_config(MemoryEngineConfig(...))` 配置默认模型。开发时可用 `InMemoryKVStore` 验证接线。需要持久化时，本地 KV 可用 `ShelveStore`，关系型存储可用 `DefaultDbStore`，语义检索需要向量存储和 Embedding。需要外部服务时用 Docker 启动，中文文档提供 MySQL 和 Milvus 示例。

用 `await set_scope_config(scope_id, MemoryScopeConfig(...))` 设置业务作用域和模型覆盖项，用 `AgentMemoryConfig` 声明要抽取的字段。对话完成后，调用 `add_messages(..., user_id=..., scope_id=..., session_id=..., agent_config=...)`。下一轮按用户和作用域用 `get_variables()` 读取偏好，或用 `search_user_mem()` 做语义检索。先验证同一用户能读回「默认单位为毫米」，再用另一用户确认隔离。[记忆引擎](agent-core-develop-docs-zh/docs/zh/2.开发指南/高阶用法/记忆引擎.md) · [LongTermMemory 实现](agent-core/openjiuwen/core/memory/long_term_memory.py)

## 3 配置知识库

当前桌面工程用 SDK 的 `OpenAIEmbedding` 接入百炼 `text-embedding-v2`，将小规模规范库的向量存放在本地文件。下文的 Milvus 组合可用于迁移到独立向量服务。[项目知识库实现](engineer/agent_knowledge.py)

知识库用于检索 CAD 制图规范、WPS 操作规程等文档。按中文示例组合 `SimpleKnowledgeBase`、`AutoFileParser`、`TextChunker`、`OpenAIEmbedding`、`MilvusVectorStore` 和 `MilvusIndexer`。给知识库指定 `kb_id`，索引器与向量库共用集合配置。本机 Milvus 可通过 Docker 提供，文档示例连接 `http://localhost:19530`。Embedding 单独配置 `model_name`、`base_url` 和 `api_key`，向量维度须与索引匹配。

用 `parse_files()` 读取文档，为每份文档分配稳定的 ID，再用 `add_documents()` 分块和建立索引。查询时先用 `retrieve(query, config=RetrievalConfig(top_k=3))` 验证能找到一条已知规范，再把命中的文本及来源 ID 交给智能体。可先用一份短 Markdown 规范做验收。[知识检索](agent-core-develop-docs-zh/docs/zh/2.开发指南/高阶用法/知识检索.md) · [SimpleKnowledgeBase 实现](agent-core/openjiuwen/core/retrieval/simple_knowledge_base.py)

## 4 配置 MCP 工具

每个服务配置一个 `McpServerConfig`。设置 `client_type="stdio"`，在 `params` 中填 `command`、`args` 和 `cwd`。当前项目的 `command` 指向各 MCP 项目自己的 `.venv/Scripts/python.exe`。AutoCAD 的 `args` 为 `["-m", "autocad_mcp.server"]`，WPS 的为 `["-m", "wps_mcp"]`。

单独验证时，用 `StdioClient` 执行 `connect()` → `list_tools()` → `call_tool()` → `disconnect()`。交给 Runner 管理时，用 `await Runner.resource_mgr.add_mcp_server(config)` 注册并获取工具。运行 stdio 客户端的 Python 服务应留在可访问 AutoCAD 和 WPS 桌面会话的 Windows 主机上。[MCP 工具](agent-core-develop-docs-zh/docs/zh/2.开发指南/高阶用法/MCP工具.md) · [本项目 MCP 配置](mcp/README.md) · [Runner 的 stdio 示例](agent-core/examples/mcp/stdio/client_as_resources_runner.py)

## 5 构建智能体

需要让模型理解用户意图、选择工具或追问缺失尺寸时，创建 `AgentCard` 和 `ReActAgentConfig`。将第 1 步的两份配置传给 `model_config_obj` 和 `model_client_config`，再加上 `prompt_template`，用 `ReActAgent(card=card).configure(config)` 建立智能体。

本地工具可以先用 `Runner.resource_mgr.add_tool(tool)` 注册，再用 `agent.ability_manager.add(tool.card)` 授权给智能体。MCP 服务可按中文示例注册后加入 `ability_manager`。工程场景可先给智能体只读工具和已封装的业务动作，例如「生成模板副本」，便于核对它选择了哪个动作。先从 Python 执行 `await agent.invoke({"query": "查询当前图纸的图层"})`，验证工具调用和最终 `output`。多轮调用应为同一会话传入稳定的 `conversation_id`。[构建 ReActAgent](agent-core-develop-docs-zh/docs/zh/2.开发指南/智能体/构建ReActAgent.md) · [ReAct 示例 Notebook](agent-core/examples/react_agent/build_react_agent.ipynb)

## 6 开发工作流

当前工程的 CAD 和 WPS 已使用 SDK 的 `Workflow`。ReActAgent 根据请求提交结构化图元或替换项，工作流执行并校验实际文件。CAD 节点为准备、绘图、保存、校验，WPS 节点为替换、保存、校验。[工程工作流实现](engineer/agent_workflows.py) · [网页与工具接入](engineer/agent_backend.py)

步骤固定的业务可以用 `Workflow` 描述。给 `WorkflowCard` 指定 ID 和版本，用 `set_start_comp()`、`add_workflow_comp()`、`set_end_comp()` 注册节点，用 `add_connection()` 连接。节点输入通过 `${start.template_id}` 这类引用读取上游输出。已有 MCP 工具可用 `ToolComponent(...).bind_tool(tool)` 接入节点。

WPS 流程可拆为「接收模板 ID 和指令 → 创建副本 → WPS 打开、编辑和保存 → 校验 → 返回下载地址」。只有保存和校验成功才标记完成。CAD 的创建和保存也应在超时后先查图档及成果状态，再决定是否重试写入。用 `Runner.run_workflow()` 独立验证工作流，或通过 `WorkflowAgent.add_workflows([flow])` 封装后调用。先跑通仓库自带的最小 stdio 示例，再替换成业务工具。

```powershell
# 从 EngineerAgent 根目录执行
.\agent-core\.venv\Scripts\python.exe .\agent-core\examples\mcp\stdio\client_as_workflow.py
```

示例会让 MCP 工具统计英文句子，预期结果为 9 个单词，工作流状态为 `COMPLETED`。

[构建工作流](agent-core-develop-docs-zh/docs/zh/2.开发指南/工作流/构建工作流.md) · [构建 WorkflowAgent](agent-core-develop-docs-zh/docs/zh/2.开发指南/智能体/构建WorkflowAgent.md) · [stdio 工作流示例](agent-core/examples/mcp/stdio/client_as_workflow.py) · [现有模板库生成入口](engineer/app/api/wps-library/route.ts)

## 7 发布并接回网页

当前工程采用 HTTP 服务方式发布。在 `engineer/agent_backend.py` 的 `/chat` 接入 `Runner.run_agent()` 或已配置的 Agent，保留网页协议，接收 `{"messages":[...]}` 并返回 `{"text":"..."}`。WPS 继续由 `/wps` 接收任务 ID 和指令，保存成功后由前端服务登记完成。若启用多轮记忆，还要在网页与 Python 的请求协议中传递稳定的会话标识，并从服务端身份取得 `user_id`。

从根目录运行 `.\engineer\start-local.ps1`，使用脚本输出的网址。发布前检查三件事：`/health` 可访问；CAD 聊天能下载并打开 DWG；WPS 成品可下载且原模板保留。把模型、智能体和工作流版本记录到同一发布记录，便于复现。若以后需要其他智能体通过 A2A 协议调用，再按中文文档接入 A2A 服务端。[网页请求适配](engineer/app/upstream.js) · [Python HTTP 入口](engineer/agent_backend.py) · [A2A 服务端](agent-core-develop-docs-zh/docs/zh/2.开发指南/API文档/openjiuwen.extensions/a2a/服务端.md)
