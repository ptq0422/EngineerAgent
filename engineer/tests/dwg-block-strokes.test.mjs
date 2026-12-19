import test from "node:test";
import assert from "node:assert/strict";
import { blockStrokePixels, stabilizeBlockStrokes } from "../app/lib/dwg-svg.mjs";

test("screen lineweights stay legible without multiplying by insert scale", () => {
  for (const weight of [undefined, 0, 9, 18, 25]) assert.equal(blockStrokePixels(weight), 1);
  assert.ok(blockStrokePixels(50) > blockStrokePixels(35));
  assert.equal(blockStrokePixels(211), 3);
});

test("reused blocks keep per-insert weights, explicit members and unrelated model lines", () => {
  const group = (dwgHandle, width) => ({
    dataset: { dwgHandle }, width, closest: () => null,
    setAttribute(name, value) { if (name === "stroke-width") this.width = Number(value); },
  });
  const a = group("A", 0.12), b = group("B", 0.27), model = group("C", 0.12);
  const explicit = group("D", 0.4), inherited = group("E");
  const root = {
    querySelectorAll: () => [a, b, model],
    getElementById: () => ({querySelectorAll: selector =>
      selector === "g[data-dwg-handle]" ? [explicit, inherited] : []}),
  };
  stabilizeBlockStrokes(root, new Map([["part", "definition"]]), [
    {type: "INSERT", handle: "A", name: "part"},
    {type: "INSERT", handle: "B", blockName: "part"},
  ], new Map([["A", 25], ["B", 50], ["C", 25], ["D", 35]]));
  assert.deepEqual([a.width, b.width, model.width, explicit.width, inherited.width],
    [1, blockStrokePixels(50), 0.12, blockStrokePixels(35), undefined]);
});

test("insert geometry keeps CAD lineweight through nested, reused and cyclic blocks", () => {
  const changes = [];
  const refs = { outer: ["nested"], nested: ["outer"], dimension: [] };
  const root = {
    querySelectorAll: () => [],
    getElementById(id) {
      return { querySelectorAll(selector) {
        if (selector === "g[data-dwg-handle]") return [];
        if (selector === "use[href]") return refs[id].map(key => ({getAttribute: () => "#" + key}));
        return [{setAttribute: (...args) => changes.push([id, ...args])}];
      }};
    }
  };
  const names = new Map([["symbol", "outer"], ["*D1", "dimension"]]);
  stabilizeBlockStrokes(root, names, [
    {type: "INSERT", name: "symbol", scale: 101.6},
    {type: "INSERT", name: "symbol", scale: 0.01},
    {type: "INSERT", name: "missing"},
    {type: "DIMENSION", name: "*D1"}
  ]);
  assert.deepEqual(changes, ["outer", "nested"].map(id => [id, "vector-effect", "non-scaling-stroke"]));
});
