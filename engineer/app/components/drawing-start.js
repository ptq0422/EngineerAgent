"use client";

import { useId, useState } from "react";
import Button from "./ui/button";

// Isometric drafting view. An ellipse's apparent minor axis is half its major axis.
function Collar({ y, radius, height, bore, holes = false, seal = false, top = false, hatch }) {
  const side = `M${-radius} 0a${radius} ${radius / 2} 0 0 0 ${radius * 2} 0v${height}a${radius} ${radius / 2} 0 0 1 ${-radius * 2} 0Z`;
  return <g className={seal ? "draft-seal" : top ? "draft-top" : undefined} transform={`translate(0 ${y})`}>
    <path d={side} fill={seal ? "var(--draft-accent)" : "var(--draft-side)"} />
    <path d={side} fill={hatch} stroke="none" />
    <ellipse rx={radius} ry={radius / 2} fill={seal ? "var(--draft-mint)" : "var(--draft-face)"} />
    {holes && [0, 60, 120, 180, 240, 300].map(angle => {
      const t = angle * Math.PI / 180;
      return <ellipse key={angle} cx={Math.cos(t) * 51} cy={Math.sin(t) * 25.5} rx="4.5" ry="2.25" fill="var(--draft-shade)" />;
    })}
    <ellipse rx={bore} ry={bore / 2} fill="var(--draft-shade)" />
    <ellipse rx={bore} ry={bore / 2} fill={hatch} stroke="none" />
    <path d={`M${-bore * .84} ${bore * .27}q${bore * .84} ${-bore * .46} ${bore * 1.68} 0`} strokeWidth=".8" />
  </g>;
}

function Fastener({ x, y }) {
  return <g className="draft-bolt" transform={`translate(${x} ${y})`}>
    <path d="M-6 4v32q6 6 12 0V4" fill="var(--draft-side)" />
    {[18, 21, 24, 27, 30, 33].map(offset =>
      <path key={offset} d={`M-6 ${offset}q6 5 12-1`} strokeWidth=".85" />)}
    <path d="M-11 0v11a11 5.5 0 0 0 22 0V0" fill="var(--draft-side)" />
    <path d="M-8 4v10m3-9v10m3-9v10" strokeWidth=".65" />
    <ellipse rx="11" ry="5.5" fill="var(--draft-face)" />
    <path d="M-5.5 0-3-2.5H3L5.5 0 3 2.5H-3Z" fill="var(--draft-shade)" />
  </g>;
}

function Assembly() {
  const id = useId();
  const hatch = `url(#${id})`;
  return <svg className="draft-assembly" viewBox="-210 0 420 330" aria-hidden="true" fill="none"
    stroke="currentColor" strokeWidth="1.35" strokeLinejoin="round" strokeLinecap="round">
    <defs>
      <pattern id={id} width="4" height="4" patternUnits="userSpaceOnUse">
        <path d="M-1 1 1-1M0 4 4 0M3 5 5 3" strokeWidth=".6" opacity=".42" />
      </pattern>
    </defs>
    <g className="draft-guides">
      <path d="m-167 99 335 193M-166 291l336-194m-290 70 164 95m-64 23 168-97" strokeDasharray="16 4 2 4" />
      <path d="m-148 159 8 4.6m-4 1.7v-8m180 111 8 4.6m-4 1.7v-8M-170 208l32-18m142 119 43-25m-36 5 37 21m74-89 37 21" />
      <path d="m-155 200 156 90m41 15 104-60" />
      <path d="m-156 205 2-10M0 295l2-10m40 25-1-10m106-50-1-10" strokeWidth="1.3" />
    </g>
    <g className="draft-labels" stroke="none" fill="currentColor">
      <text transform="translate(-81 256) rotate(30)">180</text>
      <text transform="translate(102 290) rotate(-30)">120</text>
    </g>
    <g transform="translate(0 195)">
      <path d="M-124-15v15q0 4 4.5 6l135 78q10.5 6 21 0l83-48q4.5-2 4.5-6V15" fill="var(--draft-side)" />
      <path d="M-124-15v15q0 4 4.5 6l135 78q5 3 10.5 3V72Z" fill={hatch} stroke="none" />
      <rect transform="matrix(.866 .5 -.866 .5 0 0)" x="-90" y="-60" width="180" height="120" rx="12" fill="var(--draft-face)" />
      <path d="m-119.5-6 135 78q10.5 6 21 0l83-48" strokeWidth=".75" />
      {[[ -26,-56 ],[ -97,-15 ],[ 26,56 ],[ 97,15 ]].map(([x, y]) =>
        <g key={x} transform={`translate(${x} ${y})`}>
          <ellipse rx="12" ry="6" strokeWidth=".85" />
          <ellipse rx="8" ry="4" fill="var(--draft-shade)" />
        </g>)}
    </g>
    <Collar y={182} radius={62} height={13} bore={31} holes hatch={hatch} />
    <Collar y={151} radius={42} height={31} bore={31} hatch={hatch} />
    <g className="draft-guides" strokeDasharray="4 4">
      <path d="M-97 88v113M97 118v113M-51 77v105M51 77v105M-31 45v105M31 45v105" />
    </g>
    <Fastener x={-97} y={105} />
    <Fastener x={97} y={135} />
    <Collar y={114} radius={42} height={6} bore={31} hatch={hatch} seal />
    <Collar top y={66} radius={62} height={13} bore={31} holes hatch={hatch} />
    <Collar top y={48} radius={40} height={18} bore={31} hatch={hatch} />
    <g className="draft-guides">
      <path d="M0 5v229M-77 66H77m-115 48H115" strokeDasharray="16 4 2 4" />
      <path d="m25 39 45-22h46M-108 105l-34-31h-34m216 37 49-36h51" />
    </g>
    <g className="draft-labels" fill="currentColor" stroke="none">
      <text x="97" y="13">Ø 50</text>
      <text x="-162" y="69">M12</text>
      <text x="121" y="70">6.0</text>
      <circle cx="25" cy="39" r="2.2" /><circle cx="-108" cy="105" r="2.2" /><circle cx="40" cy="111" r="2.2" />
    </g>
  </svg>;
}

export default function DrawingStart({ openDrawing, openSample, onImport, busy }) {
  const [dragging, setDragging] = useState(false);
  const [error, setError] = useState("");
  return <div className="drawing-start" data-dragging={dragging || undefined}
    onDragOver={event => {
      if (!event.dataTransfer.types.includes("Files")) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = busy ? "none" : "copy";
      setDragging(!busy);
    }}
    onDragLeave={event => {
      if (!event.currentTarget.contains(event.relatedTarget)) setDragging(false);
    }}
    onDrop={event => {
      event.preventDefault();
      setDragging(false);
      if (busy) return;
      const files = event.dataTransfer.files;
      if (files.length !== 1 || !/\.dwg$/i.test(files[0].name)) {
        setError("请一次拖入一张 DWG 图纸。");
        return;
      }
      void onImport(files[0]);
    }}>
    <div className="drawing-start-content">
      <div className="cad-hero">
        <Assembly />
        <span className="cad-register" aria-hidden="true" />
      </div>
      <h3>{dragging ? "松开以打开图纸" : "打开一张图纸"}</h3>
      <p>将 DWG 拖到此处，或从工程文件中选择</p>
      <div className="drawing-start-actions">
        {openDrawing}
        <Button icon="drawing" onClick={openSample}>查看示例</Button>
      </div>
      {error && <p role="alert">{error}</p>}
    </div>
  </div>;
}
