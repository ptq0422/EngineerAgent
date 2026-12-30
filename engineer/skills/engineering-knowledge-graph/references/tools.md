# EngineerAgent 可选工具

仅在宿主提供下列工具时使用。独立使用无需安装 EngineerAgent。

1. 调用 search_standard_part(keyword) 输入零件名或标准号。检查 parts、total 和 pending。结果可能截断，待处理文件不能视为无此零件。比对 standard_code、file、part、scope 及 tables 中的 id、keys、units、conditions、issues。
2. 将完整标准号或文件名传入 get_standard_part。多零件指定 part，表号传 table，selectors 使用该表返回的全部 keys，型号列使用 model。仅单数值选型列可用 specification 简写。不要同时传两套条件。
3. 例如仅当搜索返回对应字段时，虚构请求可写为
   `get_standard_part(standard_code="演示标准-01", part="套筒", table="表1", selectors={"型式":"A","d":12}, include_images=True)`。
4. 先看 error 和 notice，再核对 matched_tables、dimensions、technical_tables、requirements。建模时唯一选型后启用 include_images，区分 figures 图源和 observations 识读结果。无图或识读失败时保留可核实表值，明确未确认的结构。
5. 缺失条款用 search_standards(query) 回查，保存 hits 的 kind、name、section。计算资料与规范原文分别注明来源。未返回审核状态时不要推定已发布。

若用户要求写回且宿主提供审核接口，从最新快照读取 digest、key、revision。版本变化时重新读取并比对，禁止用旧决定覆盖新内容。没有写入能力时仅给修订建议。
