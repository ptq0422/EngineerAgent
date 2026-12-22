// Only advance through the matching, successful prefix of the current CAD run.
export function cadSequence(task) {
  if (task?.kind !== "create" || !task.plan?.calls?.length) return null;
  const live = ["executing", "verifying"].includes(task.status);
  if (!live && task.status !== "completed") return null;
  const run = Object.values(task.activityRuns ?? {}).at(-1);
  if (!Array.isArray(run?.events) || (live && run.status !== "running") || ["failed", "stopped"].includes(run.status)) return null;
  const { calls } = task.plan;
  const runtimeOperations = task.plan.runtimeOperations ?? [];
  const names = new Set(calls.map(([name]) => name));
  let stage = "", count = 0;
  for (const event of run.events) {
    if (event.kind === "step") stage = event.name;
    if (event.kind !== "mcp") continue;
    if (/^draw_\d+$/.test(stage) && names.has(event.name)) {
      if (event.status !== "done" || calls[count]?.[0] !== event.name) break;
      count++;
    } else if (stage === "operations" && event.name === "boundary_create") {
      if (event.status !== "done" || runtimeOperations[count - calls.length]?.kind !== "hatch") break;
      count++;
    }
  }
  const total = calls.length + runtimeOperations.length;
  if (!live && count !== total) return null;
  return { live, count, total, key: task.id + "/" + run.id, task };
}

function polyline({ vertices, closed, bulges = [] }) {
  let d = "M" + vertices[0];
  for (let i = 0; i < vertices.length - (closed ? 0 : 1); i++) {
    const [x,y] = vertices[i], end = vertices[(i+1) % vertices.length], b = bulges[i];
    if (!b) d += " L" + end;
    else {
      const r = Math.hypot(x-end[0], y-end[1]) * (1+b*b) / (4*Math.abs(b));
      d += ` A${r} ${r} 0 ${Math.abs(b)>1?1:0} ${b>0?1:0} ${end}`;
    }
  }
  return d + (closed ? " Z" : "");
}

export function replayHandles(task, entities) {
  const types = { draw_line:"LINE", draw_circle:"CIRCLE", draw_polyline:"LWPOLYLINE",
    text_create:"TEXT", dimension_create:"DIMENSION", component_insert:"INSERT" };
  const { calls, callOutputs, runtimeOperations = [] } = task.plan;
  const expected = [...calls.map(([name]) => types[name]), ...runtimeOperations.map(() => "HATCH")];
  const checks = new Map(task.result?.geometryHandles);
  // Keep template entities on the sheet. Resolve generated items by saved handle,
  // or by unique content AND insertion point for text omitted from older indexes.
  if (task.result?.template && entities?.length > expected.length) {
    const byHandle = new Map(entities.map(e => [e.handle?.toUpperCase(),e]));
    if (byHandle.size !== entities.length || !checks.size) return null;
    const texts = entities.filter(e => e.type === "TEXT" || e.type === "MTEXT");
    entities = expected.map((type,i) => {
      const key = callOutputs?.[i] ?? runtimeOperations[i-calls.length]?.id;
      if (checks.has(key)) return byHandle.get(checks.get(key).toUpperCase());
      if (type !== "TEXT") return null;
      const { content, alignment, insertion_point: xy } = calls[i][1];
      const matches = texts.filter(e => {
        const p = e.type === "TEXT" && ["center","right"].includes(alignment)
          ? e.endPoint : e.startPoint ?? e.insertionPoint;
        return e.text === content && p && xy && Math.hypot(p.x-xy[0],p.y-xy[1]) < 1e-5;
      });
      return matches.length === 1 ? matches[0] : null;
    });
    if (entities.some(e => !e)) return null;
  }
  if (entities?.length !== expected.length) return null;
  const handles = new Set();
  for (const [i, entity] of entities.entries()) {
    const key = callOutputs?.[i], handle = entity.handle?.toUpperCase();
    if (!handle || handles.has(handle) || (entity.type !== expected[i] &&
      !(expected[i] === "TEXT" && entity.type === "MTEXT"))) return null;
    if (checks.has(key) && checks.get(key).toUpperCase() !== handle) return null;
    handles.add(handle);
  }
  return [...handles];
}

function dimension(a, include) {
  const [p,q,base] = a.points;
  if (a.kind === "angular" && a.points.length === 4) {
    const anchor = a.points[3], tau = 2*Math.PI;
    const angle = ([x,y]) => Math.atan2(y-p[1],x-p[0]);
    const delta = point => (angle(point)-angle(q)+tau)%tau;
    const sweep = delta(anchor) <= delta(base);
    const span = sweep ? delta(base) : tau-delta(base);
    const r = Math.hypot(anchor[0]-p[0],anchor[1]-p[1]);
    const polar = t => [p[0]+r*Math.cos(t),p[1]+r*Math.sin(t)];
    const u = polar(angle(q)), v = polar(angle(base));
    const mid = a.text_position ?? polar(angle(q)+(sweep?1:-1)*span/2);
    include([p,q,base,anchor,u,v,mid]);
    return { d:`M${q} L${u} M${base} L${v}`, label:"角度标注",
      dimension:{ u,v,mid,rotation:0,height:2.5*(a.annotation_scale || 1),
        value:Number((span*180/Math.PI).toFixed(4))+"°",
        arc:`M${u} A${r} ${r} 0 ${span>Math.PI?1:0} ${sweep?1:0} ${v}` } };
  }
  let u=p, v=q;
  if ((a.kind === "rotated" || a.kind === "aligned") && base) {
    const axis = a.kind === "aligned" ? Math.atan2(q[1]-p[1],q[0]-p[0]) : a.rotation || 0;
    const c = Math.cos(axis), s = Math.sin(axis);
    const project = ([x,y]) => {
      const k = (x-base[0])*c + (y-base[1])*s;
      return [base[0]+k*c, base[1]+k*s];
    };
    u = project(p);
    v = project(q);
  }
  let mid = a.text_position ?? [(u[0]+v[0])/2,(u[1]+v[1])/2];
  const length = Math.hypot(v[0]-u[0],v[1]-u[1]);
  const prefix = a.kind === "radial" ? "R" : a.diameter_prefix || a.kind === "diametric" ? "Ø" : "";
  const measured = ["rotated","aligned","diametric","radial"].includes(a.kind) && length > 0;
  const value = measured ? prefix + Number((length * (a.measurement_scale ?? 1)).toFixed(4)) : "";
  const angle = Math.atan2(v[1]-u[1],v[0]-u[0])*180/Math.PI;
  const height = 2.5*(a.annotation_scale || 1);
  const round = ["radial","diametric"].includes(a.kind);
  let leader = a.text_position;
  if (round && !leader && measured) {
    // Keep the centre free. Short chords need a leader outside the feature.
    const outside = length < height*(value.length+5);
    const t = outside ? 1+height*(2+value.length*.5)/length : .81;
    mid = [u[0]+(v[0]-u[0])*t,u[1]+(v[1]-u[1])*t];
    if (outside) leader = mid;
  }
  include([p,q,u,v,mid]);
  const rotation = leader ? 0 : angle > 90 ? angle-180 : angle <= -90 ? angle+180 : angle;
  const nearer = a.kind !== "radial" && Math.hypot(mid[0]-u[0],mid[1]-u[1]) < Math.hypot(mid[0]-v[0],mid[1]-v[1]) ? u : v;
  return { d: `M${p} L${u} M${v} L${q}` + (leader ? " M"+nearer+" L"+mid : ""),
    dimension: { u,v,mid,rotation,value,radial:a.kind === "radial",height,
      movable:a.kind === "diametric" && measured && !a.text_position,
      outside:Boolean(leader) },
    label: "尺寸标注" };
}

// Preserve explicit anchors. Slide only unanchored diameter values along
// their original chords and keep the chosen positions stable across frames.
export function fitLabels(shapes, unit) {
  const boxes = [];
  const circles = shapes.filter(s=>s.circle).map(s=>s.circle);
  const place = (item) => {
    const dim = item.dimension;
    if (!dim?.value) return item;
    const {u,v,mid,rotation,value,height,clearance,movable,outside} = dim;
    const size = Math.max(height,Math.min(unit,clearance ?? unit));
    const width = size*(.62*value.length+.45);
    const cos = Math.abs(Math.cos(rotation*Math.PI/180)), sin = Math.abs(Math.sin(rotation*Math.PI/180));
    const dx = (width*cos+size*sin)/2, dy = (width*sin+size*cos)/2;
    let best = mid, cost = Infinity;
    const span = Math.hypot(v[0]-u[0],v[1]-u[1]);
    const gap = (width/2+size*1.2)/span;
    const positions = outside ? [1+gap,-gap,1+2*gap,-2*gap] : [.81,.19,.72,.28,.62,.38];
    const candidates = movable ? positions.map(t =>
      [u[0]+(v[0]-u[0])*t,u[1]+(v[1]-u[1])*t]) : [mid];
    for (const [x,y] of candidates) {
      const nearEdge = circles.some(({center,radius}) =>
        Math.abs(Math.hypot(x-center[0],y-center[1])-radius) < Math.max(dx,dy));
      const overlap = boxes.reduce((sum,b) => sum + Math.max(0,b.dx+dx-Math.abs(x-b.x)) *
        Math.max(0,b.dy+dy-Math.abs(y-b.y)),nearEdge ? size*size*.2 : 0);
      if (overlap < cost) { cost = overlap; best = [x,y]; }
      if (!cost) break;
    }
    boxes.push({x:best[0],y:best[1],dx,dy});
    const d = movable && outside ? `M${u} L${best}` : item.d;
    return {...item,d,dimension:{...dim,mid:best,size}};
  };
  const fixed = shapes.map(item => item.dimension?.movable ? item : place(item));
  return fixed.map(item => item.dimension?.movable ? place(item) : item);
}

// Limit text enhancement in tightly stacked horizontal and vertical chains.
function stackSpacing(shapes) {
  const rows = new Map();
  for (const {dimension: dim} of shapes) {
    if (!dim || ![0,90,-90].includes(dim.rotation)) continue;
    const axis = dim.rotation === 0 ? 0 : 1;
    const key = axis + "/" + dim.mid[axis].toFixed(4);
    if (!rows.has(key)) rows.set(key,[]);
    rows.get(key).push({dim, pos:dim.mid[1-axis]});
  }
  for (const row of rows.values()) {
    row.sort((a,b) => a.pos-b.pos);
    row.forEach(({dim,pos},i) => {
      dim.clearance = .87*Math.min(pos-(row[i-1]?.pos ?? -Infinity),(row[i+1]?.pos ?? Infinity)-pos);
    });
  }
}

// World coordinates stay Y-up. The SVG group reflects once, including arc sweep.
export function sketch(plan) {
  const xs = [], ys = [], paths = new Map();
  function include(points) {
    for (const [x,y] of points) { xs.push(x); ys.push(y); }
  }
  const shapes = plan.calls.map(([name,a],i) => {
    let item = { label: "其他图元" };
    if (name === "draw_line") {
      include([a.start,a.end]);
      item = { d:"M"+a.start+" L"+a.end, label:"线段" };
    } else if (name === "draw_circle") {
      const [x,y] = a.center, r = a.radius;
      include([[x-r,y-r],[x+r,y+r]]);
      item = { d:`M${x-r},${y} a${r},${r} 0 1 0 ${2*r},0 a${r},${r} 0 1 0 ${-2*r},0 Z`, label:"圆",
        circle:{center:a.center,radius:r} };
    } else if (name === "draw_polyline") {
      include(a.vertices);
      item = { d:polyline(a), label:"轮廓" };
    } else if (name === "dimension_create" && a.points?.length >= 2) {
      item = dimension(a,include);
    } else if (name === "text_create") {
      const [x,y] = a.insertion_point;
      const width = Array.from(a.content).length * a.height;
      const left = x - (a.alignment === "center" ? width/2 : 0);
      include([[left,y],[left+width,y+a.height]]);
      item = { x,y,text:a.content,height:a.height,center:a.alignment==="center",label:"图纸文字" };
    }
    if (item.d) paths.set(plan.callOutputs?.[i], item.d);
    return { ...item, layer:name === "dimension_create" ? "DIM" : a.layer };
  });
  for (const op of plan.runtimeOperations ?? []) {
    const boundaries = op.boundary_refs?.map(ref => paths.get(ref));
    shapes.push({ label:"剖面填充", hatch:true, d:boundaries?.every(Boolean) ? boundaries.join(" ") : null });
  }
  if (!xs.length) return null;
  stackSpacing(shapes);
  const left=Math.min(...xs), bottom=Math.min(...ys), top=Math.max(...ys);
  const width=Math.max(...xs)-left, height=top-bottom, pad=Math.max(width,height,1)*0.055;
  return { shapes, viewBox:[left-pad,-top-pad,width+2*pad,height+2*pad].join(" "), pad };
}
