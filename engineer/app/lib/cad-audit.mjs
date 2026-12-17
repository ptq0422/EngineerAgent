// Saved evidence has priority. A historical plan only supplies inspection hints.
export function annotationReview(task) {
  const {plan, result} = task ?? {};
  if (!result || task.kind !== "create") return [];
  const handles = new Map(result.geometryHandles ?? []);
  const keys = [...handles.keys()].filter(Boolean).sort((a,b) => b.length - a.length);
  const rows = [];
  for (const check of result.requirements ?? []) {
    if (check.kind !== "annotation_check" || check.passed === true) continue;
    for (const message of [].concat(check.actual || "标注未能完整核对")) {
      const text = String(message);
      const key = check.target || keys.find(k => text.startsWith(k + " "));
      rows.push({handle:handles.get(key),text, label:check.passed === false ? "冲突" : "待核对"});
    }
  }
  if (result.laneAuditVersion) return rows;
  const historical = [];
  for (const [index, [name, args]] of (plan?.calls ?? []).entries()) {
    if (name !== "dimension_create" || !["aligned","rotated"].includes(args.kind)) continue;
    const [a,b,p] = args.points ?? [];
    if (!a || !b || !p || !args.annotation_scale) continue;
    const axis = Math.abs(a[1]-b[1]) < 1e-7 ? 1 : Math.abs(a[0]-b[0]) < 1e-7 ? 0 : -1;
    if (axis < 0) continue;
    const offset = Math.min(Math.abs(a[axis]-p[axis]),Math.abs(b[axis]-p[axis]));
    const handle = handles.get(plan.callOutputs?.[index]);
    if (handle && offset > 20 * args.annotation_scale && !rows.some(r => r.handle === handle))
      historical.push({offset, handle, label:"历史方案提示", text:"尺寸界线较长，请对照图纸核实。未重新验收。"});
  }
  return rows.concat(historical.sort((a,b) => b.offset - a.offset));
}
