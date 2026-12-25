import { Matrix4, Quaternion, Vector3 } from "three";

// SolidWorks stores basis vectors in rows and translations in metres.
export function pose(values) {
  return new Matrix4().set(
    values[0], values[3], values[6], values[9] * 1000,
    values[1], values[4], values[7], values[10] * 1000,
    values[2], values[5], values[8], values[11] * 1000,
    0, 0, 0, 1
  );
}

// Follow the rigid motion between neighbouring samples. Interpolating the
// origins along a chord would pull an eccentric link off its rotation axis.
function interpolate(a, b, t) {
  if (t <= 0) return a;
  if (t >= 1) return b;
  const start = new Vector3().setFromMatrixPosition(a);
  const delta = new Vector3().setFromMatrixPosition(b).sub(start);
  const qa = new Quaternion().setFromRotationMatrix(a).normalize();
  const qb = new Quaternion().setFromRotationMatrix(b).normalize();
  const turn = qb.clone().multiply(qa.clone().invert());
  const axis = new Vector3(turn.x, turn.y, turn.z);
  const sinHalf = axis.length();
  const q = qa.clone().slerp(qb, t);
  if (sinHalf < 1e-7) start.addScaledVector(delta, t);
  else {
    axis.normalize();
    const axial = delta.dot(axis);
    const radial = delta.addScaledVector(axis, -axial);
    const center = new Vector3().crossVectors(axis, radial).multiplyScalar(turn.w / sinHalf)
      .add(radial).multiplyScalar(.5);
    start.addScaledVector(axis, axial * t).add(center)
      .sub(center.clone().applyQuaternion(q.clone().multiply(qa.invert())));
  }
  return new Matrix4().makeRotationFromQuaternion(q).setPosition(start);
}

function samePose(a, b) {
  return Math.hypot(...a.slice(0, 9).map((v, i) => v - b[i])) <= Math.SQRT2 * Math.PI / 180000 &&
    Math.hypot(a[9] - b[9], a[10] - b[10], a[11] - b[11]) <= 1e-6;
}

function sameAssembly(a, b) {
  if (a.snapshot !== b.snapshot || a.instances.length !== b.instances.length) return false;
  const byName = new Map(b.instances.map(i => [i.name, i]));
  return a.instances.every(({ name, part, configuration }) => {
    const other = byName.get(name);
    return other?.part === part && other.configuration === configuration &&
      a.geometry?.[part]?.snapshot === b.geometry?.[part]?.snapshot;
  });
}

function continuousFrames(run, initial) {
  const frames = run.frames;
  const valid = f => f?.reached && run.instances.every(({ name }) => {
    const m = f.transforms?.[name];
    return m?.length === 16 && m.every(Number.isFinite);
  });
  const middle = frames.findIndex(f => Math.abs(f.target - initial) < 1e-8);
  if (!valid(frames[middle])) return null;
  let left = middle, right = middle;
  while (valid(frames[left - 1]) && frames[left - 1].index === frames[left].index - 1) left--;
  while (valid(frames[right + 1]) && frames[right + 1].index === frames[right].index + 1) right++;
  if (left === right) return null;
  return { origin: frames[middle].transforms, frames: frames.slice(left, right + 1) };
}

const key = (name, kind, axis) => JSON.stringify([name, kind, axis]);

// Only build display data here. Never attach preview matrices or positions to
// motionStudies, whose frames are also used for acceptance and report export.
export function buildMotionPreview(studies, runs) {
  const linked = new Set(), candidates = new Map();
  let source, initial;
  for (const [index, run] of runs.entries()) {
    const spec = studies[index];
    if (!spec || run.invalidVersion || !run.instances?.length || !run.driver) continue;
    if (source && !sameAssembly(source, run)) continue;
    if (run.follower && run.follower !== run.reference && !spec.stationary?.includes(spec.follower))
      linked.add(key(run.follower, spec.coupling === "gear" ? "rotary" : "linear", spec.follower_axis || run.axis));
    const segment = continuousFrames(run, spec.initial);
    if (!segment) continue;
    const { origin, frames } = segment;
    if (source && !run.instances.every(i => samePose(initial[i.name], origin[i.name]))) continue;
    source ??= run;
    initial ??= origin;
    const moving = [];
    for (const { name, part } of run.instances) {
      if (name === run.reference || (!run.native && spec.stationary?.includes(part))) continue;
      if (spec.rigid_group?.includes(part)) linked.add(key(name, run.kind, run.axis));
      if (name !== run.driver && !frames.some(f => !samePose(origin[name], f.transforms[name]))) continue;
      // Include passive links moved by native mates, even without a named transmission.
      const inverse = pose(origin[name]).invert();
      moving.push({ name, deltas: frames.map(f => pose(f.transforms[name]).multiply(inverse)) });
    }
    const id = key(run.driver, run.kind, run.axis);
    const min = frames[0].target, max = frames.at(-1).target;
    const previous = candidates.get(id);
    if (previous && previous.max - previous.min >= max - min) continue;
    candidates.set(id, { id, run, moving, min, max, initial: spec.initial,
      targets: frames.map(f => f.target), partial: frames.length < run.total });
  }
  const tracks = [...candidates.values()].filter(track => !linked.has(track.id));
  if (!tracks.length) return null;
  const base = new Map(source.instances.map(({ name }) => [name, pose(initial[name])]));
  const drivers = new Set(tracks.map(t => t.run.driver));
  const moving = new Set(tracks.flatMap(t => t.moving.map(m => m.name)));
  // A joint on a moving base acts in that base's frame. Apply its local
  // displacement before moving the parent, independent of the slider order.
  const order = [], visited = new Set();
  function visit(parent) {
    if (visited.has(parent)) return;
    visited.add(parent);
    for (const child of tracks) {
      if (parent.moving.some(m => m.name === child.run.reference)) visit(child);
    }
    order.push(parent);
  }
  tracks.forEach(visit);
  return { source, base, tracks, drivers, moving, order };
}

export function previewMatrices(preview, values) {
  const matrices = new Map(preview.base);
  for (const track of preview.order) {
    const value = values[track.id] ?? track.initial;
    if (value === track.initial) continue;
    const targets = track.targets;
    const end = Math.min(track.max, Math.max(track.min, value));
    const i = Math.max(1, targets.findIndex(v => v >= end));
    const t = (end - targets[i - 1]) / (targets[i] - targets[i - 1]);
    for (const { name, deltas } of track.moving) {
      const delta = interpolate(deltas[i - 1], deltas[i], t);
      matrices.set(name, new Matrix4().multiplyMatrices(delta, matrices.get(name)));
    }
  }
  return matrices;
}
