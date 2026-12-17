// Infer a conservative empty rectangle only for simple model-space frames.
// Unknown inserts, rotated text and occupied centres need an explicit profile.
export function templateArea(entities) {
  if (!entities.length) return null;
  const fail = () => { throw new Error("无法可靠识别模板内框与空白区，请登记 model_area 或选择其他模板。"); };
  const lines = [], obstacles = [];
  function line(a,b) {
    if (![a?.x,a?.y,b?.x,b?.y].every(Number.isFinite)) fail();
    const box = [Math.min(a.x,b.x),Math.min(a.y,b.y),Math.max(a.x,b.x),Math.max(a.y,b.y)];
    lines.push(box);
    obstacles.push(box);
  }
  for (const e of entities) {
    if (e.type === "LINE") line(e.startPoint,e.endPoint);
    else if (e.type === "LWPOLYLINE" && e.vertices.length && e.vertices.every(p=>!p.bulge)) {
      e.vertices.slice(1).forEach((p,i)=>line(e.vertices[i],p));
      if (e.flag & 0x200) line(e.vertices.at(-1),e.vertices[0]);
    } else if (e.type === "MTEXT" && e.attachmentPoint === 1 && !e.rotation &&
      e.direction?.x === 1 && !e.direction.y && e.extentsWidth > 0 && e.extentsHeight > 0) {
      const {x,y} = e.insertionPoint;
      obstacles.push([x,y-e.extentsHeight,x+e.extentsWidth,y]);
    } else fail();
  }
  if (!lines.length || lines.length > 10000) fail();
  const lo = [0,1].map(i=>Math.min(...lines.map(b=>b[i])));
  const hi = [0,1].map(i=>Math.max(...lines.map(b=>b[i+2])));
  const mid = lo.map((x,i)=>(x+hi[i])/2);
  const area = [...lo,...hi];
  for (const i of [0,1]) {
    const j = 1-i;
    const edges = lines.filter(b=>b[i+2]-b[i]<1e-5 && b[j+2]-b[j] >= .75*(hi[j]-lo[j]));
    area[i] = Math.max(...edges.filter(b=>b[i]<mid[i]).map(b=>b[i]));
    area[i+2] = Math.min(...edges.filter(b=>b[i]>mid[i]).map(b=>b[i]));
  }
  if (!area.every(Number.isFinite)) fail();
  const span = [area[2]-area[0], area[3]-area[1]];
  const gap = Math.min(...span)*.015;
  // Trim the nearest edge for each occupied box (title tables, registration marks).
  for (const b of obstacles) {
    if (!b.every(Number.isFinite)) fail();
    if ([0,1].some(i=>b[i+2]<=area[i]+1e-5 || b[i]>=area[i+2]-1e-5)) continue;
    const costs = [0,1,2,3].map(k=>Math.abs(b[(k+2)%4]-area[k])/span[k%2]);
    const side = costs.indexOf(Math.min(...costs));
    area[side] = b[(side+2)%4];
  }
  if ([0,1].some(i=>area[i+2]-area[i]<.5*(hi[i]-lo[i]))) fail();
  return area.map((x,i)=>x+(i<2?gap:-gap));
}
