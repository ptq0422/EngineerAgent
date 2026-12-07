"use client";

import { useEffect, useMemo, useState } from "react";
import Icon from "./ui-icon";

const labels = {
  type: "类型", handle: "句柄", layer: "图层", colorIndex: "颜色索引", colorName: "颜色",
  lineType: "线型设置", effectiveLineType: "实际线型", lineweight: "线宽编码", center: "圆心", radius: "半径",
  startPoint: "起点", endPoint: "终点", startAngle: "起始角（弧度）", endAngle: "结束角（弧度）",
  vertices: "顶点（最多显示 200 个）", numberOfVertices: "顶点数", position: "位置",
  insertionPoint: "插入点", text: "文字", textHeight: "字高", styleName: "文字样式",
  fontName: "字体", bigFontName: "大字体", name: "名称", patternName: "填充图案",
  rotation: "旋转角（弧度）", elevation: "高程", thickness: "厚度", extrusionDirection: "挤出方向",
};
const types = { CIRCLE: "圆", LINE: "直线", ARC: "圆弧", INSERT: "图块", TEXT: "文字",
  MTEXT: "多行文字", LWPOLYLINE: "轻量多段线", POLYLINE: "多段线", DIMENSION: "标注", HATCH: "图案填充" };
const pageSize = 20;

export function entityShape(entity) {
  const point = p => {
    const xy = Array.isArray(p) ? p.slice(0, 2) : [p?.x, p?.y];
    return xy.length === 2 && xy.every(Number.isFinite) ? xy : null;
  };
  const center = point(entity.center);
  const radius = entity.radius;
  if (entity.type === "CIRCLE" && center && Number.isFinite(radius) && radius > 0) {
    return { tag: "circle", cx: center[0], cy: -center[1], r: radius };
  }
  const from = point(entity.startPoint), to = point(entity.endPoint);
  if (entity.type === "LINE" && from && to) {
    return { tag: "line", x1: from[0], y1: -from[1], x2: to[0], y2: -to[1] };
  }
  if (entity.type === "ARC" && center && radius > 0 && [radius, entity.startAngle, entity.endAngle].every(Number.isFinite)) {
    const [x, y] = center;
    const start = entity.startAngle, end = entity.endAngle;
    const sweep = ((end - start) % (2 * Math.PI) + 2 * Math.PI) % (2 * Math.PI);
    if (!sweep) return { tag: "circle", cx: x, cy: -y, r: radius };
    return { tag: "path", d: `M ${x + radius * Math.cos(start)} ${-y - radius * Math.sin(start)} A ${radius} ${radius} 0 ${sweep > Math.PI ? 1 : 0} 0 ${x + radius * Math.cos(end)} ${-y - radius * Math.sin(end)}` };
  }
  if (entity.type === "LWPOLYLINE" && entity.vertices?.length > 1 && entity.vertices.length < 200) {
    const points = entity.vertices.map(point);
    if (!points.every(Boolean)) return null;
    const closed = Boolean(entity.flag & 0x200);
    if (!entity.vertices.some(vertex => vertex.bulge)) {
      return { tag: closed ? "polygon" : "polyline", points: points.map(([x, y]) => `${x},${-y}`).join(" ") };
    }
    const svgPoint = ([x, y]) => `${x} ${-y}`;
    const segments = closed ? points.length : points.length - 1;
    const commands = [`M ${svgPoint(points[0])}`];
    for (let index = 0; index < segments; index++) {
      const start = points[index], end = points[(index + 1) % points.length];
      const bulge = entity.vertices[index].bulge ?? 0;
      if (!Number.isFinite(bulge)) return null;
      if (bulge === 0) {
        commands.push(`L ${svgPoint(end)}`);
      } else {
        const chord = Math.hypot(end[0] - start[0], end[1] - start[1]);
        const radius = chord * (1 + bulge ** 2) / (4 * Math.abs(bulge));
        commands.push(`A ${radius} ${radius} 0 ${Math.abs(bulge) > 1 ? 1 : 0} ${bulge > 0 ? 0 : 1} ${svgPoint(end)}`);
      }
    }
    if (closed) commands.push("Z");
    return { tag: "path", d: commands.join(" ") };
  }
  if (entity.type === "HATCH" && entity.hatchOutline) {
    return { tag: "path", d: entity.hatchOutline, transform: "scale(1,-1)" };
  }
  return null;
}

export default function EntityInspector({ result, selected, onSelect, openInChat, layer = "", onLayerChange }) {
  const [query, setQuery] = useState("");
  const [type, setType] = useState("");
  const [page, setPage] = useState(0);
  const entities = result?.entities;
  const allEntities = result?.allEntities ?? entities;
  const options = useMemo(() => ({
    layers: [...new Set((allEntities ?? []).map(entity => entity.layer).filter(Boolean))].sort(),
    types: [...new Set((entities ?? []).map(entity => entity.type).filter(Boolean))].sort(),
  }), [allEntities, entities]);
  function selectLayer(nextLayer) {
    setQuery("");
    setType("");
    setPage(0);
    onLayerChange(nextLayer);
  }
  const visible = useMemo(() => {
    const tokens = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
    return (entities ?? []).map((entity, index) => ({ entity, index })).filter(({ entity }) =>
      (!layer || entity.layer === layer) && (!type || entity.type === type) &&
      tokens.every(token => [entity.handle, "#" + entity.handle, entity.type, types[entity.type], entity.layer, entity.name, entity.text]
        .filter(Boolean).join(" ").toLowerCase().includes(token)));
  }, [entities, query, layer, type]);
  const current = entities?.[selected];
  useEffect(() => {
    if (selected == null) return;
    const index = visible.findIndex(item => item.index === selected);
    if (index >= 0) setPage(Math.floor(index / pageSize));
  }, [selected, visible]);
  const lastPage = Math.max(0, Math.ceil(visible.length / pageSize) - 1);
  const currentPage = Math.min(page, lastPage);
  return <aside className="entity-panel" aria-label="图元信息">
    <h2>图元信息</h2>
    {!entities ? <p>{result?.error || "打开 DWG，查看图层、尺寸和图元句柄。"}</p> : <>
      <input type="search" aria-label="搜索图元" placeholder="句柄、图层、文字或图块名" value={query}
        onChange={e => { setQuery(e.target.value); setPage(0); }} />
      <div className="entity-filters">
        <select aria-label="图元图层" value={layer} onChange={e => selectLayer(e.target.value)}>
          <option value="">全部图层</option>{options.layers.map(value => <option key={value} value={value}>{value}</option>)}
        </select>
        <select aria-label="图元类型" value={type} onChange={e => { setType(e.target.value); setPage(0); }}>
          <option value="">全部类型</option>{options.types.map(value => <option key={value} value={value}>{types[value] || value}</option>)}
        </select>
      </div>
      {current && <section className="entity-selection" aria-label="当前图元">
        <strong>{types[current.type] || current.type} · #{current.handle || selected + 1}</strong>
        {!entityShape(current) && <small>此图元可查看属性，预览暂无轮廓定位。</small>}
        <dl>{Object.entries(current).filter(([key, value]) => labels[key] && value !== "").map(([key, value]) =>
          <div key={key}><dt>{labels[key]}</dt><dd>{typeof value === "object" ? JSON.stringify(value) : String(value)}</dd></div>)}</dl>
        {current.handle && openInChat && <button className="icon-label" onClick={() => openInChat(current)}><Icon name="clip" />引用</button>}
        <button onClick={() => { setQuery(""); setType(""); setPage(Math.floor(selected / pageSize)); }}>定位到列表</button>
        {current.layer && layer !== current.layer && <button onClick={() => selectLayer(current.layer)}>只看此图层</button>}
      </section>}
      <p className="entity-result-count" role="status">{visible.length
        ? `显示 ${currentPage * pageSize + 1}–${Math.min((currentPage + 1) * pageSize, visible.length)} 项，共 ${visible.length}`
        : "没有匹配的图元"}</p>
      <ul>{visible.slice(currentPage * pageSize, (currentPage + 1) * pageSize).map(({ entity, index }) =>
        <li key={index}><button aria-pressed={selected === index} onClick={() => onSelect(index)}>
          <strong>{types[entity.type] || entity.type} · #{entity.handle || index + 1}</strong><small>{entity.layer || "—"}</small>
        </button></li>)}</ul>
      {lastPage > 0 && <div className="entity-filters">
        <button disabled={currentPage === 0} onClick={() => setPage(currentPage - 1)}>上一页</button>
        <span>{currentPage + 1} / {lastPage + 1}</span>
        <button disabled={currentPage === lastPage} onClick={() => setPage(currentPage + 1)}>下一页</button>
      </div>}
    </>}
  </aside>;
}
