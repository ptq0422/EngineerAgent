// LibreDWG can count the insertion X twice for left-aligned model-space TEXT.
export function modelGeometryViewBox(database, toSvg) {
  const records = database.tables.BLOCK_RECORD;
  const model = records.entries.find(block => block.name.toUpperCase() === "*MODEL_SPACE");
  if (!model?.entities.some(entity => entity.type === "TEXT" && !entity.halign && entity.startPoint?.x)) return;
  const shapes = model.entities.filter(entity => !["TEXT", "MTEXT"].includes(entity.type));
  if (!shapes.length) return;
  const entries = records.entries.map(block => block === model ? { ...block, entities: shapes } : block);
  const geometry = { ...database, tables: { ...database.tables, BLOCK_RECORD: { ...records, entries } } };
  const viewBox = toSvg(geometry).match(/viewBox="([^"]+)"/)?.[1];
  if (viewBox && viewBox.trim().split(/\s+/).slice(2).some(value => Number(value) > 0)) return viewBox;
}

// Extend the geometric extent to include text glyphs and dimension padding.
export function fitDwgText(svg, entities, dimensionPadding = 0, geometryViewBox) {
  return svg.replace(/viewBox="([^"]+)"/, (attribute, value) => {
    const [x, y, width, height] = (geometryViewBox || value).trim().split(/\s+/).map(Number);
    if (![x, y, width, height].every(Number.isFinite)) return attribute;
    const left = Math.min(x, x + width), top = Math.min(y, y + height);
    const bounds = [left, top, left + Math.abs(width), top + Math.abs(height)];
    for (const entity of entities) {
      if (!["TEXT", "MTEXT"].includes(entity.type) || entity.isVisible === false) continue;
      const point = entity.insertionPoint || (entity.halign && entity.endPoint) || entity.startPoint;
      const size = entity.textHeight;
      if (![point?.x, point?.y, size].every(Number.isFinite) || size <= 0) continue;
      const lines = String(entity.text ?? "").split(/\\P|\r?\n/);
      const advance = Math.max(...lines.map(line => [...line].reduce((total, char) =>
        total + (/[^\u0000-\u00ffA-Za-z0-9]/.test(char) ? 1.15 : 0.8), 0))) * size;
      const angle = entity.rotation || 0;
      const centered = entity.halign === 1 || [2, 5, 8].includes(entity.attachmentPoint);
      const rightAligned = entity.halign === 2 || [3, 6, 9].includes(entity.attachmentPoint);
      const start = centered ? -advance / 2 : rightAligned ? -advance : 0;
      const baselineOffset = entity.type === "MTEXT" ? lines.length * size * 1.35 : size * 0.35;
      for (const dx of [start - size * 0.15, start + advance + size * 0.15]) {
        for (const dy of [-baselineOffset, size * 1.2]) {
          const px = point.x + dx * Math.cos(angle) - dy * Math.sin(angle);
          const py = -point.y - dx * Math.sin(angle) - dy * Math.cos(angle);
          bounds[0] = Math.min(bounds[0], px);
          bounds[1] = Math.min(bounds[1], py);
          bounds[2] = Math.max(bounds[2], px);
          bounds[3] = Math.max(bounds[3], py);
        }
      }
    }
    const padding = Math.max(dimensionPadding, Math.max(width, height) * 0.005);
    return `viewBox="${bounds[0] - padding} ${bounds[1] - padding} ${bounds[2] - bounds[0] + 2 * padding} ${bounds[3] - bounds[1] + 2 * padding}"`;
  });
}
