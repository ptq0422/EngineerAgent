// Only join identities from this delivery. A matching numeric value is not evidence.
export function inspectDrawing(task, entity) {
  const {plan,result} = task || {};
  if (!entity?.handle || !plan || !result?.geometryHandles) return null;
  const handles = new Map(result.geometryHandles);
  const outputs = [...handles].filter(([,h]) => h.toUpperCase() === entity.handle.toUpperCase());
  if (outputs.length !== 1) return null;
  const id = outputs[0][0];
  const links = new Set([id]);
  const rules = new Set();
  const kinds = new Map();
  for (const req of plan.requirements || []) {
    const circle = req.kind === "diameter_relation" && req.expected?.circle;
    if (req.target === id || circle === id) {
      if (!req.id) continue;
      rules.add(req.id);
      kinds.set(req.id,req.kind);
      if (circle) links.add(circle);
      if (req.target) links.add(req.target);
    }
  }
  const checks = (result.requirements || []).filter(item => (rules.has(item.id) && kinds.get(item.id) === item.kind) ||
    (item.kind === "component_placement" && item.id === "component:" + id));
  const rows = (plan.drawingParameters || []).filter(row => row.bindings?.some(binding =>
    plan.parameterTargets?.[binding.path]?.some(key => links.has(key) || rules.has(key))));
  const related = [...links].filter(key => key !== id && handles.has(key)).map(key => handles.get(key));
  return {id, checks, rows, related, diameter: result.drawingReadback?.diameters?.[id], unit: result.unit};
}
