import { readFile, writeFile } from "node:fs/promises";
import createOCCT from "occt-import-js";

const [source, target] = process.argv.slice(2);
const occt = await createOCCT();
const model = occt.ReadStepFile(await readFile(source), {
  linearUnit: "millimeter",
  linearDeflectionType: "bounding_box_ratio",
  linearDeflection: 0.001,
  angularDeflection: 0.5,
});
const triangles = model.success
  ? model.meshes.reduce((total, mesh) => total + mesh.index.array.length / 3, 0)
  : 0;
if (!Number.isInteger(triangles) || triangles <= 0) throw new Error("No STEP surface mesh");
if (84 + triangles * 50 > 50_000_000) process.exit(3);

const output = Buffer.alloc(84 + triangles * 50);
output.writeUInt32LE(triangles, 80);
let offset = 84;
for (const mesh of model.meshes) {
  const positions = mesh.attributes.position.array;
  const indices = mesh.index.array;
  for (let index = 0; index < indices.length; index += 3) {
    const a = 3 * indices[index], b = 3 * indices[index + 1], c = 3 * indices[index + 2];
    const ux = positions[b] - positions[a], uy = positions[b + 1] - positions[a + 1], uz = positions[b + 2] - positions[a + 2];
    const vx = positions[c] - positions[a], vy = positions[c + 1] - positions[a + 1], vz = positions[c + 2] - positions[a + 2];
    const nx = uy * vz - uz * vy, ny = uz * vx - ux * vz, nz = ux * vy - uy * vx;
    const length = Math.hypot(nx, ny, nz) || 1;
    for (const normal of [nx, ny, nz]) {
      output.writeFloatLE(normal / length, offset);
      offset += 4;
    }
    for (let vertex = 0; vertex < 3; vertex += 1) {
      const start = 3 * indices[index + vertex];
      for (let coordinate = 0; coordinate < 3; coordinate += 1) {
        const value = positions[start + coordinate];
        if (!Number.isFinite(value)) throw new Error("Invalid STEP vertex");
        output.writeFloatLE(value, offset);
        offset += 4;
      }
    }
    offset += 2;
  }
}
await writeFile(target, output);
