import { Dwg_File_Type, LibreDwg } from "/dwg-runtime/dist/libredwg-web.js";

self.onmessage = async ({ data: buffer }) => {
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
      "name", "rotation", "elevation", "thickness", "extrusionDirection"];
    const entities = database.entities.slice(0, 3000).map(entity => Object.fromEntries(
      fields.filter(field => entity[field] !== undefined).map(field =>
        [field, Array.isArray(entity[field]) ? entity[field].slice(0, 200) : entity[field]])));
    // Adapt common CAD screen colors to the light preview canvas.
    const svg = reader.dwg_to_svg(database)
      .replace(/\b(stroke|fill)="rgb\(255,\s*255,\s*255\)"/gi, '$1="#242c38"')
      .replace(/\b(stroke|fill)="rgb\(0,\s*255,\s*255\)"/gi, '$1="#007e87"');
    if (!/<(?:path|line|circle|ellipse|polyline|polygon|rect|text|use)\b/i.test(svg)) {
      self.postMessage({ entities, total: database.entities.length, renderNote: "这张图纸可读取部分属性，当前预览器无法绘制其图元。" });
      return;
    }
    self.postMessage({ svg, entities, total: database.entities.length });
  } catch {
    self.postMessage({ error: "无法解析 DWG，请检查文件是否损坏，或尝试从 CAD 另存为 DWG。" });
  } finally {
    if (drawing) reader.dwg_free(drawing);
  }
};
