"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { STLLoader } from "three/addons/loaders/STLLoader.js";
import Button from "./ui/button";
import { motionReport, driveLabel } from "../lib/motion-report.mjs";
import { buildDesignPreview, buildMotionPreview, pose, previewMatrices } from "../lib/motion-preview.mjs";
import { hasDesignMotion, nativeMotionRuns } from "../lib/task-progress.mjs";

const num = v => Number.isFinite(v) ? String(Number(v.toFixed(4))) : "—";
const label = v => ({ passed: "采样通过", failed: "存在异常", missing: "待复核", checking: "正在采样" })[v];
const distance = f => f.clearance?.distance_mm;
const sizes = f => f.box?.size.map(num).join(" × ") ?? "—";

function localMesh(bytes, box, part) {
  const geometry = new STLLoader().parse(bytes);
  geometry.computeBoundingBox();
  const meshBox = geometry.boundingBox;
  const size = meshBox.getSize(new THREE.Vector3()).toArray();
  // SW can translate STL into the positive octant. Restore the local datum using measured extremes.
  const scale = [1, 1000, 25.4, 10].find(k => size.every((s, i) =>
    Math.abs(k * s - box.size[i]) <= Math.max(.15, .015 * box.size[i])));
  if (!scale) {
    geometry.dispose();
    throw new Error(`${part} 成品网格与实测外包不一致，已暂停三维显示。请查看下方实测数据。`);
  }
  const center = meshBox.getCenter(new THREE.Vector3());
  geometry.scale(scale, scale, scale);
  geometry.translate(...box.min.map((v, i) => v + box.size[i] / 2 - center.getComponent(i) * scale));
  geometry.computeBoundingBox();
  geometry.computeVertexNormals();
  return geometry;
}

function previewBounds(preview, parts) {
  const bounds = new THREE.Box3();
  const add = (name, matrix) => {
    const mesh = parts.get(name);
    if (mesh) bounds.union(mesh.geometry.boundingBox.clone().applyMatrix4(matrix));
  };
  for (const [name, matrix] of preview.base) add(name, matrix);
  for (const track of preview.tracks) {
    for (const { name, deltas, at } of track.moving) {
      const limits = at ? [at(track.min), at(track.max)] : deltas;
      for (const delta of limits) add(name, new THREE.Matrix4().multiplyMatrices(delta, preview.base.get(name)));
    }
  }
  return bounds;
}

function AssemblyScene({ task, run, frame, ghost }) {
  const [requested, setRequested] = useState(false);
  if (!requested && !run.design && !task.result?.nativePreview && !run.planned && task.plan.motionTask?.selectedAssembly &&
      run.instances.some(item => !run.geometry?.[item.part]?.box)) {
    return <Button size="sm" variant="secondary" onClick={() => setRequested(true)}>加载三维回放</Button>;
  }
  return <MotionScene task={task} run={run} frame={frame} ghost={ghost} />;
}

function MotionScene({ task, run, frame, ghost }) {
  const host = useRef(null);
  const api = useRef(null);
  const [error, setError] = useState("");
  const [ready, setReady] = useState(false);
  const [loading, setLoading] = useState("");
  const preferredParts = useRef(new Set(task.cachedMotionParts));
  const frameRef = useRef(frame);
  const ghostRef = useRef(ghost);
  const source = JSON.stringify(run.instances.map(item => ({
    ...item, version: run.geometry?.[item.part]?.snapshot,
    geometry: run.geometry?.[item.part],
  })));
  const planned = Boolean(run.planned);
  const taskId = planned ? task.plan.motionTask.sourceId : task.id, thread = task.thread, driver = run.driver;
  const travel = run.kind === "linear" ? run.end - run.start : 0;
  useEffect(() => {
    frameRef.current = frame;
    ghostRef.current = ghost;
    api.current?.show();
  }, [frame, ghost]);

  useEffect(() => {
    const el = host.current;
    const abort = new AbortController();
    const geometries = new Map(), parts = new Map();
    let renderer, controls, observer, raf, last;
    setReady(false);
    setError("");
    async function build() {
      const instances = JSON.parse(source);
      const groups = new Map();
      for (const item of instances) {
        if (!groups.has(item.part)) groups.set(item.part, []);
        groups.get(item.part).push(item);
      }
      const total = groups.size;
      setLoading("正在加载零件网格 0 / " + total);
      const scene = new THREE.Scene();
      const camera = new THREE.PerspectiveCamera(32, 1, .01, 1e6);
      camera.up.set(0, 0, 1);
      renderer = new THREE.WebGLRenderer({ alpha: true, antialias: true });
      renderer.setPixelRatio(Math.min(2, window.devicePixelRatio));
      el.appendChild(renderer.domElement);
      controls = new OrbitControls(camera, renderer.domElement);
      scene.add(new THREE.HemisphereLight(0xffffff, 0x92a4bc, 2.1));
      const sun = new THREE.DirectionalLight(0xfffaf1, 2.3);
      sun.position.set(3, 6, 5);
      scene.add(sun);
      const render = () => renderer.render(scene, camera);
      const show = () => {
        cancelAnimationFrame(raf);
        const { preview, matrices } = frameRef.current;
        if (preview) {
          for (const [name, mesh] of parts) {
            mesh.matrix.copy(matrices.get(name));
            mesh.matrixWorldNeedsUpdate = true;
            mesh.material.color.setHex(preview.drivers.has(name) ? 0x078a93 :
              preview.moving.has(name) ? 0x30aba0 : 0x899bb2);
            const fade = ghostRef.current && !preview.moving.has(name);
            mesh.material.transparent = fade;
            mesh.material.opacity = fade ? .24 : 1;
            mesh.material.depthWrite = !fade;
          }
          render();
          return;
        }
        const animate = (planned || frameRef.current.reached) && last != null && frameRef.current.index === last + 1 &&
          !window.matchMedia("(prefers-reduced-motion: reduce)").matches;
        last = planned || frameRef.current.reached ? frameRef.current.index : null;
        const transitions = [];
        for (const [name, mesh] of parts) {
          const next = pose(frameRef.current.transforms[name]);
          const from = new THREE.Vector3(), to = new THREE.Vector3(), scale = new THREE.Vector3();
          const qa = new THREE.Quaternion(), qb = new THREE.Quaternion();
          mesh.matrix.decompose(from, qa, scale);
          next.decompose(to, qb, scale);
          const group = frameRef.current.groups?.find(g => g.instance === name);
          const hit = frameRef.current.overlaps?.some(pair => pair.components?.includes(name));
          mesh.material.color.setHex(hit || group?.passed === false ? 0xd25c37 :
            name === driver ? 0x078a93 : group && !group.static ? 0x30aba0 : 0x899bb2);
          const fade = ghostRef.current && name !== driver && !hit && (!group || group.static);
          mesh.material.transparent = fade;
          mesh.material.opacity = fade ? .24 : 1;
          mesh.material.depthWrite = !fade;
          if (name === driver) mesh.material.color.set(frameRef.current.interferences ? 0xd85732 : 0x078a93);
          transitions.push(t => {
            if (t >= 1) mesh.matrix.copy(next);
            else mesh.matrix.compose(mesh.position.lerpVectors(from, to, t),
              mesh.quaternion.slerpQuaternions(qa, qb, t), scale);
            mesh.matrixWorldNeedsUpdate = true;
          });
        }
        // Interpolation is display-only. The measurements and exported report refer solely to solved frames.
        const started = performance.now();
        function draw(now) {
          const t = animate ? Math.min(1, (now - started) / 350) : 1;
          transitions.forEach(apply => apply(t));
          render();
          if (t < 1) raf = requestAnimationFrame(draw);
        }
        draw(started);
      };
      api.current = { show };
      let adjusted = false;
      controls.addEventListener("start", () => { adjusted = true; });
      function fitScene() {
        const preview = frameRef.current.preview;
        const bounds = preview ? previewBounds(preview, parts) : new THREE.Box3().setFromObject(scene);
        const sphere = bounds.getBoundingSphere(new THREE.Sphere());
        const radius = Math.max(1, sphere.radius + (preview ? 0 : travel * .8));
        camera.near = radius / 1000;
        camera.far = radius * 150;
        camera.position.set(1.6, -1, .9).normalize().multiplyScalar(radius * 4.7).add(sphere.center);
        controls.target.copy(sphere.center);
        controls.update();
        if (preview) {
          const aspect = el.clientWidth / el.clientHeight || 1;
          const local = bounds.clone().translate(sphere.center.clone().negate())
            .applyMatrix4(new THREE.Matrix4().makeRotationFromQuaternion(camera.quaternion.clone().invert()));
          const { x, y, z } = local.max;
          const fit = z + 1.16 * Math.max(x / aspect, y) / Math.tan(THREE.MathUtils.degToRad(camera.fov / 2));
          camera.position.sub(sphere.center).setLength(fit).add(sphere.center);
          controls.update();
        }
        camera.updateProjectionMatrix();
        render();
      }
      controls.addEventListener("change", render);
      observer = new ResizeObserver(() => {
        const w = el.clientWidth, h = el.clientHeight;
        if (!w || !h) return;
        camera.aspect = w / h;
        camera.updateProjectionMatrix();
        renderer.setSize(w, h);
        render();
      });
      observer.observe(el);
      const failures = [];
      let completed = 0;
      async function load(group) {
        const { part, version, geometry, configuration } = group[0];
        if (group.some(item => item.configuration !== configuration))
          throw new Error(part + " 包含多个配置，无法共用同一网格。");
        if (!version || !configuration || geometry?.configuration !== configuration)
          throw new Error(part + " 的成品版本、配置或局部坐标尚未核实");
        const query = new URLSearchParams({ file: taskId, thread,
          ...(planned ? { livePart: part, staticVersion: version } : { motionPart: part, v: version }) });
        const response = await fetch("/api/tasks?" + query, { signal: abort.signal });
        if (!response.ok) throw new Error(`${part} 网格不可用，请检查零件文件和配置。`);
        const box = geometry.box || JSON.parse(response.headers.get("X-SW-Box") || "null");
        if (!box?.min || !box?.size) throw new Error(part + " 的局部外包尺寸尚未核实");
        const bytes = await response.arrayBuffer();
        if (abort.signal.aborted) return;
        const local = localMesh(bytes, box, part);
        geometries.set(part, local);
        for (const { name } of group) {
          const mat = new THREE.MeshStandardMaterial({
            color: name === driver ? 0x078a93 : 0x899bb2, metalness: .2, roughness: .5, side: THREE.DoubleSide,
          });
          const mesh = new THREE.Mesh(local, mat);
          mesh.matrixAutoUpdate = false;
          parts.set(name, mesh);
          scene.add(mesh);
        }
        show();
        if (!adjusted) fitScene();
      }
      const queue = [...groups.values()].sort((a, b) => Number(preferredParts.current.has(b[0].part)) - Number(preferredParts.current.has(a[0].part)));
      async function drain() {
        while (!abort.signal.aborted && queue.length) {
          const group = queue.shift();
          try {
            await load(group);
          } catch (err) {
            if (abort.signal.aborted) return;
            failures.push(err.message || group[0].part);
          }
          if (!abort.signal.aborted) setLoading("正在加载零件网格 " + (++completed) + " / " + total);
        }
      }
      await Promise.all(Array.from({ length: Math.min(6, total) }, drain));
      if (abort.signal.aborted) return;
      if (failures.length) setError(failures.length + " 种零件未显示 · " + failures[0]);
      setReady(true);
    }
    build().catch(e => { if (!abort.signal.aborted) setError(e.message || "无法显示三维视图"); });
    return () => {
      cancelAnimationFrame(raf);
      abort.abort();
      observer?.disconnect();
      api.current = null;
      controls?.dispose();
      for (const m of parts.values()) m.material.dispose();
      for (const g of geometries.values()) g.dispose();
      renderer?.dispose();
      renderer?.domElement.remove();
    };
  }, [taskId, thread, source, driver, travel, planned]);
  return <div className={"sw-motion-canvas" + (frame.preview ? " sw-motion-canvas--interactive" : "")}>
    <div ref={host} role="img" aria-label={frame.preview ? "自由预览装配姿态" :
      planned ? "按计划驱动值展示的目标姿态" : "按实测组件变换重建的装配姿态"} />
    {(!ready || error) && <span className="sw-motion-load" role="status">{error || loading || "正在读取运动总装…"}</span>}
  </div>;
}

export function PlannedMotion({ task }) {
  const { initialInstances, preview } = task.plan.motionTask;
  const motions = task.plan.parallelBuild.assembly.motions;
  const [selection, select] = useState(0);
  const study = motions[selection];
  const { frames, driver } = preview.studies[selection];
  const [cursor, seek] = useState(null);
  const [playing, play] = useState(false);
  const [ghost, fade] = useState(true);
  const index = cursor ?? Math.max(0, frames.findIndex(f => Math.abs(f.target - study.initial) < 1e-8));
  const frame = { ...frames[index], transforms: {
    ...Object.fromEntries(initialInstances.map(item => [item.name, item.transform])), ...frames[index].transforms,
  }};
  const unit = study.kind === "linear" ? "mm" : "°";
  const run = { ...study, planned: true, driver, instances: initialInstances, geometry: preview.geometry };
  useEffect(() => {
    if (!playing) return;
    const timer = setInterval(() => seek(i => ((i ?? index) + 1) % frames.length), 470);
    return () => clearInterval(timer);
  }, [playing, frames.length, index]);
  return <section className="sw-motion sw-motion--compact" aria-label="目标运动预览">
    <div className="sw-motion-heading">
      {motions.length > 1 ? <select aria-label="预览工况" value={selection} onChange={e => {
        play(false); seek(null); select(Number(e.target.value));
      }}>{motions.map((m, i) => <option key={i} value={i}>{m.name}</option>)}</select> : <strong>{study.name}</strong>}
      <span>目标预览 · 未经求解</span>
    </div>
    <AssemblyScene key={selection} task={task} run={run} frame={frame} ghost={ghost} />
    <div className="sw-motion-controls">
      <Button size="sm" onClick={() => play(v => !v)}>{playing ? "暂停" : "播放预览"}</Button>
      <input type="range" aria-label="计划姿态" min={0} max={frames.length - 1} value={index}
        onChange={e => { play(false); seek(Number(e.target.value)); }} />
      <span>{num(frame.target)} {unit}</span>
      <label><input type="checkbox" checked={ghost} onChange={e => fade(e.target.checked)} />透视</label>
    </div>
    <small>{driver} · {study.direction < 0 ? "−" : "+"}{study.axis} · 目标原点 ({frame.transforms[driver].slice(9,12).map(v => num(v * 1000)).join("，")}) mm</small>
    <small>按静态初态和计划驱动值演示驱动件与刚性组。未求解从动关系、配合或碰撞，不计入验收。</small>
  </section>;
}

function download(task, runs, raw = false) {
  const data = { title: task.plan.outputTitle, taskId: task.id, plan: task.plan.parallelBuild.assembly.motions,
    scope: "离散姿态实测。长度 mm，角度 deg，原生变换平移分量为 m。", studies: runs,
    preflight: task.result.mechanismPreflight || task.parallelProgress?._assembly?.preflight,
    parameters: task.result.requirementAcceptance, nativeChecks: task.result.modelChecks };
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([raw ? JSON.stringify(data, null, 2) : motionReport(task, runs)],
    { type: raw ? "application/json" : "text/html;charset=utf-8" }));
  link.download = "SolidWorks-运动验收-" + task.id.slice(0, 8) + (raw ? ".json" : ".html");
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

function Study({ run, task, compact }) {
  const [cursor, seek] = useState(null);
  const [playing, play] = useState(false);
  const [ghost, fade] = useState(false);
  const frames = run.frames;
  const end = frames.length - 1;
  const valid = run.invalidVersion ? [] : frames.filter(f => f.reached);
  const positions = run.positions || frames.map(f => f.target);
  const byIndex = new Map(frames.map((f, i) => [f.index, i]));
  const index = Math.min(cursor ?? frames.findLastIndex(f => f.reached), end);
  const frame = !run.invalidVersion && frames[index]?.reached ? frames[index] : null;
  useEffect(() => {
    if (!playing) return;
    const timer = setInterval(() => seek(i => {
      const next = frames.findIndex((f, j) => f.reached && j > (i ?? end));
      return next < 0 ? frames.findIndex(f => f.reached) : next;
    }), 420);
    return () => clearInterval(timer);
  }, [playing, end, frames]);
  function select(i) {
    if (i !== null && !frames[i]?.reached) return;
    play(false); seek(i);
  }
  return <>
    <div className="sw-motion-heading">
      <span>{run.kind === "linear" ? "直线" : "旋转"} · {run.direction < 0 ? "−" : "+"}{run.axis} 轴 · 到位 {valid.length}/{run.total}</span>
      <strong data-state={run.status}>{label(run.status)}</strong>
    </div>
    {run.strategy && <small>{driveLabel(run.strategy)} · 已采样 {frames.length} · 未到位 {frames.length - valid.length} · 测项不符 {run.coverage?.mismatched ?? "—"} · 未采样 {Math.max(0, run.total - frames.length)}
      {run.strategy === "limit" || run.strategy === "dimension" ? " · 配合驱动结果不证明可自由移动" : ""}</small>}
    {run.transmissionPlan && <div className="sw-transmission">
      <strong>{run.driver} → {run.follower} · {run.transmissionPlan.mate}</strong>
      <small>{run.transmissionPlan.inputMode === "temporary_angle" ? "临时角度驱动" : "原生角度驱动"}
        {run.transmissionPlan.passiveLimit ? " · 求解期间暂时释放从动限位，恢复后取证" : ""}
        {" · 仅验证离散姿态，不证明自由运动"}</small>
      {frame?.drive?.angular?.passiveLimit?.restored && <small>限位已恢复 · {frame.drive.angular.passiveLimit.name}
        {" · "}{num(frame.drive.angular.passiveLimit.value)} {run.transmissionPlan.outputUnit}</small>}
      {frame?.transmission && <small>预计{frame.transmission.expectedSigned == null ? "幅值" : ""} {num(frame.transmission.expectedSigned ?? frame.transmission.expectedMagnitude)}
        {" · "}实测 {num(frame.transmission.actual)} {frame.transmission.unit} · {frame.transmission.passed ? "随动一致" : "随动异常"}</small>}
    </div>}
    <div className="sw-pose-track" aria-label="各目标姿态">
      {positions.map((p, i) => {
        const j = byIndex.get(i + 1), f = frames[j];
        const state = !f ? "pending" : !f.reached || f.interferences || f.transmission?.passed === false ||
          f.groups?.some(g => !g.passed) ? "failed" : f.interferences == null || !f.box || f.clearance?.distance_mm == null ? "missing" : "passed";
        const hint = num(p) + " " + run.unit + " · " + ({ pending: "未采样", failed: "异常", missing: "读数不全", passed: "已到位" })[state];
        return <button key={i} type="button" disabled={!f?.reached} title={hint} aria-label={hint} data-state={state}
          aria-current={index === j} onClick={() => select(j)} />;
      })}
    </div>
    {(run.error || run.detail) && <div className="sw-motion-note" data-state={run.status} role="status">{run.error || run.detail}</div>}
    {run.status === "checking" && run.pending && <small role="status">{run.pending}</small>}
    {!frame && !run.pending && <small>{run.status === "checking" ? "正在核实初态与原生配合…" : "暂无实测姿态，无法回放。"}</small>}
    {frame && <>
      <AssemblyScene task={task} run={run} frame={frame} ghost={ghost} />
      <div className="sw-motion-controls">
        <Button size="sm" variant="secondary" disabled={valid.length < 2} onClick={() => play(v => !v)}>{playing ? "暂停" : "回放"}</Button>
        <input aria-label="实测姿态" type="range" min={0} max={valid.length - 1} value={valid.indexOf(frame)} disabled={valid.length < 2}
          onChange={event => select(frames.indexOf(valid[+event.target.value]))} />
        <span>{index + 1} / {end + 1}</span>
        {run.status === "checking" && <Button size="sm" variant="ghost" onClick={() => select(null)}>跟随实测</Button>}
        <label><input type="checkbox" checked={ghost} onChange={e => fade(e.target.checked)} />透视</label>
      </div>
      <dl className="sw-motion-metrics">
        <div><dt>实际 / 目标 · {run.unit}</dt><dd>{num(frame.actual)} / {num(frame.target)}</dd></div>
        <div><dt>最近距离 · mm</dt><dd>{num(distance(frame))}</dd></div>
        {frame.transmission && <div><dt>随动实测 · {frame.transmission.unit}</dt>
          <dd data-state={frame.transmission.passed ? "" : "failed"}>{num(frame.transmission.actual)}</dd></div>}
        <div><dt>干涉 · 处</dt><dd data-state={frame.interferences ? "failed" : ""}>{num(frame.interferences)}</dd></div>
        <div><dt>外包 X × Y × Z · mm</dt><dd>{sizes(frame)}</dd></div>
      </dl>
      {!compact && <>
        <small>最近距离取 {run.clearancePair?.join(" 与 ")}。三维回放在实测姿态间插值，未做连续碰撞判定。</small>
        {frame.groups?.length > 0 && <div className="sw-group-readings">
          {frame.groups.map(g => <span key={g.instance} data-state={g.passed ? "passed" : "failed"}>
            {g.part} · {g.static ? "静止" : "随动"} · 偏差 {num(g.errorMm)} mm / {num(g.rotationErrorDeg)}°
          </span>)}
        </div>}
        {frame.drive?.dimension && <small>尺寸驱动 · {frame.drive.dimension.name} · {num(frame.drive.dimension.value)} {run.unit}</small>}
        {frame.drive?.limit && <small>原生限位驱动 · {frame.drive.limit.name} · 配合读数 {num(frame.drive.limit.value)} {run.unit}</small>}
        {frame.errors?.map((message, i) => <small key={i}>{message}</small>)}
        {frame.clearance?.error && <small>{frame.clearance.error}</small>}
        <details><summary>逐姿态读数与原生约束</summary>
          <p>驱动件 {run.driver} · 基准 {run.reference} · 原生配合 {run.mates?.length ?? 0} 个</p>
          {run.limit && <p>{run.limit.name} · 驱动坐标 {num(run.limit.minimum)} ～ {num(run.limit.maximum)} {run.unit}</p>}
          {run.limit?.native && <p>原生限位 {num(run.limit.native.minimum)} ～ {num(run.limit.native.maximum)} {run.unit} · 初值 {num(run.limit.native.value)} {run.unit}</p>}
          {frame.fixedStates && <p>本姿态　{Object.entries(frame.fixedStates).map(([name, fixed]) =>
            name + (fixed == null ? " 固定状态未读到" : fixed ? " 固定" : " 浮动")).join(" · ")}</p>}
          {frame.transforms && <details><summary>本姿态的实例变换</summary>
            {Object.entries(frame.transforms).map(([name, matrix]) => <p key={name}>
              {name} · 原点 ({matrix.slice(9, 12).map(v => num(v * 1000)).join("，")}) mm<br />
              局部轴 {matrix.slice(0, 9).map(num).join("，")}
            </p>)}
          </details>}
          <div className="confirmation-scroll"><table>
            <thead><tr>{["姿态", "目标", "回读", "外包尺寸 (mm)", "最近距离 (mm)", "干涉数"].map(x => <th key={x}>{x}</th>)}</tr></thead>
            <tbody>{frames.map((f,i) => <tr key={i} aria-current={i === index}>
              <td><button type="button" disabled={!f.reached} onClick={() => select(i)}>#{f.index}</button></td>
              <td>{num(f.target)}</td><td>{num(f.actual)}{!f.reached && (f.driverReached ? " 主动到位，随动异常" : " 未到位")}</td>
              <td>{sizes(f)}</td><td>{num(distance(f))}</td><td>{num(f.interferences)}</td>
            </tr>)}</tbody>
          </table></div>
        </details>
      </>}
    </>}
  </>;
}

function InteractiveMotion({ task, preview }) {
  const [values, setValues] = useState({});
  const design = preview.source.design;
  const [selected, select] = useState(design ? preview.tracks[0].id : "");
  const [playing, play] = useState(false);
  const current = preview.tracks.find(t => t.id === selected);
  const startValue = useRef(0);
  useEffect(() => {
    if (!playing || !current) return;
    const { id, min, max } = current;
    const start = performance.now(), offset = (startValue.current - min) / (max - min);
    let raf;
    function tick(now) {
      const progress = (offset + (now - start) / 4500) % 2;
      setValues(prev => ({ ...prev, [id]: min + (max - min) * (1 - Math.abs(1 - progress)) }));
      raf = requestAnimationFrame(tick);
    }
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [playing, current]);
  const [ghost, fade] = useState(false);
  const frame = useMemo(() => ({ preview, matrices: previewMatrices(preview, values) }), [preview, values]);
  const changed = preview.tracks.some(t => (values[t.id] ?? t.initial) !== t.initial);
  return <>
    <AssemblyScene task={task} run={preview.source} frame={frame} ghost={ghost} />
    <div className="sw-motion-controls sw-motion-toolbar">
      {design ? <>
        <select aria-label="运动工况" value={selected} onChange={event => {
          play(false); setValues({}); select(event.target.value);
        }}>
          {preview.tracks.map(t => <option key={t.id} value={t.id}>{t.run.name}</option>)}
          {preview.tracks.length > 1 && <option value="">多轴联动</option>}
        </select>
        {current && <Button size="sm" variant="secondary" onClick={() => {
          startValue.current = values[current.id] ?? current.initial;
          play(!playing);
        }}>{playing ? "暂停" : "播放"}</Button>}
      </> : <strong>{task.result?.nativePreview ? "原生运动" : "自由预览"} · {preview.tracks.length} 个驱动</strong>}
      <label><input type="checkbox" checked={ghost} onChange={e => fade(e.target.checked)} />静止件透视</label>
      <Button size="sm" disabled={!changed && !playing} onClick={() => { play(false); setValues({}); }}>恢复初态</Button>
    </div>
    <div className="sw-motion-sliders">
      {(current ? [current] : preview.tracks).map(({ id, run, moving, min, max, initial, partial }) => {
        const value = values[id] ?? initial;
        const unit = run.kind === "linear" ? "mm" : "°";
        const axis = (run.direction < 0 ? "−" : "+") + run.axis + (run.kind === "linear" ? " 轴平移" : " 轴旋转");
        const followers = moving.map(m => m.name).filter(name => name !== run.driver);
        return <div key={id} className="sw-motion-slider">
          <div className="sw-motion-heading">
            <strong title={run.driver}>{run.name || run.driver} · {axis}</strong>
            <output>{num(value)} {unit}</output>
          </div>
          <div className="sw-motion-scale">
            <span>{num(min)}</span>
            <input type="range" min={min} max={max} step="any" value={value}
              aria-label={run.driver + " " + axis} aria-valuetext={num(value) + " " + unit}
              onChange={event => {
                play(false);
                const next = event.target.valueAsNumber;
                setValues(current => ({ ...current, [id]: next }));
              }} />
            <span>{num(max)}</span>
          </div>
          {partial && <small>仅显示初态附近可连续求解的区间</small>}
          {followers.length > 0 && <details><summary>随动 {followers.length} 件</summary>
            <small>{followers.join("、")}</small></details>}
        </div>;
      })}
    </div>
    {design ? <small>按运动方案实时计算，仅供预览，未进行 SolidWorks 运动求解验证。</small> :
      <small>单轴轨迹来自 SolidWorks 求解。滑块中间位置采用插值，多轴叠加仅供预览。</small>}
    {preview.warnings?.map((warning, i) => <small key={i} data-state="failed">{warning}</small>)}
  </>;
}

export default function SolidWorksMotion({ task, compact = false }) {
  const live = task.status === "verifying";
  const native = task.result?.nativePreview;
  const runs = useMemo(() => native ? nativeMotionRuns(task) : (live ? task.acceptanceProgress : task.result)?.motionStudies || [],
    [task, native, live]);
  const [selection, select] = useState(null);
  const [mode, setMode] = useState(null);
  const studies = task.plan.parallelBuild?.assembly?.motions;
  const design = hasDesignMotion(task);
  const preview = useMemo(() => design ? buildDesignPreview(task) : buildMotionPreview(studies || [], runs),
    [design, task, studies, runs]);
  const interactive = preview && (mode === null ? compact && !live : mode === "preview");
  const run = runs.find(s => s.id === selection) ||
    runs.findLast(s => !s.invalidVersion && s.frames.some(f => f.reached)) || runs.at(-1);
  if (design) return <section className="sw-motion sw-motion--compact" aria-label="运动方案预览">
    {preview ? <InteractiveMotion key={task.id + preview.source.snapshot} task={task} preview={preview} /> :
      <p>总装实例与运动方案不匹配，无法预览。</p>}
  </section>;
  if (native) return <section className="sw-motion sw-motion--compact" aria-label="原生运动预览">
    {preview ? <InteractiveMotion key={task.id + preview.source.snapshot} task={task} preview={preview} /> :
      <p>{native.error || "未取得可连续拖动的原生运动轨迹。"}</p>}
    {runs.map(r => r.warnings?.length > 0 && <small key={r.id} data-state="failed">
      {r.name} · {r.warnings[0]}
    </small>)}
  </section>;
  if (!run) return null;
  return <section className={"sw-motion" + (compact ? " sw-motion--compact" : "")} aria-label="机构运动验收">
    <div className="sw-motion-heading">
      {preview && <div role="group" aria-label="运动视图" className="sw-motion-modes">
        <Button size="sm" variant={interactive ? "primary" : "ghost"} aria-pressed={interactive}
          onClick={() => setMode("preview")}>自由预览</Button>
        <Button size="sm" variant={interactive ? "ghost" : "primary"} aria-pressed={!interactive}
          onClick={() => setMode("measured")}>实测回放</Button>
      </div>}
      {interactive && live && <small>后台正在采样</small>}
      {interactive && runs.some(r => r.status === "failed") && <small data-state="failed">实测存在异常</small>}
      {!compact && !live && <div className="sw-motion-controls">
        <Button size="sm" variant="ghost" onClick={() => download(task, runs, true)}>原始证据 JSON</Button>
        <Button size="sm" variant="secondary" onClick={() => download(task, runs)}>导出实测报告</Button>
      </div>}
    </div>
    {interactive ? <InteractiveMotion key={task.id + preview.source.snapshot} task={task} preview={preview} /> : <>
      {runs.length > 1 ? <select aria-label="运动工况" value={run.id} onChange={e => select(e.target.value)}>
        {runs.map(r => <option key={r.id} value={r.id}>{r.name}</option>)}
      </select> : <strong>{run.name}</strong>}
      <Study key={run.id} run={run} task={task} compact={compact} />
    </>}
  </section>;
}
