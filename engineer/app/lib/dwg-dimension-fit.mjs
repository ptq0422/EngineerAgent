// DWG coordinates (Y up). A preview label may grow away from its dimension
// line, but must stay on its original side and clear the surrounding geometry.
export function dimensionObstacles(entities) {
  const edges = [];
  for (const e of entities) {
    if (e.type === "LINE" && e.startPoint && e.endPoint) edges.push([e.startPoint, e.endPoint]);
    if (e.type === "CIRCLE" && e.center) edges.push([e.center, e.center, e.radius]);
    if (e.type !== "LWPOLYLINE" || !e.vertices?.length) continue;
    const points = e.vertices;
    for (let i = 1; i < points.length; i++) edges.push([points[i-1], points[i]]);
    if (e.flag & 512) edges.push([points.at(-1), points[0]]);
  }
  return edges;
}

// Project nearby segments onto the label axes once, outside the zoom loop.
export function dimensionFit({ x, y, angle, size, width }, edges, paper) {
  const c = Math.cos(angle), s = Math.sin(angle);
  const reach = size * (width * 2 + 6);
  const nearby = [];
  let base = Infinity;
  for (const [a,b,r = 0,dimension] of edges) {
    if (Math.min(a.x,b.x) > x+reach+r || Math.max(a.x,b.x) < x-reach-r ||
        Math.min(a.y,b.y) > y+reach+r || Math.max(a.y,b.y) < y-reach-r) continue;
    const u = (a.x-x)*c + (a.y-y)*s, v = (a.y-y)*c - (a.x-x)*s;
    const p = (b.x-x)*c + (b.y-y)*s, q = (b.y-y)*c - (b.x-x)*s;
    if (dimension && Math.abs(v-q) < size*1e-5 && Math.abs(u-p) > size && u*p <= 0 &&
        Math.abs(v) < Math.abs(base) && Math.abs(v) < size*1.5) base = v;
    nearby.push({ u,v,p,q,r });
  }
  return desired => {
    // Reserve space for the bold glyphs, halo and stroke. Never shrink the
    // original DWG label, even if its source geometry already overlaps.
    for (let font = desired; font > size*1.01; font *= .9) {
      const h = font*.7, w = font*width/2;
      const offset = -Math.sign(base)*Math.max(0, h - Math.abs(base));
      const dx = -s*offset, dy = c*offset;
      const rx = Math.abs(c)*w + Math.abs(s)*h, ry = Math.abs(s)*w + Math.abs(c)*h;
      if (paper && (x+dx-rx < paper.x || x+dx+rx > paper.x+paper.width ||
          -y-dy-ry < paper.y || -y-dy+ry > paper.y+paper.height)) continue;
      if (nearby.some(({u,v,p,q,r}) => {
        if (r) return Math.hypot(Math.max(0,Math.abs(u)-w), Math.max(0,Math.abs(v-offset)-h)) < r &&
          Math.hypot(Math.abs(u)+w, Math.abs(v-offset)+h) > r;
        const lo = Math.min(v,q), hi = Math.max(v,q);
        if (Math.min(u,p) >= w || Math.max(u,p) <= -w || lo >= offset+h-1e-8 || hi <= offset-h+1e-8) return false;
        // Separating axis perpendicular to an oblique segment.
        return Math.abs(u*(q-v)-(v-offset)*(p-u)) < w*Math.abs(q-v)+h*Math.abs(p-u);
      })) continue;
      return { font, dx, dy };
    }
    return null;
  };
}
