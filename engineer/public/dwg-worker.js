import { Dwg_File_Type, LibreDwg } from "/dwg-runtime/dist/libredwg-web.js";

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
      "vertices", "numberOfVertices", "position", "insertionPoint", "text", "textHeight",
      "name", "rotation", "elevation", "thickness", "extrusionDirection", "flag"];
    const entities = database.entities.map(entity => Object.fromEntries(
      fields.filter(field => entity[field] !== undefined).map(field =>
        [field, Array.isArray(entity[field]) ? entity[field].slice(0, 200) : entity[field]])));
    // Adapt common CAD screen colors to the light preview canvas.
    let svg = reader.dwg_to_svg(database)
      .replace(/\b(stroke|fill)="rgb\(255,\s*255,\s*255\)"/gi, '$1="#242c38"')
      .replace(/\b(stroke|fill)="rgb\(0,\s*255,\s*255\)"/gi, '$1="#007e87"');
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
