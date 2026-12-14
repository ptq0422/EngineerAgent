# CAD 资源基线

## 资料参数与几何验收

`create_drawing` 的 `source_parameters` 可以登记 Excel 单元格或图示读数，再用 `parameter_bindings` 将明确值写入计划中以 ID 定位的数值字段。Excel 数值以已上传工作簿的原始单元格为准。任务单显示图示读数的位置，并保留上限、下限、未读出及来源冲突。互相矛盾或只有界限的读数无法绑定进定型几何。

使用 `hole_diameter_dimension` 引用圆。`plan.hole_patterns` 声明轮廓与同视图的圆孔关系，可同时给定横纵孔距。工作台在建单时检查编译后的几何，执行后从 DWG 回读圆、标注测量点和轮廓，再运行同一组关系检查。

## 内置组件库

工作区和「设置 → CAD 资源」打开的是同一个组件库。它与模型的 `search_components`、CAD 执行器的 `component_insert` 共享组件目录和插入 ID。用户可以按名称、规格或 ID 搜索，按内置、用户或当前项目筛选。目录底部显示当前结果范围和总数。遇到同名记录，可以用来源文件、块名和 ID 区分，复制引用后可粘贴到对话。

`mcp/AutoCADMCP/components` 随 MCP 发布。服务根据自身模块位置定位并扫描这个目录。用户组件默认登记到 `engineer/.data/cad-components`，也可在设置中选择其他目录。绑定工作区后，当前项目的组件仍保存在该项目的 `compenent` 目录，和项目成果一起管理。

从组件库的「上传用户组件」中选择包含命名图块的 DWG。可同时选同名元数据：

```text
Valve.dwg
Valve.components.json
```

元数据文件的键对应 DWG 内实际的块名。登记时 AutoCAD 检查可插入的块和元数据对应关系，通过后写入用户目录。只有 DWG 时也可以按真实块名查找，单位从图块读取。「校验组件库」可离线检查搜索来源中的文件配对、元数据格式和重复块名。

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

新建 CAD 任务由 `create_drawing.sheet` 统一提交图名、图号和技术说明。模板可在 `title_block.sheet_fields` 将 `title`、`drawing_number` 和 `unit` 对应到本模板已登记的字段。例如 `{"drawing_number":"工程索引"}` 可让图号写入名为「工程索引」的文字格或属性。能识别的标准字段默认沿用，尚未登记的位置由工作台排版。
