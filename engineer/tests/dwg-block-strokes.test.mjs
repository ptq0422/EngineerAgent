import test from "node:test";
import assert from "node:assert/strict";
import { stabilizeBlockStrokes } from "../app/lib/dwg-svg.mjs";

test("insert geometry keeps CAD lineweight through nested, reused and cyclic blocks", () => {
  const changes = [];
  const refs = { outer: ["nested"], nested: ["outer"], dimension: [] };
  const root = {
    getElementById(id) {
      return { querySelectorAll(selector) {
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
