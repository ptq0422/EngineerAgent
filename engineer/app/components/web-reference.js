"use client";

import { ReferenceChip } from "./reference-chip";

export function WebReferences({ sources }) {
  if (!sources?.length) return null;
  return <details className="workspace-references">
    <summary>联网搜索来源 · {sources.length}</summary>
    <div className="reference-list">{sources.map(source => <ReferenceChip key={source.url}
      href={source.url} external reference={{ kind: "web", label: `${source.title} · ${source.host}`, path: source.url }} />)}</div>
  </details>;
}
