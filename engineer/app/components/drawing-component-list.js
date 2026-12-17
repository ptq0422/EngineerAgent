"use client";

import { useLayoutEffect, useMemo, useRef, useState } from "react";
import Icon from "./ui-icon";
import EmptyState from "./ui/empty-state";

function insertionLabel(entity) {
  const point = entity.insertionPoint;
  const [x, y] = Array.isArray(point) ? point : [point?.x, point?.y];
  const format = value => Number(value.toFixed(3)).toString();
  return [x, y].every(Number.isFinite) ? `${format(x)}, ${format(y)}` : "";
}

// Reuse the drawing's sanitized block definitions without copying markup or IDs.
function SymbolPreview({ href }) {
  const ref = useRef(null);
  const [box,setBox] = useState("");
  useLayoutEffect(() => {
    if (!href) return;
    const frame = requestAnimationFrame(() => {
      const shape = ref.current;
      if (!shape) return;
      const {x,y,width,height} = shape.getBBox();
      const size = Math.max(width,height);
      if (size > 0 && Number.isFinite(size)) {
        const pad = size*.12;
        setBox([x-pad,-y-height-pad,width+2*pad,height+2*pad].join(" "));
      }
    });
    return () => cancelAnimationFrame(frame);
  },[href]);
  return <span className="dock-symbol" aria-hidden="true">
    {!box && <Icon name="component" />}
    {href && <svg viewBox={box || "0 0 1 1"} style={{visibility:box ? "visible":"hidden"}} fill="none" stroke="currentColor">
      <use ref={ref} href={href} transform="scale(1,-1)" />
    </svg>}
  </span>;
}

export default function DrawingComponentList({ groups, current, locate, svg, searching }) {
  const symbols = useMemo(() => {
    const map = new Map();
    for (const use of svg?.querySelectorAll("g[data-dwg-handle] > use[href]") || []) {
      map.set(use.parentElement.dataset.dwgHandle,use.getAttribute("href"));
    }
    return map;
  },[svg]);
  const list = useRef(null);
  useLayoutEffect(() => {
    const selected = list.current?.querySelector('[aria-pressed="true"]');
    if (selected) list.current.scrollTop = selected.offsetTop - 4;
  },[current]);
  if (!groups.length) return <EmptyState icon="component" title={searching ? "没有匹配的组件" : "本图没有组件图块"} />;
  return <ul className="dock-components" ref={list} aria-label="图块实例">
    {groups.flatMap(group => group.instances.map((entity,index) => {
      const label = group.label + (group.instances.length > 1 ? " · " + (index+1) : "");
      return <li key={group.key + ":" + index}>
        <button type="button" aria-pressed={current === entity} title={label + " · " + insertionLabel(entity)}
          onClick={() => locate(entity)}>
          <SymbolPreview key={symbols.get(entity.handle)} href={symbols.get(entity.handle)} />
          <strong>{label}</strong><small>{group.origin} · #{entity.handle || index+1}</small>
        </button>
      </li>;
    }))}
  </ul>;
}
