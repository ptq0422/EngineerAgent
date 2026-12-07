"use client";

import Button from "./ui/button";
import { useEffect, useState } from "react";
import { ReferenceChip } from "./reference-chip";

export const recommendationPreference = "engineering-chat:recommend-official-documents";

export function WebReferences({ sources }) {
  if (!sources?.length) return null;
  return <details className="workspace-references">
    <summary>联网搜索来源 · {sources.length}</summary>
    <div className="reference-list">{sources.map(source => <ReferenceChip key={source.url}
      href={source.url} external reference={{ kind: "web", label: `${source.title} · ${source.host}`, path: source.url }} />)}</div>
  </details>;
}

export function DocumentRecommendation({ reference, threadId }) {
  const key = `engineering-chat:web-reference:${reference.id}`;
  const [decision, setDecision] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    const sync = () => setDecision(localStorage.getItem(key) || "");
    sync();
    window.addEventListener(key, sync);
    return () => window.removeEventListener(key, sync);
  }, [key]);

  async function decide(add) {
    setBusy(true);
    setError("");
    try {
      const response = await fetch("/api/engineering", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "web-reference", referenceId: reference.id, add }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || "文档确认失败。");
      const status = add ? "已加入知识库" : "本次不加入";
      setDecision(status);
      localStorage.setItem(key, status);
      window.dispatchEvent(new Event(key));
      window.dispatchEvent(new CustomEvent("engineering-task-updated", { detail: threadId }));
    } catch (err) { setError(err.message); }
    finally { setBusy(false); }
  }

  return <section className="official-reference" aria-label="官方文档推荐">
    <strong>官方文档推荐</strong>
    <ReferenceChip href={reference.url} external
      reference={{ kind: "document", label: reference.title, path: reference.url }} />
    <small>{reference.host}{reference.date ? ` · ${reference.date.slice(0, 10)}` : ""}</small>
    <p>{reference.relevance}</p>
    <details><summary>预览文档节选</summary><div className="official-reference-preview">{reference.preview}</div></details>
    {decision ? <small role="status">{decision}</small> : <>
      <p>是否将这份文档的节选与原文链接加入 CAD 知识库？</p>
      <div className="scope-controls">
        <Button variant="primary" type="button" disabled={busy} onClick={() => void decide(true)}>加入知识库</Button>
        <button type="button" disabled={busy} onClick={() => void decide(false)}>本次跳过</button>
      </div>
    </>}
    {error && <p role="alert">{error}</p>}
  </section>;
}
