"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import Icon from "./ui-icon";
import Button from "./ui/button";
import EmptyState from "./ui/empty-state";
import IconButton from "./ui/icon-button";
import DrawingComponentList from "./drawing-component-list";
import { drawingComponentGroups } from "../lib/drawing-components.mjs";

const labels = {
  colorIndex: "颜色索引", colorName: "颜色",
  lineType: "线型设置", effectiveLineType: "实际线型", lineweight: "线宽编码", center: "圆心", radius: "半径",
  startPoint: "起点", endPoint: "终点", startAngle: "起始角（弧度）", endAngle: "结束角（弧度）",
  vertices: "顶点（最多显示 200 个）", numberOfVertices: "顶点数", position: "位置",
  insertionPoint: "插入点", text: "文字", textHeight: "字高", styleName: "文字样式", measurement: "测量值",
  fontName: "字体", bigFontName: "大字体", name: "名称", patternName: "填充图案",
  rotation: "旋转角（弧度）", elevation: "高程", thickness: "厚度", extrusionDirection: "挤出方向", blockName: "块名称",
};
const types = { CIRCLE: "圆", LINE: "直线", ARC: "圆弧", INSERT: "图块", TEXT: "文字",
  MTEXT: "多行文字", LWPOLYLINE: "轻量多段线", POLYLINE: "多段线", DIMENSION: "标注", HATCH: "图案填充" };
const pageSize = 20;
const axisLabels = { x: "X", y: "Y", z: "Z", bulge: "凸度", startWidth: "起点宽度", endWidth: "终点宽度" };
const coordinateFields = new Set(["center", "startPoint", "endPoint", "position", "insertionPoint", "extrusionDirection", "vertices"]);

function PropertyValue({ value, coordinates }) {
  if (value == null || typeof value !== "object") return String(value ?? "—");
  if (Array.isArray(value) && !(coordinates && value.length >= 2 && value.length <= 3 && value.every(Number.isFinite))) {
    return <ol className="entity-property-list">{value.map((entry, index) =>
      <li key={index}><PropertyValue value={entry} coordinates={coordinates} /></li>)}</ol>;
  }
  return <span className="entity-property-parts">{Object.entries(value).map(([key, entry]) => {
    const label = Array.isArray(value) ? ["X", "Y", "Z"][key] : axisLabels[key] || key;
    return <span key={key}><span>{label} </span><PropertyValue value={entry} /></span>;
  })}</span>;
}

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

export default function EntityInspector({ id, result, selected, onSelect, openInChat, onClose, layer = "", onLayerChange,
  componentGroups, componentResources, view, onViewChange, onLocate = onSelect }) {
  const [query, setQuery] = useState("");
  const [type, setType] = useState("");
  const [page, setPage] = useState(0);
  const [locateRequest, setLocateRequest] = useState(0);
  const [internalView, setInternalView] = useState("entities");
  const [pendingComponent, setPendingComponent] = useState(null);
  const list = useRef(null);
  const entities = result?.entities;
  const allEntities = result?.allEntities ?? entities;
  const currentView = view ?? internalView;
  const changeView = onViewChange ?? setInternalView;
  const groups = useMemo(() => componentGroups ?? drawingComponentGroups(allEntities, componentResources),
    [componentGroups, allEntities, componentResources]);
  const options = useMemo(() => ({
    layers: [...new Set((allEntities ?? []).map(entity => entity.layer).filter(Boolean))].sort(),
    types: [...new Set((entities ?? []).map(entity => entity.type).filter(Boolean))].sort(),
  }), [allEntities, entities]);
  const visible = useMemo(() => {
    const tokens = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
    return (entities ?? []).map((entity, index) => ({ entity, index })).filter(({ entity }) =>
      (!type || entity.type === type) &&
      tokens.every(token => [entity.handle, "#" + entity.handle, entity.type, types[entity.type], entity.layer, entity.name, entity.text]
        .filter(Boolean).join(" ").toLowerCase().includes(token)));
  }, [entities, query, type]);
  const current = entities?.[selected];
  const properties = current && Object.entries(current).filter(([key, value]) =>
    labels[key] && value != null && value !== "" && (!Array.isArray(value) || value.length));
  useEffect(() => {
    if (selected == null) return;
    const index = visible.findIndex(item => item.index === selected);
    if (index >= 0) setPage(Math.floor(index / pageSize));
  }, [selected, visible]);
  const lastPage = Math.max(0, Math.ceil(visible.length / pageSize) - 1);
  const currentPage = Math.min(page, lastPage);
  useEffect(() => {
    if (!locateRequest) return;
    const button = list.current?.querySelector('[aria-pressed="true"]');
    button?.focus({ preventScroll: true });
    button?.scrollIntoView({ block: "nearest", inline: "nearest" });
  }, [locateRequest]);
  useEffect(() => {
    if (!pendingComponent) return;
    const index = entities?.indexOf(pendingComponent) ?? -1;
    if (index < 0) return;
    const frame = requestAnimationFrame(() => {
      onLocate(index);
      setPendingComponent(null);
    });
    return () => cancelAnimationFrame(frame);
  }, [entities, onLocate, pendingComponent]);

  function clearListFilters() {
    setQuery("");
    setType("");
    setPage(0);
  }

  function selectLayer(nextLayer) {
    clearListFilters();
    onLayerChange(nextLayer);
  }

  function locateInList() {
    clearListFilters();
    setPage(Math.floor(selected / pageSize));
    setLocateRequest(request => request + 1);
  }

  function locateComponent(entity) {
    const index = entities.indexOf(entity);
    if (index >= 0) onLocate(index);
    else if (layer) {
      setPendingComponent(entity);
      selectLayer("");
    }
  }

  return <aside id={id} className="entity-panel" aria-label="图纸检查" data-tutorial-protect>
    <header className="entity-heading" data-tutorial-target="inspector-heading">
      <h2>图纸检查</h2>
      {onClose && <IconButton size="sm" icon="close" label="关闭图纸检查" onClick={onClose} />}
    </header>
    <div className="drawing-inspector-switch" role="group" aria-label="检查内容">
      <button type="button" aria-pressed={currentView === "entities"} onClick={() => changeView("entities")}>图元信息</button>
      <button type="button" aria-pressed={currentView === "components"} onClick={() => changeView("components")}>图中组件</button>
    </div>
    {!entities ? <p role="status">{result?.error || "正在读取图元…"}</p> : currentView === "components" ?
      <DrawingComponentList groups={groups} current={current} locate={locateComponent} /> : <>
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
      {current && <section key={selected} className="entity-selection" data-tutorial-target="entity-detail" aria-label="当前图元">
        <div className="entity-selection-title">
          <Icon name="entity" />
          <strong title={current.type}>{types[current.type] || current.type}</strong>
        </div>
        <dl className="entity-summary">
          <div><dt>图层</dt><dd title={current.layer}>{current.layer || "—"}</dd></div>
          <div><dt>句柄</dt><dd><code>{current.handle ? `#${current.handle}` : "—"}</code></dd></div>
        </dl>
        <div className="entity-selection-actions">
          {current.handle && openInChat && <Button size="sm" variant="primary" icon="clip" data-tutorial-target="entity-reference"
            onClick={() => openInChat(current)}>引用到对话</Button>}
          <Button size="sm" onClick={locateInList}>定位到列表</Button>
          {current.layer && layer !== current.layer && <Button size="sm" onClick={() => selectLayer(current.layer)}>只看此图层</Button>}
        </div>
        {properties.length > 0 && <details className="entity-properties">
          <summary>详细属性</summary>
          <dl tabIndex={0} aria-label="图元详细属性">{properties.map(([key, value]) =>
            <div key={key}><dt>{labels[key]}</dt><dd><PropertyValue value={value} coordinates={coordinateFields.has(key)} /></dd></div>)}</dl>
          {!entityShape(current) && <p>预览暂无此图元的定位轮廓。</p>}
        </details>}
      </section>}
      <div className="entity-list-heading">
        <p className="entity-result-count" role="status">{visible.length
          ? `显示 ${currentPage * pageSize + 1}–${Math.min((currentPage + 1) * pageSize, visible.length)} 项，共 ${visible.length}`
          : "没有匹配的图元"}</p>
        {visible.length > 0 && <span>图层</span>}
      </div>
      {visible.length > 0 ? <ul ref={list} className="entity-list" data-tutorial-target="entity-list">{visible.slice(currentPage * pageSize, (currentPage + 1) * pageSize).map(({ entity, index }) =>
        <li key={index}><button aria-pressed={selected === index} onClick={() => onSelect(index)}>
          <strong>{types[entity.type] || entity.type} · #{entity.handle || index + 1}</strong>
          <small title={entity.layer || undefined}>{entity.layer || "—"}</small>
        </button></li>)}</ul> : <EmptyState icon={null}
          action={(query || layer || type) && <Button size="sm" onClick={() => selectLayer("")}>清除筛选</Button>} />}
      {lastPage > 0 && <div className="entity-filters entity-pagination">
        <Button size="sm" disabled={currentPage === 0} onClick={() => setPage(currentPage - 1)}>上一页</Button>
        <span>{currentPage + 1} / {lastPage + 1}</span>
        <Button size="sm" disabled={currentPage === lastPage} onClick={() => setPage(currentPage + 1)}>下一页</Button>
      </div>}
    </>}
  </aside>;
}
