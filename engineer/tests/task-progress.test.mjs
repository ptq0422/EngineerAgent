import assert from "node:assert/strict";
import test from "node:test";
import { motionReport } from "../app/lib/motion-report.mjs";
import { currentTask, drawingOwner, solidWorksAcceptanceState, solidWorksAssemblyChecks, taskStages, taskState, unresolvedRequirements } from "../app/lib/task-progress.mjs";

const events = (...statuses) => statuses.map(status => ({ status }));
const drawing = (cadId, kind = "create") => ({ kind, status: "completed", result: { cadId } });

test("incomplete event histories still show only the current step as running", () => {
  const cases = {
    awaiting_input: ["pending", "pending", "pending", "pending"],
    awaiting_confirmation: ["done", "pending", "pending", "pending"],
    queued: ["done", "running", "pending", "pending"],
    executing: ["done", "running", "pending", "pending"],
    verifying: ["done", "done", "running", "pending"],
    completed: ["done", "done", "done", "done"],
  };
  for (const [status, expected] of Object.entries(cases)) {
    assert.deepEqual(taskStages({ status }).states, expected, status);
  }
  const inactive = { status: "superseded", events: events("queued", "executing", "failed", "superseded") };
  assert.ok(!taskStages(inactive).states.includes("running"));
  assert.equal(taskState(inactive).tone, "neutral");
});

test("failed and interrupted attempts stop at the last reached step", () => {
  for (const status of ["failed", "interrupted"]) {
    assert.deepEqual(taskStages({ status }).states, ["failed", "pending", "pending", "pending"]);
    assert.deepEqual(taskStages({ status, events: events("executing", status) }).states,
      ["done", "failed", "pending", "pending"]);
    assert.deepEqual(taskStages({ status, events: events("queued", "verifying", status) }).states,
      ["done", "done", "failed", "pending"]);
    assert.equal(taskState({ status }).tone, "danger");
  }
});

test("a retry starts its own stage history and does not reuse verification timestamps", () => {
  const history = events("awaiting_confirmation", "queued", "executing", "verifying", "failed", "queued", "executing");
  const retry = taskStages({ status: "executing", events: history });
  assert.deepEqual(retry.attemptEvents, history.slice(-2));
  assert.deepEqual(retry.states, ["done", "running", "pending", "pending"]);
  assert.deepEqual(taskStages({ status: "failed", events: history }).states,
    ["done", "failed", "pending", "pending"]);
});

test("an original modeling message follows a retry through the final saved model and acceptance", () => {
  const original = { kind: "solidworks_mcp", thread: "thread", id: "original", status: "failed",
    continuation: { status: "queued", taskId: "retry" } };
  const retry = { kind: original.kind, thread: original.thread, id: "retry", status: "executing" };
  const byId = new Map([[original.id, original]]);
  assert.equal(currentTask(original.id, byId), original);
  byId.set(retry.id, retry);
  assert.equal(currentTask(original.id, byId), retry);

  const checked = { kind: original.kind, thread: original.thread, id: "final", status: "completed",
    result: { primaryFile: "model.sldprt", requirementAcceptance: [{ passed: true }] } };
  byId.set(retry.id, { ...retry, status: "completed", continuation: { taskId: checked.id } });
  byId.set(checked.id, checked);
  assert.equal(currentTask(original.id, byId), checked);
  assert.equal(currentTask(retry.id, byId), checked);
  assert.equal(currentTask("unknown", byId), undefined);

  byId.set(checked.id, { ...checked, thread: "other" });
  assert.equal(currentTask(original.id, byId).id, retry.id);
  byId.set(checked.id, { ...checked, continuation: { taskId: original.id } });
  assert.equal(currentTask(original.id, byId).id, checked.id);
});

test("SolidWorks measurements distinguish mismatch, missing evidence and criteria", () => {
  assert.equal(solidWorksAcceptanceState({ status: "criteria", passed: null }), "criteria");
  assert.equal(solidWorksAcceptanceState({ status: "missing", passed: null, actual: 14 }), "missing");
  assert.equal(solidWorksAcceptanceState({ passed: false, detail: "未取得读数" }), "missing");
  assert.equal(solidWorksAcceptanceState({ passed: false, actual: 0 }), "failed");
  assert.equal(solidWorksAcceptanceState({ passed: true, actual: 0 }), "passed");
});

test("parallel acceptance shows final assembly checks without part checks", () => {
  const part = { document: "part.sldprt", step: "最终验收" };
  const assembly = { document: "fixture.SLDASM", step: "最终验收" };
  const references = { step: "总装引用检查" };
  const task = { plan: { parallelBuild: { assembly: { filename: "fixture.sldasm" } } },
    result: { modelChecks: [part, assembly, references] } };
  assert.deepEqual(solidWorksAssemblyChecks(task), [assembly, references]);
  task.plan.parallelBuild.assembly = null;
  assert.deepEqual(solidWorksAssemblyChecks(task), []);
});

test("a generated file with a save error has no successful export step", () => {
  const task = drawing("output");
  task.result.saveError = "自动保存失败";
  assert.deepEqual(taskStages(task).states, ["done", "done", "done", "failed"]);
  assert.equal(taskState(task).label, "保存异常");
  assert.equal(taskState(task).tone, "warning");
});

test("only completed drawings flag failed or unconfirmed acceptance checks", () => {
  const task = drawing("plate", "modify");
  const checks = [{ passed: true }, { passed: false }, { passed: null }, {}];
  task.result.requirements = checks;
  assert.deepEqual(unresolvedRequirements(task), checks.slice(1));
  assert.equal(taskState(task).label, "验收待处理");
  assert.equal(taskState(task).tone, "warning");
  assert.deepEqual(taskStages(task).states, ["done", "done", "done", "done"]);
  assert.deepEqual(unresolvedRequirements({ ...task, status: "verifying" }), []);
  assert.deepEqual(unresolvedRequirements({ ...task, kind: "wps" }), []);
  task.result.requirements = [checks[0]];
  assert.equal(taskState(task).tone, "success");
});

test("an outdated report stays distinct from a current successful report", () => {
  const report = { kind: "wps", status: "completed", reportOutdated: true };
  assert.equal(taskState(report).label, "旧版报告");
  assert.equal(taskState(report).tone, "neutral");
  assert.equal(taskState({ ...report, reportOutdated: false }).tone, "success");
});

test("only the matching completed drawing owns message-level file details", () => {
  const first = drawing("first");
  const second = drawing("second", "modify");
  const failed = { ...second, status: "failed" };
  const document = drawing("second", "wps");
  assert.equal(drawingOwner([failed, document, second], "second"), second);
  assert.equal(drawingOwner([first, second], "second"), second);
  assert.equal(drawingOwner([first, second], "unknown"), undefined);
  assert.equal(drawingOwner([first, second]), undefined);
  assert.equal(drawingOwner([first], "second"), undefined);
  assert.equal(drawingOwner([failed, document], "second"), undefined);
});

test("legacy IDs and verification data can be linked to a single unambiguous drawing", () => {
  const legacy = drawing();
  const current = drawing("plate");
  assert.equal(drawingOwner([legacy], "plate"), legacy);
  assert.equal(drawingOwner([current]), current);
  assert.equal(drawingOwner([legacy, current], "other"), undefined);
  assert.equal(drawingOwner([legacy, drawing()], "plate"), undefined);
});

test("transmission evidence can be exported during preflight and after pose sampling", () => {
  const drive = { method: "temporary_angle", angular: { removed: true, passiveLimit: { restored: true, value: 25 } } };
  const transmission = { actual: 2, unit: "mm", expectedSigned: 2, passed: true };
  const step = { study: "input", target: 45, actual: 45, reached: true, unit: "deg", drive, transmission };
  const task = { id: "demo", plan: {}, parallelProgress: { _assembly: { preflight: { steps: [step] } } } };
  assert.match(motionReport(task, []), /已恢复/);
  const html = motionReport(task, [{
    name: "drive", frames: [{ ...step, index: 1 }], total: 1,
    transmissionPlan: { inputMode: "temporary_angle", passiveLimit: { name: "stop" } },
  }]);
  assert.match(html, /已移除/);
  assert.match(html, /限位恢复后读数/);
  assert.match(html, /<td>25<\/td>/);
});
