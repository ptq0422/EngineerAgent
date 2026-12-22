"use client";

import { RevisionComparison, RequestTrace, TaskVersion, measurementSummary, taskRequirements, taskValue } from "./task-acceptance";
import { measurementParts } from "../lib/engineering-measures.mjs";
import { templateProfileSummary } from "../lib/cad-template-profile";

export const modificationScopes = {
  selected: "仅选中实体", same_radius: "模型空间内全部同半径圆", current_block: "仅当前图块参照",
};

function RevisionImpact({ impact }) {
  const { objects, parents, views, outputs } = impact;
  const links = Object.entries(parents).filter(([, source]) => source != null);
  const changes = (label, delta) => <div>
    <strong>{label}</strong>
    {Object.entries({ changed: "修改", added: "新增", removed: "移除" }).map(([key, name]) =>
      delta[key].length > 0 && <div key={key}>{name} {delta[key].length} 项 · {delta[key].join("、")}</div>)}
    {!Object.values(delta).some(ids => ids.length) && " · 无变化"}
  </div>;
  return <details className="task-review-checks" style={{ overflowWrap: "anywhere" }}>
    <summary>修订影响 · {links.length} 个关联对象</summary>
    {changes("计划对象", objects)}
    {views.length > 0 && <div>涉及视图 · {views.join("、")}</div>}
    {links.length > 0 && <div>引用关系 · {links.map(([id, source]) => source + " → " + id).join("、")}</div>}
    {outputs ? changes("编译输出（含排版）", outputs) : <div>缺少可比的编译输出</div>}
    <small>每个关联对象列出一条来源。保存后的实际几何以 DWG 复核为准。</small>
  </details>;
}

export default function TaskReviewSummary({ task, currentVersion, children }) {
  const plan = task.plan;
  const modifying = task.kind === "modify";
  const criteria = plan.coverage ?? [];
  const requirements = taskRequirements(plan);
  const dimensions = requirements.filter(rule => ["dimension", "feature_geometry", "feature_diameter", "feature_dimension"].includes(rule.kind));
  const dimensionsFromCoverage = criteria.filter(item => typeof item.expected === "string");
  const parameters = task.parameters ?? [];
  const primaryValues = parameters.slice(0, 4).map(row => [row.name, [row.value, row.unit].filter(Boolean).join(" ")]);
  const keyValues = [...primaryValues];
  if (plan.excelRevision) {
    const { path, previousSha256, sha256, changes } = plan.excelRevision;
    keyValues.push([plan.excelRevision.ordinary ? "参数表版本" : "验收表版本", `${path} · ${previousSha256.slice(0, 10)} → ${sha256.slice(0, 10)}`]);
    if (plan.excelRevision.ordinary) keyValues.push(["确认前核对", "请核对其他视图、未绑定说明及原始 PDF 与新版表格的差异。"]);
    for (const rule of plan.excelRevision.ruleChanges ?? []) {
      keyValues.push(["同步验收值", `${rule.target}（${rule.id}） ${rule.before} → ${rule.after} ${rule.unit}`]);
    }
    for (const row of changes) {
      if (row.datum) {
        const format = values => values.map(x => Number(x.toPrecision(10))).join("、");
        keyValues.push([`${row.label} · ${row.cell}`, `${row.before} → ${row.after} ${row.unit} · ${row.datum}`]);
        if (row.added?.length) {
          keyValues.push(["阵列孔数", `${row.members.length - row.added.length} → ${row.members.length}，新增 ${row.added.join("、")}`]);
          for (const change of row.textChanges ?? []) keyValues.push(["孔数文字", `${change.before} → ${change.after}`]);
        }
        keyValues.push(["各列孔心 X", `${format(row.columnsBefore)} → ${format(row.columnsAfter)} ${row.unit}`]);
        keyValues.push(["左右孔心边距", `${format(row.marginsBefore)} → ${format(row.marginsAfter)} ${row.unit}`]);
        continue;
      }
      for (const group of row.projectionChanges ?? []) keyValues.push(["请确认投影关联", `${group.view} 视图的 ${group.id} 共 ${group.count} 条隐线将随孔径调整`]);
      for (const change of row.textChanges ?? []) keyValues.push(["孔组说明", `${change.before} → ${change.after}`]);
      keyValues.push([`${row.label} · ${row.cell}`,
        `${row.before} → ${row.after} ${row.unit} · 直接绑定 ${row.members.length} 个图元（${row.members.join("、")}）`]);
    }
    keyValues.push(["复核提示", "请检查自由文字中的旧尺寸。确认后另存新图，原图保留。"]);
  }
  if (plan.featureRevision?.summary) keyValues.push(["联动修改", plan.featureRevision.summary]);
  for (const slot of plan.slotChanges ?? []) {
    keyValues.push([`${slot.id} 槽长`, `${slot.before} → ${slot.after} ${plan.unit || ""}`]);
  }
  for (const opening of plan.openingChanges ?? []) {
    keyValues.push([`${opening.name} 洞口宽度`, `${opening.before} → ${opening.after} ${plan.unit || ""}`]);
    if (opening.marginsAfter) {
      keyValues.push(["距墙起点、终点", `${opening.marginsBefore.join("、")} → ${opening.marginsAfter.join("、")} ${plan.unit || ""}`]);
    }
  }
  if (plan.holeChanges) {
    const { count, deltaMm, diameterMm, originalDiametersMm, sections, unit } = plan.holeChanges;
    keyValues.push([`${count} 个安装孔`, `X ${deltaMm[0]} mm，Y ${deltaMm[1]} mm`]);
    if (diameterMm != null) keyValues.push(["孔径", `${originalDiametersMm.join(" / ")} → ${diameterMm} mm`]);
    for (const section of sections) {
      keyValues.push([`${section.name} 剖切位置`, `${section.axis.toUpperCase()} ${section.station} → ${section.after} ${unit}`]);
    }
  }
  for (const item of dimensionsFromCoverage.slice(0, 3)) {
    if (primaryValues.some(([name, value]) => item.source === `${name} ${value}` && item.expected === value)) continue;
    keyValues.push([item.source === item.expected ? "尺寸要求" : item.source, item.expected]);
  }
  if (dimensionsFromCoverage.length === 0) {
    for (const rule of dimensions.slice(0, 3)) {
      const value = ["feature_dimension", "feature_diameter"].includes(rule.kind)
        ? measurementSummary(rule) : taskValue(rule.expected);
      keyValues.push([rule.target || rule.id || "尺寸要求", value]);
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
  const design = [...new Set([...(plan.planV2?.assumptions ?? []), ...(plan.geometry?.assumptions ?? [])])]
    .filter(note => typeof note === "string" && note.trim());
  const views = (plan.planV2?.views ?? []).map(view => view.name).filter(Boolean);
  const pending = task.status === "awaiting_confirmation";
  const unresolved = (plan.requestEvidence?.rows ?? []).filter(row => ["冲突","待核对"].includes(row.status));
  const editCount = modifying ? (task.result?.entities ?? new Set(plan.rows.map(row => row.handle)).size) : 0;
  return <section className="task-review-summary" aria-label="任务核对摘要">
    {task.kind === "create" && <section className="cad-proposal">
      <h4>{plan.revisionBase ? "修订方案" : "绘制方案"}</h4>
      <p>{views.length ? views.join("、") : plan.outputTitle} · 输出可编辑 DWG</p>
      {design.length > 0 && <><h4>设计说明与假设</h4>
        <ul>{design.map(note => <li key={note}>{measurementParts(note).map((part,i) =>
          typeof part === "string" ? part : <strong className="engineering-measure" key={i}>{part.value}</strong>)}</li>)}</ul></>}
      {pending && <div className="cad-decision">
        <strong>请你确认</strong>
        <p>{design.length ? "以上设计取值和假设是否符合你的要求？" : "请核对图纸范围、单位和关键参数。"}如需调整，请先返回对话说明修改要求。</p>
        {unresolved.length > 0 && <p>另有 {unresolved.length} 条需求需要核对，请展开下方需求追踪。</p>}
      </div>}
    </section>}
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
      {task.kind === "create" && template?.profile?.model_area && <div>
        <dt>模板绘图区</dt><dd>{template.profile.inferred ? "自动识别" : "已登记"} · {template.profile.model_area.map(x => Number(x.toFixed(2))).join("，")}（左下、右上）</dd>
      </div>}
      {plan.revisionBase && <div><dt>来源图纸</dt><dd>{(plan.revisionBase.published || plan.revisionBase.archive).split(/[\\/]/).at(-1)}</dd></div>}
      {plan.assemblySource && <div><dt>装配依据</dt><dd>{plan.assemblySource.title}</dd></div>}
      {templateProfileSummary(template?.profile).map(([label, value]) =>
        <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
    </dl>
    {plan.revisionCheck && !task.result && <RevisionComparison check={plan.revisionCheck} />}
    {plan.revisionImpact && <RevisionImpact impact={plan.revisionImpact} />}
    {keyValues.length > 0 && <div className="task-review-key-values">
      <h4>关键参数</h4>
      <dl className="task-review-facts">
        {keyValues.map(([name, value], index) => <div key={index}><dt>{name}</dt><dd>{value}</dd></div>)}
      </dl>
    </div>}
    {(criteria.length > 0 || requirements.length > 0 || plan.geometry?.assumptions?.length > 0) &&
      <div className="task-review-checks">
        <h4>验收范围</h4>
        {(criteria.length > 0 || (modifying && plan.geometry?.assumptions?.length > 0)) && <ul>
          {criteria.slice(0, 3).map(item => <li key={item.id}>{item.source}</li>)}
          {modifying && plan.geometry?.assumptions?.slice(0, 2).map((value, index) => <li key={`assumption-${index}`}>{value}</li>)}
        </ul>}
        <p>{requirements.length > 0 ? `计划验收 ${requirements.length} 项` : criteria.length > 0 ? `需求 ${criteria.length} 项` : ""}
          {plan.geometry?.assumptions?.length > 0 &&
            `${criteria.length || requirements.length ? " · " : ""}默认参数 ${plan.geometry.assumptions.length} 项`}
        </p>
      </div>}
    {plan.requestTrace && <details className="task-plan-details" open={unresolved.length > 0}>
      <summary>需求追踪与核对依据</summary><RequestTrace task={task} />
    </details>}
    {children}
  </section>;
}
