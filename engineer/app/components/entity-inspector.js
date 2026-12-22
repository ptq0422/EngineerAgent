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
  dock, collapsed, setCollapsed, referenced, pickVersion, inspection, componentGroups, componentResources, view, onViewChange, onLocate = onSelect }) {
  const [query, setQuery] = useState("");
  const [type, setType] = useState("");
  const [page, setPage] = useState(0);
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

  function locateComponent(entity) {
    const index = entities.indexOf(entity);
    if (index >= 0) onLocate(index);
    else if (layer) {
      setPendingComponent(entity);
      selectLayer("");
    }
  }

  const [height, setHeight] = useState(null);
  const resize = useRef(null);
  const adjust = n => setHeight(Math.max(24,Math.min(58,Math.round(n))));
  const [componentQuery, setComponentQuery] = useState("");
  const [listOnly, setListOnly] = useState(false);
  const components = currentView === "components";
  const matched = useMemo(() => {
    const key = componentQuery.trim().toLowerCase();
    if (!key) return groups;
    return groups.flatMap(group => {
      if ([group.label,group.origin,group.blockName].join(" ").toLowerCase().includes(key)) return [group];
      const instances = group.instances.filter(e => ("#" + e.handle).toLowerCase().includes(key));
      return instances.length ? [{...group,instances}] : [];
    });
  }, [componentQuery,groups]);
  const component = current?.type === "INSERT" && groups.find(g => g.instances.includes(current));
  const title = component?.label || types[current?.type] || current?.type;
  const showDetail = current && (!components || component);
  const inspecting = Boolean(showDetail && !listOnly);
  const size = height ?? (inspecting ? 25 : 32);
  const glyph = e => ({INSERT:"component",CIRCLE:"circle",LINE:"line",LWPOLYLINE:"polyline",
    DIMENSION:"ruler",TEXT:"note",MTEXT:"note",HATCH:"layers"})[e.type] || "entity";
  const search = components ? componentQuery : query;
  function updateSearch(value) {
    if (components) setComponentQuery(value);
    else { setQuery(value); setPage(0); }
  }
  function switchView(next) {
    setCollapsed?.(false);
    setListOnly(true);
    changeView(next);
  }
  useEffect(() => { setListOnly(false); },[selected, pickVersion]);
  useEffect(() => { if (components && !groups.length && entities) changeView("entities"); },
    [components,groups.length,entities,changeView]);
  useEffect(() => {
    if (!list.current) return;
    const item = list.current.querySelector('[aria-pressed="true"]');
    list.current.scrollTop = item ? item.offsetTop - 36 : 0;
  },[currentPage,selected,components,collapsed,listOnly]);
  return <aside id={id} className={"entity-panel drawing-dock" + (dock ? " in-workspace" : "")}
    style={{"--inspector-size": size+"%"}} data-folded={collapsed || undefined} data-detail={inspecting || undefined} aria-label="图纸检查" data-tutorial-protect>
    {dock && !collapsed && <div role="separator" tabIndex={0} aria-label="调整检查区高度"
      title="上下拖动调整高度，双击复原" aria-orientation="horizontal"
      aria-valuenow={size} aria-valuemin={24} aria-valuemax={58} className="dock-grip"
      onKeyDown={e => {
        const next = {ArrowUp:size+4,ArrowDown:size-4,Home:24,End:58}[e.key];
        if (next !== undefined) {e.preventDefault();adjust(next);}
      }}
      onDoubleClick={() => setHeight(null)}
      onPointerDown={e => {
        if (e.button !== 0) return;
        const panel = e.currentTarget.parentElement;
        resize.current = {y:e.clientY,h:panel.offsetHeight,available:panel.parentElement.clientHeight};
        e.currentTarget.setPointerCapture(e.pointerId);
      }}
      onPointerMove={e => {
        const drag = resize.current;
        if (drag && e.currentTarget.hasPointerCapture(e.pointerId)) adjust(100*(drag.h+drag.y-e.clientY)/drag.available);
      }}
      onLostPointerCapture={() => {resize.current = null;}} />}
    <header className="entity-heading" data-tutorial-target="inspector-heading">
      {!inspecting && <div className="dock-tabs" role="group" aria-label="检查内容">
        <button type="button" aria-pressed={!components} onClick={() => switchView("entities")}>
          <Icon name="layers" />图元信息 <span>{entities?.length ?? 0}</span></button>
        {groups.length > 0 && <button type="button" aria-pressed={components} onClick={() => switchView("components")}>
          <Icon name="component" />图中组件 <span>{groups.reduce((sum,g) => sum+g.instances.length,0)}</span></button>}
      </div>}
      {showDetail && <button type="button" className="dock-return" onClick={() => {setListOnly(inspecting);setCollapsed?.(false);}}>
        {inspecting ? <><Icon name="chevron" />{components ? "组件列表" : "图元列表"}</> : "#" + current.handle}</button>}
      {dock && <IconButton size="sm" icon="down" label={collapsed ? "展开检查" : "收起检查"}
        aria-expanded={!collapsed} onClick={() => setCollapsed(!collapsed)} />}
      {onClose && <IconButton size="sm" icon="close" label="关闭图纸检查" onClick={onClose} />}
    </header>
    {!entities ? <p role="status">{result?.error || "正在读取图元…"}</p> :
      <div className="dock-body" hidden={collapsed}>
        {!inspecting && <div className="dock-browser">
          <div className="dock-controls">
            <label className="dock-search">
              <Icon name="search" />
              <input type="search" aria-label={components ? "搜索图中组件" : "搜索图元"}
                placeholder={components ? "组件名称、来源或编号" : "搜索图元、编号或文字"}
                value={search} onChange={e => updateSearch(e.target.value)} />
            </label>
            {!components && <>
              <select aria-label="图元图层" title={layer || "全部图层"} value={layer} onChange={e => selectLayer(e.target.value)}>
                <option value="">全部图层</option>{options.layers.map(value => <option key={value}>{value}</option>)}
              </select>
              <select aria-label="图元类型" value={type} onChange={e => { setType(e.target.value); setPage(0); }}>
                <option value="">全部类型</option>{options.types.map(value => <option key={value} value={value}>{types[value] || value}</option>)}
              </select>
            </>}
          </div>
          {components ? <DrawingComponentList groups={matched} current={current} svg={result.svgSource}
            searching={Boolean(search)} locate={entity => {setListOnly(false); locateComponent(entity);}} /> :
          visible.length > 0 ? <>
            <ul ref={list} className="entity-list" data-tutorial-target="entity-list">
              {visible.slice(currentPage * pageSize, (currentPage + 1) * pageSize).map(({ entity, index }) =>
                <li key={entity.handle || index}><button type="button" aria-pressed={selected === index}
                  onClick={() => {setListOnly(false);onSelect(index);}}>
                  <Icon name={glyph(entity)} />
                  <strong>{types[entity.type] || entity.type}</strong>
                  <code>#{entity.handle || index + 1}</code>
                  <small title={entity.layer || undefined}>{entity.layer || "—"}</small>
                </button></li>)}
            </ul>
            <div className="dock-page">
              <span role="status">{currentPage * pageSize + 1}–{Math.min((currentPage + 1) * pageSize, visible.length)} / {visible.length}</span>
              {lastPage > 0 && <>
                <IconButton icon="chevron" label="上一页" size="sm" disabled={!currentPage} onClick={() => setPage(currentPage - 1)} />
                <IconButton icon="chevron" label="下一页" size="sm" disabled={currentPage === lastPage} onClick={() => setPage(currentPage + 1)} />
              </>}
            </div>
          </> : <EmptyState icon={null} title="没有匹配的图元"
            action={(query || layer || type) && <Button size="sm" onClick={() => selectLayer("")}>清除筛选</Button>} />}
        </div>}
        {inspecting && <section key={current.handle || selected} className="dock-detail" data-tutorial-target="entity-detail" aria-label="当前图元">
          <div className="dock-title">
            <Icon name={glyph(current)} /><strong title={title}>{title}</strong><code>#{current.handle}</code>
            {current.handle && openInChat && <Button size="sm" variant="primary" icon={referenced ? "check" : "clip"}
              disabled={referenced} data-tutorial-target="entity-reference" onClick={() => openInChat(current,title)}>
              {referenced ? "已引用" : "引用到对话"}</Button>}
          </div>
          <div className="dock-data" tabIndex={0} aria-label="图元属性与依据">
            <div className="dock-meta">
              <span>图层　{current.layer || "—"}</span>
              {current.colorIndex != null && <span>{current.colorIndex === 256 ?
                "随层 " + (current.layerColor ?? "未解析") : current.colorIndex === 0 ? "随块" : "索引色 " + current.colorIndex}</span>}
              {component && <span>{component.origin}</span>}
              <span className="dock-actions">
                {current.layer && <button type="button" onClick={() => selectLayer(layer === current.layer ? "" : current.layer)}>
                  {layer === current.layer ? "全部图层" : "只看此图层"}</button>}
              </span>
            </div>
            {current.text && <p className="dock-text">{current.text}</p>}
            {inspection && <section className="cad-evidence" aria-label="图纸依据">
              {Number.isFinite(inspection.diameter) && <div className="dock-measure">回读直径 <strong>Ø{inspection.diameter} {inspection.unit}</strong></div>}
              {inspection.checks.map(check => <p key={check.id} data-pass={check.passed}>
                {check.passed === true ? "✓ 本项通过" : check.passed === false ? "△ 未通过" : "待核对"}
                {["string","number"].includes(typeof check.actual) && " · " + check.actual}</p>)}
              {inspection.rows.length > 0 && <details className="dock-sources">
                <summary>参数依据 · {inspection.rows.length} 项</summary>
                {inspection.rows.map(row => <div key={row.id}>
                  <strong>{row.label} · {row.status === "resolved" ? [row.value,row.unit].join(" ") : "待核对"}</strong>
                  <small>{row.originLabel}</small>
                  {row.evidence?.map((s,i) => <p key={i}>{[s.path,s.location,s.cell || s.locator].filter(Boolean).join(" · ")}</p>)}
                </div>)}
              </details>}
              {!inspection.rows.length && !component && <small>未关联独立资料参数</small>}
            </section>}
            {properties.length > 0 && <details className="entity-properties">
              <summary>详细属性</summary>
              <dl aria-label="图元详细属性">{properties.map(([key, value]) =>
                <div key={key}><dt>{labels[key]}</dt><dd><PropertyValue value={value} coordinates={coordinateFields.has(key)} /></dd></div>)}</dl>
            </details>}
          </div>
        </section>}
      </div>}
  </aside>;
}
