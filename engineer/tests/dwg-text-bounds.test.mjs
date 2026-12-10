import assert from "node:assert/strict";
import test from "node:test";
import { fitDwgText, modelGeometryViewBox } from "../public/dwg-text-bounds.mjs";

test("keeps a large title above its baseline in the saved drawing's full preview", () => {
  const svg = '<svg viewBox="200 -1500 3900 1540"></svg>';
  const fitted = fitDwgText(svg, [{ type: "TEXT", startPoint: { x: 1200, y: 1500 }, textHeight: 120, text: "侧视示意" }], 5);
  const [, y, , height] = fitted.match(/viewBox="([^"]+)"/)[1].split(" ").map(Number);
  assert.ok(y < -1620);
  assert.ok(y + height > 40);
});

test("fits a template with a title near the right edge without counting its X twice", () => {
  const frame = { type: "LWPOLYLINE" };
  const title = { type: "TEXT", startPoint: { x: 725, y: -696 }, halign: 0, textHeight: 6, text: "mm" };
  const model = { name: "*Model_Space", entities: [frame, title] };
  const database = { tables: { BLOCK_RECORD: { entries: [model] } } };
  const viewBox = modelGeometryViewBox(database, geometry => {
    assert.deepEqual(geometry.tables.BLOCK_RECORD.entries[0].entities, [frame]);
    return '<svg viewBox="-340 -510 1190 1230"></svg>';
  });
  const svg = fitDwgText('<svg viewBox="-340 -510 1802 1230"></svg>', [title], 0, viewBox);
  const [x, , width] = svg.match(/viewBox="([^"]+)"/)[1].split(" ").map(Number);
  assert.ok(x + width >= 850 && x + width < 860);
  assert.deepEqual(model.entities, [frame, title]);
});
