"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { cadDisplayCategory, cadEntityVisible, defaultCadDisplay } from "./cad-drawing-tools";
import EntityInspector, { entityShape } from "./entity-inspector";

const noHighlights = [];
function isTextEntity(entity) {
  return ["TEXT", "MTEXT", "AcDbText", "AcDbMText"].includes(String(entity.type || ""));
}
function isTechnicalNote(entity) {
  return isTextEntity(entity) && cadDisplayCategory(entity) === "technicalNotes";
}
function technicalNotesViewBox(notes) {
  const boxes = notes.map(entity => {
    const point = entity.insertionPoint || entity.startPoint;
    const height = Math.max(Number(entity.textHeight) || 3, 1);
    if (!point || !Number.isFinite(point.x) || !Number.isFinite(point.y)) return null;
    const width = Math.max(String(entity.text || "").length * height * 0.68, height);
    const y = -point.y;
    return { left: point.x, right: point.x + width, top: y - height * 1.3, bottom: y + height * 0.7 };
  }).filter(Boolean);
  if (!boxes.length) return null;
  const left = Math.min(...boxes.map(box => box.left)) - 4;
  const right = Math.max(...boxes.map(box => box.right)) + 4;
  const top = Math.min(...boxes.map(box => box.top)) - 4;
  const bottom = Math.max(...boxes.map(box => box.bottom)) + 4;
  return `${left} ${top} ${Math.max(right - left, 1)} ${Math.max(bottom - top, 1)}`;
}

export default function DwgPreview({ file, highlights = noHighlights, inspector, displayFilters }) {
  const [result, setResult] = useState({});
  const [zoom, setZoom] = useState(100);
  const [inspect, setInspect] = useState(false);
  const [focusMode, setFocusMode] = useState(null);
  const [internalSelection, setInternalSelection] = useState(null);
  const [internalLayer, setInternalLayer] = useState("");
  const canvasRef = useRef(null);
  const dragRef = useRef(null);
  const movedRef = useRef(false);
  const selected = inspector ? inspector.selected : internalSelection;
  const onSelect = inspector ? inspector.onSelect : setInternalSelection;
  const onResult = inspector?.onResult;
  const layer = inspector ? inspector.layer : internalLayer;
  const filters = displayFilters || defaultCadDisplay;
  const visibleEntities = useMemo(() => (result.entities || []).filter(entity => cadEntityVisible(entity, filters, layer)),
    [result.entities, filters, layer]);
  const technicalNotes = useMemo(() => visibleEntities.filter(isTechnicalNote), [visibleEntities]);
  const viewBox = (focusMode === "notes" && technicalNotesViewBox(technicalNotes)) || result.viewBox;
  const displayResult = useMemo(() => ({ entities: visibleEntities, allEntities: result.entities,
    total: visibleEntities.length, error: result.error, renderNote: result.renderNote }), [result.entities, result.error, result.renderNote, visibleEntities]);
  const hitShapes = useMemo(() => visibleEntities.map((entity, index) => {
    const shape = entityShape(entity);
    if (!shape) return null;
    const { tag: Shape, ...props } = shape;
    return <Shape key={index} {...props} data-entity={index} className="dwg-hit-shape" vectorEffect="non-scaling-stroke" />;
  }), [visibleEntities]);
  const { tag: SelectedShape, ...selectedShapeProps } = visibleEntities[selected] && entityShape(visibleEntities[selected]) || {};

  useEffect(() => {
    onResult?.(displayResult);
    return () => onResult?.(null);
  }, [onResult, displayResult]);
  useEffect(() => { onSelect(null); }, [displayFilters, layer, onSelect]);
  useEffect(() => { setFocusMode(null); }, [layer]);
  useEffect(() => {
    setResult({});
    setZoom(100);
    setInspect(false);
    setFocusMode(null);
    setInternalSelection(null);
    setInternalLayer("");
    if (!file) return;
    if (file.size > 50_000_000) {
      setResult({ error: "DWG 超出 50 MB 预览上限。" });
      return;
    }
    const worker = new Worker("/dwg-worker.js?v=linetypes", { type: "module" });
    let active = true;
    const timeout = setTimeout(() => {
      worker.terminate();
      setResult({ error: "DWG 解析超时，请尝试较小的图纸。" });
    }, 30_000);
    function finish(message) {
      if (!active) return;
      clearTimeout(timeout);
      worker.terminate();
      setResult(message);
    }
    worker.onmessage = ({ data }) => {
      if (data.svg) {
        finish({ ...data, svgSource: data.svg, svg: undefined, url: null });
      } else finish(data);
    };
    worker.onerror = () => finish({ error: "DWG 解析器加载失败，请刷新后重试。" });
    file.arrayBuffer().then(buffer => {
      if (active) worker.postMessage({ buffer, highlights }, [buffer]);
    }).catch(() => finish({ error: "无法读取 DWG 文件。" }));
    return () => {
      active = false;
      clearTimeout(timeout);
      worker.terminate();
    };
  }, [file, JSON.stringify(highlights)]);

  useEffect(() => {
    if (!result.svgSource || !result.entities) return;
    const visibleHandles = new Set(visibleEntities.map(entity => String(entity.handle || "")).filter(Boolean));
    const hiddenHandles = new Set(result.entities.map(entity => entity.handle).filter(Boolean).map(String)
      .filter(handle => !visibleHandles.has(handle)));
    const document = new DOMParser().parseFromString(result.svgSource, "image/svg+xml");
    document.documentElement.setAttribute("preserveAspectRatio", "xMinYMin meet");
    if (viewBox) document.documentElement.setAttribute("viewBox", viewBox);
    const groups = new Map(Array.from(document.getElementsByTagName("g"), node => [node.getAttribute("id"), node]));
    for (const handle of hiddenHandles) groups.get(handle)?.remove();
    const hiddenHighlights = new Set([...hiddenHandles].map(handle => handle.toUpperCase()));
    const visibleHighlights = new Set([...visibleHandles].map(handle => handle.toUpperCase()));
    for (const highlight of document.querySelectorAll("[data-dwg-highlight]")) {
      const handle = highlight.getAttribute("data-dwg-highlight").toUpperCase();
      if (hiddenHighlights.has(handle) || (layer && !visibleHighlights.has(handle))) highlight.remove();
    }
    const svg = new XMLSerializer().serializeToString(document.documentElement);
    setResult(current => current.svgSource === result.svgSource ? { ...current, svgDisplay: svg } : current);
  }, [result.svgSource, result.entities, layer, visibleEntities, viewBox]);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || !result.svgDisplay) return;
    const pending = dragRef.current?.zoomAnchor;
    if (!pending) return;
    requestAnimationFrame(() => {
      const factor = zoom / pending.zoom;
      canvas.scrollLeft = pending.left * factor - pending.x;
      canvas.scrollTop = pending.top * factor - pending.y;
      dragRef.current = null;
    });
  }, [zoom, result.svgDisplay]);

  function zoomAt(next, x, y) {
    const canvas = canvasRef.current;
    if (!canvas) return;
    dragRef.current = { zoomAnchor: { zoom, left: canvas.scrollLeft + x, top: canvas.scrollTop + y, x, y } };
    setZoom(next);
  }

  function focusSelectedText() {
    const entity = visibleEntities[selected];
    if (!entity || !["TEXT", "MTEXT"].includes(entity.type)) return;
    const canvas = canvasRef.current;
    if (!canvas || !entity.handle) return;
    const nextZoom = Math.max(100, Math.min(2400, Math.round(zoom * 2)));
    setZoom(nextZoom);
    requestAnimationFrame(() => {
      const group = [...canvas.querySelectorAll(".dwg-vector-preview g[id]")]
        .find(node => node.id === String(entity.handle));
      if (!group) return;
      const bounds = group.getBoundingClientRect();
      const canvasBounds = canvas.getBoundingClientRect();
      canvas.scrollLeft += bounds.left + bounds.width / 2 - canvasBounds.left - canvas.clientWidth / 2;
      canvas.scrollTop += bounds.top + bounds.height / 2 - canvasBounds.top - canvas.clientHeight / 2;
    });
  }

  function focusTechnicalNotes() {
    setFocusMode(mode => mode === "notes" ? null : "notes");
    setZoom(100);
    dragRef.current = null;
  }

  if (!file || result.error || !result.entities) return <p className="preview-message" role="status">
    {result.error || (file ? "正在解析 DWG…" : "选择 DWG 文件，或从工作区列表中点击图纸。")}
  </p>;
  return <div className="dwg-view">
    {highlights.length > 0 && <p className="highlight-legend">橙色轮廓为本任务修改目标（{new Set(highlights.map(row => row.handle)).size} 个实体）。图块以整体包围框定位。</p>}
    <div className="dwg-toolbar" aria-label="DWG 缩放">
      {!inspector && <button className="dwg-inspector-toggle" aria-expanded={inspect}
        onClick={() => setInspect(!inspect)}>图元信息（{result.total}）</button>}
      {visibleEntities[selected] && ["TEXT", "MTEXT"].includes(visibleEntities[selected].type) &&
        <button className="dwg-focus-text" type="button" onClick={focusSelectedText}>放大所选文字</button>}
      {technicalNotes.length > 0 && <button className="dwg-focus-text" type="button" aria-pressed={focusMode === "notes"}
        onClick={focusTechnicalNotes}>{focusMode === "notes" ? "返回整图" : `技术说明聚焦（${technicalNotes.length}）`}</button>}
      {result.svgDisplay && <>
      <button aria-label="缩小图纸" disabled={zoom <= 25} onClick={() => zoomAt(Math.max(25, zoom - 25), 0, 0)}>−</button>
      <button aria-label="重置缩放" title="重置缩放" onClick={() => { dragRef.current = null; setZoom(100); }}>{zoom}%</button>
      <button aria-label="放大图纸" disabled={zoom >= 2400} onClick={() => zoomAt(Math.min(2400, zoom + 25), 0, 0)}>＋</button>
      </>}
    </div>
    {technicalNotes.length > 0 && <details className="dwg-readable-notes" open>
      <summary>技术说明（{technicalNotes.length}）</summary>
      <ol>{technicalNotes.map(entity => <li key={entity.handle || entity.text}>{entity.text}</li>)}</ol>
    </details>}
    {inspect && <EntityInspector result={displayResult} selected={selected} onSelect={onSelect}
      layer={internalLayer} onLayerChange={setInternalLayer} />}
    <div className="dwg-canvas" ref={canvasRef} onWheel={event => {
      if (!result.svgDisplay || event.ctrlKey || event.metaKey) return;
      event.preventDefault();
      const rect = event.currentTarget.getBoundingClientRect();
      const next = Math.max(25, Math.min(2400, Math.round((zoom * (event.deltaY < 0 ? 1.15 : 1 / 1.15)) / 5) * 5));
      zoomAt(next, event.clientX - rect.left, event.clientY - rect.top);
    }} onPointerDown={event => {
      if (event.button !== 0 || !result.svgDisplay) return;
      movedRef.current = false;
      dragRef.current = { x: event.clientX, y: event.clientY, left: event.currentTarget.scrollLeft,
        top: event.currentTarget.scrollTop, zoomAnchor: null };
      event.currentTarget.setPointerCapture(event.pointerId);
    }} onPointerMove={event => {
      const drag = dragRef.current;
      if (!drag || drag.zoomAnchor) return;
      const dx = event.clientX - drag.x, dy = event.clientY - drag.y;
      if (Math.abs(dx) + Math.abs(dy) > 3) movedRef.current = true;
      if (movedRef.current) {
        event.currentTarget.scrollLeft = drag.left - dx;
        event.currentTarget.scrollTop = drag.top - dy;
      }
    }} onPointerUp={() => {
      if (dragRef.current && !dragRef.current.zoomAnchor) dragRef.current = null;
    }} onPointerCancel={() => { dragRef.current = null; }} onClickCapture={event => {
      if (movedRef.current) { event.stopPropagation(); movedRef.current = false; }
    }}>
      {result.svgDisplay ? <div className="dwg-image-stack" style={{ width: `${zoom}%`, height: `${zoom}%` }}>
        <div className="dwg-vector-preview" role="img" aria-label={file.name} dangerouslySetInnerHTML={{ __html: result.svgDisplay }} />
        {viewBox && <svg className="dwg-pick-layer" viewBox={viewBox} preserveAspectRatio="xMinYMin meet"
          fill="none" aria-label="图元定位" onClick={event => {
            const index = event.target.getAttribute("data-entity");
            if (index !== null) onSelect(Number(index));
          }}>
          {hitShapes}
          {SelectedShape && <SelectedShape {...selectedShapeProps} data-entity={selected}
            className="dwg-selected-shape" vectorEffect="non-scaling-stroke" />}
        </svg>}
      </div> : <p className="preview-message" role="status">{result.renderNote}</p>}
    </div>
  </div>;
}
