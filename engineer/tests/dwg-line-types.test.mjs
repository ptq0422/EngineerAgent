import assert from "node:assert/strict";
import test from "node:test";
import { resolveDwgLineType, withLineTypeDashes } from "../public/dwg-line-types.mjs";

test("uses the saved effective pattern and scales for the line's SVG group", () => {
  const table = (name, lengths) => ({ name, pattern: lengths.map(elementLength => ({ elementLength, elementTypeFlag: 0 })) });
  const resolve = resolveDwgLineType({ header: { LTSCALE: 2 }, tables: {
    LAYER: { entries: [{ name: "Center", lineType: "EA_CENTER" }, { name: "Hidden", lineType: "EA_HIDDEN" }] },
    LTYPE: { entries: [table("EA_CENTER", [3, -0.75, 1, -0.75]), table("EA_HIDDEN", [1.5, -0.75])] },
  } });
  const center = resolve({ layer: "CENTER", lineType: "ByLayer", lineTypeScale: 0.25 });
  const hidden = resolve({ layer: "HIDDEN", lineTypeScale: 0.5 });
  const solid = resolve({ layer: "HIDDEN", lineType: "Continuous" });
  assert.equal(center.name, "EA_CENTER");
  assert.equal(hidden.name, "EA_HIDDEN");
  assert.equal(solid.name, "Continuous");
  const svg = withLineTypeDashes('<g id="AB" stroke="black"><line/></g><g id="AC"><line/></g><g id="AD"><line/></g>',
                              new Map([["AB", center], ["AC", hidden], ["AD", solid]]));
  assert.match(svg, /id="AB" stroke="black" stroke-dasharray="1.5 0.375 0.5 0.375"/);
  assert.match(svg, /id="AC" stroke-dasharray="1.5 0.75"/);
  assert.match(svg, /<g id="AD"><line\/><\/g>/);
});
