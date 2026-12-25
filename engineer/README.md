# 工程成果工作台

当前的 AutoCAD、SolidWorks、WPS 执行路径及配置见 [工程工作流](./ENGINEERING_WORKFLOWS.md)。

基于 Next.js 和 assistant-ui 的本地工程对话工作台。支持浏览器本地 DWG 图元检查、PDF 与 GLB 预览，并自动将生成的工程成果保存到所选工作区。首次启动默认进入本地演示模式，无需 API 密钥。

界面配色、圆角、字号、间距与布局尺寸统一由设计变量控制，改动方式见 [DESIGN.md](DESIGN.md)。

## 启动

在 Windows 上从仓库根目录运行 `.\start-local.ps1`，可在后台启动工作台和本地智能体。脚本输出访问地址和已配置的模型。运行 `.\start-local.ps1 -Restart` 可重启该实例。

链接工作树优先读取自己的 `.env.agent.local` 和已保存的连接档案。缺少本地配置时，启动器会读取主工作区中的原文件，也可以用 `-ConfigDirectory` 指定配置所在的 `engineer` 目录。启动状态和前后端日志位于当前工作树的 `engineer/.data`。

使用 Node.js 22 或更新的受支持 LTS 版本。在项目目录运行：

```powershell
npm.cmd ci
npm.cmd run dev
```

打开 [本地工作台](http://127.0.0.1:3000)。桌面端可在右侧对话区输入需求，生成的图纸和文档可在中央画布预览。在窄屏上使用「图纸」「对话」切换视图。点击问号按钮可随时打开工作台教程。

「知识库」「模板库」「设置」固定在左侧项目和对话列表下方。侧栏收起时，点击左上角的展开按钮即可找到这三个入口。

点击「查看示例」即可体验内置图纸。点击画布下方的百分比选择缩放比例，用「重置缩放」让图纸适应画布。打开自己的图纸时，点击「打开 DWG」、将单张 DWG 拖入空白画布，或打开顶栏的「工程文件」，按文件名和类型筛选后选择图纸。浏览器通过 GPL-3.0 的 LibreDWG WebAssembly 解析二维模型空间。

在输入框下方、联网搜索旁开启「模型校核」，SolidWorks 模型交付后会自动对照原始规格。可在成果卡点击「查看校核」，分别查看零件、装配和运动结果。新对话默认关闭，也可直接引用已有模型要求单次校核。

对话中的表格可放大查看，也可复制到电子表格中。每份成果都有对应的任务记录，展开「执行过程」可以查看具体步骤。遇到「保存异常」时仍可下载已生成的文件。看到「验收待处理」时，点击「查看验收」核对具体项目。

## 对话工作区

### WPS 模板库

从工作台进入「模板库」，切换到「WPS 文档」，上传普通 `.docx` 并选择模板、填写任务说明。后端把原件保存到模板库，为任务在共享根目录下创建独立的 `tasks/<taskId>/document.docx`。页面显示任务 ID 和对应的 Windows、Docker 路径。完成 WPS 编辑并保存后，可由 openJiuwen 调用完成接口，或在仍打开的页面手动标记完成及下载。

使用文件目录持久化，无需数据库。默认 Windows 本机根目录是项目下的 `.data/wps-shared`。实际部署建议在 `.env.local` 固定以下映射。三项指向**同一份共享数据**。

```dotenv
WPS_SHARE_LOCAL_ROOT=C:/WpsShared
WPS_SHARE_WINDOWS_ROOT=C:/WpsShared
WPS_SHARE_CONTAINER_ROOT=/wps-shared
WPS_LIBRARY_TOKEN=<为 openJiuwen 单独生成的随机令牌>
```

Next.js 在 Windows 上运行时，`LOCAL_ROOT` 是后端实际写入的 Windows 目录。在 Docker 中运行 Next.js 时，将同一 Windows 目录挂载到容器，例如 `C:/WpsShared:/wps-shared`，把 Next.js 的 `LOCAL_ROOT` 改成 `/wps-shared`，保留 `WINDOWS_ROOT`。如果 openJiuwen 也需要直接读取副本，给它所在容器增加相同的挂载，通常可使用只读权限：

```yaml
volumes:
  - type: bind
    source: C:/WpsShared
    target: /wps-shared
    read_only: true
```

如果 openJiuwen 只发 HTTP 请求和调用 WPS MCP，可以省略它自身的挂载。调用 WPS MCP 时始终传 `windowsPath`。该路径必须对运行 WPS 的 Windows 用户可读写。Windows 和 Docker 内的路径名由后端根据同一相对路径生成。

#### openJiuwen HTTP 工作流

给模板 API 的请求添加 `Authorization: Bearer <WPS_LIBRARY_TOKEN>`。默认 Next.js 仅监听回环地址。从容器访问时，使用指向 Windows 主机的可达地址，例如 Docker Desktop 的 `http://host.docker.internal:3047`，并使用受控的主机监听或转发。仅转发模板 API 即可。WPS MCP 使用实际部署的 Streamable HTTP 地址，单独配置。

1. `GET /api/wps-library` 列出模板，或从网页上传。上传接口为同一路径的 multipart POST，字段为 `file` 和可选 `title`，上限 12 MB。
2. `POST /api/wps-library` 发送 `{"action":"create","templateId":"<ID>","instruction":"根据项目进度更新周报"}`，拿到任务 `id`、说明、`windowsPath` 和 `containerPath`。
3. 智能体通过现有 WPS MCP `wps_documents`，传入 `{"params":{"operation":"open","component":"writer","file_path":"<windowsPath>"}}`。通过现有 Writer 工具检查结构、完成修改，再对同一路径调用 `wps_documents` 的 `save` 并关闭。应用后端不改 Word 内容。
4. 保存成功后，向相同 API POST `{"action":"complete","taskId":"<任务 ID>"}`。`GET /api/wps-library?task=<任务 ID>` 可查询状态，完成后响应中的 `download` 用于下载成品。标记完成表示调用方已完成编辑，后端只复核文件仍是可识别的 DOCX。

### 本地文件

1. 在左侧「新建项目」，选择 Windows 文件夹并填写项目介绍。项目内创建的对话会继承文件夹，项目介绍会随请求提供给模型。左侧也可新建独立对话或删除本地对话记录。
2. 在「对话设置」选择所属项目，或选择对话专用目录。专用目录优先，清除后恢复到项目目录。没有绑定时，沿用旧版全局保存设置或「文档 / EngineerAgent 成果」。
3. 点击文件名预览。支持 DWG、PDF、常见图片、UTF-8 文本和自包含 GLB。列表会扫描子目录，跳过隐藏项和 `node_modules`，至多扫描 700 项及 8 层子目录。
4. 发送消息时，工作台按当前问题匹配工作区中的文件名和 UTF-8 文本片段。SolidWorks 工作流可按相对路径只读打开 DOCX 和 XLSX，每份上限 20 MB。可点击文件旁的引用按钮，或在问题中写明文件名，如“根据工作区的支架要求.docx 和尺寸.xlsx 用 SolidWorks 建模”。工作流会提取 Word 章节、正文和表格，保留 Excel 工作表名和单元格地址。长文档可分页续读。公式优先显示文件内已保存的结果，无缓存时标明公式，不执行重算。
5. 工程工作流生成的 CAD 图纸和 WPS 文档会直接写入该目录。结果显示实际路径和「打开保存位置」，刷新工作台列表即可查看。

打开 DWG 后，点击「图元信息」可查看支持的顶层图元属性，并按类型、图层或标识筛选。面板最多列出 3000 个图元，顶点数组最多显示 200 项。图元数据在浏览器本地读取。

当前 DWG 预览区的「分析图纸」使用 AutoCAD MCP 做只读分析，读取来源摘要、单位、图层和模型空间实体，并可下载 Excel 记录。分析不会保存或修改来源图纸，报告保存在 `.data/cad-analyses`。

对话历史保存在浏览器中。普通回复留在对话里。

## 配置模型或智能体

点击页面右上角的「接入设置」，选择「官方 / 兼容模型」或「自建智能体」并填写配置。「测试连接」会发送一条实际请求。模型面板可以新增、编辑和清除多条独立配置。保存后会自动切换到该配置，也可在聊天框左下角选择其他模型或智能体。使用同一浏览器打开同一地址时，服务重启后也会恢复上次的选择。

配置和密钥加密保存在服务端的 `.data/connections`。浏览器用会话 Cookie 找回该浏览器的配置，并在本地存储中记录当前选项 ID。清除站点数据会解除浏览器与已保存配置的关联。可用 `CONNECTION_DATA_DIR` 指定其他持久化目录。迁移项目时如要保留配置，请一并保留该目录和其中的 `storage.key`，并限制对该目录的访问。

如需设置长期使用的默认连接，把 `.env.example` 复制为 `.env.local`，填写所需配置并重启服务。默认模型会单独出现在聊天选择器里。页面保存的智能体配置优先于环境变量。

- **官方或兼容模型**填写 `MODEL_API_KEY` 和 `MODEL_NAME`。OpenAI 使用默认 `MODEL_BASE_URL`。其他兼容提供方填写自己的 API 基础地址，服务端会追加 `/chat/completions`。
- **自建智能体**填写 `AGENT_URL`，按需填写 `AGENT_API_KEY`。服务端向该 URL 发送 JSON POST 并读取一次性 JSON 回复。智能体如使用其他协议，可在 `app/api/chat/route.js` 调整适配逻辑。

智能体请求示例：

```json
{"messages":[{"role":"user","content":"打开安装板"}]}
```

智能体响应示例：

```json
{"text":"已找到安装板工程图。","fileId":"cad"}
```

对话绑定文件夹时，智能体请求多一个 `workspace: {"files":[{"path":"notes.md","content":"..."}]}` 字段。智能体可在响应中返回 `workspaceFiles: [{"name":"summary.md","content":"..."}]` 让浏览器保存文件；`text` 仍必填。

`fileId` 可省略，允许值为 `cad`、`wps` 和 `solidworks`。浏览器只用经过校验的 ID 打开预设示例。模型和智能体密钥由服务端读取。开发和生产启动命令默认只监听本机。
