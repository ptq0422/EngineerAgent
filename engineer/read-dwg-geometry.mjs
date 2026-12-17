import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { Dwg_File_Type, LibreDwg } from "@mlightcad/libredwg-web";
import { resolveDwgLineType } from "./public/dwg-line-types.mjs";
import { templateArea } from "./cad-template-area.mjs";

const [filename, ...handles] = process.argv.slice(2);
const requested = new Set(handles.map(handle => handle.toUpperCase()));
const wasm = fileURLToPath(new URL("./node_modules/@mlightcad/libredwg-web/wasm", import.meta.url)).replaceAll("\\", "/");
const reader = await LibreDwg.create(wasm);
const drawing = reader.dwg_read_data(readFileSync(filename), Dwg_File_Type.DWG);
if (!drawing) throw new Error("Cannot read the saved DWG");

try {
  const database = reader.convert(drawing);
  if (handles[0] === "--sheet") {
    process.stdout.write(JSON.stringify({model_area:templateArea(database.entities), units:database.header?.INSUNITS}));
  } else {
  const linetype = resolveDwgLineType(database);
  const geometry = {};
  const point = value => Number.isFinite(value?.x) && Number.isFinite(value?.y);
  const xy = value => [value.x, value.y];
  const blocks = new Map(database.tables.BLOCK_RECORD.entries.map(block => [block.name, block.entities]));
  for (const entity of database.entities) {
    const handle = entity.handle?.toUpperCase();
    if (!requested.has(handle)) continue;
    if (entity.type === "LWPOLYLINE"
        && entity.vertices.every(vertex => point(vertex) && Number.isFinite(vertex.bulge ?? 0))) {
      geometry[handle] = { vertices: entity.vertices.map(xy), bulges: entity.vertices.map(vertex => vertex.bulge ?? 0),
        closed: Boolean(entity.flag & 0x200), layer: entity.layer };
    } else if (entity.type === "CIRCLE" && point(entity.center) && Number.isFinite(entity.radius)) {
      geometry[handle] = { center: xy(entity.center), radius: entity.radius };
    } else if (entity.type === "TEXT" || entity.type === "MTEXT") {
      geometry[handle] = { text: entity.text, style: entity.styleName };
      if (entity.type === "TEXT" && point(entity.startPoint) && !entity.halign && !entity.valign)
        geometry[handle].text_origin = xy(entity.startPoint);
    } else if (entity.type === "INSERT" && point(entity.insertionPoint)) {
      geometry[handle] = { insertion_point: xy(entity.insertionPoint), layer: entity.layer };
    } else if (entity.type === "HATCH") {
      const loops = (entity.boundaryPaths ?? []).map(boundary => {
        const vertices = boundary.vertices;
        if (boundary.isClosed && vertices?.length && vertices.every(vertex => point(vertex) && !vertex.bulge)) {
          return vertices.map((vertex, index) => [xy(vertex), xy(vertices[(index + 1) % vertices.length])]);
        }
        if (boundary.edges?.length && boundary.edges.every(edge => edge.type === 1 && point(edge.start) && point(edge.end))) {
          return boundary.edges.map(edge => [xy(edge.start), xy(edge.end)]);
        }
        return null;
      });
      geometry[handle] = { loops, pattern: entity.patternName };
    } else if (entity.type === "LINE" && point(entity.startPoint) && point(entity.endPoint)) {
      geometry[handle] = { start: xy(entity.startPoint), end: xy(entity.endPoint), layer: entity.layer, linetype: linetype(entity) };
    } else if (entity.type === "DIMENSION" && Number.isFinite(entity.measurement)) {
      geometry[handle] = { measurement: entity.measurement, text_override: entity.text ?? "" };
      if (entity.subclassMarker === "AcDbDiametricDimension" && point(entity.centerPoint) && point(entity.definitionPoint)) {
        geometry[handle].witnesses = [xy(entity.centerPoint), xy(entity.definitionPoint)];
        geometry[handle].axis = "diametric";
        geometry[handle].plane_z = [entity.centerPoint, entity.definitionPoint]
          .every(p => Math.abs(p.z ?? 0) <= 1e-7) ? 0 : null;
      }
      if (["AcDbAlignedDimension", "AcDbRotatedDimension"].includes(entity.subclassMarker)
          && point(entity.subDefinitionPoint1) && point(entity.subDefinitionPoint2)) {
        geometry[handle].witnesses = [xy(entity.subDefinitionPoint1), xy(entity.subDefinitionPoint2)];
        if (point(entity.definitionPoint)) geometry[handle].dimension_point = xy(entity.definitionPoint);
        geometry[handle].rotation_angle = entity.subclassMarker === "AcDbAlignedDimension" ? 0 : entity.rotationAngle;
        geometry[handle].plane_z = [entity.subDefinitionPoint1, entity.subDefinitionPoint2, entity.definitionPoint]
          .every(p => p && Math.abs(p.z ?? 0) <= 1e-7) ? 0 : null;
        geometry[handle].axis = entity.subclassMarker === "AcDbAlignedDimension" ? "aligned"
          : Math.abs(Math.sin(entity.rotationAngle)) <= 1e-7 ? "x"
          : Math.abs(Math.cos(entity.rotationAngle)) <= 1e-7 ? "y" : null;
      }
      const graphics = blocks.get(entity.name) ?? [];
      const labels = graphics.filter(item => ["TEXT","MTEXT"].includes(item.type));
      geometry[handle].tolerance_free = labels.length > 0 &&
        labels.every(label => !/±|%%p|\\U\+00B1|\\S|[+-]\s*\d/i.test(label.text ?? ""));
      geometry[handle].diameter_prefix = graphics.some(label =>
        label.type === "MTEXT" && /%%c|[Øø⌀]|\\U\+2205/i.test(label.text ?? ""));
      geometry[handle].label_boxes = graphics.flatMap(label => {
        if (label.type !== "MTEXT" || !point(label.insertionPoint) || ![label.extentsWidth, label.extentsHeight].every(value => value > 0)) return [];
        const angle = point(label.direction) ? Math.atan2(label.direction.y, label.direction.x) : (label.rotation || 0);
        const [x, y] = xy(label.insertionPoint);
        const attachment = (label.attachmentPoint || 5) - 1;
        const column = attachment % 3;
        const row = Math.floor(attachment / 3);
        const points = [0, 1].flatMap(i => [0, 1].map(j => {
          const u = label.extentsWidth * (i - column / 2);
          const v = label.extentsHeight * (j - 1 + row / 2);
          return [x + u * Math.cos(angle) - v * Math.sin(angle), y + u * Math.sin(angle) + v * Math.cos(angle)];
        }));
        const axes = [0, 1].map(i => points.map(p => p[i]));
        return [[...axes.map(values => Math.min(...values)), ...axes.map(values => Math.max(...values))]];
      });
      geometry[handle].annotation_lines = graphics.filter(item => item.type === "LINE" && point(item.startPoint) && point(item.endPoint))
        .map(item => [xy(item.startPoint), xy(item.endPoint)]);
    }
  }
  process.stdout.write(JSON.stringify(geometry));
  }
} finally {
  reader.dwg_free(drawing);
}
