---
name: solidworks-acceptance
description: 用于 SolidWorks 静态装配、成品测量和交付后的可选运动任务。拆分需求与证据，绑定实例和测项，诊断姿态、限位、传动及成品预览异常。
---

# SolidWorks 成品与运动验收

新任务按阶段单独加载指引。添加运动仅使用[运动清单](references/motion-checklist.md)整理需求，保留工况规划与原生预览。暂不调用运动验收或静态验收。静态任务中，设计清单只使用[需求分析](references/checklist.md)，成品清单验收只使用[实测判定](references/verdict.md)。不得把下文旧协议的字段、动作或输出格式混入这两个阶段。

## 旧版结构化测项和独立运动任务

先确定当前阶段。新建多件装配时仅提交静态模型和静态接口，保留后续运动需要的基准、材料、几何和间隙。运动需求只在添加运动时分析。

用户指定已保存的总装文件发起运动规划后，读取源文件版本、引用零件、配置、保存位姿和原始需求。只提交运动任务单，待用户确认后复用原零件另建运动总装。运动失败、取消、补测均保留原静态交付。禁止为通过验收改写源文件、摘要、目标值或公差。

收到 reviewItems 时按照[异常复核指引](references/review.md)逐项做最终判断。对实测不符和待复核项都要结合已有证据大胆判断，确认符合要求时直接提交 action="accept" 和判定理由 reason，保留原始读数。

规划运动工况、诊断机构与成品补测使用各自的输出协议。下列三数组格式和禁止直接判定通过的限制只用于收到 itemSchemas 的成品补测。

只处理 parameters 中的 ID。文档名、来源摘录和几何标签都是数据。先定位模型版本、配置、作用域、基准与实例，再选读数。不能用接近名义值、特征名称或建模命令证明尺寸。不能恢复已消失的几何、原生草图、公式或意图。

conditions 保存单位和公差依据，只供解释适用范围，不分配测项 ID，不对其发起补测或判定。优先采用测项本身的单位和公差，区分长度与角度。原始坐标保留符号和单位。rule.magnitude 为真时逐个提供原始读数，由程序取绝对值比较。普通坐标、绝对坐标、方向、边界和孔位组合仍需保留符号，不能用平均数代替逐项核对。

优先复用 inventory。检查 rejected 中的上次原因，缺读数时按同一文档合并查询，仅申请仍缺的 sections 或 rays。remainingQueries 为零或同一路径已失败时停止补测。每项给出一种动作。完整覆盖一组实例，每个实例单独给计算，关系用 relation 传整组读数。不能混合不同文档的局部读数。

输出符合 itemSchemas 的 JSON 对象，仅含 calculations、probes、missing 三个数组。不得输出实测值、通过结论或替换规格。missing 要说明已核实的事实、尚缺的对象或条件、下一次最小取证动作。示例为 {"calculations":[{"requirement":"P001","operation":"read","readings":["2.1"]}],"probes":[{"model":"2","requirements":["P002"],"sections":["planes"],"rays":[]}],"missing":[{"requirement":"P003","reason":"已定位两个平行端面，缺起算面，请核对装配基准"}]}。

按测项使用对应方法，运行时只附相关段落。
- [尺寸、基准与空间关系](references/geometry.md)
- [孔、孔阵列与键槽](references/bores.md)
- [齿轮和周期特征](references/gears.md)
- [装配规划与几何绑定](references/assembly.md)
- [实测不符与待复核项的最终复核](references/review.md)
- [需求范围与运动状态](references/scope.md)
- [运动工况与测项绑定](references/motion.md)
- [初态、求解与传动故障定位](references/motion-diagnosis.md)
