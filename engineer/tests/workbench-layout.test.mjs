import assert from "node:assert/strict";
import test from "node:test";
import { runInNewContext } from "node:vm";
import { defaultLayout, layoutBootstrap, layoutStorageKey, panelLimits } from "../app/lib/workbench-layout.mjs";

// Exercise the exact script emitted in <head>, before React reads the same preferences.
function checkFirstPaint(saved, expected) {
  const properties = {};
  const hidden = {};
  runInNewContext(layoutBootstrap, {
    localStorage: {
      getItem(key) {
        if (key !== layoutStorageKey) return null;
        if (saved instanceof Error) throw saved;
        return typeof saved === "string" ? saved : JSON.stringify(saved);
      },
    },
    document: { documentElement: {
      style: { setProperty(key, value) { properties[key] = value; } },
      toggleAttribute(key, value) { hidden[key] = value; },
    } },
  });
  for (const panel of Object.keys(panelLimits)) {
    assert.equal(properties["--workbench-" + panel + "-width"], expected[panel + "Width"] + "px");
    assert.equal(hidden["data-workbench-hide-" + panel], expected.maximized || !expected[panel]);
  }
}

test("a new workbench shows navigation and chat with files available on demand", () => {
  assert.deepEqual([defaultLayout.nav, defaultLayout.files, defaultLayout.agent], [true, false, true]);
  for (const saved of [null, "{", new Error("storage unavailable")]) checkFirstPaint(saved, defaultLayout);
});

test("saved panels and widths survive reload, including a maximized canvas", () => {
  const saved = { nav: false, files: true, agent: false, navWidth: 170, filesWidth: 310, agentWidth: 490 };
  checkFirstPaint(saved, saved);
  checkFirstPaint({ ...saved, maximized: true }, { ...saved, maximized: true });
});

test("invalid widths are bounded and legacy defaults keep the user's file panel choice", () => {
  checkFirstPaint({ navWidth: 100, filesWidth: 777, agentWidth: 819 },
    { ...defaultLayout, navWidth: panelLimits.nav.min, filesWidth: panelLimits.files.max, agentWidth: panelLimits.agent.max });
  checkFirstPaint({ navWidth: 220, filesWidth: 240, agentWidth: 360, files: true }, { ...defaultLayout, files: true });
});
