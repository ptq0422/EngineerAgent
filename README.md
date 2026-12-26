# EngineerAgent

EngineerAgent 是一个本地 AI 工程工作台。它通过 openJiuwen agent-core 和 MCP 将自然语言请求转为 AutoCAD 绘图与 WPS 模板生成任务，支持项目工作区、资料检索、CAD 组件库和成果预览。

- [engineer](engineer/README.md) 是 Next.js 工程工作台，包含聊天、工程文件预览和 WPS 模板库。
- [agent-core](agent-core/README.zh.md) 是从 AtomGit 克隆的 openJiuwen Python SDK。基础安装无需外部数据库，需使用 Python 3.11–3.13。如果后续启用需要外部数据库的存储后端，由 Docker 提供对应服务。
- [mcp](mcp/README.md) 包含 AutoCADMCP 和 WpsMCP。两个服务默认使用 stdio，由 Windows 上的 MCP 客户端启动。

## CAD 开发入口

先读 [二维 CAD 架构与联调](mcp/AutoCADMCP/docs/CAD架构.md)。文档说明从附件、需求契约和 plan v2 到确认执行、DWG 回读和视觉复核的完整流程，并列出新机器安装、测试、故障定位及已知边界。历史实验见 [开发进度与路线图](mcp/AutoCADMCP/docs/CAD开发进度与路线图.md)。

## 启动前端

在 `engineer` 目录使用 Node.js 24 运行以下命令，然后打开 [本机工作台](http://127.0.0.1:3047)。

```powershell
npm ci
npm run dev -- --port 3047
```

如需调用模型或自建智能体，可参考 `engineer/.env.example` 创建本机 `.env.local`。

## 安装 agent-core

在项目根目录初始化固定版本的 SDK 子模块。随后进入 `agent-core` 安装依赖。

```powershell
git submodule update --init -- agent-core
cd agent-core
uv sync --locked --no-dev --python 3.12 --extra chromadb
```

资源库使用 openJiuwen Core 的两个 SimpleKnowledgeBase。首次正文搜索会通过现有百炼 Embedding 配置建立本地索引，后续按文件摘要增量同步。新索引保存在 `engineer/.data/knowledge-chroma/`，旧的 `standards-index.json` 不再读写。若需完整重建，请在工作台停止后将新索引目录移至备份位置，再启动并分别检索两个库。

## 启动本机联调

安装前端、agent-core 和 [两个 MCP 服务](mcp/README.md)的依赖后，从项目根目录运行：

```powershell
.\start-local.ps1
```

启动脚本在 Windows 后台运行网页和本地智能体。打开 [工程工作台](http://127.0.0.1:32621)，在聊天中选择「自建智能体」，发送「绘制 100×60 毫米矩形，中心画半径 10 毫米的圆」。成功后可下载 DWG。

关闭可运行 `.\stop-local.ps1`，重新启动可运行 `.\start-local.ps1 -Restart`。如果默认端口已占用，可例如运行 `.\start-local.ps1 -WebPort 3147 -AgentPort 3148`，并在浏览器打开脚本输出的网址。检查关闭目标可运行 `.\stop-local.ps1 -WhatIf`。

在 [WPS 模板库](http://127.0.0.1:32621/templates) 上传并选择包含「项目名称」的 DOCX 模板，填写 `将「项目名称」替换为「工程验收」`，再点击「生成 Word 文档」。生成任务使用模板副本，成功后页面提供下载链接。

本地智能体使用 agent-core 的 ReActAgent 理解自然语言，支持新建由直线、圆和折线组成的二维图纸，以及阅读模板副本和替换正文。参照 `engineer/.env.agent.example` 配置 Python 专用的 `engineer/.env.agent.local`，用 `ENGINEER_AGENT_MODEL` 在 `gpt-6.1-sol`、`gpt-6.2-sol`、`deepseek-flash` 和 `qwen3.8-flash` 之间切换。更改后重启 Python 服务。网页中的模型和自建智能体配置仍可通过接入设置使用。启动日志和生成的文件保存在 `engineer/.data`。

中转站的 `claude-opus-5-5` 和 `claude-sonnet-5-5` 共用 `ENGINEER_CLAUDE_GATEWAY_API_KEY`。在 `engineer/.env.agent.local` 配置后重启工作台，即可在模型下拉列表选择。

## 长期记忆和资料库

在网页「自建智能体」里说「以后我的图纸默认用厘米」，新建对话后再问「我设置的默认图纸单位是什么」。工作台按当前浏览器身份持久化该偏好。也可进入「工程资料库」查看和更改单位。新图的坐标和 DWG 的 INSUNITS 使用图纸单位。

- **CAD 资源目录**在工作台的「设置 → CAD 资源」分别选择 DWG 组件、PAT 填充图案和 LIN 线型目录。列表递归读取子目录，显示资源数量及相对路径。自动搜索同时支持内置组件、已配置的组件目录和当前项目的 `compenent` 文件夹。DWG 可搭配同名 `.components.json` 保存元数据。自定义 PAT 的文件名需与图案名一致，一个 LIN 可以包含多个线型。未指定共享组件目录时，默认使用 `engineer/.data/cad-components`，也可以用 `CAD_COMPONENT_ROOT` 指定默认位置。
- **WPS 模板库**使用 `engineer/.data/wps-shared/templates`。通过 WPS 模板库上传和选用 DOCX，成品保存在独立任务目录。启动前可用 `WPS_TEMPLATE_ROOT` 更换模板目录。
- **资料库**包含规范库和设计知识库。新文件分别保存到 `engineer/.data/standards/standards` 和 `engineer/.data/standards/design`，父目录可用 `ENGINEER_STANDARDS_ROOT` 配置。旧 `cad` 目录在规范库可见，旧 `wps` 目录在设计知识库可见。两个库的正文和查询都使用百炼 `text-embedding-v2`，共用本地索引和 `DASHSCOPE_API_KEY`。网页可上传、检索和下载原文，支持文本 PDF、DOCX、XLSX、Markdown 和常见文本格式。

长期记忆使用 agent-core 的用户变量和本地持久化 KV，规范向量索引保存在 `engineer/.data/standards-index.json`。这两项功能无需单独启动数据库服务。已附带项目 CAD 制图约定，企业规范或国家标准正文可通过工程资料库加入。

## CAD 和 WPS 工作流

- **CAD** 在「工程资料库」的「CAD 模板库」上传 DWT 或 DWG，再到「默认 CAD 模板」选择并保存。设置按浏览器身份生效，后续从工作台创建的每张新图都使用该模板。选择「使用 AutoCAD 默认模板」可恢复默认。DWT 用于新建图纸，DWG 用其工作副本出图。模板默认保存在 `engineer/.data/cad-templates`，可在启动前用绝对路径环境变量 `CAD_TEMPLATE_ROOT` 指定。
- **WPS** 在模板库选择 DOCX 并提交指令。网页服务先创建独立任务副本，ReActAgent 再调用工作流编辑、保存和校验副本。
- **验收** CAD 工作流准备模板和单位、绘图或插入组件、暂存 DWG、核对图层和新增实体后发布下载。WPS 工作流核对替换文本及保存后的 DOCX 结构后，网页才把任务标记为已完成。[工作流实现](engineer/agent_workflows.py)
- **自动保存** 在工作台右侧「选择工作区」，或在项目设置中选定 Windows 文件夹。工程工作流生成的 DWG 和 DOCX 会保存到该目录，普通对话留在网页聊天记录里。未设置目录或指定目录写入失败时，使用 Windows「文档」下的「EngineerAgent 成果」。成品会自动预览，结果旁可点击「打开保存位置」。
