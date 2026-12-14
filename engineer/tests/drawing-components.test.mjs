import assert from "node:assert/strict";
import test from "node:test";
import { drawingComponentGroups, drawingSourceTask } from "../app/lib/drawing-components.mjs";

test("groups actual DWG inserts under their verified task catalog names", () => {
  const componentId = "f".repeat(24);
  const blockName = `ACM_${componentId}`;
  const inserts = [
    { type: "INSERT", name: blockName, handle: "2A", layer: "COMPONENTS" },
    { type: "INSERT", blockName: blockName.toUpperCase(), handle: "2B", layer: "COMPONENTS" },
  ];
  const entities = [...inserts, { type: "CIRCLE", handle: "2C" },
    { type: "INSERT", name: "DOOR-700", handle: "2D" }];
  const resources = [{ component_id: componentId, name: "六角头螺钉 - 10 毫米", library: "components" }];
  const [catalog, external] = drawingComponentGroups(entities, resources);
  assert.equal(catalog.label, resources[0].name);
  assert.equal(catalog.origin, "内置组件");
  assert.equal(catalog.unresolvedId, undefined);
  assert.deepEqual(catalog.instances, inserts);
  assert.equal(external.label, "DOOR-700");
  assert.equal(external.unresolvedId, undefined);
  const [unresolved] = drawingComponentGroups(inserts);
  assert.equal(unresolved.label, blockName);
  assert.equal(unresolved.unresolvedId, componentId);
});

test("uses only the completed task that produced the displayed asset", () => {
  const actual = { status: "completed", result: { cadId: "drawing-a", savedPath: "E:\\Output\\Layout.dwg" } };
  const pending = { status: "awaiting_confirmation", result: { cadId: "drawing-b" } };
  const tasks = [pending, actual];
  assert.equal(drawingSourceTask(tasks, "drawing-a"), actual);
  assert.equal(drawingSourceTask(tasks, "drawing-b", "e:/output/layout.dwg"), actual);
  assert.equal(drawingSourceTask(tasks, "drawing-b"), undefined);
  assert.equal(drawingSourceTask(tasks, "drawing-a", "e:/output/other.dwg"), undefined);
});
