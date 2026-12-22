"use client";

import { useEffect, useRef, useState } from "react";
import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { STLLoader } from "three/addons/loaders/STLLoader.js";
import Button from "./ui/button";
import { motionReport, driveLabel } from "../lib/motion-report.mjs";

const num = v => Number.isFinite(v) ? String(Number(v.toFixed(4))) : "—";
const label = v => ({ passed: "采样通过", failed: "存在异常", missing: "待复核", checking: "正在采样" })[v];
const distance = f => f.clearance?.distance_mm;
const sizes = f => f.box?.size.map(num).join(" × ") ?? "—";

function pose(values) {
  // SW axes are rows. three.js multiplies column vectors, with mesh positions in mm.
  return new THREE.Matrix4().set(
    values[0], values[3], values[6], values[9] * 1000,
    values[1], values[4], values[7], values[10] * 1000,
    values[2], values[5], values[8], values[11] * 1000,
    0, 0, 0, 1
  );
}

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
  geometry.computeVertexNormals();
  return geometry;
}

function AssemblyScene({ task, run, frame, ghost }) {
  const host = useRef(null);
  const api = useRef(null);
  const [error, setError] = useState("");
  const [ready, setReady] = useState(false);
  const frameRef = useRef(frame);
  const ghostRef = useRef(ghost);
  const source = JSON.stringify(run.instances.map(item => ({
    ...item, version: run.geometry?.[item.part]?.snapshot,
    geometry: run.geometry?.[item.part],
  })));
  const taskId = task.id, thread = task.thread, driver = run.driver;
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
      for (const { part, geometry, configuration, version } of instances) {
        if (!version || !configuration || !geometry?.box || geometry.configuration !== configuration)
          throw new Error(part + " 的成品版本、配置或局部坐标尚未核实");
        if (geometries.has(part)) continue;
        const query = new URLSearchParams({ file: taskId, thread, motionPart: part, v: version || "" });
        const response = await fetch("/api/tasks?" + query, { signal: abort.signal });
        if (!response.ok) throw new Error(`${part} 成品网格不可用，实测数据仍可查看。`);
        const bytes = await response.arrayBuffer();
        if (abort.signal.aborted) return;
        geometries.set(part, localMesh(bytes, geometry.box, part));
      }
      if (abort.signal.aborted) return;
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
      for (const { name, part } of instances) {
        const mat = new THREE.MeshStandardMaterial({
          color: name === driver ? 0x078a93 : 0x899bb2, metalness: .2, roughness: .5, side: THREE.DoubleSide,
        });
        const mesh = new THREE.Mesh(geometries.get(part), mat);
        mesh.matrixAutoUpdate = false;
        parts.set(name, mesh);
        scene.add(mesh);
      }
      const render = () => renderer.render(scene, camera);
      const show = () => {
        cancelAnimationFrame(raf);
        const animate = frameRef.current.reached && last != null && frameRef.current.index === last + 1 &&
          !window.matchMedia("(prefers-reduced-motion: reduce)").matches;
        last = frameRef.current.reached ? frameRef.current.index : null;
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
      show();
      const sphere = new THREE.Box3().setFromObject(scene).getBoundingSphere(new THREE.Sphere());
      const radius = Math.max(1, sphere.radius + travel * .8);
      camera.near = radius / 1000;
      camera.far = radius * 150;
      camera.position.set(1.6, -1, .9).normalize().multiplyScalar(radius * 4.7).add(sphere.center);
      controls.target.copy(sphere.center);
      controls.update();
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
  }, [taskId, thread, source, driver, travel]);
  return <div className="sw-motion-canvas">
    <div ref={host} role="img" aria-label="按实测组件变换重建的装配姿态" />
    {!ready && <span>{error || "正在读取已验收版本的成品网格…"}</span>}
  </div>;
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
  const valid = frames.filter(f => f.reached);
  const positions = run.positions || frames.map(f => f.target);
  const byIndex = new Map(frames.map((f, i) => [f.index, i]));
  const index = Math.min(cursor ?? frames.findLastIndex(f => f.reached), end);
  const frame = frames[index];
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
          {run.limit && <p>{run.limit.name} · {num(run.limit.minimum)} ～ {num(run.limit.maximum)} {run.unit}</p>}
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

export default function SolidWorksMotion({ task, compact = false }) {
  const live = task.status === "verifying";
  const runs = (live ? task.acceptanceProgress : task.result)?.motionStudies || [];
  const [selection, select] = useState(null);
  const run = runs.find(s => s.id === selection) || runs.at(-1);
  if (!run) return null;
  return <section className={"sw-motion" + (compact ? " sw-motion--compact" : "")} aria-label="机构运动验收">
    <div className="sw-motion-heading">
      {runs.length > 1 ? <select aria-label="运动工况" value={run.id} onChange={e => select(e.target.value)}>
        {runs.map(r => <option key={r.id} value={r.id}>{r.name}</option>)}
      </select> : <strong>{run.name}</strong>}
      {!compact && !live && <div className="sw-motion-controls">
        <Button size="sm" variant="ghost" onClick={() => download(task, runs, true)}>原始证据 JSON</Button>
        <Button size="sm" variant="secondary" onClick={() => download(task, runs)}>导出实测报告</Button>
      </div>}
    </div>
    <Study key={run.id} run={run} task={task} compact={compact} />
  </section>;
}
