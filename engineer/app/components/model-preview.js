"use client";

import { useEffect, useRef, useState } from "react";
import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { STLLoader } from "three/addons/loaders/STLLoader.js";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";
import { bindPicking, nativeGeometry } from "../live/picking";

const clean = value => String(value ?? "").toLowerCase()
  .replace(/\.(sldprt|sldasm)$/i, "").replace(/@.*$/, "").trim();
const withoutInstance = value => value.replace(/[-_ ]\d+$/, "");
const LOADING_MODEL = "正在加载三维模型…";

// SolidWorks 的 glTF 节点名与零部件实例名不一定逐字相同：先按全名匹配，
// 再按去掉实例序号的基名匹配，且只在基名唯一时才认定，避免 bracket-1/-2 混淆。
function componentIndex(instances) {
  const exact = new Map(), unique = new Map();
  for (const item of instances || []) {
    const key = clean(item.name), base = withoutInstance(key);
    exact.set(key, item);
    unique.set(base, unique.has(base) ? null : item);
  }
  return mesh => {
    const chain = [];
    for (let node = mesh; node; node = node.parent) {
      const name = node.userData?.name || node.name;
      if (!name) continue;
      const item = exact.get(clean(name));
      if (item) return item;
      chain.push(name);
    }
    for (const name of chain) {
      const item = unique.get(withoutInstance(clean(name)));
      if (item) return item;
    }
    return { name: chain[0] || "" };
  };
}

export default function ModelPreview({ url, format = "sample", partName, selected, onSelect, rememberView = false, onStatusChange, live = false }) {
  const assetUrl = live ? null : url;
  const updateMesh = useRef(null);
  const host = useRef(null);
  const highlight = useRef(null);
  const select = useRef(onSelect);
  const current = useRef(selected);
  const savedView = useRef(null);
  const [status, setStatus] = useState(LOADING_MODEL);
  const [pickable, setPickable] = useState(false);
  select.current = onSelect;
  current.current = selected;

  useEffect(() => { highlight.current?.(selected); }, [selected]);
  useEffect(() => { onStatusChange?.(status === LOADING_MODEL ? null : status); }, [onStatusChange, status]);

  useEffect(() => {
    const container = host.current;
    setStatus(LOADING_MODEL);
    setPickable(false);
    highlight.current = null;
    let renderer;
    try { renderer = new THREE.WebGLRenderer({ antialias: true, alpha: live }); }
    catch { setStatus("当前浏览器无法启用 WebGL。"); return; }

    const controller = new AbortController();
    const scene = new THREE.Scene();
    scene.background = live ? null : new THREE.Color("#edf0f6");
    scene.add(new THREE.HemisphereLight(0xffffff, 0x8d98b0, 2.2));
    const light = new THREE.DirectionalLight(0xffffff, 3);
    light.position.set(3, 6, 4);
    const grid = new THREE.GridHelper(12, 24, live ? 0xbcc8d9 : 0xa9b3cb, 0xd5dbea);
    if (live) {
      grid.material.transparent = true;
      grid.material.opacity = 0.48;
      scene.fog = new THREE.Fog(0xeff2f7, 9, 17);
    }
    scene.add(light, grid);
    const camera = new THREE.PerspectiveCamera(40, 1, 0.1, 100);
    camera.position.set(5, 4, 6);
    const controls = new OrbitControls(camera, renderer.domElement);
    controls.target.y = 0.55;
    const view = rememberView ? savedView.current : null;
    if (view) {
      camera.position.copy(view.position);
      controls.target.copy(view.target);
    }
    controls.minDistance = 2.5;
    controls.maxDistance = 18;
    const draw = () => renderer.render(scene, camera);
    controls.addEventListener("change", draw);
    controls.update();
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    renderer.domElement.setAttribute("aria-label", "三维模型，拖动旋转，滚轮缩放");
    container.appendChild(renderer.domElement);
    const resize = new ResizeObserver(() => {
      const { clientWidth: width, clientHeight: height } = container;
      if (!width || !height) return;
      camera.aspect = width / height;
      if (live) {
        camera.zoom = Math.min(1, camera.aspect * 0.81);
        // Leave room below the model for the floating command field.
        camera.setViewOffset(width, height, 0, Math.min(42, height * 0.06), width, height);
      }
      camera.updateProjectionMatrix();
      renderer.setSize(width, height);
      draw();
    });
    resize.observe(container);

    let liveFrame = null;
    if (live) {
      setStatus("");
      updateMesh.current = (source, signal) => {
        const swap = frame => {
          if (liveFrame) { scene.remove(liveFrame); dispose(liveFrame); }
          liveFrame = frame;
          if (frame) scene.add(frame);
          draw();
          setStatus("");
        };
        if (!source) return swap(null);
        fetch(source, { signal }).then(async response => {
          if (!response.ok) throw new Error();
          return [await response.arrayBuffer(), response.headers.get("Content-Type")?.includes("octet-stream")];
        }).then(([bytes, native]) => {
          if (signal.aborted) return;
          const geometry = native ? nativeGeometry(bytes) : new STLLoader().parse(bytes);
          geometry.center();
          geometry.computeBoundingBox();
          const size = geometry.boundingBox.getSize(new THREE.Vector3());
          const scale = Math.min(4.6 / Math.max(size.x, size.y), 3.5 / size.z, 5.9 / size.length());
          if (!Number.isFinite(scale)) { geometry.dispose(); throw new Error(); }
          const frame = new THREE.Mesh(geometry, new THREE.MeshStandardMaterial({
            color: 0x7994be, metalness: 0.16, roughness: 0.49, fog: false, side: THREE.DoubleSide,
          }));
          frame.rotation.x = -Math.PI / 2;
          frame.scale.setScalar(scale);
          frame.position.y = size.z * scale / 2 + 0.02;
          frame.add(new THREE.LineSegments(new THREE.EdgesGeometry(geometry, 24),
            new THREE.LineBasicMaterial({ color: 0x354c6a, transparent: true, opacity: 0.6, fog: false })));
          if (!liveFrame) { controls.target.y = frame.position.y; controls.update(); }
          swap(frame);
          highlight.current = native ? bindPicking(renderer.domElement, camera, frame, source,
            draw, (value, append) => select.current?.(value, append), signal) : null;
          highlight.current?.(current.current);
        }).catch(() => { if (!signal.aborted) setStatus("无法加载三维预览"); });
      };
    }
    const asset = live ? null : fetch(assetUrl, { signal: controller.signal }).then(response => {
      if (!response.ok) throw new Error("文件无法读取");
      return format === "sample" ? response.json() : response.arrayBuffer();
    });

    if (format !== "sample") asset?.then(async bytes => {
      let model;
      if (format === "stl") {
        const geometry = new STLLoader().parse(bytes);
        const material = new THREE.MeshStandardMaterial({ color: "#677db8", roughness: 0.55 });
        model = new THREE.Mesh(geometry, material);
        model.rotation.x = -Math.PI / 2;
        model.updateMatrixWorld();
      } else {
        const manager = new THREE.LoadingManager();
        manager.setURLModifier(resource => /^(?:blob:|data:)/i.test(resource) ? resource : "data:application/octet-stream,");
        ({ scene: model } = await new GLTFLoader(manager).parseAsync(bytes, ""));
      }
      if (controller.signal.aborted) { dispose(model); return; }
      const bounds = new THREE.Box3().setFromObject(model);
      const center = bounds.getCenter(new THREE.Vector3());
      const size = bounds.getSize(new THREE.Vector3());
      const longest = Math.max(size.x, size.y, size.z);
      if (!Number.isFinite(longest) || longest <= 0) { dispose(model); throw new Error("模型没有可显示的几何体"); }
      const scale = 3.4 / longest;
      const frame = new THREE.Group();
      frame.add(model);
      frame.scale.setScalar(scale);
      frame.position.set(-center.x * scale, -bounds.min.y * scale + 0.03, -center.z * scale);
      scene.add(frame);
      if (!view) controls.target.y = size.y * scale / 2;
      controls.update();
      if (select.current && (format === "glb" || partName)) enablePicking(model, frame);
      draw();
      setStatus("");
    }).catch(error => {
      if (controller.signal.aborted) return;
      setStatus(`${format === "stl" ? "无法显示 SolidWorks 导出的网格" : "无法加载 GLB"}：${error.message || "未知原因"}`);
    });
    else asset?.then(({ radius, bore, boltCircle, boltRadius, boltCount, thickness, hubRadius, hubHeight }) => {
      if (controller.signal.aborted) return;
      const material = new THREE.MeshStandardMaterial({ color: "#677db8", roughness: 0.4, metalness: 0.2 });
      const profile = (outer, inner) => {
        const shape = new THREE.Shape();
        shape.absarc(0, 0, outer, 0, Math.PI * 2, false);
        const hole = new THREE.Path();
        hole.absarc(0, 0, inner, 0, Math.PI * 2, true);
        shape.holes.push(hole);
        return shape;
      };
      const flange = profile(radius, bore);
      for (let index = 0; index < boltCount; index++) {
        const angle = index * Math.PI * 2 / boltCount;
        const hole = new THREE.Path();
        hole.absarc(boltCircle * Math.cos(angle), boltCircle * Math.sin(angle), boltRadius, 0, Math.PI * 2, true);
        flange.holes.push(hole);
      }
      for (const [shape, depth, y] of [[flange, thickness, 0.04], [profile(hubRadius, bore), hubHeight, thickness + 0.04]]) {
        const geometry = new THREE.ExtrudeGeometry(shape, { depth, bevelEnabled: false, curveSegments: 32 });
        const mesh = new THREE.Mesh(geometry, material);
        mesh.rotation.x = -Math.PI / 2;
        mesh.position.y = y;
        scene.add(mesh);
      }
      draw();
      setStatus("");
    }).catch(() => { if (!controller.signal.aborted) setStatus("无法加载三维示例文件。"); });

    // 点选：只在按下与抬起几乎同位时才算点击，拖动旋转不会误选。
    function enablePicking(model, frame) {
      const marked = new THREE.MeshStandardMaterial({ color: "#f2a93b", emissive: "#5c3600", roughness: 0.45 });
      const resolve = componentIndex(model.userData?.swInstances);
      const meshes = [], byMesh = new Map(), groups = new Map();
      model.traverse(mesh => {
        if (!mesh.isMesh) return;
        const item = partName ? { name: partName } : resolve(mesh);
        meshes.push(mesh);
        byMesh.set(mesh, item);
        if (!groups.has(item.name)) groups.set(item.name, []);
        groups.get(item.name).push({ mesh, material: mesh.material });
      });
      if (!meshes.length) { marked.dispose(); return; }
      const raycaster = new THREE.Raycaster();
      const pointer = new THREE.Vector2();
      const canvas = renderer.domElement;
      canvas.style.cursor = "pointer";
      canvas.setAttribute("aria-label", "三维模型，拖动旋转，滚轮缩放，单击零件读取参数");
      let origin = null;
      const down = event => { origin = { x: event.clientX, y: event.clientY, at: Date.now() }; };
      const up = event => {
        if (!origin) return;
        const moved = Math.hypot(event.clientX - origin.x, event.clientY - origin.y);
        const elapsed = Date.now() - origin.at;
        origin = null;
        if (moved > 5 || elapsed > 600) return;
        const rect = canvas.getBoundingClientRect();
        pointer.set((event.clientX - rect.left) / rect.width * 2 - 1, -((event.clientY - rect.top) / rect.height) * 2 + 1);
        raycaster.setFromCamera(pointer, camera);
        const hit = raycaster.intersectObjects(meshes, false)[0];
        const item = hit && byMesh.get(hit.object);
        highlight.current?.(item?.name || null);
        select.current?.(item?.name || "", item);
      };
      canvas.addEventListener("pointerdown", down);
      canvas.addEventListener("pointerup", up);
      let highlighted;
      highlight.current = name => {
        if (highlighted === name) return;
        for (const pick of groups.get(highlighted) || []) pick.mesh.material = pick.material;
        if (name) for (const pick of groups.get(name) || []) pick.mesh.material = marked;
        highlighted = name;
        draw();
      };
      frame.updateMatrixWorld(true);
      highlight.current(current.current);
      setPickable(true);
      controller.signal.addEventListener("abort", () => {
        canvas.removeEventListener("pointerdown", down);
        canvas.removeEventListener("pointerup", up);
        // 高亮中的网格换回了原材质，清理时才能把原材质一并释放。
        highlight.current(null);
        marked.dispose();
      });
    }

    return () => {
      if (rememberView) savedView.current = { position: camera.position.clone(), target: controls.target.clone() };
      controller.abort();
      updateMesh.current = null;
      highlight.current = null;
      resize.disconnect();
      controls.dispose();
      dispose(scene);
      renderer.dispose();
      renderer.domElement.remove();
    };
  }, [assetUrl, format, partName, rememberView, live]);

  useEffect(() => {
    if (!live) return;
    const controller = new AbortController();
    updateMesh.current?.(url, controller.signal);
    return () => controller.abort();
  }, [live, url]);

  return <div className="model">
    <div ref={host} className="model-surface" />
    {!live && status && <p role="status">{status}</p>}
    {!status && pickable && <p className="model-pick-hint">单击零件读取参数</p>}
  </div>;
}

function dispose(root) {
  const resources = new Set();
  root.traverse(object => {
    if (object.geometry) resources.add(object.geometry);
    for (const material of [object.material].flat().filter(Boolean)) {
      resources.add(material);
      for (const value of Object.values(material)) if (value?.isTexture) resources.add(value);
    }
  });
  resources.forEach(resource => resource.dispose());
}
