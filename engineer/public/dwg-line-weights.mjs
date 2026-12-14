// LibreDWG exposes the DWG bit-packed codes, rather than DXF's signed weights.
const DWG_LINEWEIGHTS = [0, 5, 9, 13, 15, 18, 20, 25, 30, 35, 40, 50, 53, 60, 70, 80,
  90, 100, 106, 120, 140, 158, 200, 211];
const BY_LAYER = 29;
const key = value => String(value ?? "").toUpperCase();

export function dwgLineweights(database) {
  const layers = new Map(database.tables.LAYER.entries.map(layer => [key(layer.name), layer.lineweight]));
  const widths = new Map();
  const record = (entity, inBlock) => {
    let code = entity.lineweight ?? BY_LAYER;
    if (code === BY_LAYER) {
      // Layer 0 in a reused block inherits the insertion's layer. Keep the
      // definition unstyled so different insertions can inherit separately.
      if (inBlock && key(entity.layer) === "0") return;
      code = layers.get(key(entity.layer));
    }
    const width = DWG_LINEWEIGHTS[code];
    if (entity.handle && width !== undefined) widths.set(key(entity.handle), width);
  };
  for (const block of database.tables.BLOCK_RECORD.entries) {
    if (!/^\*(?:model_space|paper_space)/i.test(block.name)) {
      for (const entity of block.entities) record(entity, true);
    }
  }
  for (const entity of database.entities) record(entity, false);
  return widths;
}

export function withDwgLineweights(svg, widths) {
  if (!widths.size) return svg;
  const [, , width, height] = (svg.match(/\bviewBox="([^"]+)"/)?.[1] ?? "").trim().split(/[\s,]+/).map(Number);
  if (!(width > 0 && height > 0)) return svg;
  // Normalize the model-space preview to a reference sheet. Applying widths
  // in model units keeps the saved dash lengths on the same SVG scale.
  const modelUnitsPerMm = Math.max(Math.max(width, height) / 297, Math.min(width, height) / 210);
  return svg.replace(/<g id="([a-f0-9]+)"([^>]*)>/gi, (tag, handle, attributes) => {
    const hundredths = widths.get(key(handle));
    if (hundredths === undefined) return tag;
    const stroke = Math.max(0.09, hundredths / 100) * modelUnitsPerMm;
    const remaining = attributes.replace(/\sstroke-width="[^"]*"/g, "");
    return `<g id="${handle}"${remaining} stroke-width="${stroke}">`;
  });
}
