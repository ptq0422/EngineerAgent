"use client";

import Icon from "./ui-icon";

export const fileReference = path => ({
  kind: /\.(dwg|sldprt)$/i.test(path) ? "drawing" : "document",
  path,
  label: path.split(/[\\/]/).at(-1),
});

export const referenceKey = ref => JSON.stringify([ref.kind, ref.path, ref.cadId, ref.handle]);

export function ReferenceChip({ reference: ref, href, external, onOpen, onRemove }) {
  const description = [ref.path || ref.cadId || ref.label, ref.layer, ref.handle && "#" + ref.handle].filter(Boolean).join(" · ");
  const body = <><Icon name={ref.kind === "document" ? "file" : ref.kind} /><span className="reference-label">{ref.label}</span></>;
  return <span className="reference-chip" title={description}>
    {href ? <a href={href} target={external ? "_blank" : undefined} rel={external ? "noreferrer" : undefined}>{body}</a> : onOpen ? <button type="button" onClick={onOpen}>{body}</button> : <span className="reference-body">{body}</span>}
    {onRemove && <button type="button" onClick={onRemove} aria-label={`移除引用 ${ref.label}`}><Icon name="close" /></button>}
  </span>;
}
