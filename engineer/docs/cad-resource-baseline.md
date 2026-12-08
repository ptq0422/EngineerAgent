# CAD 资源基线

## 内置组件库

`mcp/AutoCADMCP/components` 是 AutoCADMCP 的内置组件库。它随 MCP 服务发布，由 DWG 和同名 `.components.json` 组成。聊天中的 `search_components` 和 CAD 创建流程中的 `component_insert` 都使用这套目录。

`engineer/.data/cad-components` 只保存当前机器额外上传的自定义组件。自定义组件必须同时上传：

```text
Valve.dwg
Valve.components.json
```

元数据文件的键必须是 DWG 内真实的块名。上传接口会先校验 JSON 结构，再成对写入文件。工程资料库中的“运行组件库校验”会调用 AutoCADMCP 的离线校验器，报告文件配对、元数据格式和重复块名问题。

## CAD 模板库

`engineer/.data/cad-templates` 保存可选的 DWT 或 DWG 模板。每个模板可以有同名档案：

```text
完整模板A1.dwg
完整模板A1.cad-template.json
```

只上传 DWT 或 DWG 就可以在工作台选择并使用模板。档案是可选的补充资料，不是模板的前置条件，也不会影响模板能否用于出图。档案用于登记模板的工程属性：

```json
{
  "title": "A1 机械制图模板",
  "page_size": "A1",
  "unit": "mm",
  "layers": ["轮廓线", "标注与尺寸"],
  "layouts": ["Model", "Layout1"],
  "title_block": { "name": "标题栏名称", "version": "版本号" },
  "plot": { "device": "DWG To PDF.pc3", "paper": "A1" }
}
```

资料库会返回模板的 DWG 版本、文件大小、SHA-256 和档案完整度。未确认的图幅、单位、图层、布局、标题栏或打印配置保持待补全状态，不从文件名推断。

## 图框、绘制区和标题栏

模板档案可登记模型空间的绘制区 `model_area` 和底图的 `dwg_sha256`。使用属性块的标题栏可登记块参照的 `handle` 和标签映射 `fields`。使用预留文字格时，可以在 `text_slots` 中记录各字段的插入 X、基线 Y、最大 X、最大 Y 和字高。

[完整模板 A1 档案](./完整模板A1.cad-template.json)与同版本 DWG 原件一起存入模板库。任务执行后会核对主体边界和标题栏字段。纸空间中的视口和比例须独立标定。
