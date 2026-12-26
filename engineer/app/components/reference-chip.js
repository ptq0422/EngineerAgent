"use client";

import Icon from "./ui-icon";

export const fileReference = path => ({
  kind: /\.(dwg|sldprt)$/i.test(path) ? "drawing" : "document",
  path,
  label: path.split(/[\\/]/).at(-1),
});

// 三维预览里点选的零部件：path 用工作区相对路径，component 是 SolidWorks 实例名。
export const componentReference = (path, component) => ({ kind: "block", path, component, label: component });

export const referenceKey = ref => ref.wpsRole ? [ref.wpsRole, ref.wpsId].join(":") : JSON.stringify([ref.kind, ref.path, ref.cadId, ref.handle, ref.component]);

export function ReferenceChip({ reference: ref, href, external, onOpen, onRemove }) {
  const description = [ref.path || ref.cadId || ref.label, ref.component, ref.layer, ref.handle && "#" + ref.handle].filter(Boolean).join(" · ");
  const body = <><Icon name={ref.kind === "document" ? "file" : ref.kind} /><span className="reference-label">{ref.label}</span></>;
  return <span className="reference-chip" title={description}>
    {href ? <a href={href} target={external ? "_blank" : undefined} rel={external ? "noreferrer" : undefined}>{body}</a> : onOpen ? <button type="button" onClick={onOpen}>{body}</button> : <span className="reference-body">{body}</span>}
    {onRemove && <button type="button" onClick={onRemove} aria-label={`移除引用 ${ref.label}`}><Icon name="close" /></button>}
  </span>;
}
