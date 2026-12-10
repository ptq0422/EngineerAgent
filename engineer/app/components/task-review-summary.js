"use client";

import { TaskVersion, taskRequirements, taskValue } from "./task-acceptance";
import { templateProfileSummary } from "../lib/cad-template-profile";

export const modificationScopes = {
  selected: "仅选中实体", same_radius: "模型空间内全部同半径圆", current_block: "仅当前图块参照",
};

export default function TaskReviewSummary({ task, currentVersion, children }) {
  const plan = task.plan;
  const modifying = task.kind === "modify";
  const criteria = plan.coverage ?? [];
  const requirements = taskRequirements(plan);
  const dimensions = requirements.filter(rule => ["dimension", "feature_geometry"].includes(rule.kind));
  const dimensionsFromCoverage = criteria.filter(item => typeof item.expected === "string");
  const parameters = task.parameters ?? [];
  const primaryValues = parameters.slice(0, 4).map(row => [row.name, [row.value, row.unit].filter(Boolean).join(" ")]);
  const keyValues = [...primaryValues];
  for (const slot of plan.slotChanges ?? []) {
    keyValues.push([`${slot.id} 槽长`, `${slot.before} → ${slot.after} ${plan.unit || ""}`]);
  }
  for (const opening of plan.openingChanges ?? []) {
    keyValues.push([`${opening.name} 洞口宽度`, `${opening.before} → ${opening.after} ${plan.unit || ""}`]);
  }
  for (const item of dimensionsFromCoverage.slice(0, 3)) {
    if (primaryValues.some(([name, value]) => item.source === `${name} ${value}` && item.expected === value)) continue;
    keyValues.push([item.source === item.expected ? "尺寸要求" : item.source, item.expected]);
  }
  if (dimensionsFromCoverage.length === 0) {
    for (const rule of dimensions.slice(0, 3)) {
      keyValues.push([rule.target || rule.id || "尺寸要求", taskValue(rule.expected)]);
    }
  }
  if (modifying) {
    for (const row of (plan.rows ?? []).filter(item => item.operation === "radius").slice(0, 3)) {
      keyValues.push([`#${row.handle} 直径`, `${row.before.radius * 2} → ${row.after.radius * 2}`]);
    }
    for (const row of (plan.rows ?? []).filter(item => item.operation === "dimension_witnesses").slice(0, 4)) {
      keyValues.push([`#${row.handle} 尺寸`, `${row.before.measurement} → ${row.after.measurement} ${plan.unit || ""}`]);
    }
  }
  const stages = plan.geometry?.stages ?? [];
  const entityCount = stages.length
    ? stages.reduce((count, stage) => count + (stage.entity_count ?? 0), 0) : plan.geometry?.entities?.length;
  const viewCount = plan.planV2?.views?.length;
  const template = plan.template;
  const editCount = modifying ? (task.result?.entities ?? new Set(plan.rows.map(row => row.handle)).size) : 0;
  return <section className="task-review-summary" aria-label="任务核对摘要">
    <TaskVersion task={task} currentVersion={currentVersion} />
    <dl className="task-review-facts" aria-label="任务概况">
      {plan.unit && <div><dt>图纸单位</dt><dd>{plan.unit}</dd></div>}
      {modifying ? <>
        <div><dt>作用范围</dt><dd>{plan.geometryEditGroup ? "成组修改" : (modificationScopes[plan.scope] || plan.scope || "—")}</dd></div>
        {(editCount > 0 || plan.calls.length > 0) && <div><dt>图元变更</dt><dd>修改 {editCount} 个 · 新增 {plan.calls.length} 个</dd></div>}
        {(plan.repairDimensionLayout || plan.rows.some(row => row.operation === "dimension_witnesses")) &&
          <div><dt>标注排版</dt><dd>{plan.repairDimensionLayout ? "核对全图线性尺寸" : "避让本次修改的尺寸"}</dd></div>}
        {plan.source && <div><dt>来源图纸</dt><dd>{plan.source.split(/[\\/]/).at(-1)}</dd></div>}
      </> : <>
        {viewCount > 0 && <div><dt>视图</dt><dd>{viewCount} 个</dd></div>}
        {entityCount > 0 && <div><dt>计划图元</dt><dd>{entityCount} 个</dd></div>}
      </>}
      {task.kind === "create" && <div><dt>图纸模板</dt><dd>{template?.name || "AutoCAD 默认空白图纸"}</dd></div>}
      {plan.revisionBase && <div><dt>来源图纸</dt><dd>{(plan.revisionBase.published || plan.revisionBase.archive).split(/[\\/]/).at(-1)}</dd></div>}
      {plan.assemblySource && <div><dt>装配依据</dt><dd>{plan.assemblySource.title}</dd></div>}
      {templateProfileSummary(template?.profile).map(([label, value]) =>
        <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
    </dl>
    {keyValues.length > 0 && <div className="task-review-key-values">
      <h4>关键参数</h4>
      <dl className="task-review-facts">
        {keyValues.map(([name, value], index) => <div key={index}><dt>{name}</dt><dd>{value}</dd></div>)}
      </dl>
    </div>}
    {(criteria.length > 0 || requirements.length > 0 || plan.geometry?.assumptions?.length > 0) &&
      <div className="task-review-checks">
        <h4>待核对项</h4>
        {(criteria.length > 0 || plan.geometry?.assumptions?.length > 0) && <ul>
          {criteria.slice(0, 3).map(item => <li key={item.id}>{item.source}</li>)}
          {plan.geometry?.assumptions?.slice(0, 2).map((value, index) => <li key={`assumption-${index}`}>{value}</li>)}
        </ul>}
        <p>{requirements.length > 0 ? `计划验收 ${requirements.length} 项` : criteria.length > 0 ? `需求 ${criteria.length} 项` : ""}
          {plan.geometry?.assumptions?.length > 0 &&
            `${criteria.length || requirements.length ? " · " : ""}默认参数 ${plan.geometry.assumptions.length} 项`}
        </p>
      </div>}
    {children}
  </section>;
}
