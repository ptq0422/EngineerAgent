import test from "node:test";
import assert from "node:assert/strict";
import { cadDelivery } from "../app/components/cad-delivery.mjs";

test("file verification cannot override layout, pending review or missing evidence", () => {
  const layout = { kind: "annotation_check", passed: false, actual: ["碰撞", "遮挡"] };
  const result = { verified: true, requirements: [layout] };
  const task = { status: "completed", kind: "create", plan: {}, result };
  assert.equal(cadDelivery(task, []).layoutIssues.length, 2);
  assert.equal(cadDelivery(task, []).title, "已生成，需修订");
  result.requirements.push({kind: "annotation_check", passed: null, target: "width", actual: "穿过边线"});
  const mixed = cadDelivery(task, [{status: "pending"}]);
  assert.deepEqual(mixed.layoutPending, ["width · 穿过边线"]);
  assert.deepEqual(mixed.layoutIssues, ["碰撞", "遮挡"]);
  result.requirements.pop();
  layout.passed = true;
  assert.equal(cadDelivery(task, [{status: "passed"}]).title, "已生成，需复核");
  result.requestEvidence = { rows: [{status: "已核实"}] };
  assert.equal(cadDelivery(task, [{status: "pending"}]).title, "已生成，需复核");
  assert.equal(cadDelivery(task, [{status: "passed"}]).title, "已记录的检查均通过");
  assert.equal(cadDelivery({...task, kind: "wps"}, []), null);
});
