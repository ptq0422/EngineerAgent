import assert from "node:assert/strict";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { LibreDwg } from "@mlightcad/libredwg-web";
import { renderDwgSvg } from "../public/dwg-svg-text.mjs";

test("exports CAD labels as SVG text and preserves their original extent", async () => {
  const wasm = fileURLToPath(new URL("../node_modules/@mlightcad/libredwg-web/wasm", import.meta.url)).replaceAll("\\", "/");
  const reader = await LibreDwg.create(wasm);
  const point = { x: 0, y: 0 };
  const text = { type: "TEXT", handle: "1", text: "R < 5 mm & A > B &lt;", textHeight: 5, halign: 0,
    startPoint: point, endPoint: point };
  const mtext = { type: "MTEXT", handle: "2", text: "\\FArial;间距 \\U+003c 5 & 直径\\P保留 > 与 \\U+0026 😀\u0001",
    textHeight: 5, extentsWidth: 25, insertionPoint: point };
  const table = { type: "ACAD_TABLE", handle: "3", rowCount: 1, columnCount: 1, rowHeightArr: [8], columnWidthArr: [15],
    startPoint: point, cells: [{ text: "A & B < C", textHeight: 5, leftBorderVisibility: true }] };
  const block = { name: '孔 & "标注"', entities: [{ ...text, handle: "4" }] };
  const insert = { type: "INSERT", name: block.name, handle: "5", insertionPoint: point, rotation: 0, xScale: 1, yScale: 1 };
  const database = { tables: { LAYER: { entries: [] }, BLOCK_RECORD: { entries: [block,
    { name: "*Model_Space", entities: [text, mtext, table, insert] }] } } };
  const toSvg = source => reader.dwg_to_svg(source);
  const svg = renderDwgSvg(database, toSvg);

  assert.match(svg, />R &lt; 5 mm &amp; A &gt; B &amp;lt;<\/text>/);
  assert.match(svg, />间距 &lt; 5 &amp; 直径<\/text>/);
  assert.match(svg, />保留 &gt; 与 &amp; 😀<\/text>/);
  assert.match(svg, />A &amp; B &lt; C<\/text>/);
  assert.ok(svg.includes('id="孔 &amp; &quot;标注&quot;"'));
  assert.ok(svg.includes('href="#孔 &amp; &quot;标注&quot;"'));
  assert.equal(svg.match(/viewBox="[^"]+"/)[0], toSvg(database).match(/viewBox="[^"]+"/)[0]);
  assert.equal(text.text, "R < 5 mm & A > B &lt;");
});
