import assert from "node:assert/strict";
import test from "node:test";
import { buildDesignPreview, buildMotionPreview, previewMatrices } from "../app/lib/motion-preview.mjs";
import { motionReport } from "../app/lib/motion-report.mjs";
import { hasNativeMotion, nativeMotionRuns } from "../app/lib/task-progress.mjs";

function transform(x = 0, y = 0, z = 0, degrees = 0) {
  const c = Math.cos(degrees * Math.PI / 180), s = Math.sin(degrees * Math.PI / 180);
  return [c, s, 0, -s, c, 0, 0, 0, 1, x / 1000, y / 1000, z / 1000, 1, 0, 0, 0];
}

function study(driver, axis, positions, sample, extra = {}) {
  const frames = positions.map((target, i) => ({
    index: i + 1, target, reached: true, transforms: { base: transform(), ...sample(target) },
  }));
  const instances = Object.keys(frames[0].transforms).map(name => ({ name, part: name, configuration: "Default" }));
  return { name: driver, driver, axis, reference: "base", kind: "linear", frames, instances,
    snapshot: "v1", total: positions.length, start: positions[0], end: positions.at(-1), ...extra };
}

function near(actual, expected) {
  assert.ok(Math.abs(actual - expected) < 1e-8, actual + " != " + expected);
}

test("native sliders use versioned solver tracks independently of acceptance", () => {
  const run = study("table", "X", [-10, -5, 0], x => ({ table: transform(x), jaw: transform(x / 2) }), { native: true });
  const task = { result: { assemblyReference: { digest: "v1" },
    nativePreview: { snapshot: "v1", runs: [run] } } };
  assert.ok(hasNativeMotion(task));
  const preview = buildMotionPreview([{ initial: 0, stationary: ["jaw"] }], nativeMotionRuns(task));
  near(previewMatrices(preview, { [preview.tracks[0].id]: -7 }).get("jaw").elements[12], -3.5);
  task.result.assemblyReference.digest = "v2";
  assert.equal(hasNativeMotion(task), false);
});

test("combine independent axes, move the rigid group, reset and preserve acceptance data", () => {
  const samples = (x, y) => ({ slide: transform(10 - x, y), tip: transform(15 - x, y) });
  const runs = [study("slide", "X", [-1, 0, 3, 10], x => samples(x, 0), { direction: -1 }),
    study("slide", "Y", [1, 5, 9], y => samples(0, y - 5))];
  const specs = [{ initial: 0, rigid_group: ["tip"] }, { initial: 5, rigid_group: ["tip"] }];
  const task = { plan: { outputTitle: "fixture", parallelBuild: { assembly: { motions: specs } } }, result: {} };
  const before = JSON.stringify(runs);
  const report = motionReport(task, runs);
  const preview = buildMotionPreview(specs, runs);
  const [x, y] = preview.tracks;
  assert.equal(preview.tracks.length, 2);
  const values = { [x.id]: 4.5, [y.id]: 2 };
  const matrices = previewMatrices(preview, values);
  near(matrices.get("slide").elements[12], 5.5);
  near(matrices.get("tip").elements[12], 10.5);
  near(matrices.get("tip").elements[13], -3);
  near(matrices.get("base").elements[13], 0);
  assert.deepEqual(previewMatrices(preview, {}), preview.base);
  near(preview.base.get("slide").elements[12], 10);
  assert.equal(JSON.stringify(runs), before);
  assert.equal(motionReport(task, runs), report);
});

test("a transmission drives its output without a second limit slider or duplicate study", () => {
  const samples = angle => ({ gear: transform(0, 0, 0, angle), rack: transform(0, -angle / 3) });
  const drive = study("gear", "Z", [0, 30, 60], samples, { kind: "rotary", follower: "rack" });
  const limit = study("rack", "Y", [-20, -10, 0], y => ({ ...samples(0), rack: transform(0, y) }));
  const spec = { initial: 0, coupling: "rack_pinion", follower_axis: "Y" };
  const preview = buildMotionPreview([{ initial: 0 }, spec, spec], [limit, drive, drive]);
  assert.equal(preview.tracks.length, 1);
  const frame = previewMatrices(preview, { [preview.tracks[0].id]: 45 });
  near(frame.get("gear").elements[0], Math.SQRT1_2);
  near(frame.get("rack").elements[13], -15);
});

test("an offset rotating follower preserves its radius and axial advance across the angle wrap", () => {
  const run = study("shaft", "Z", [0, 45, 90], degrees => {
    const a = -2 * degrees * Math.PI / 180;
    return { shaft: transform(0, 0, degrees / 10, degrees),
      wheel: transform(25 + 5 * Math.cos(a), 5 * Math.sin(a), 0, 190 - degrees * 2) };
  }, { kind: "rotary", follower: "wheel" });
  const preview = buildMotionPreview([{ initial: 0, coupling: "gear" }], [run]);
  const frame = previewMatrices(preview, { [preview.tracks[0].id]: 22.5 });
  near(frame.get("shaft").elements[14], 2.25);
  near(frame.get("wheel").elements[12], 25 + 5 * Math.SQRT1_2);
  near(frame.get("wheel").elements[13], -5 * Math.SQRT1_2);
  near(frame.get("wheel").elements[0], Math.cos(145 * Math.PI / 180));
});

test("a rotating base carries its sliding child regardless of study order", () => {
  const rotate = study("table", "Z", [0, 45, 90], a => ({
    table: transform(0, 0, 0, a), slide: transform(0, 0, 0, a),
  }), { kind: "rotary" });
  const linear = study("slide", "X", [0, 5, 10], x => ({ table: transform(), slide: transform(x) }),
    { reference: "table" });
  for (const runs of [[rotate, linear], [linear, rotate]]) {
    const preview = buildMotionPreview([{ initial: 0 }, { initial: 0 }], runs);
    const frame = previewMatrices(preview, Object.fromEntries(preview.tracks.map(t => [t.id, t.max])));
    near(frame.get("slide").elements[12], 0);
    near(frame.get("slide").elements[13], 10);
  }
});

test("do not cross a failed or absent frame, mix versions or invent a missing initial pose", () => {
  const run = study("slide", "X", [-1, 0, 1, 2, 3], x => ({ slide: transform(x) }));
  const other = { ...run, axis: "Y", snapshot: "v2" };
  const spec = { initial: 0 };
  run.frames[3].reached = false;
  for (const frames of [run.frames, run.frames.filter(f => f.reached)]) {
    const preview = buildMotionPreview([spec, spec], [{ ...run, frames }, other]);
    assert.equal(preview.tracks.length, 1);
    assert.equal(preview.tracks[0].max, 1);
    assert.equal(preview.tracks[0].partial, true);
  }
  assert.equal(buildMotionPreview([spec], [{ ...run, invalidVersion: true }]), null);
  run.frames[1].reached = false;
  assert.equal(buildMotionPreview([spec], [run]), null);
});

test("design sliders compose nested rigid groups and gear turns without solver frames", () => {
  const mechanism = {
    joints: [{ motion: 1, driver: "table", reference: "bed" }, { motion: 2, driver: "shaft", reference: "mount" }],
    rigid_groups: [{ anchor: "table", members: ["mount"] }, { anchor: "shaft", members: ["arm"] }],
    passive_joints: [{ component: "output", reference: "table" }],
    transmissions: [{ motion: 2, follower: "output" }],
  };
  const motions = [
    { kind: "linear", axis: "Y", start: -20, initial: 2, end: 30, direction: -1 },
    { kind: "rotary", axis: "Z", start: 0, initial: 0, end: 720, pivot_mm: [10, 0, 0], coupling: "gear", follower_direction: 1 },
  ];
  const instances = ["bed", "table", "mount", "shaft", "arm", "output"].map((name, i) =>
    ({ name, part: name, configuration: "Default", transform: transform([0, 0, 0, 10, 20, 50][i]) }));
  const task = { status: "completed", plan: { motionTask: { mechanism }, parallelBuild: { assembly: { motions } } },
    result: { assemblyReference: { digest: "v1" }, modelDelivery: { digest: "v1" }, componentVersions: {},
      assemblyPlacement: { instances, couplings: { "motion-2": {
        type: "gear", components: ["output", "shaft"], numerator: 40, denominator: 20,
      } } } } };
  assert.ok(hasNativeMotion(task));
  const preview = buildDesignPreview(task);
  const moved = previewMatrices(preview, { "motion-1": 5.25, "motion-2": 450 });
  near(moved.get("arm").elements[12], 10);
  near(moved.get("arm").elements[13], 6.75);
  near(moved.get("output").elements[0], Math.cos(225 * Math.PI / 180));
  near(moved.get("output").elements[13], -3.25);
  near(moved.get("bed").elements[13], 0);
  const reset = previewMatrices(preview, {});
  near(reset.get("arm").elements[12], 20);
  near(reset.get("output").elements[0], 1);
  task.result.assemblyPlacement.staticOnly = true;
  assert.equal(hasNativeMotion(task), false);
});
