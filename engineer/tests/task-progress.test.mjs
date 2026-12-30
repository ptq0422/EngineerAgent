import assert from "node:assert/strict";
import test from "node:test";
import { motionReport } from "../app/lib/motion-report.mjs";
import { currentTask, deliveredModelFile, messageBatches, drawingOwner, replanningUnit, retryRequest, solidWorksAcceptanceState, solidWorksAssemblyChecks,
  taskStages, taskState, unresolvedRequirements, visibleParallelProgress } from "../app/lib/task-progress.mjs";

const events = (...statuses) => statuses.map(status => ({ status }));
const drawing = (cadId, kind = "create") => ({ kind, status: "completed", result: { cadId } });

test("task previews use only the matching delivered model after completion", () => {
  const files = [
    { kind: "sldasm", name: "A.SLDASM", path: "C:/A.SLDASM" },
    { kind: "sldprt", name: "P.SLDPRT", path: "C:/old/P.SLDPRT" },
    { kind: "sldprt", name: "P.SLDPRT", path: "C:/new/P.SLDPRT" },
  ];
  const part = { id: "p", filename: "P.SLDPRT" };
  const task = { status: "completed", result: {}, parallelProgress: {
    p: { savedPath: "c:\\new\\P.sldprt" }, _assembly: { savedPath: "C:/A.SLDASM" },
  } };
  for (const status of ["executing", "verifying", "interrupted", "failed"]) {
    assert.equal(deliveredModelFile({ ...task, status }, part, files), undefined);
  }
  assert.equal(deliveredModelFile(task, part, files), files[2]);
  assert.equal(deliveredModelFile(task, { id: "_assembly" }, files), files[0]);
  assert.equal(deliveredModelFile(task, { id: "_model" }, files.slice(1)), files[1]);
  assert.equal(deliveredModelFile(task, part, files.slice(0, 2)), undefined);
  delete task.parallelProgress.p;
  assert.equal(deliveredModelFile(task, part, files), undefined);
  assert.equal(deliveredModelFile(task, part, files.slice(0, 2)), files[1]);
});

test("SolidWorks retry submits a versioned request for the chosen target only", () => {
  const task = { id: "old", thread: "chat", kind: "solidworks_mcp", status: "failed",
    revision: 2, attempt: 3, retryGeneration: 1, solidworksRetryTargets: ["rod", "pin"] };
  assert.deepEqual(retryRequest(task, "rod"), { action: "retry", task_id: "old", thread_id: "chat",
    revision: 2, version: 3, retry_generation: 1, retry_unit: "rod" });
  for (const key of ["base", "_model", "_assembly"]) assert.equal(retryRequest(task, key), null);
  for (const patch of [{ outdated: true }, { dependencyPending: true }, { projectSuccessor: "next" },
    { continuation: { status: "planning" } }, { continuation: { taskId: "new" } }, { kind: "create" }]) {
    assert.equal(retryRequest({ ...task, ...patch }, "rod"), null);
  }
});

test("replanning clears only the selected part and dependent assembly, then restores the retry on failure", () => {
  const parallelProgress = { base: { status: "completed" }, rod: { status: "failed", error: "old", done: 3 },
    pin: { status: "failed", error: "outage" }, _assembly: { status: "failed", preview: "old" } };
  const task = { kind: "solidworks_mcp", status: "executing", parallelProgress, solidworksRetryTargets: ["rod"],
    continuation: { status: "planning", retryUnit: "rod" } };
  const live = { ...task, continuation: null, solidworksRetryTargets: ["rod", "pin"],
    parallelProgress: { ...parallelProgress, rod: { status: "failed", retryGeneration: 2 } } };
  assert.equal(retryRequest(live, "rod").retry_generation, 2);
  assert.equal(retryRequest(live, "pin").retry_generation, 0);
  task.status = "failed";
  assert.equal(taskState(task).label, "重新规划中");
  assert.deepEqual(visibleParallelProgress(task), { ...parallelProgress, rod: { status: "planning" }, _assembly: { status: "waiting" } });
  task.continuation.status = "failed";
  assert.equal(replanningUnit(task), null);
  assert.equal(taskState(task).label, "重试规划失败");
  assert.equal(visibleParallelProgress(task).rod.error, "old");
  assert.equal(retryRequest(task, "rod").retry_unit, "rod");
});

test("the original radial task follows a fresh MCP plan and failed stage planning is visible", () => {
  const original = { id: "old", kind: "solidworks", status: "interrupted", thread: "chat", solidworksRetryTargets: ["_model"] };
  assert.equal(retryRequest(original, "_model").version, 0);
  const child = { id: "new", kind: "solidworks_mcp", status: "completed", thread: "chat", continuation: { status: "failed" } };
  original.continuation = { status: "queued", taskId: child.id };
  assert.equal(currentTask("old", new Map([["old", original], ["new", child]])), child);
  assert.equal(taskState(child).label, "续建规划失败");
});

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

test("static assembly status displays acceptance results but preserves delivery errors", () => {
  for (const [status, label] of [["failed", "验收未通过"], ["incomplete", "验收待复核"]]) {
    const task = { kind: "solidworks_mcp", status: "completed", plan: { stageKind: "static" },
      result: { projectAcceptance: { status } } };
    assert.equal(taskState(task).label, label);
    assert.equal(taskState({ ...task, plan: { stageKind: "motion" } }).label, label);
    task.result.saveError = "保存失败";
    assert.equal(taskState(task).label, "保存异常");
  }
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

test("batch navigation retains previous deliveries and replaces only retries of the same batch", () => {
  const batch = (id, current, taskId) => [id, { id, thread: "t", kind: "solidworks_mcp", continuation: { taskId },
    plan: { deliveryId: "d", deliveryProgress: { current, titles: ["base", "frame", "arm"] } } }];
  const byId = new Map([batch("failed", 1, "retry"), batch("retry", 1, "second"), batch("second", 2, "third")]);
  const ids = () => messageBatches("failed", byId).map(task => task.id);
  assert.deepEqual(ids(), ["retry", "second"]);
  byId.set(...batch("third", 3, "failed"));
  assert.deepEqual(ids(), ["retry", "second", "third"]);
  assert.equal(currentTask("failed", byId).id, "third");
  assert.deepEqual(messageBatches("missing", byId), []);
});
