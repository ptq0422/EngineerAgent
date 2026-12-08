"use client";

import { useEffect, useRef, useState } from "react";
import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { STLLoader } from "three/addons/loaders/STLLoader.js";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";

export default function ModelPreview({ url, format = "sample" }) {
  const host = useRef(null);
  const [status, setStatus] = useState("正在加载三维模型…");

  useEffect(() => {
    const container = host.current;
    setStatus("正在加载三维模型…");
    let renderer;
    try { renderer = new THREE.WebGLRenderer({ antialias: true }); }
    catch { setStatus("当前浏览器无法启用 WebGL。"); return; }

    const controller = new AbortController();
    const scene = new THREE.Scene();
    scene.background = new THREE.Color("#edf0f6");
    scene.add(new THREE.HemisphereLight(0xffffff, 0x8d98b0, 2.2));
    const light = new THREE.DirectionalLight(0xffffff, 3);
    light.position.set(3, 6, 4);
    scene.add(light, new THREE.GridHelper(12, 24, 0xa9b3cb, 0xd5dbea));
    const camera = new THREE.PerspectiveCamera(40, 1, 0.1, 100);
    camera.position.set(5, 4, 6);
    const controls = new OrbitControls(camera, renderer.domElement);
    controls.target.y = 0.55;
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
      camera.updateProjectionMatrix();
      renderer.setSize(width, height);
      draw();
    });
    resize.observe(container);

    const asset = fetch(url, { signal: controller.signal }).then(response => {
      if (!response.ok) throw new Error("文件无法读取");
      return format === "sample" ? response.json() : response.arrayBuffer();
    });

    if (format !== "sample") asset.then(async bytes => {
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
      controls.target.y = size.y * scale / 2;
      controls.update();
      draw();
      setStatus("");
    }).catch(() => { if (!controller.signal.aborted) setStatus(format === "stl" ? "无法显示 SolidWorks 导出的网格。" : "无法加载 GLB。请使用包含完整网格和材质的自包含文件。"); });
    else asset.then(({ radius, bore, boltCircle, boltRadius, boltCount, thickness, hubRadius, hubHeight }) => {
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

    return () => {
      controller.abort();
      resize.disconnect();
      controls.dispose();
      dispose(scene);
      renderer.dispose();
      renderer.domElement.remove();
    };
  }, [url, format]);

  return <div className="model">
    <div ref={host} className="model-surface" />
    {status && <p role="status">{status}</p>}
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
