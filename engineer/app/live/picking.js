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
  const mark = new THREE.Group();
  frame.add(mark);
  function clear() {
    for (const obj of [...mark.children]) {
      obj.geometry.dispose();
      obj.material.dispose();
      mark.remove(obj);
    }
    draw();
  }
  function pick(event) {
    const rect = canvas.getBoundingClientRect();
    const xy = new THREE.Vector2(event.clientX - rect.left, event.clientY - rect.top);
    ray.setFromCamera(new THREE.Vector2(2 * xy.x / rect.width - 1, 1 - 2 * xy.y / rect.height), camera);
    const [hit] = ray.intersectObject(frame, false);
    clear();
    if (!hit) return onPick(null);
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
    const color = segment ? 0xff9b31 : 0x00c6ff;
    if (segment) {
      mark.add(new THREE.Line(new THREE.BufferGeometry().setFromPoints(segment),
        new THREE.LineBasicMaterial({ color, depthTest: false })));
    } else {
      const start = ends[face - 1] || 0;
      const g = new THREE.BufferGeometry();
      g.setAttribute("position", new THREE.BufferAttribute(geometry.attributes.position.array.slice(start * 9, ends[face] * 9), 3));
      mark.add(new THREE.Mesh(g, new THREE.MeshBasicMaterial({ color, side: THREE.DoubleSide,
        transparent: true, opacity: 0.38, depthWrite: false, polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -2 })));
    }
    const dot = new THREE.Mesh(new THREE.SphereGeometry(0.052 / frame.scale.x, 16, 12),
      new THREE.MeshBasicMaterial({ color, depthTest: false }));
    dot.position.copy(point);
    dot.renderOrder = 4;
    mark.add(dot);
    draw();
    onPick({ mesh: new URL(source, location.href).searchParams.get("mesh"), face,
      kind: segment ? "edge" : "face", point: point.add(center).toArray().map(n => +n.toFixed(5)) });
  }
  let down;
  canvas.addEventListener("pointerdown", e => { down = e.button === 0 ? [e.clientX, e.clientY] : null; }, { signal });
  canvas.addEventListener("pointerup", e => {
    if (down && Math.hypot(e.clientX - down[0], e.clientY - down[1]) < 4) pick(e);
    down = null;
  }, { signal });
  return clear;
}
