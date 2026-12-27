import * as THREE from "three";

// Binary header contains cumulative triangle counts in SolidWorks face order.
export function nativeGeometry(bytes) {
  const count = new Uint32Array(bytes, 0, 1)[0];
  const ends = new Uint32Array(bytes, 4, count);
  const positions = new Float32Array(bytes, 4 + 4 * count);
  if (!count || positions.length !== ends[count - 1] * 9) throw new Error("面索引无效");
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.BufferAttribute(positions, 3));
  geometry.computeVertexNormals();
  geometry.computeBoundingBox();
  geometry.userData.native = { ends, center: geometry.boundingBox.getCenter(new THREE.Vector3()), borders: new Map() };
  return geometry;
}

// An internal triangulation diagonal belongs to two triangles of the same face.
function boundary(geometry, face) {
  const { ends, borders } = geometry.userData.native;
  if (borders.has(face)) return borders.get(face);
  const segments = new Map();
  const vertices = geometry.getAttribute("position");
  for (let i = (ends[face - 1] || 0) * 3; i < ends[face] * 3; i += 3) {
    const points = [0, 1, 2].map(j => new THREE.Vector3().fromBufferAttribute(vertices, i + j));
    const keys = points.map(v => v.toArray().map(n => Math.round(n * 10000)).join(","));
    for (let j = 0; j < 3; j++) {
      const k = (j + 1) % 3;
      const key = [keys[j], keys[k]].sort().join("|");
      if (segments.has(key)) segments.delete(key);
      else segments.set(key, [points[j], points[k]]);
    }
  }
  borders.set(face, [...segments.values()]);
  return borders.get(face);
}

export function bindPicking(canvas, camera, frame, source, draw, onPick, signal) {
  const geometry = frame.geometry, { ends, center } = geometry.userData.native;
  const ray = new THREE.Raycaster();
  const fixed = new THREE.Group(), hover = new THREE.Group();
  const mesh = new URL(source, location.href).searchParams.get("mesh");
  frame.add(fixed, hover);
  const labels = [];
  function clear(group) {
    for (const obj of group.children) {
      obj.geometry.dispose();
      obj.material.dispose();
    }
    group.clear();
  }
  const projected = new THREE.Vector3();
  frame.onBeforeRender = () => {
    for (const { el, p } of labels) {
      projected.copy(p).applyMatrix4(frame.matrixWorld).project(camera);
      el.hidden = Math.abs(projected.z) > 1;
      el.style.transform = "translate(" + ((projected.x+1)*canvas.clientWidth/2+7) + "px," +
        ((1-projected.y)*canvas.clientHeight/2-26) + "px)";
    }
  };
  function pick(event) {
    const rect = canvas.getBoundingClientRect();
    const xy = new THREE.Vector2(event.clientX - rect.left, event.clientY - rect.top);
    ray.setFromCamera(new THREE.Vector2(2 * xy.x / rect.width - 1, 1 - 2 * xy.y / rect.height), camera);
    const [hit] = ray.intersectObject(frame, false);
    if (!hit) return null;
    const face = ends.findIndex(end => end > hit.faceIndex);
    const point = frame.worldToLocal(hit.point.clone());
    let segment, best = event.pointerType === "touch" ? 11 : 7;
    const project = v => {
      const p = frame.localToWorld(v.clone()).project(camera);
      return new THREE.Vector2((1 + p.x) * rect.width / 2, (1 - p.y) * rect.height / 2);
    };
    for (const [a, b] of boundary(geometry, face)) {
      const u = project(a), v = project(b).sub(u);
      const t = THREE.MathUtils.clamp(xy.clone().sub(u).dot(v) / (v.lengthSq() || 1), 0, 1);
      const distance = xy.distanceTo(u.addScaledVector(v, t));
      if (distance >= best) continue;
      const closest = new THREE.Vector3(), onRay = new THREE.Vector3();
      ray.ray.distanceSqToSegment(frame.localToWorld(a.clone()), frame.localToWorld(b.clone()), onRay, closest);
      // Don't snap to a rim on the rear of a curved face.
      if (closest.distanceTo(hit.point) > 0.06 * hit.distance / camera.zoom) continue;
      best = distance;
      point.copy(frame.worldToLocal(closest));
      segment = [a, b];
    }
    let kind = segment ? "edge" : "face";
    const borders = boundary(geometry, face);
    if (event.altKey) {
      kind = "point";
      point.copy(frame.worldToLocal(hit.point.clone()));
    } else if (segment) {
      for (const endpoint of segment) {
        if (xy.distanceTo(project(endpoint)) > (event.pointerType === "touch" ? 13 : 9)) continue;
        // Only snap corners, never a smooth tessellation point on a circular rim.
        const dirs = borders.flatMap(([a,b]) => a.equals(endpoint) ? [b.clone().sub(a).normalize()] :
          b.equals(endpoint) ? [a.clone().sub(b).normalize()] : []);
        if (dirs.length === 2 && dirs[0].dot(dirs[1]) > -0.94) {
          point.copy(endpoint);
          kind = "vertex";
          break;
        }
      }
    }
    const index = segment ? borders.findIndex(row => row[0] === segment[0]) : -1;
    const coords = point.add(center).toArray().map(n => +n.toFixed(5));
    const key = ["point", "vertex"].includes(kind) ? coords.join(",") : face + "/" + index;
    return { mesh, face, kind, point: coords, key, index };
  }

  function paint(group, item, number) {
    const { face, kind } = item;
    const color = kind === "edge" ? 0xff8b16 : kind === "face" ? 0x00c6ff : 0x8455ff;
    const p = new THREE.Vector3(...item.point).sub(center);
    if (kind === "edge") {
      const segment = boundary(geometry, face)[item.index];
      if (!segment) return;
      const line = new THREE.Line(new THREE.BufferGeometry().setFromPoints(segment),
        new THREE.LineBasicMaterial({ color, transparent: true, depthTest: false }));
      line.renderOrder = 3;
      group.add(line);
    } else if (kind === "face") {
      const start = ends[face - 1] || 0;
      const g = new THREE.BufferGeometry();
      g.setAttribute("position", new THREE.BufferAttribute(geometry.attributes.position.array.subarray(start*9, ends[face]*9), 3));
      group.add(new THREE.Mesh(g, new THREE.MeshBasicMaterial({ color, side: THREE.DoubleSide,
        transparent: true, opacity: number ? 0.36 : 0.18, depthWrite: false, polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -2 })));
    }
    if (kind !== "face" || number) {
      const dot = new THREE.Mesh(new THREE.SphereGeometry(0.052 / frame.scale.x, 12, 10),
        new THREE.MeshBasicMaterial({ color, transparent: true, depthTest: false }));
      dot.position.copy(p);
      dot.renderOrder = 4;
      group.add(dot);
    }
    if (number) {
      const el = document.createElement("span");
      el.setAttribute("data-live-marker", kind);
      el.textContent = number;
      canvas.parentElement.appendChild(el);
      labels.push({el, p});
    }
  }
  function resetLabels() {
    for (const {el} of labels.splice(0)) el.remove();
  }
  let down, pending, event, lastKey;
  function unhover() {
    cancelAnimationFrame(pending);
    pending = null;
    if (lastKey) { clear(hover); draw(); }
    lastKey = null;
  }
  canvas.addEventListener("pointermove", e => {
    if (e.buttons || e.pointerType === "touch") return;
    event = e;
    if (pending) return;
    pending = requestAnimationFrame(() => {
      pending = null;
      const item = pick(event);
      if (item?.key === lastKey && item?.kind !== "edge") return;
      lastKey = item?.key;
      clear(hover);
      if (item) paint(hover, item);
      draw();
    });
  }, { signal });
  canvas.addEventListener("pointerleave", unhover, { signal });
  canvas.addEventListener("pointerdown", e => {
    unhover();
    down = e.button === 0 && e.isPrimary ? [e.clientX, e.clientY] : null;
  }, { signal });
  canvas.addEventListener("pointercancel", () => { down = null; }, {signal});
  canvas.addEventListener("pointerup", e => {
    if (down && Math.hypot(e.clientX - down[0], e.clientY - down[1]) < 4)
      onPick(pick(e), e.ctrlKey || e.metaKey || e.shiftKey || e.pointerType === "touch");
    down = null;
  }, { signal });
  signal.addEventListener("abort", () => {
    cancelAnimationFrame(pending);
    resetLabels();
    frame.onBeforeRender = () => {};
  }, {once:true});
  return items => {
    if (signal.aborted) return;
    clear(fixed);
    resetLabels();
    items?.filter(item => item.mesh === mesh).forEach((item, i) => paint(fixed, item, i+1));
    draw();
  };
}
