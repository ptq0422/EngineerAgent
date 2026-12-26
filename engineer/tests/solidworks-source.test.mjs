import assert from "node:assert/strict";
import test from "node:test";
import { specificationQuote, requirementView } from "../app/lib/solidworks-requirements.mjs";

test("display the original short excerpt alongside the source", () => {
  const row = { id: "P1", target: "Bed", parameter: "孔位", specification: "横向 100 mm",
    source: "M15-K.xlsx · 零件参数", original: "X=100" };
  const { rows } = requirementView([row]);
  assert.equal(specificationQuote(rows[0]), "X=100");
  assert.equal(specificationQuote({quote: "旧记录"}), "旧记录");
});
