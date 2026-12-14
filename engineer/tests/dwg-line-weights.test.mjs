import assert from "node:assert/strict";
import test from "node:test";
import { dwgLineweights, withDwgLineweights } from "../public/dwg-line-weights.mjs";

test("uses saved layer weights and keeps reused block geometry inheritable", () => {
  const database = {
    entities: [
      { handle: "A1", layer: "0", lineweight: 29 },
      { handle: "A2", layer: "dim", lineweight: 29 },
      { handle: "A3", layer: "component", lineweight: 29 },
      { handle: "A4", layer: "0", lineweight: 0 },
    ],
    tables: {
      LAYER: { entries: [
        { name: "0", lineweight: 9 },
        { name: "DIM", lineweight: 5 },
        { name: "COMPONENT", lineweight: 7 },
      ] },
      BLOCK_RECORD: { entries: [{ name: "shared", entities: [
        { handle: "B1", layer: "0", lineweight: 29 },
        { handle: "B2", layer: "0", lineweight: 30 },
        { handle: "B3", layer: "0", lineweight: 11 },
      ] }] },
    },
  };
  const widths = dwgLineweights(database);
  assert.deepEqual(Object.fromEntries(widths), { B3: 50, A1: 35, A2: 18, A3: 25, A4: 0 });
  const svg = '<svg viewBox="0 0 594 420"><g id="A3" stroke-width="1"><use href="#shared"/></g>' +
    '<g id="B1"><line/></g><g id="B3" stroke-dasharray="3 1"><path/></g></svg>';
  assert.match(withDwgLineweights(svg, widths), /id="A3" stroke-width="0\.5"/);
  assert.match(withDwgLineweights(svg, widths), /<g id="B1"><line\/>/);
  assert.match(withDwgLineweights(svg, widths), /id="B3" stroke-dasharray="3 1" stroke-width="1"/);
  assert.equal(withDwgLineweights(svg, new Map()), svg);
});
