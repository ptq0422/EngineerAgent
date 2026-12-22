"use client";

import { memo, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from "react";
import { fitLabels, replayHandles, sketch } from "../lib/cad-sequence.mjs";
import { enhanceDimensions } from "./dwg-preview";

const paths = {
  close: "M6 6l12 12M18 6L6 18", collapse: "M5 9l7 7 7-7",
  play: "M7 4v16l13-8Z", pause: "M7 5h3v14H7zM14 5h3v14h-3z",
  previous: "M5 5v14M19 5L9 12l10 7Z", next: "M19 5v14M5 5l10 7-10 7Z",
  restart: "M4 10a8 8 0 1 1 2 8M4 4v6h6",
};
function Control({ label, icon, onClick, disabled, primary }) {
  return <button type="button" title={label} aria-label={label} onClick={onClick} disabled={disabled}
    className={primary ? "cad-play-main" : ""}>
    <svg width="18" height="18" viewBox="0 0 24 24" aria-hidden="true">
      <path d={paths[icon]} fill={["play","pause"].includes(icon) ? "currentColor" : "none"}
        stroke="currentColor" strokeWidth="1.8" strokeLinejoin="round" strokeLinecap="round" />
    </svg>
  </button>;
}

// Build an independent copy of the validated DWG. Never hide definition children
// or reuse DOM ids from the inspector's sheet underneath the player.
function nativeFrames(task, drawing, prefix) {
  if (!drawing?.svgSource) return null;
  const handles = replayHandles(task, drawing.allEntities);
  if (!handles) return null;
  const svg = drawing.svgSource.cloneNode(true);
  svg.setAttribute("preserveAspectRatio","xMidYMid meet");
  if (drawing.sheetBox) svg.setAttribute("viewBox",drawing.sheetBox);
  for (const node of svg.querySelectorAll("[id]")) node.id = prefix + node.id;
  for (const use of svg.querySelectorAll("use[href]"))
    use.setAttribute("href","#" + prefix + use.getAttribute("href").slice(1));
  for (const node of svg.querySelectorAll('[fill^="url(#"]'))
    node.setAttribute("fill", node.getAttribute("fill").replace("#", "#" + prefix));
  const groups = new Map();
  for (const g of svg.querySelectorAll("g[data-dwg-handle]")) {
    if (g.closest("defs") || g.parentElement.closest("g[data-dwg-handle]")) continue;
    const key = g.dataset.dwgHandle.toUpperCase();
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(g);
  }
  if (handles.some(h => !groups.has(h))) return null;
  const frames = handles.map(h => groups.get(h));
  const byHandle = new Map(drawing.allEntities.map(e => [e.handle?.toUpperCase(), e]));
  frames.forEach((nodes,i) => {
    const entity = byHandle.get(handles[i]);
    for (const node of nodes) {
      node.style.display = "none";
      if (!["LINE","LWPOLYLINE","CIRCLE"].includes(entity.type)) continue;
      node.classList.add("cad-contour");
      if (!node.querySelector("[stroke-dasharray]") && !node.hasAttribute("stroke-dasharray")) {
        for (const line of node.querySelectorAll("line,polyline,polygon,path,circle")) {
          line.setAttribute("pathLength","1");
          line.classList.add("cad-ink");
        }
      }
    }
  });
  return { svg, frames, entities:drawing.allEntities };
}

function Sheet({ native, cursor }) {
  const host = useRef(null);
  const previous = useRef(0);
  useLayoutEffect(() => {
    host.current.replaceChildren(native.svg);
    previous.current = 0;
    const restore = enhanceDimensions(native.svg, native.entities);
    const observer = new ResizeObserver(() => {
      const scale = native.svg.getScreenCTM()?.a;
      if (scale > 0) native.svg.style.setProperty("--cad-hairline", (1/scale)+"px");
    });
    observer.observe(native.svg);
    return () => { observer.disconnect(); restore(); };
  }, [native]);
  useLayoutEffect(() => {
    const start = previous.current;
    for (let i = Math.min(start,cursor); i < Math.max(start,cursor); i++) {
      for (const node of native.frames[i]) {
        node.classList.toggle("cad-running",cursor === start+1);
        node.style.display = i < cursor ? "" : "none";
      }
    }
    previous.current = cursor;
  }, [native,cursor]);
  const [, ,w,h] = native.svg.getAttribute("viewBox").trim().split(/\s+/).map(Number);
  return <div ref={host} style={{"--paper-ratio": w/h}} className="dwg-vector-preview cad-sheet" />;
}

const Stroke = memo(function Stroke({ shape, prefix }) {
  if (shape.text) return <text transform="scale(1,-1)" x={shape.x} y={-shape.y}
    textAnchor={shape.center ? "middle" : "start"} fontSize={shape.height} fill="var(--text-primary)">{shape.text}</text>;
  if (!shape.d) return null;
  if (shape.hatch) return <path d={shape.d} fill={`url(#${prefix}hatch)`} fillRule="evenodd" />;
  const center = shape.layer === "CENTER", hidden = shape.layer === "HIDDEN";
  if (shape.dimension) {
    const { u,v,mid,rotation,value,radial,size } = shape.dimension;
    const arrow = `url(#${prefix}arrow)`;
    return <g className="cad-enter" stroke="var(--brand)" fill="none">
      <path d={shape.d} vectorEffect="non-scaling-stroke" strokeWidth=".85" />
      <path d={shape.dimension.arc || `M${u} L${v}`} vectorEffect="non-scaling-stroke" strokeWidth=".95"
        markerStart={radial ? undefined : arrow} markerEnd={arrow} />
      <text transform={`translate(${mid}) rotate(${rotation}) scale(1,-1)`} textAnchor="middle"
        dominantBaseline="central" className="cad-measure" fontSize={size}>{value}</text>
    </g>;
  }
  return <path d={shape.d} vectorEffect="non-scaling-stroke" pathLength={center || hidden ? undefined : 1}
    className={center || hidden ? "" : "cad-ink"} fill="none" strokeLinejoin="round"
    stroke={center ? "var(--brand)" : hidden ? "var(--text-tertiary)" : "var(--text-primary)"}
    strokeWidth={center || hidden ? .9 : 1.4} strokeDasharray={center ? "12 3 2 3" : hidden ? "5 4" : undefined} />;
});

function Sketch({ drawing, cursor, prefix }) {
  const ref = useRef(null);
  const [unit,setUnit] = useState(0);
  const shapes = useMemo(() => fitLabels(drawing.shapes,unit), [drawing,unit]);
  useLayoutEffect(() => {
    const svg = ref.current;
    function resize() {
      const scale = svg.getScreenCTM()?.a;
      if (scale > 0) setUnit(Math.min(drawing.pad*.38, 12/scale));
    }
    resize();
    const observer = new ResizeObserver(resize);
    observer.observe(svg);
    return () => observer.disconnect();
  }, [drawing]);
  const size = drawing.pad / 6;
  return <svg ref={ref} viewBox={drawing.viewBox} role="img" aria-label="绘制过程示意图">
    <defs>
      <pattern id={prefix+"hatch"} width={size} height={size} patternUnits="userSpaceOnUse">
        <path d={`M0,0 L${size},${size}`} stroke="var(--brand)" strokeWidth={size/7} />
      </pattern>
      <marker id={prefix+"arrow"} viewBox="0 0 8 4" refX="8" refY="2" markerWidth="7" markerHeight="4" orient="auto-start-reverse">
        <path d="M0 0L8 2L0 4Z" fill="var(--brand)" />
      </marker>
    </defs>
    <g transform="scale(1,-1)">{shapes.slice(0,cursor).map((shape,i) =>
      <Stroke key={i} shape={shape} prefix={prefix} />)}</g>
  </svg>;
}

export default function CadPlayback({ sequence, close, drawing }) {
  const { task, count, total, live } = sequence;
  const prefix = "film-" + useId().replaceAll(":", "") + "-";
  const native = useMemo(() => live ? null : nativeFrames(task,drawing,prefix), [live,task,drawing,prefix]);
  const draft = useMemo(() => native ? null : sketch(task.plan), [native,task.plan]);
  const [cursor, setCursor] = useState(0);
  const [paused, setPaused] = useState(false);
  const [speed, setSpeed] = useState(1);
  const panel = useRef(null);
  const action = task.plan.calls[cursor-1]?.[0];
  const step = ({draw_circle:"圆",draw_line:"直线",draw_polyline:"轮廓",text_create:"文字",
    component_insert:"插入图块",dimension_create:"标注尺寸"})[action] ||
    (cursor > task.plan.calls.length ? "剖面填充" : "准备绘图");
  useEffect(() => {
    if (!live) panel.current.focus({preventScroll:true});
  }, [live]);
  const caughtUp = cursor >= count;
  const end = cursor === total;
  const bar = { "--progress": (100*cursor/total) + "%" };
  const toggle = () => { if (end) setCursor(0); setPaused(!end && !paused); };
  const seek = n => { setPaused(true); setCursor(Math.min(count,Math.max(0,n))); };
  useEffect(() => {
    if (paused || caughtUp) return;
    if (live && matchMedia("(prefers-reduced-motion: reduce)").matches) {
      setCursor(count);
      return;
    }
    const timer = setInterval(() => setCursor(n => Math.min(count,n+(live ? Math.max(1,Math.ceil((count-n)/10)) : 1))),
      (live ? 44 : 110) / speed);
    return () => clearInterval(timer);
  }, [count, live, speed, paused, caughtUp]);

  return <section className={"cad-playback" + (live ? " is-live" : "")} aria-label="绘图过程" tabIndex={-1} ref={panel}
    onKeyDown={e => {
      if (e.key === "Escape") { e.stopPropagation(); close(); }
      if (live || e.target.tagName === "INPUT") return;
      if (e.code === "Space" && e.target === panel.current) { e.preventDefault(); toggle(); }
      if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
        e.preventDefault();
        seek(cursor + (e.key === "ArrowRight" ? 1 : -1));
      }
    }}>
    <header>
      <strong>{live ? task.status === "verifying" ? "正在校验" : end ? "正在收尾" : "绘制中" : "绘图回放"}</strong>
      <span>{task.result?.filename || task.plan.outputTitle || "二维图纸"}</span>
      <small className="cad-step">{step} · {cursor} / {total}</small>
      <Control label={live ? "收起" : "返回图纸"} icon={live ? "collapse" : "close"} onClick={close} />
    </header>
    {live && <div className="cad-progress" style={bar} />}
    <div className="cad-stage" data-native={native ? "true" : undefined}>
      {native ? <Sheet native={native} cursor={cursor} /> : draft ?
        <Sketch drawing={draft} cursor={cursor} prefix={prefix} /> : null}
      {!cursor && <span>{live ? "正在准备绘图…" : "绘图起点"}</span>}
      {!native && <small>{draft ? "过程预览 · 以最终 DWG 为准" : "请查看最终 DWG"}</small>}
    </div>
    {!live && <footer>
      <Control label={end ? "重播" : paused ? "播放" : "暂停"} icon={end ? "restart" : paused ? "play" : "pause"}
        onClick={toggle} primary />
      <Control label="上一步" icon="previous" disabled={!cursor} onClick={() => seek(cursor-1)} />
      <Control label="下一步" icon="next" disabled={end} onClick={() => seek(cursor+1)} />
      <input type="range" aria-label="绘制步数" aria-valuetext={`第 ${cursor} 步，共 ${total} 步，${step}`} min={0} max={count} value={cursor} style={bar}
        onChange={e => seek(Number(e.target.value))} />
      <span>{end ? "已结束" : paused ? "已暂停" : "播放中"}</span>
      <button type="button" title="播放速度" onClick={() => setSpeed(speed === 4 ? 0.5 : speed*2)}>{speed}×</button>
    </footer>}
  </section>;
}
