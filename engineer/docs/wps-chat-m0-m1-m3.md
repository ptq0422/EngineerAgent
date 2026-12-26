# 主对话 WPS 工作流实施记录 · M0 / M1 / M3

## 使用方法

在主对话输入区展开「WPS 文档引用」，选择本次模板或沿用对话绑定。按需引用一到八张已完成或失败的工程任务单，输入“请根据所选任务编制验收报告，分别列出要求值、模型读取值及未通过项”。核对 WPS 任务单后沿用现有执行流程。新请求不会自动修改对话绑定。

可以不选工程任务。明确提及任务名称、刚才的模型或复验时，系统在当前用户当前对话最近 100 条任务中解析。多个合理候选会提示选择。复验通过父任务 ID 追溯初验，不根据文件名合并。仅选择模板、完成工程任务都不会自行建单。未绑定模板时仍然可使用现有 DOCX 引用路径，库内自动匹配留给 M2。

## M0 基线

- 运行既有意图、项目资料和任务测试，122 项通过，另有 45 个子测试。
- 对本机库内五个模板仅做只读结构盘点。三份包含六张表格，都没有内嵌行内图片。另用两份临时样本通过 WPS COM 测试打开、修改、保存及重读。原模板没有改写。
- 以 SQLite 只读方式检查 CAD、SW 和 WPS 的历史任务结构。对 505 条已完成或失败的适用记录进行适配器兼容检查，批量检查跳过真实文件哈希。单独对 SW 和 CAD 样本读取实际文件并比对。SW 样本 73 条 actual 和 passed 与来源逐项一致，模型摘要一致。CAD drawingReadback 与来源一致，样本无历史文件摘要，标记为仅当前快照。
- 真实任务内容、项目文件及客户资料未复制到仓库。

## M1 接入

- 前端引用按消息存入现有历史，WPS 标识单独序列化为 wpsContext，经本地代理传入 ChatRequest.wps_context。单次选择优先，可本次忽略默认模板。未提交第二份模板库任务。
- 主对话使用现有 wps_template 分支和 WPS 队列。只读解析模板库 UUID，校验目录和元数据，在独立文件副本上规划。按现有请求键去重，重放已生成请求不回写其工作文件。
- 现阶段沿用文字替换及追加章节。只读任务引用可包含旧 WPS 规划内容，不能替代读取人工编辑后的实际文档。版式迁移、精确局部修订、插图和动态表格属 M2、M4。

## M3 取证

- wps_engineering_context.py 只读处理任务要求、CAD 标注与回读记录、SW 实际测量与验收、装配和运动结果、旧版模型属性及历史 WPS 规划内容。
- E1.1 表示第一份任务的第一页。提示词提供各任务首页和分类目录，read_evidence 按需取后续页。提交替换时拒绝未知或未读取的来源编号。任务计划存储 engineeringEvidence，保留修订号、来源位置、版本状态和判定。原有 S 编号继续用于项目资料。
- 成果清单限于任务声明的输出及受限目录。匹配不到历史摘要不能判断版本一致。图片只核查声明、可用性和摘要，不导出新视图。模型对文字结论的事实复核仍属于 M5。
- 没有改动 CAD、SolidWorks、MCP、工程任务存储或执行调度代码。共享改动限于主对话传参、意图识别及 WPS 规划入口。

## 复现验证

在 engineer 目录执行以下 PowerShell 命令。WPS_LIVE_TEST 开关会调用本机 WPS，在临时目录中生成并核验副本。省略该开关可只跑离线逻辑。实机测试以固定模型回复隔离模型服务，不能代表真实模型生成质量。

```powershell
$env:WPS_LIVE_TEST = '1'
../agent-core/.venv/Scripts/python.exe -m pytest tests/test_workflow_intent.py tests/test_wps_project_sources.py tests/test_engineering_tasks.py tests/test_chat_attachments.py tests/test_wps_chat_context.py -q
node --test tests/wps-references.test.mjs
$env:PROTOTYPE_NEXT_DIR = '.next-verify-build'
npm.cmd run build
```
