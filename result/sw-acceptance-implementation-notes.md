# 实现笔记：SW 点选参数 + 验收模块（工作文件，完成后可删）

## 架构结论
- engineer/solidworks_tools.py 无直接 COM，是 MCP 工具序列执行器；COM 在 ../mcp/SolidworksMCP 外部进程。
- Next.js 不 spawn Python：全部经 callLocalAgent(route,data,signal) POST 常驻 Starlette 后端（ENGINEER_AGENT_URL + Bearer AGENT_API_KEY，200s 超时）。
- 确定性路径已存在：file_preview.py 的 solidworks_preview 不经大模型，直接 service("solidworks")+tool(client,name,input_data=...)。
- 新增后端模块 solidworks_acceptance.py + Route("/solidworks-op", ...) + Next 路由 app/api/solidworks/route.js 照 tasks 模式。
- MCP 现有工具：open_model/list_open_documents/activate_document/close_model(save=False)/list_components/check_interference(/data/interference_found /data/interference_count /data/interferences /data/scope)/get_mass_properties/list_model_dimensions(data.dimensions)/list_bodies/export_stl。**无 glTF 导出、无按名取 IComponent2、无 CustomPropertyManager** → 需查 mcp/SolidworksMCP 源码可否加 COM 工具，或在 engineer 侧直接 win32com（需确认 engineer venv 有 pywin32）。

## 后端关键片段（agent_backend.py）
- service(name) :365 @asynccontextmanager；solidworks 分支 server_config(ENGINEER)（solidworks_workflow.py:56，默认 ../mcp/SolidworksMCP/.venv/Scripts/solidworks-mcp.exe --year 2026 --mode local）；env SOLIDWORKS_MCP_TOOLSETS=all TOOL_MODE=list HEADLESS=1；headless 先 background_pid(DATA/"solidworks"/"background.json", desktop_executable("solidworks")) → env ENGINEER_SW_INSTANCE=pid；StdioClient(McpServerConfig(server_name,server_path=f"stdio://{name}",client_type="stdio",params={command,args,cwd,env}))；connect(timeout=120)。
- tool(client,tool_name,*,wait_seconds=75,**arguments) :431 → invoke_mcp :478 client.call_tool(tool_name,arguments,timeout)；错误判定 result.get("status") in {"error","failed"} or success is False or error。
- endpoint(schema,workflow) :2428：authorize(request.headers.get("authorization"))；schema.model_validate(await request.json())；422 "任务请求格式无效。"；JSONResponse(await invoke_request(...))。
- preview_file :2624 authorize + uploaded_preview(request, service, tool)。
- Route 注册 :2657-2681（/health /tasks /task-file /file-preview /solidworks-tools /chat ... /desktop-apps）；exception_handlers={HTTPException: http_error}。
- QUEUES = engineering_runtime.py:32 {name: asyncio.Lock() for ('cad','wps','solidworks')}；用法 async with QUEUES["solidworks"]:。

## file_preview.py solidworks_preview 样板 (:137-192)
- TemporaryDirectory；sldasm/slddrw 用原路径（保引用），sldprt 拷贝临时副本。
- async with service("solidworks") as client: call(name,**params)=tool(client,name,input_data=params)；错误→HTTPException(502,...)。
- documents()=(await call("list_open_documents"))["documents"]；active(docs)=唯一 is_active。
- before/previous 记录；already_open；open_model(file_path=str)；activate_document(title_or_path=str)；活动校验 409；export_stl(file_path=str(converted))。
- finally：若当前活动是预览且非原本打开→close_model(save=False)；恢复 previous activate_document。
- render_preview :223：kind 校验 LIMITS；SW 文档 async with QUEUES["solidworks"] → solidworks_preview；返回 Response(bytes, media_type="model/stl")。
- uploaded_preview :242：sldasm/slddrw JSON {path}（须绝对路径+后缀匹配）；其他流式字节写临时文件。

## 前端关键片段
### model-preview.js（全文已读，140行）
- props {url, format="sample"}；format: sample(JSON法兰)/stl(STLLoader单Mesh, rotation.x=-PI/2)/glb(GLTFLoader.parseAsync, LoadingManager.setURLModifier 屏蔽外部资源)。
- 场景：WebGLRenderer antialias；HemisphereLight(0xffffff,0x8d98b0,2.2)+DirectionalLight 3 @(3,6,4)+GridHelper(12,24)；PerspectiveCamera(40,1,0.1,100) @(5,4,6)；OrbitControls target.y=0.55 minDistance2.5 maxDistance18；按需渲染 draw()，controls change→draw；ResizeObserver。
- 模型包 frame Group：scale=3.4/longest；position(-cx*s, -min.y*s+0.03, -cz*s)；controls.target.y=size.y*s/2。
- dispose(root) 遍历 geometry/material/texture dispose。
- 无 raycaster/无 onSelect/无 mesh.name 处理。返回 <div className="model"><div ref={host} className="model-surface"/>{status&&<p role="status">}</div>。

### file-preview.js RemoteFilePreview (:76-122)
- props {url,name}；fetch url+page/sheet 参数；mime application/json→setData(json)；model/stl→blob→objectURL→setData({url,format:"stl"})；其他 throw。
- 渲染：error→EmptyState+重试；excel→SheetPreview；pages→PdfPreview；loading→提示文案；data.format==="stl"→<ModelPreview url format="stl"/>；否则 WordPreview。
- **改法**：后端 SW 预览改为返回 JSON {url:"/api/solidworks?op=model&...", format:"glb", components:[...]}或新增 model/gltf mime→format:"glb"；给 ModelPreview 传 onSelectComponent。

### workspace-browser.js LocalFileContent (:86-92)
- sldprt/sldasm/slddrw/step/stp/docx/xlsx/pdf → <RemoteFilePreview key={entry.previewUrl} url={entry.previewUrl} name={entry.name}/>；其余 BrowserFileContent。
- entry.previewUrl="/api/engineering?...&preview=1"（工作区）或 "/api/tasks?thread=&file=&preview=1"（任务产物 local）。

### agent-panel.js（41行全文见上轮）
- 结构 ThreadPrimitive.Root.chat.workspace-panel.agent-panel > ThreadTasks.Provider > ThreadHeader(:28) MessageList(:29) EngineeringPanel(:30) DesignPulse ToolCallList Composer。
- 页签插入点：ThreadHeader 之后。props 需新增 workspace folder/binding 信息（验收模块要选 SW 文件）。

### engineering-panel.js 页签样板 (:623-644)
- div.engineering-tabs role=tablist + onKeyDown 方向键 + Button variant=ghost size=sm role=tab aria-selected aria-controls tabIndex + region(id)={id,role:"tabpanel",hidden,tabIndex:0}。

### api/tasks/route.js 样板（全文39行）
- import {localRequest,localUser,callLocalAgent} from "../../lib/local-agent"; export const runtime="nodejs";
- POST: localRequest 校验→localUser(request)→body=await request.json()→callLocalAgent("/tasks",{...body,user_id:user.id},request.signal)→user.reply(result.data,result.status)。
- 流式：直接 fetch(new URL("/task-file",agent),{method POST,headers Bearer,body JSON,signal:request.signal})→new Response(result.body,{status,headers Content-Type/Disposition/Cache-Control})。

### lib/local-agent.js
- localRequest：host 须 localhost/127.0.0.1；POST 须 origin===http://host。
- callLocalAgent :30（见上）；requestFilePreview :64：sldasm/slddrw JSON{path}，其余字节；返回透传 Response。

## 样式（style.css）
- .engineering-tabs :579-583；agent 内分段式 :955-968（.cad-workspace .agent-panel .engineering-tabs：flex gap2 margin 0 var(--space-3) var(--space-2) padding2 border-radius md background surface-hover；button flex1 居中 aria-selected=true→brand-strong+surface-panel+shadow-1）。
- .entity-properties :524-529（dl 网格 minmax(58px,28%) 1fr）；.geometry-table :595-600（table-layout fixed；thead surface-hover；th:first-child 34%；td border-bottom）。
- .model/.model-surface :45-47。
- 新增类建议：.sw-acceptance（验收面板）、.sw-params-table（复用 geometry-table 样式）、.sw-component-hit（高亮提示）。

## MCP 调研结论（已确认，2026-12-14）
- editable 安装：.venv/Lib/site-packages/_editable_impl_solidworks_mcp_python.pth → src；改 src 重启 exe 即生效。入口 solidworks_mcp.server:cli_main。
- 注册：tools/__init__.py:52-79 register_*_tools；每模块 mcp=with_tool_boundary(mcp)；新工具必须登记 tools/tool_hints.py（_reads/_overwrites 等）+ tools/support_levels.py（缺项 KeyError）。toolsets 按模块家族分组，export/analysis 已在 core，无需登记。
- adapter 返回 AdapterResult dataclass（base.py:96-121，status success/error/warning/timeout）；COM 全走 _handle_com_operation(name, closure)（pywin32_adapter.py:2028，线程亲和守卫 :2057）；Application=self.swApp，当前文档=self.currentModel；late-binding 须 _sw_type_info.flagged/flag_methods 标记接口；_attempt(lambda,default=None) 容错；_get_attr_or_call 兼容属性/方法。
- **circuit_breaker.py 默认启用且无 __getattr__ 透传：新 adapter 方法必须加显式转发**（样板 :2253 list_components）。connection_pool 默认关。mock_adapter 可选同步。
- glb 导出零新 COM：pywin32_adapter.py:2647-2656 format_map 含 "glb":41/"gltf":41（SW 2023+ 注释）；export_file(path,"glb") 走 SaveAs3(path,0,SAVE_AS_COPY=2)，格式由扩展名决定；circuit_breaker:2131 已转发 export_file；ui/services/preview_service.py:161 已有真实调用+STL 回退。
- 按名定位：adapters/component_identity.py resolve_component(reference, inventory, assembly)（唯一精确，否则 ValueError）；清单 _active_assembly_inventory(adapter)（io.py:817）→ (model, assembly, identity, inventory[(name,path,component)])；GetModelDoc2 前必须 flag_methods(c,"IComponent2")（pywin32_adapter.py:1649-1662 样板）。
- 自定义属性：documentation.py:917-929 Extension.CustomPropertyManager(config or "")+GetNames+_read_custom_property(:289-312, Get6→Get 回退)。
- 质量：io.py:2785-2811 ForceRebuild3(False)→Extension.CreateMassProperty()（Volume m³→*1e9 mm³、SurfaceArea→*1e6、Mass kg、CenterOfMass m→*1000 mm、GetMomentOfInertia(0)）；fallback GetMassProperties。无 GetMassProperties2 用法。
- 尺寸：documentation.py:461 list_model_dimensions(feature_name=None)→行 full_name/feature/value/system_value/read_only(:548-558)；SystemValue 长度 m/角度 rad；刻意不用 GetValue3（单位问题）；_dimension_reading 在 io.py；_strip_document_suffix documentation.py:343。
- 干涉：io.py:4334 check_interference(params)；IInterferenceDetectionMgr（刻意不用 ToolsCheckInterference2，ByRef late-binding 问题）；返回 interference_found/count/interferences/scope；InterferenceCheckInput(analysis.py:44-64) 有 components:list[str]、include_hidden。
- 工具输入惯例：单个 pydantic 模型 input_data: XxxInput（CompatInput 基类，extra=allow）；tool_boundary 自动 dict→model；工具内 normalize_input 兜底；成功返回 {"status":"success","message","data"/平铺,"execution_time"}；require_success(result,context=...)。
- export_stl 工具样板 tools/export.py:229-262；ExportFileInput(:27-42) file_path 必填。
- 文档一致性检查 src/utils/check_tool_docs_consistency.py 对照 docs/user-guide/tools-overview.md，加工具需同步。

## 实施方案（定稿）
- MCP 新增（委托代理）：export_glb 工具（export.py，调 export_file(path,"glb")）+ inspect_component 工具（analysis.py）+ adapter inspect_component（按名→GetModelDoc2→质量/属性/尺寸/包围盒）+ hints/support/circuit_breaker 转发 + 文档同步。
- engineer 后端：file_preview.py solidworks_preview 改 glb 导出（失败回退 stl），media_type model/gltf-binary，头 X-SW-Components（quote(JSON)）+X-SW-Source（quote(path)）；新 solidworks_acceptance.py + Route("/solidworks-op")（authorize+QUEUES["solidworks"]），op=component/interference/mass/dimensions；sldprt 用现有 get_mass_properties/list_model_dimensions，sldasm+component 用 inspect_component。
- Next：app/api/solidworks/route.js（preview 流式透传含自定义头；其余 callLocalAgent JSON）。
- 前端：model-preview.js 加 raycaster 点选+高亮+onSelect(name)；file-preview.js 加 gltf-binary 分支+参数表格（新组件 sw-component-table 或内联）；agent-panel.js ThreadHeader 后加 对话/模型验收 页签（hidden 保活聊天）；新 acceptance-panel.js（选文件+零件+三项检查+表格）。
- 待实测：glb 节点名↔SW 零部件名映射（前端做容错匹配：mesh.name/祖先名 vs components 清单，大小写不敏感+去后缀）。