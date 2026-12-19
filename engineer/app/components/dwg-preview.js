"use client";

import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from "react";
import { parseDwgSvg } from "../lib/dwg-svg.mjs";
import { dimensionFit, dimensionObstacles } from "../lib/dwg-dimension-fit.mjs";
import { cadDisplayCategory, cadEntityVisible, defaultCadDisplay } from "./cad-drawing-tools";
import EntityInspector, { entityShape } from "./entity-inspector";
import Button from "./ui/button";
import IconButton from "./ui/icon-button";
import Icon from "./ui-icon";
import EmptyState from "./ui/empty-state";

// The forgiving hit area often covers multiple concentric circles. Prefer the
// closest actual edge, without changing pointer targets during hover.
function pickEdge(event) {
  const {clientX:x,clientY:y,currentTarget:overlay,target} = event;
  const hits = document.elementsFromPoint(x,y).filter(n =>
    n.ownerSVGElement === overlay && n.classList.contains("dwg-hit-shape"));
  if (hits.length < 2) return target.getAttribute("data-entity");
  const points = hits.map(shape => new DOMPoint(x,y).matrixTransform(shape.getScreenCTM().inverse()));
  try {
    for (const width of [1,2,4,7,10]) {
      for (const shape of hits) shape.style.strokeWidth = String(width);
      const index = hits.findIndex((shape,i) => shape.isPointInStroke(points[i]));
      if (index >= 0) return hits[index].dataset.entity;
    }
  } finally {
    for (const shape of hits) shape.style.removeProperty("stroke-width");
  }
  return target.getAttribute("data-entity");
}

export function enhanceDimensions(svg, entities) {
  const handles = new Set(entities.filter(e => e.type === "DIMENSION").map(e => String(e.handle)));
  const labels = new Set();
  const blocks = new Set();
  for (const group of svg.querySelectorAll("g[data-dwg-handle]")) {
    if (!handles.has(group.dataset.dwgHandle)) continue;
    blocks.add(group);
    for (const text of group.querySelectorAll("text[font-size]")) labels.add(text);
    for (const use of group.querySelectorAll("use[href]")) {
      const block = svg.getElementById(use.getAttribute("href").slice(1));
      if (block) blocks.add(block);
      for (const text of block?.querySelectorAll("text[font-size]") ?? []) labels.add(text);
    }
  }
  if (!labels.size) return;
  const edges = dimensionObstacles(entities);
  for (const block of blocks) {
    for (const line of block.querySelectorAll("line")) {
      edges.push([{x:line.x1.baseVal.value,y:line.y1.baseVal.value},
        {x:line.x2.baseVal.value,y:line.y2.baseVal.value}, 0, true]);
    }
  }
  const fits = new Map(), transforms = new Map();
  const context = document.createElement("canvas").getContext("2d");
  if (context) context.font = '600 100px "Microsoft YaHei", SimHei, sans-serif';
  // Stacked dimension chains share an axis. Reserve a gap between rows.
  const stacks = new Map(), clearance = new Map();
  for (const text of labels) {
    const rotation = text.parentElement.getAttribute("transform") || "";
    const angle = rotation ? Number(/^rotate\(([^ ]+)/.exec(rotation)?.[1]) * Math.PI/180 : 0;
    const size = Number(text.getAttribute("font-size"));
    if (Number.isFinite(angle) && size > 0 && text.getAttribute("text-anchor") === "middle" &&
        text.parentElement.getAttribute("dominant-baseline") === "central") {
      const width = (context ? context.measureText(text.textContent).width/100 : text.textContent.length) + .3;
      fits.set(text, dimensionFit({ x:Number(text.getAttribute("x")), y:Number(text.getAttribute("y")),
        size, width, angle }, edges, svg.viewBox.baseVal));
      transforms.set(text, text.parentElement.getAttribute("transform"));
    }
    const vertical = /^rotate\((90|-90|270)\s/.test(rotation);
    if (rotation && !vertical) continue;
    const key = (vertical ? "v" : "h") + Math.round(Number(text.getAttribute(vertical ? "y" : "x")) * 1e5);
    if (!stacks.has(key)) stacks.set(key, []);
    stacks.get(key).push({ text, pos: Number(text.getAttribute(vertical ? "x" : "y")) });
  }
  for (const rows of stacks.values()) {
    rows.sort((a, b) => a.pos - b.pos);
    rows.forEach(({ text, pos }, i) => clearance.set(text, Math.min(
      pos - (rows[i - 1]?.pos ?? -Infinity), (rows[i + 1]?.pos ?? Infinity) - pos
    ) * 0.9));
  }
  function resize() {
    const scale = svg.getScreenCTM()?.a;
    if (!(scale > 0)) return;
    for (const text of labels) {
      const size = Number(text.getAttribute("font-size"));
      const desired = Math.min(size * 4, 12 / scale, clearance.get(text) ?? Infinity);
      const fit = desired > size && fits.get(text)?.(desired);
      if (fit) {
        const transform = transforms.get(text);
        text.parentElement.setAttribute("transform", `translate(${fit.dx} ${fit.dy}) ${transform || ""}`);
        text.style.fontSize = fit.font + "px";
        text.classList.add("dwg-readable-dimension");
      } else restore(text);
    }
  }
  function restore(text) {
    if (transforms.has(text)) {
      const transform = transforms.get(text);
      if (transform === null) text.parentElement.removeAttribute("transform");
      else text.parentElement.setAttribute("transform", transform);
    }
    text.style.removeProperty("font-size");
    text.classList.remove("dwg-readable-dimension");
  }
  resize();
  const observer = new ResizeObserver(resize);
  observer.observe(svg);
  return () => { observer.disconnect(); labels.forEach(restore); };
}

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

export default function DwgPreview({ file, highlights = noHighlights, inspector, displayFilters, componentResources }) {
  const [result, setResult] = useState({});
  const [zoom, setZoom] = useState(100);
  const [readDimensions, setReadDimensions] = useState(true);
  const zoomMenu = useId();
  const [inspect, setInspect] = useState(false);
  const [focusMode, setFocusMode] = useState(null);
  const [retry, setRetry] = useState(0);
  const [internalSelection, setInternalSelection] = useState(null);
  const [internalLayer, setInternalLayer] = useState("");
  const [internalLocateVersion, setInternalLocateVersion] = useState(0);
  const canvasRef = useRef(null);
  const paperRef = useRef(null);
  const vectorRef = useRef(null);
  const zoomAnchor = useRef(null);
  // Preserve the model point in the centre when the inspector or a side panel changes width.
  useLayoutEffect(() => {
    const canvas = canvasRef.current, paper = paperRef.current;
    if (!canvas || !paper) return;
    let center, width, height;
    const remember = () => {
      const a = canvas.getBoundingClientRect(), b = paper.getBoundingClientRect();
      if (!b.width || !b.height) return;
      width = a.width; height = a.height;
      center = [(a.left + width/2 - b.left)/b.width, (a.top + height/2 - b.top)/b.height];
    };
    const observer = new ResizeObserver(() => {
      const a = canvas.getBoundingClientRect(), b = paper.getBoundingClientRect();
      if (center && a.width && a.height && (width !== a.width || height !== a.height)) {
        canvas.scrollLeft += b.left + center[0]*b.width - a.left - a.width/2;
        canvas.scrollTop += b.top + center[1]*b.height - a.top - a.height/2;
      }
      remember();
    });
    remember();
    observer.observe(canvas);
    canvas.addEventListener("scroll", remember);
    return () => { observer.disconnect(); canvas.removeEventListener("scroll",remember); };
  }, [result.svgDisplay,zoom]);
  const dragRef = useRef(null);
  const movedRef = useRef(false);
  const selected = inspector ? inspector.selected : internalSelection;
  const onSelect = inspector ? inspector.onSelect : setInternalSelection;
  const onResult = inspector?.onResult;
  const layer = inspector ? inspector.layer : internalLayer;
  const locateVersion = inspector?.componentLocateVersion ?? internalLocateVersion;
  const locateInternal = useCallback(index => {
    setInternalSelection(index);
    setInternalLocateVersion(version => version + 1);
  }, []);
  const {dimensions,viewLabels,titleBlock,technicalNotes: showNotes} = displayFilters || defaultCadDisplay;
  const filters = useMemo(() => ({dimensions,viewLabels,titleBlock,technicalNotes:showNotes}),
    [dimensions,viewLabels,titleBlock,showNotes]);
  const visibleEntities = useMemo(() => (result.entities || []).filter(entity => cadEntityVisible(entity, filters, layer)),
    [result.entities, filters, layer]);
  const technicalNotes = useMemo(() => (result.entities || []).filter(isTechnicalNote), [result.entities]);
  const notesVisible = filters.technicalNotes !== false;
  const notesViewBox = useMemo(() => technicalNotesViewBox(visibleEntities.filter(isTechnicalNote)), [visibleEntities]);
  const notesFocused = focusMode === "notes" && Boolean(notesViewBox);
  const viewBox = (notesFocused && notesViewBox) || result.viewBox;
  const [, , drawingWidth, drawingHeight] = viewBox?.trim().split(/\s+/).map(Number) ?? [];
  const aspectRatio = drawingWidth > 0 && drawingHeight > 0 ? drawingWidth / drawingHeight : 1;
  const displayResult = useMemo(() => ({ entities: result.entities ? visibleEntities : undefined, allEntities: result.entities, svgSource: result.svgSource, sheetBox: result.viewBox,
    total: visibleEntities.length, error: result.error, renderNote: result.renderNote }), [result.entities, result.svgSource, result.viewBox, result.error, result.renderNote, visibleEntities]);
  const hitShapes = useMemo(() => visibleEntities.map((entity, index) => {
    const shape = entityShape(entity);
    if (!shape) return null;
    const { tag: Shape, ...props } = shape;
    return <Shape key={index} {...props} data-entity={index} className="dwg-hit-shape" vectorEffect="non-scaling-stroke" />;
  }), [visibleEntities]);
  const { tag: SelectedShape, ...selectedShapeProps } = visibleEntities[selected] && entityShape(visibleEntities[selected]) || {};
  const selectedHandle = !SelectedShape && visibleEntities[selected]?.handle;
  const pick = inspector?.pick ?? onSelect;
  const related = inspector?.related || [];

  useEffect(() => {
    onResult?.(displayResult);
    return () => onResult?.(null);
  }, [onResult, displayResult]);
  useEffect(() => { onSelect(null); }, [filters.dimensions,filters.viewLabels,filters.titleBlock,filters.technicalNotes,layer,onSelect]);
  useEffect(() => { setFocusMode(null); }, [layer, notesVisible]);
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
    const worker = new Worker("/dwg-worker.js?v=paper-3", { type: "module" });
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
      const { svg, weights, ...drawing } = data;
      if (svg === undefined) return finish(drawing);
      const svgSource = parseDwgSvg(svg, drawing.entities, drawing.inherited, weights);
      if (!svgSource) return finish({ error: "图纸已读取，但生成的 SVG 无法显示。可以尝试重新解析或在 CAD 中另存后再打开。" });
      finish({ ...drawing, svgSource, viewBox: svgSource.getAttribute("viewBox") });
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
  }, [file, JSON.stringify(highlights), retry]);

  useEffect(() => {
    if (!result.svgSource || !result.entities) return;
    const visibleHandles = new Set(visibleEntities.map(entity => String(entity.handle || "")).filter(Boolean));
    const hiddenHandles = new Set(result.entities.map(entity => entity.handle).filter(Boolean).map(String)
      .filter(handle => !visibleHandles.has(handle)));
    const svg = result.svgSource.cloneNode(true);
    svg.setAttribute("preserveAspectRatio", "xMinYMin meet");
    if (viewBox) svg.setAttribute("viewBox", viewBox);
    for (const group of svg.querySelectorAll("g[data-dwg-handle]")) {
      if (hiddenHandles.has(group.getAttribute("data-dwg-handle"))) group.remove();
    }
    const hiddenHighlights = new Set([...hiddenHandles].map(handle => handle.toUpperCase()));
    const visibleHighlights = new Set([...visibleHandles].map(handle => handle.toUpperCase()));
    for (const highlight of svg.querySelectorAll("[data-dwg-highlight]")) {
      const handle = highlight.getAttribute("data-dwg-highlight").toUpperCase();
      if (hiddenHighlights.has(handle) || (layer && !visibleHighlights.has(handle))) highlight.remove();
    }
    setResult(current => current.svgSource === result.svgSource ? { ...current, svgDisplay: svg } : current);
  }, [result.svgSource, result.entities, layer, visibleEntities, viewBox]);

  useLayoutEffect(() => {
    // Mount the validated SVG tree without parsing it again as HTML.
    const svg = result.svgDisplay;
    if (!svg || !vectorRef.current) return;
    vectorRef.current.replaceChildren(svg);
    // Sparse linework is hard to hit at sheet scale. Give each inserted symbol
    // its own transparent pick area, leaving the original block definition intact.
    const inserts = new Set(result.entities.filter(e => e.type === "INSERT").map(e => e.handle));
    if (inserts.size) {
      for (const group of svg.querySelectorAll("g[data-dwg-handle]")) {
        if (!inserts.has(group.dataset.dwgHandle) || group.closest("defs") || group.querySelector(".cad-block-hit")) continue;
        const {x,y,width,height} = group.getBBox();
        if (!(width > 0 && height > 0) || width * height > svg.viewBox.baseVal.width * svg.viewBox.baseVal.height * .25) continue;
        const hit = document.createElementNS("http://www.w3.org/2000/svg","rect");
        for (const [key,value] of Object.entries({x,y,width,height})) hit.setAttribute(key,String(value));
        hit.setAttribute("class","cad-block-hit");
        group.prepend(hit);
      }
    }
    // Some exporters include invisible formatting codes in the text extent.
    // Fit the complete rendered sheet once, before hiding any layers.
    if (result.fitted || !inspector?.modelHandles || layer || focusMode || visibleEntities.length !== result.total) return;
    const {x,y,width,height} = svg.getBBox();
    if (width <= 0 || height <= 0 || !Number.isFinite(width+height+x+y)) return;
    const box = svg.viewBox.baseVal;
    const margin = Math.max(width,height)*.012;
    if (box.width < width*1.08 && box.height < height*1.08) return;
    const fitted = [x-margin,y-margin,width+2*margin,height+2*margin].join(" ");
    if (svg.querySelectorAll("g[data-dwg-handle]").length < 2) return;
    setResult(current => current.svgDisplay === svg ? {...current, fitted:true, viewBox:fitted} : current);
  }, [result.svgDisplay]);

  // Only change the mounted preview. Keep the original glyph sizes for zoom,
  // layer switches and print. Native dimension text lives inside SVG blocks.
  useLayoutEffect(() => {
    const svg = vectorRef.current?.firstElementChild;
    if (!svg || !readDimensions || !result.svgDisplay) return;
    return enhanceDimensions(svg, result.entities);
  }, [result.svgDisplay, readDimensions]);

  useLayoutEffect(() => {
    const canvas = canvasRef.current;
    const anchor = zoomAnchor.current;
    if (!canvas || !paperRef.current || !anchor) return;
    const bounds = canvas.getBoundingClientRect();
    const paper = paperRef.current.getBoundingClientRect();
    canvas.scrollLeft += paper.left + anchor.u * paper.width - bounds.left - anchor.x;
    canvas.scrollTop += paper.top + anchor.v * paper.height - bounds.top - anchor.y;
    zoomAnchor.current = null;
  }, [zoom]);

  useLayoutEffect(() => {
    const canvas = canvasRef.current;
    const target = inspector?.auditHandle || selectedHandle;
    if (!target || !canvas || !result.svgDisplay) return;
    const group = Array.from(paperRef.current?.querySelectorAll(".dwg-vector-preview g[data-dwg-handle]") ?? [])
      .find(node => node.getAttribute("data-dwg-handle") === String(target));
    if (!group) return;
    let box;
    try { box = group.getBBox(); }
    catch { return; }
    const { x, y, width, height } = box;
    if (![x, y, width, height].every(Number.isFinite) || (!width && !height)) return;
    const padding = Math.max(width, height) * 0.035;
    const outline = document.createElementNS("http://www.w3.org/2000/svg", "rect");
    for (const [key, value] of Object.entries({ x: x - padding, y: y - padding,
      width: width + 2 * padding, height: height + 2 * padding })) outline.setAttribute(key, String(value));
    outline.setAttribute("class", inspector?.auditHandle ? "dwg-audit-highlight" : "dwg-component-highlight");
    outline.setAttribute("vector-effect", "non-scaling-stroke");
    group.append(outline);
    const bounds = outline.getBoundingClientRect(), viewport = canvas.getBoundingClientRect();
    if (bounds.left < viewport.left || bounds.right > viewport.right || bounds.top < viewport.top || bounds.bottom > viewport.bottom) {
      canvas.scrollBy({ left: (bounds.left + bounds.right - viewport.left - viewport.right) / 2,
        top: (bounds.top + bounds.bottom - viewport.top - viewport.bottom) / 2 });
    }
    return () => outline.remove();
  }, [result.svgDisplay, selectedHandle, locateVersion, inspector?.auditHandle]);

  const zoomAt = useCallback((next, x, y) => {
    const canvas = canvasRef.current;
    const paper = paperRef.current?.getBoundingClientRect();
    if (!canvas || !paper?.width || !paper.height || next === zoom) return;
    const bounds = canvas.getBoundingClientRect();
    const anchorX = x ?? canvas.clientWidth / 2;
    const anchorY = y ?? canvas.clientHeight / 2;
    zoomAnchor.current = {
      x: anchorX, y: anchorY,
      u: (bounds.left + anchorX - paper.left) / paper.width,
      v: (bounds.top + anchorY - paper.top) / paper.height,
    };
    setZoom(next);
  }, [zoom]);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || !result.svgDisplay) return;
    function handleWheel(event) {
      if (event.ctrlKey || event.metaKey) return;
      event.preventDefault();
      const rect = canvas.getBoundingClientRect();
      const next = Math.max(25, Math.min(2400, Math.round((zoom * (event.deltaY < 0 ? 1.15 : 1 / 1.15)) / 5) * 5));
      zoomAt(next, event.clientX - rect.left, event.clientY - rect.top);
    }
    canvas.addEventListener("wheel", handleWheel, { passive: false });
    return () => canvas.removeEventListener("wheel", handleWheel);
  }, [result.svgDisplay, zoom, zoomAt]);

  function resetZoom() {
    zoomAnchor.current = null;
    canvasRef.current?.scrollTo(0, 0);
    setZoom(100);
  }

  function fitModel() {
    const svg = vectorRef.current?.firstElementChild, canvas = canvasRef.current;
    if (!svg || !canvas) return;
    const handles = new Set(inspector.modelHandles.map(([,handle]) => handle.toUpperCase()));
    const groups = [...svg.querySelectorAll("g[data-dwg-handle]")].filter(g =>
      !g.closest("defs") && handles.has(g.dataset.dwgHandle.toUpperCase()));
    const rects = groups.map(g => g.getBoundingClientRect()).filter(b => b.width || b.height);
    if (!rects.length) return;
    const bounds = rects.reduce((a,b) => ({left: Math.min(a.left,b.left), top: Math.min(a.top,b.top),
      right: Math.max(a.right,b.right), bottom: Math.max(a.bottom,b.bottom)}));
    const paper = paperRef.current.getBoundingClientRect();
    const u = ((bounds.left+bounds.right)/2-paper.left)/paper.width;
    const v = ((bounds.top+bounds.bottom)/2-paper.top)/paper.height;
    const next = Math.floor(zoom * .88 * Math.min(canvas.clientWidth/(bounds.right-bounds.left),
      (canvas.clientHeight-60)/(bounds.bottom-bounds.top)));
    setZoom(Math.min(2400,Math.max(100,next)));
    requestAnimationFrame(() => {
      if (!paperRef.current) return;
      const b = paperRef.current.getBoundingClientRect(), a = canvas.getBoundingClientRect();
      canvas.scrollLeft += b.left + u*b.width - a.left - canvas.clientWidth/2;
      canvas.scrollTop += b.top + v*b.height - a.top - (canvas.clientHeight-50)/2;
    });
  }

  function focusSelectedText() {
    const entity = visibleEntities[selected];
    if (!entity || !["TEXT", "MTEXT"].includes(entity.type)) return;
    const canvas = canvasRef.current;
    if (!canvas || !entity.handle) return;
    const nextZoom = Math.max(100, Math.min(2400, Math.round(zoom * 2)));
    setZoom(nextZoom);
    requestAnimationFrame(() => {
      const group = [...canvas.querySelectorAll(".dwg-vector-preview g[data-dwg-handle]")]
        .find(node => node.getAttribute("data-dwg-handle") === String(entity.handle));
      if (!group) return;
      const bounds = group.getBoundingClientRect();
      const canvasBounds = canvas.getBoundingClientRect();
      canvas.scrollLeft += bounds.left + bounds.width / 2 - canvasBounds.left - canvas.clientWidth / 2;
      canvas.scrollTop += bounds.top + bounds.height / 2 - canvasBounds.top - canvas.clientHeight / 2;
    });
  }

  function focusTechnicalNotes() {
    setFocusMode(mode => mode === "notes" ? null : "notes");
    resetZoom();
  }

  if (result.error) return <EmptyState icon="alert" title="无法预览 DWG" description={result.error}
    action={file?.size <= 50_000_000 && <Button size="sm" icon="refresh"
      onClick={() => { setResult({}); setRetry(count => count + 1); }}>重新解析</Button>} />;
  if (!file || !result.entities) return <p className="preview-message" role="status">
    {file ? "正在解析 DWG…" : "选择 DWG 文件，或从工作区列表中点击图纸。"}
  </p>;
  return <div className="dwg-view">
    {highlights.length > 0 && <p className="highlight-legend">橙色轮廓为本任务修改目标（{new Set(highlights.map(row => row.handle)).size} 个实体）。图块以整体包围框定位。</p>}
    {!inspector && <div className="dwg-inspector-tools"><Button size="sm" icon="entity" aria-expanded={inspect}
      onClick={() => setInspect(!inspect)}>图元信息（{result.total}）</Button></div>}
    {inspect && <EntityInspector result={displayResult} selected={selected} onSelect={onSelect}
      layer={internalLayer} onLayerChange={setInternalLayer} componentResources={componentResources} onLocate={locateInternal} />}
    <div className="dwg-viewport">
      <div className="dwg-canvas" ref={canvasRef} onPointerDown={event => {
        if (event.button !== 0 || !result.svgDisplay) return;
        movedRef.current = false;
        dragRef.current = { pointerId: event.pointerId, x: event.clientX, y: event.clientY,
          left: event.currentTarget.scrollLeft, top: event.currentTarget.scrollTop };
      }} onPointerMove={event => {
        const drag = dragRef.current;
        if (drag?.pointerId !== event.pointerId) return;
        const dx = event.clientX - drag.x;
        const dy = event.clientY - drag.y;
        if (!movedRef.current && Math.abs(dx) + Math.abs(dy) > 3) {
          event.currentTarget.setPointerCapture(event.pointerId);
          movedRef.current = true;
        }
        if (movedRef.current) {
          event.currentTarget.scrollLeft = drag.left - dx;
          event.currentTarget.scrollTop = drag.top - dy;
        }
      }} onPointerUp={() => { dragRef.current = null; }} onPointerLeave={() => {
        if (!movedRef.current) dragRef.current = null;
      }} onPointerCancel={() => { dragRef.current = null; }} onClickCapture={event => {
        if (movedRef.current) { event.stopPropagation(); movedRef.current = false; }
      }}>
        {result.svgDisplay ? <div className="dwg-stage" style={{ "--dwg-scale": zoom / 100, "--dwg-aspect": aspectRatio }}>
          <div className="dwg-image-stack" ref={paperRef}>
            <div className="dwg-vector-preview" ref={vectorRef} role="img" aria-label={file.name}
              onClick={event => {
                const handle = event.target.closest("g[data-dwg-handle]")?.dataset.dwgHandle;
                if (!handle) return;
                const index = visibleEntities.findIndex(e => e.handle === handle);
                if (index >= 0) pick(index);
              }} />
            {viewBox && <svg className="dwg-pick-layer" viewBox={viewBox} preserveAspectRatio="xMinYMin meet"
              fill="none" aria-label="图元定位" onClick={event => {
                const index = pickEdge(event);
                if (index !== null) pick(Number(index));
              }}>
              {hitShapes}
              {related.map(h => {
                const entity = visibleEntities.find(e => e.handle === h);
                const shape = entity && entityShape(entity);
                if (!shape) return null;
                const {tag: Shape,...props} = shape;
                return <Shape key={h} {...props} className="cad-related" vectorEffect="non-scaling-stroke" />;
              })}
              {SelectedShape && <SelectedShape {...selectedShapeProps} data-entity={selected}
                className="dwg-selected-shape" vectorEffect="non-scaling-stroke" />}
            </svg>}
          </div>
        </div> : <p className="preview-message" role="status">{result.renderNote}</p>}
      </div>
      {technicalNotes.length > 0 && <details className="dwg-readable-notes">
        <summary>阅读技术说明 <span>{technicalNotes.length}</span></summary>
        <ol>{technicalNotes.map(entity => <li key={entity.handle || entity.text}>{entity.text}</li>)}</ol>
        {notesVisible && notesViewBox ? <Button size="sm" icon="expand" onClick={focusTechnicalNotes}>
          {notesFocused ? "返回整图" : "在图纸中定位"}
        </Button> : !notesVisible && <small>在「显示」中勾选技术说明后即可定位。</small>}
      </details>}
      {result.svgDisplay && <div className="dwg-toolbar" role="group" aria-label="图纸缩放" data-tutorial-target="drawing-zoom">
        {inspector?.modelHandles?.length > 0 && !notesFocused && !layer && visibleEntities.length === result.total &&
          <Button size="sm" variant="ghost" className="cad-fit-model" title="放大本次绘制的主体，重置缩放可返回整图"
            onClick={fitModel}>看主体</Button>}
        <IconButton icon="ruler" label="增强尺寸文字（仅预览）" aria-pressed={readDimensions}
          onClick={() => setReadDimensions(value => !value)} />
        {visibleEntities[selected] && ["TEXT", "MTEXT"].includes(visibleEntities[selected].type) &&
          <IconButton icon="expand" label="放大所选文字" onClick={focusSelectedText} />}
        <IconButton icon="minus" label="缩小图纸" disabled={zoom <= 25} onClick={() => zoomAt(Math.max(25, zoom - 25))} />
        <Button variant="ghost" size="sm" aria-label={`缩放比例 ${zoom}%`} title="选择缩放比例" popoverTarget={zoomMenu}>
          {zoom}%<Icon name="down" />
        </Button>
        <div id={zoomMenu} popover="auto" className="dwg-zoom-options" role="group" aria-label="预设缩放比例">
          {[25, 50, 75, 100, 150, 200, 400, 800].map(value => <button key={value} type="button"
            aria-pressed={zoom === value} onClick={event => {
              event.currentTarget.parentElement.hidePopover();
              if (value === 100) resetZoom();
              else zoomAt(value);
            }}>{value}%{value === zoom && <Icon name="check" />}</button>)}
        </div>
        <IconButton icon="plus" label="放大图纸" disabled={zoom >= 2400} onClick={() => zoomAt(Math.min(2400, zoom + 25))} />
        <span className="zoom-divider" aria-hidden="true" />
        <IconButton icon="fit" label="重置缩放" title="适应画布 · 重置缩放" onClick={resetZoom} />
      </div>}
    </div>
  </div>;
}
