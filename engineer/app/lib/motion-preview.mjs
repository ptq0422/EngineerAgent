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
  return assemblePreview(source, base, tracks);
}

function assemblePreview(source, base, tracks) {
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
    if (track.design) {
      const applied = new Map();
      for (const { name, at } of track.moving) {
        if (!applied.has(at)) applied.set(at, at(end));
        matrices.set(name, new Matrix4().multiplyMatrices(applied.get(at), matrices.get(name)));
      }
      continue;
    }
    const i = Math.max(1, targets.findIndex(v => v >= end));
    const t = (end - targets[i - 1]) / (targets[i] - targets[i - 1]);
    for (const { name, deltas } of track.moving) {
      const delta = interpolate(deltas[i - 1], deltas[i], t);
      matrices.set(name, new Matrix4().multiplyMatrices(delta, matrices.get(name)));
    }
  }
  return matrices;
}

function displacement(axis, pivot, scale, initial, lead = 0) {
  const unit = new Vector3().setComponent("XYZ".indexOf(axis), 1);
  if (!pivot) return value => new Matrix4().makeTranslation(...unit.clone().multiplyScalar((value - initial) * scale).toArray());
  const center = new Vector3(...pivot);
  return value => {
    const degrees = (value - initial) * scale;
    const rotation = new Matrix4().makeRotationAxis(unit, degrees * Math.PI / 180);
    return rotation.setPosition(center.clone().sub(center.clone().applyMatrix4(rotation))
      .addScaledVector(unit, degrees * lead / 360));
  };
}

// Stored assembly transforms are the zero pose. Only the browser moves the meshes.
export function buildDesignPreview(task) {
  const { assemblyPlacement: placement, componentVersions, assemblyReference } = task.result;
  const mechanism = task.plan.motionTask.mechanism;
  const studies = task.plan.parallelBuild.assembly.motions;
  const base = new Map(), geometry = {}, children = new Map(), tracks = [], warnings = [];
  const fixed = new Set(mechanism.fixed_group);
  const instances = placement.instances.map(({ name, part, configuration, transform }) => {
    base.set(name, pose(transform));
    geometry[part] = { snapshot: componentVersions[part], configuration };
    return { name, part, configuration };
  });
  function attach(parent, child) {
    if (!children.has(parent)) children.set(parent, new Set());
    children.get(parent).add(child);
  }
  for (const { anchor, members } of mechanism.rigid_groups || []) {
    for (const name of members) { attach(anchor, name); attach(name, anchor); }
  }
  for (const mate of task.plan.motionTask.staticMates || []) {
    if (mate.type !== "lock" || mate.suppressed || mate.components?.length !== 2) continue;
    const [a, b] = mate.components;
    attach(a, b); attach(b, a);
  }
  for (const joint of mechanism.joints) attach(joint.reference, joint.driver);
  for (const joint of mechanism.passive_joints || []) attach(joint.reference, joint.component);

  for (const { motion, driver, reference } of mechanism.joints) {
    const spec = studies[motion - 1], id = "motion-" + motion;
    if (!spec || !base.has(driver) || !base.has(reference)) continue;
    const { axis, initial, direction = 1, coupling } = spec;
    const follower = mechanism.transmissions?.find(t => t.motion === motion)?.follower;
    const mate = placement.couplings?.[id];
    const transforms = new Map();
    function move(name, at) {
      if (!base.has(name) || fixed.has(name) || name === reference || transforms.has(name)) return;
      transforms.set(name, at);
      for (const child of children.get(name) || []) move(child, at);
    }
    let lead = 0;
    if (coupling) {
      const gear = coupling === "gear";
      const ratio = mate?.components?.[0] === driver ? mate?.numerator / mate?.denominator : mate?.denominator / mate?.numerator;
      const gain = gear ? ratio : mate?.travel_per_rev_mm / 360;
      const stationary = follower === reference || spec.stationary?.includes(spec.follower);
      if (!(Number.isFinite(gain) && gain > 0 && base.has(follower) && mate.type === coupling &&
          mate.components?.includes(driver) && mate.components.includes(follower))) {
        warnings.push(spec.name + " 缺少有效的传动参数，仅演示主动件运动。");
      } else if (coupling === "screw" && stationary) {
        lead = mate.travel_per_rev_mm * (mate.reverse ? -1 : 1);
      } else {
        const sign = spec.follower_direction ?? (gear ? (mate.reverse ? 1 : -1) : (mate.reverse ? -1 : 1)) * direction;
        const center = gear ? new Vector3().setFromMatrixPosition(base.get(follower)).toArray() : null;
        move(follower, displacement(spec.follower_axis || axis, center, gain * sign, initial));
      }
    }
    move(driver, displacement(axis, spec.kind === "rotary" ? spec.pivot_mm : null, direction, initial, lead));
    if (!transforms.has(driver)) continue;
    tracks.push({ id, design: true, run: { ...spec, driver, reference }, initial, min: spec.start, max: spec.end,
      moving: Array.from(transforms, ([name, at]) => ({ name, at })) });
  }
  if (!tracks.length) return null;
  const source = { ...tracks[0].run, design: true, snapshot: assemblyReference.digest, instances, geometry };
  return { ...assemblePreview(source, base, tracks), warnings };
}
