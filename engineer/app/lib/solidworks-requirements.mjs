// Only shorten labels at the display boundary. Source identity and quotes still
// distinguish scopes when resolving units, tolerances and occurrence orders.
export function sourceLabel(source) {
  const file = source?.split(/\s+·\s+/)[0].trim();
  if (!file) return "";
  if (/^规范库[\\/]/.test(file)) return "规范库";
  return file.split(/[\\/]/).at(-1);
}

export function rowSources(row) {
  return [...new Set([row.source, row.comparison?.unitSource?.source, row.comparison?.toleranceSource?.source]
    .map(sourceLabel).filter(Boolean))].join("、");
}

export function sourceReference(source) {
  if (!source) return "—";
  const [path, ...sections] = source.split(/\s+·\s+/);
  const file = path.split(/[\\/]/).at(-1);
  return [/^规范库[\\/]/.test(path) ? "规范库 / " + file : file, ...sections].join(" · ");
}

export function specificationQuote(row) {
  return row.original || row.instanceQuotes?.join("\n") || row.quote || "—";
}

function coordinate(row) {
  const { rule, parameter, observation, comparison } = row;
  const axis = row.axis ?? rule?.axis;
  if (!["position", "component_origin"].includes(rule?.op) || !["X", "Y", "Z"].includes(axis)
      || rule.magnitude || row.dimension || /幅值|边界|范围|绝对值/.test(parameter)) return;
  // Older tasks spell out the axis on either side of 坐标.
  const name = parameter.replace(new RegExp("\\s*(?:" + axis + "\\s*坐标|坐标\\s*" + axis + "|\\s+" + axis + ")$"), "").trim();
  if (name === parameter) return;
  const key = JSON.stringify([name, row.target, row.group, row.frame, row.sourceId, row.source, rule.op,
    observation?.subject, observation?.occurrence, observation?.kind, rule.instances, comparison?.unit,
    comparison?.tolerance, comparison?.toleranceUnit, rowSources(row)]);
  return { axis, name, key };
}

function common(values) {
  return values.length && values.every(value => value === values[0]) ? values[0] : "";
}

export function requirementView(parameters) {
  const groups = new Map();
  const entries = parameters.map(row => {
    const point = coordinate(row);
    const entry = { row, point };
    if (point) {
      if (!groups.has(point.key)) groups.set(point.key, []);
      groups.get(point.key).push(entry);
    }
    return entry;
  });
  const rows = [];
  for (const entry of entries) {
    const { point, row } = entry;
    const members = point && groups.get(point.key);
    // Conflicting or ambiguous repeated axes must remain individually visible.
    if (!members || members.length < 2 || new Set(members.map(m => m.point.axis)).size !== members.length) {
      rows.push(row);
      continue;
    }
    if (members[0] !== entry) continue;
    const ordered = [...members].sort((a, b) => a.point.axis.localeCompare(b.point.axis));
    const axes = ordered.map(m => m.point.axis).join("");
    rows.push({ ...row, parameter: [point.name, axes, "坐标"].filter(Boolean).join(" "),
      id: ordered.map(m => m.row.id).join(" / "),
      quote: ordered.map(m => m.point.axis + "　" + specificationQuote(m.row)).join("\n"),
      specification: "(" + ordered.map(m => m.row.specification).join(", ") + ")" });
  }
  const dimensions = parameters.filter(row => row.comparison?.unit !== "count" &&
    (row.comparison?.unit || (row.rule?.op !== "count" && /\d/.test(row.specification))));
  return { rows, target: common(rows.map(row => row.target)), source: common(rows.map(rowSources)),
    unit: common(dimensions.map(row => row.comparison?.unit)) };
}
