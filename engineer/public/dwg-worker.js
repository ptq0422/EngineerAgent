import { Dwg_File_Type, LibreDwg } from "/dwg-runtime/dist/libredwg-web.js";

function prepareDimensionGraphics(database) {
  const blocks = database.tables.BLOCK_RECORD.entries;
  const dimensions = blocks.flatMap(block => block.entities.filter(entity => entity.type === "DIMENSION"));
  const blockNames = new Set(dimensions.map(entity => entity.name));
  const dimensionHandles = new Set(dimensions.map(entity => entity.handle));
  const arrows = new Set();
  const labels = new Map();
  let padding = 0;

  for (const block of blocks) {
    if (!blockNames.has(block.name)) continue;
    block.entities = block.entities.map(entity => {
      if (entity.type === "SOLID") {
        // SOLID stores corners 3 and 4 in the opposite order to a polygon.
        const vertices = [entity.corner1, entity.corner2, entity.corner4, entity.corner3];
        if (!vertices.every(point => Number.isFinite(point?.x) && Number.isFinite(point?.y))) return entity;
        arrows.add(entity.handle);
        return { ...entity, type: "LWPOLYLINE", flag: 512, vertices };
      }
      if (entity.type === "TEXT" || entity.type === "MTEXT") {
        labels.set(entity.handle, entity);
        if (Number.isFinite(entity.textHeight)) padding = Math.max(padding, entity.textHeight * 2);
      }
      return entity;
    });
  }
  return { dimensionHandles, arrows, labels, padding };
}

function finishDimensionGraphics(svg, { dimensionHandles, arrows, labels, padding }) {
  return svg.replace(/<g id="([^"]+)"([^>]*)>/g, (group, handle, attributes) => {
    if (arrows.has(handle)) {
      const color = attributes.match(/\bstroke="([^"]+)"/)?.[1] || "var(--dwg-dimension-color, var(--dwg-default-stroke, #242c38))";
      const shape = attributes.replace(/\s(?:fill|stroke)="[^"]*"/g, "");
      return `<g id="${handle}"${shape} fill="${color}" stroke="none">`;
    }
    if (dimensionHandles.has(handle)) {
      const color = attributes.match(/\bstroke="([^"]+)"/)?.[1];
      return color ? `<g id="${handle}"${attributes} style="--dwg-dimension-color:${color}">` : group;
    }
    const label = labels.get(handle);
    if (!label) return group;
    const point = label.insertionPoint || label.startPoint;
    if (!Number.isFinite(point?.x) || !Number.isFinite(point?.y)) return group;
    const { direction } = label;
    const angle = Number.isFinite(direction?.x) && Number.isFinite(direction?.y) && (direction.x || direction.y)
      ? Math.atan2(direction.y, direction.x) : label.rotation;
    const rotation = Number.isFinite(angle) && angle
      ? ` transform="rotate(${angle * 180 / Math.PI} ${point.x} ${point.y})"` : "";
    const baseline = [4, 5, 6].includes(label.attachmentPoint) ? ' dominant-baseline="central"' : "";
    return `<g id="${handle}"${attributes}${rotation}${baseline}>`;
  }).replace(/viewBox="([^"]+)"/, (viewBox, value) => {
    const [x, y, width, height] = value.split(/\s+/).map(Number);
    if (![x, y, width, height].every(Number.isFinite)) return viewBox;
    const edgePadding = Math.max(width, height) * 0.005;
    const totalPadding = Math.max(padding, edgePadding);
    if (!totalPadding) return viewBox;
    return `viewBox="${x - totalPadding} ${y - totalPadding} ${width + 2 * totalPadding} ${height + 2 * totalPadding}"`;
  });
}

self.onmessage = async ({ data }) => {
  const buffer = data.buffer || data;
  const highlights = data.highlights || [];
  let reader, drawing;
  try {
    reader = await LibreDwg.create("/dwg-runtime/wasm");
    drawing = reader.dwg_read_data(buffer, Dwg_File_Type.DWG);
    if (!drawing) throw new Error("Invalid drawing");
    const database = reader.convert(drawing);
    if (!database.entities.length) {
      self.postMessage({ error: "这个 DWG 没有可预览的模型空间图元。" });
      return;
    }
    const fields = ["type", "handle", "layer", "colorIndex", "colorName", "lineType", "lineweight",
      "center", "radius", "startPoint", "endPoint", "startAngle", "endAngle",
      "vertices", "numberOfVertices", "position", "insertionPoint", "text", "textHeight", "styleName", "fontName", "bigFontName",
      "name", "rotation", "elevation", "thickness", "extrusionDirection", "flag"];
    const entities = database.entities.map(entity => Object.fromEntries(
      fields.filter(field => entity[field] !== undefined).map(field =>
        [field, Array.isArray(entity[field]) ? entity[field].slice(0, 200) : entity[field]])));
    const dimensionGraphics = prepareDimensionGraphics(database);
    // Adapt common CAD screen colors to the light preview canvas.
    let svg = reader.dwg_to_svg(database)
      .replace(/\b(stroke|fill)="rgb\(255,\s*255,\s*255\)"/gi, '$1="var(--dwg-default-stroke, #242c38)"')
      .replace(/\b(stroke|fill)="rgb\(0,\s*255,\s*255\)"/gi, '$1="#007e87"')
      // LibreDWG puts the CAD color on the parent group. Remove that inherited stroke
      // from text so enlarged glyphs stay crisp instead of becoming filled blobs.
      .replace(/<text\b([^>]*)>/gi, (match, attributes) => {
        const clean = attributes.replace(/\s(?:stroke|fill)="[^"]*"/gi, "");
        return `<text${clean} stroke="none" fill="#242c38" font-family="Microsoft YaHei, SimHei, sans-serif" font-weight="400">`;
      })
      // Dense library blocks are often exported as solid black geometry. Keep text fills intact,
      // while rendering geometric primitives as readable outlines in the preview.
      .replace(/(<(?:path|polygon|polyline|rect|circle|ellipse)\b[^>]*?)\sfill="(?:rgb\(0,\s*0,\s*0\)|#000(?:000)?|black)"/gi, '$1 fill="none"')
      .replace(/(<(?:path|polygon|polyline|rect|circle|ellipse)\b[^>]*?)\sstyle="([^"]*)"/gi, (match, prefix, style) => {
        const cleaned = style.replace(/(?:^|;)\s*fill\s*:\s*(?:rgb\(0,\s*0,\s*0\)|#000(?:000)?|black)\s*;?/i, "");
        return `${prefix}style="${cleaned}"`;
      });
    svg = finishDimensionGraphics(svg, dimensionGraphics);
    if (highlights.length) {
      const valid = value => Number.isFinite(Number(value));
      const point = value => Array.isArray(value) && value.length >= 2 && value.every(valid);
      const overlay = highlights.map(entity => {
        if (point(entity.center) && valid(entity.radius)) return `<circle cx="${Number(entity.center[0])}" cy="${Number(entity.center[1])}" r="${Number(entity.radius)}" />`;
        if (point(entity.start) && point(entity.end)) return `<line x1="${Number(entity.start[0])}" y1="${Number(entity.start[1])}" x2="${Number(entity.end[0])}" y2="${Number(entity.end[1])}" />`;
        if (entity.bounds?.length === 2 && entity.bounds.every(point)) {
          const [a, b] = entity.bounds;
          return `<rect x="${Number(a[0])}" y="${Number(a[1])}" width="${Number(b[0]) - Number(a[0])}" height="${Number(b[1]) - Number(a[1])}" />`;
        }
        return "";
      }).join("");
      svg = svg.replace("</svg>", `<g stroke="#ed6c02" stroke-width="0.65%" fill="none" opacity="0.9" transform="matrix(1,0,0,-1,0,0)">${overlay}</g></svg>`);
    }
    if (!/<(?:path|line|circle|ellipse|polyline|polygon|rect|text|use)\b/i.test(svg)) {
      self.postMessage({ entities, total: database.entities.length, renderNote: "这张图纸可读取部分属性，当前预览器无法绘制其图元。" });
      return;
    }
    const viewBox = svg.match(/viewBox="([^"]+)"/)?.[1];
    self.postMessage({ svg, viewBox, entities, total: database.entities.length });
  } catch {
    self.postMessage({ error: "无法解析 DWG，请检查文件是否损坏，或尝试从 CAD 另存为 DWG。" });
  } finally {
    if (drawing) reader.dwg_free(drawing);
  }
};
