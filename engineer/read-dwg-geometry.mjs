import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { Dwg_File_Type, LibreDwg } from "@mlightcad/libredwg-web";
import { resolveDwgLineType } from "./public/dwg-line-types.mjs";

const [filename, ...handles] = process.argv.slice(2);
const requested = new Set(handles.map(handle => handle.toUpperCase()));
const wasm = fileURLToPath(new URL("./node_modules/@mlightcad/libredwg-web/wasm", import.meta.url)).replaceAll("\\", "/");
const reader = await LibreDwg.create(wasm);
const drawing = reader.dwg_read_data(readFileSync(filename), Dwg_File_Type.DWG);
if (!drawing) throw new Error("Cannot read the saved DWG");

try {
  const database = reader.convert(drawing);
  const linetype = resolveDwgLineType(database);
  const geometry = {};
  const point = value => Number.isFinite(value?.x) && Number.isFinite(value?.y);
  const xy = value => [value.x, value.y];
  for (const entity of database.entities) {
    const handle = entity.handle?.toUpperCase();
    if (!requested.has(handle)) continue;
    if (entity.type === "LWPOLYLINE" && (entity.flag & 0x200)
        && entity.vertices.every(vertex => point(vertex) && Number.isFinite(vertex.bulge ?? 0))) {
      geometry[handle] = { vertices: entity.vertices.map(xy), bulges: entity.vertices.map(vertex => vertex.bulge ?? 0) };
    } else if (entity.type === "CIRCLE" && point(entity.center) && Number.isFinite(entity.radius)) {
      geometry[handle] = { center: xy(entity.center), radius: entity.radius };
    } else if (entity.type === "LINE" && point(entity.startPoint) && point(entity.endPoint)) {
      geometry[handle] = { start: xy(entity.startPoint), end: xy(entity.endPoint), layer: entity.layer, linetype: linetype(entity) };
    } else if (entity.type === "DIMENSION" && Number.isFinite(entity.measurement)) {
      geometry[handle] = { measurement: entity.measurement };
    }
  }
  process.stdout.write(JSON.stringify(geometry));
} finally {
  reader.dwg_free(drawing);
}
