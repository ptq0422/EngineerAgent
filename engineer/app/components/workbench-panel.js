"use client";

import { useEffect, useRef } from "react";
import { panelLimits } from "../lib/workbench-layout.mjs";

const labels = { nav: "调整项目导航宽度", files: "调整工程文件宽度", agent: "调整 AI 助手宽度" };

export default function WorkbenchPanel({ panel, width, resize, resizable = true, children, ...props }) {
  const drag = useRef(null);
  const { min, max } = panelLimits[panel];
  const clamp = value => Math.min(max, Math.max(min, Math.round(value)));
  const direction = panel === "agent" ? -1 : 1;
  const property = `--workbench-${panel}-width`;

  useEffect(() => () => {
    if (drag.current) document.documentElement.style.setProperty(property, `${drag.current.saved}px`);
  }, [property]);

  function finish(event, commit) {
    if (drag.current?.pointerId !== event.pointerId) return;
    const { start, x, saved, moved } = drag.current;
    drag.current = null;
    if (commit && moved) resize(panel, clamp(start + (event.clientX - x) * direction));
    else document.documentElement.style.setProperty(property, `${saved}px`);
  }

  return <div className={`panel-slot workbench-panel--${panel}`} {...props}>
    {children}
    {resizable && <span className={`panel-resizer${panel === "agent" ? " panel-resizer--left" : ""}`}
      role="separator" aria-orientation="vertical" tabIndex={0} aria-label={labels[panel]}
      aria-valuenow={width} aria-valuemin={min} aria-valuemax={max}
      onPointerDown={event => {
        if (event.button !== 0 || drag.current) return;
        event.preventDefault();
        event.currentTarget.focus({ preventScroll: true });
        event.currentTarget.setPointerCapture(event.pointerId);
        drag.current = { pointerId: event.pointerId, x: event.clientX,
          start: event.currentTarget.parentElement.getBoundingClientRect().width, saved: width, moved: false };
      }} onPointerMove={event => {
        const current = drag.current;
        if (current?.pointerId !== event.pointerId || event.clientX === current.x && !current.moved) return;
        current.moved = true;
        const next = clamp(current.start + (event.clientX - current.x) * direction);
        document.documentElement.style.setProperty(property, `${next}px`);
      }}
      onPointerUp={event => finish(event, true)}
      onPointerCancel={event => finish(event, false)}
      onLostPointerCapture={event => finish(event, false)}
      onKeyDown={event => {
        if (!["ArrowLeft", "ArrowRight"].includes(event.key)) return;
        event.preventDefault();
        const current = event.currentTarget.parentElement.getBoundingClientRect().width;
        const delta = (event.key === "ArrowRight" ? 1 : -1) * (event.shiftKey ? 40 : 10) * direction;
        resize(panel, clamp(current + delta));
      }} />}
  </div>;
}
