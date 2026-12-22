import { Dwg_File_Type, LibreDwg } from "/dwg-runtime/dist/libredwg-web.js";
import { resolveDwgLineType, withLineTypeDashes } from "./dwg-line-types.mjs";
import { dwgLineweights, withDwgLineweights } from "./dwg-line-weights.mjs";
import { fitDwgText, modelGeometryViewBox } from "./dwg-text-bounds.mjs";
import { renderDwgSvg } from "./dwg-svg-text.mjs";

function prepareDimensionGraphics(database) {
  const blocks = database.tables.BLOCK_RECORD.entries;
  const dimensions = blocks.flatMap(block => block.entities.filter(entity => entity.type === "DIMENSION"));
  const blockNames = new Set(dimensions.map(entity => entity.name));
  const dimensionHandles = new Set(dimensions.map(entity => entity.handle));
  const arrows = new Set();
  const labels = new Map();
  let padding = 0;

  for (const block of blocks) {
    const dimension = blockNames.has(block.name);
    block.entities = block.entities.map(entity => {
      if (entity.type === "SOLID") {
        // SOLID stores corners 3 and 4 in the opposite order to a polygon.
        const vertices = [entity.corner1, entity.corner2, entity.corner4, entity.corner3];
        if (!vertices.every(point => Number.isFinite(point?.x) && Number.isFinite(point?.y))) return entity;
        arrows.add(entity.handle);
        return { ...entity, type: "LWPOLYLINE", flag: 512, vertices };
      }
      if (dimension && (entity.type === "TEXT" || entity.type === "MTEXT")) {
        labels.set(entity.handle, entity);
        if (Number.isFinite(entity.textHeight)) padding = Math.max(padding, entity.textHeight * 2);
      }
      return entity;
    });
  }
  return { dimensionHandles, arrows, labels, padding };
}

function finishDimensionGraphics(svg, { dimensionHandles, arrows, labels }) {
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
  });
}

function linearHatchGraphics(entity) {
  if (entity.type !== "HATCH" || entity.isVisible === false || entity.solidFill || !/^[a-f\d]+$/i.test(entity.handle || "")) return null;
  const point = value => Number.isFinite(value?.x) && Number.isFinite(value?.y);
  const extrusion = entity.extrusionDirection;
  if (extrusion && (extrusion.x !== 0 || extrusion.y !== 0 || extrusion.z !== 1)) return null;
  const paths = [];
  for (const boundary of entity.boundaryPaths || []) {
    let vertices;
    if (boundary.vertices && boundary.isClosed && !boundary.vertices.some(vertex => vertex.bulge)) {
      vertices = boundary.vertices;
    } else if (boundary.edges?.every(edge => edge.type === 1 && point(edge.start) && point(edge.end))) {
      const edges = boundary.edges;
      if (!edges.every((edge, index) => {
        const next = edges[(index + 1) % edges.length].start;
        return Math.hypot(edge.end.x - next.x, edge.end.y - next.y) < 1e-7;
      })) return null;
      vertices = edges.map(edge => edge.start);
    }
    if (!vertices || vertices.length < 3 || !vertices.every(point)) return null;
    paths.push(`M ${vertices.map(vertex => `${vertex.x} ${vertex.y}`).join(" L ")} Z`);
  }
  const [line] = entity.definitionLines || [];
  if (!paths.length || entity.definitionLines?.length !== 1 || line.dashLengths?.length ||
      !Number.isFinite(line.angle) || !point(line.base) || !point(line.offset)) return null;
  const spacing = Math.abs(-Math.sin(line.angle) * line.offset.x + Math.cos(line.angle) * line.offset.y);
  if (!Number.isFinite(spacing) || spacing < 1e-6) return null;
  const angle = line.angle * 180 / Math.PI;
  const patternId = `dwg-hatch-${entity.handle}`;
  const outline = paths.join(" ");
  const stroke = "var(--dwg-default-stroke, #242c38)";
  const pattern = `<pattern id="${patternId}" patternUnits="userSpaceOnUse" width="${spacing}" height="${spacing}" patternTransform="translate(${line.base.x} ${line.base.y}) rotate(${angle}) translate(0 ${-spacing/2})"><path d="M 0 ${spacing/2} H ${spacing}" fill="none" stroke="${stroke}" stroke-width="0.18" stroke-linecap="square"/></pattern>`;
  return { outline, pattern, group: `<g id="${entity.handle}"><path d="${outline}" fill="url(#${patternId})" fill-rule="evenodd" stroke="none"/></g>` };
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
      "name", "blockName", "rotation", "elevation", "thickness", "extrusionDirection", "flag", "patternName", "measurement"];
    const hatchGraphics = new Map();
    const lineTypes = new Map();
    const resolveLineType = resolveDwgLineType(database);
    const lineTypeEntities = new Set(["LINE", "CIRCLE", "ARC", "ELLIPSE", "LWPOLYLINE", "POLYLINE", "SPLINE"]);
    function recordLineType(entity) {
      if (!entity.handle || !lineTypeEntities.has(entity.type)) return;
      const linetype = resolveLineType(entity);
      lineTypes.set(entity.handle.toUpperCase(), linetype);
      return linetype.name;
    }
    for (const block of database.tables.BLOCK_RECORD.entries) {
      for (const entity of block.entities) recordLineType(entity);
    }
    const layerColors = new Map(database.tables.LAYER.entries.map(layer => [layer.name, layer.colorIndex]));
    const entities = database.entities.map(entity => {
      const hatch = linearHatchGraphics(entity);
      if (hatch) hatchGraphics.set(entity.handle, hatch);
      const result = Object.fromEntries(fields.filter(field => entity[field] !== undefined).map(field =>
        [field, Array.isArray(entity[field]) ? entity[field].slice(0, 200) : entity[field]]));
      result.layerColor = layerColors.get(entity.layer);
      if (hatch) result.hatchOutline = hatch.outline;
      const linetype = recordLineType(entity);
      if (linetype) result.effectiveLineType = linetype;
      return result;
    });
    const dimensionGraphics = prepareDimensionGraphics(database);
    const toSvg = source => renderDwgSvg(source, prepared => reader.dwg_to_svg(prepared));
    // Adapt common CAD screen colors to the light preview canvas.
    let svg = toSvg(database)
      .replace(/\b(stroke|fill)="rgb\(255,\s*255,\s*255\)"/gi, '$1="var(--dwg-default-stroke, #242c38)"')
      .replace(/\b(stroke|fill)="rgb\(0,\s*255,\s*255\)"/gi, '$1="#007e87"')
      // LibreDWG puts the CAD color on the parent group. Remove that inherited stroke
      // from text so enlarged glyphs stay crisp instead of becoming filled blobs.
      .replace(/<text\b([^>]*)>/gi, (match, attributes) => {
        const clean = attributes.replace(/\s(?:stroke|fill)="[^"]*"/gi, "");
        return `<text${clean} stroke="none" fill="currentColor" font-family="Microsoft YaHei, SimHei, sans-serif" font-weight="400">`;
      })
      // Dense library blocks are often exported as solid black geometry. Keep text fills intact,
      // while rendering geometric primitives as readable outlines in the preview.
      .replace(/(<(?:path|polygon|polyline|rect|circle|ellipse)\b[^>]*?)\sfill="(?:rgb\(0,\s*0,\s*0\)|#000(?:000)?|black)"/gi, '$1 fill="none"')
      .replace(/(<(?:path|polygon|polyline|rect|circle|ellipse)\b[^>]*?)\sstyle="([^"]*)"/gi, (match, prefix, style) => {
        const cleaned = style.replace(/(?:^|;)\s*fill\s*:\s*(?:rgb\(0,\s*0,\s*0\)|#000(?:000)?|black)\s*;?/i, "");
        return `${prefix}style="${cleaned}"`;
      });
    const geometryViewBox = modelGeometryViewBox(database, toSvg);
    svg = fitDwgText(finishDimensionGraphics(svg, dimensionGraphics), database.entities, dimensionGraphics.padding, geometryViewBox);
    svg = withLineTypeDashes(svg, lineTypes);
    const weights = dwgLineweights(database);
    svg = withDwgLineweights(svg, weights);
    if (hatchGraphics.size) {
      const hatches = [...hatchGraphics.values()];
      svg = svg.replace("</svg>", `<defs>${hatches.map(hatch => hatch.pattern).join("")}</defs><g transform="matrix(1,0,0,-1,0,0)">${hatches.map(hatch => hatch.group).join("")}</g></svg>`);
    }
    if (highlights.length) {
      const valid = value => Number.isFinite(Number(value));
      const point = value => Array.isArray(value) && value.length >= 2 && value.every(valid);
      const overlay = highlights.map(entity => {
        const handle = String(entity.handle || "");
        const marker = `data-dwg-highlight="${/^[a-f0-9]+$/i.test(handle) ? handle : ''}"`;
        if (point(entity.center) && valid(entity.radius)) return `<circle ${marker} cx="${Number(entity.center[0])}" cy="${Number(entity.center[1])}" r="${Number(entity.radius)}" />`;
        if (point(entity.start) && point(entity.end)) return `<line ${marker} x1="${Number(entity.start[0])}" y1="${Number(entity.start[1])}" x2="${Number(entity.end[0])}" y2="${Number(entity.end[1])}" />`;
        if (entity.bounds?.length === 2 && entity.bounds.every(point)) {
          const [a, b] = entity.bounds;
          return `<rect ${marker} x="${Number(a[0])}" y="${Number(a[1])}" width="${Number(b[0]) - Number(a[0])}" height="${Number(b[1]) - Number(a[1])}" />`;
        }
        return "";
      }).join("");
      svg = svg.replace("</svg>", `<g stroke="#ed6c02" stroke-width="0.65%" fill="none" opacity="0.9" transform="matrix(1,0,0,-1,0,0)">${overlay}</g></svg>`);
    }
    if (!/<(?:path|line|circle|ellipse|polyline|polygon|rect|text|use)\b/i.test(svg)) {
      self.postMessage({ entities, total: database.entities.length, renderNote: "这张图纸可读取部分属性，当前预览器无法绘制其图元。" });
      return;
    }
    // Keep BYBLOCK and layer 0 inheritance local to each <use> instance.
    const inherited = {};
    for (const block of database.tables.BLOCK_RECORD.entries) {
      for (const e of block.entities) {
        if (e.colorIndex === 0) inherited[e.handle] = "block";
        else if (e.layer === "0" && e.colorIndex === 256) inherited[e.handle] = "layer";
      }
    }
    self.postMessage({ svg, entities, inherited, weights, total: database.entities.length });
  } catch {
    self.postMessage({ error: "无法解析 DWG，请检查文件是否损坏，或尝试从 CAD 另存为 DWG。" });
  } finally {
    if (drawing) reader.dwg_free(drawing);
  }
};
