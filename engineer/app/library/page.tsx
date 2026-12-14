"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import ResourcePage from "../components/resource-page";
import { ResourceLink } from "../components/workbench-navigation";
import Button from "../components/ui/button";
import EmptyState from "../components/ui/empty-state";
import Icon from "../components/ui-icon";
import { engineering } from "../lib/engineering-client";

type Hit = { name: string; section: string; text: string };
type SearchResult = { query: string; hits?: Hit[]; error?: string };
const fileUrl = (name: string) => "/api/engineering?" + new URLSearchParams({ kind: "cad", name });

function SearchExcerpt({ text, query }: { text: string; query: string }) {
  const terms = [...new Set(query.match(/[\p{L}\p{N}]+/gu) ?? [])].sort((a, b) => b.length - a.length);
  const pattern = terms.join("|");
  if (!pattern) return text;
  const match = new RegExp(pattern, "giu");
  const parts = [];
  let cursor = 0;
  for (const entry of text.matchAll(match)) {
    const start = entry.index;
    parts.push(text.slice(cursor, start), <mark key={start}>{entry[0]}</mark>);
    cursor = start + entry[0].length;
  }
  parts.push(text.slice(cursor));
  return parts;
}

export default function KnowledgeLibrary() {
  const [files, setFiles] = useState<string[] | null>(null);
  const [loadError, setLoadError] = useState("");
  const [reload, setReload] = useState(0);
  const [query, setQuery] = useState("");
  const [result, setResult] = useState<SearchResult | null>(null);
  const [searching, setSearching] = useState(false);
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState("");
  const [error, setError] = useState("");
  const uploadPanel = useRef<HTMLDetailsElement>(null);
  const managePanel = useRef<HTMLDetailsElement>(null);

  useEffect(() => {
    let active = true;
    engineering("?kind=cad").then(data => { if (active) setFiles(data.files); })
      .catch(error => { if (active) setLoadError(error.message); });
    return () => { active = false; };
  }, [reload]);

  const term = query.trim();
  const visible = files?.filter(name => name.toLocaleLowerCase().includes(term.toLocaleLowerCase())) ?? [];
  const currentResult = result?.query === term ? result : null;

  async function search(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!term || searching) return;
    setSearching(true);
    setResult({ query: term });
    try {
      const data = await engineering("", { action: "standards", kind: "cad", query: term });
      setResult({ query: term, hits: data.hits ?? [] });
    } catch (error) {
      setResult({ query: term, error: (error as Error).message });
    } finally { setSearching(false); }
  }

  async function manage(operation: () => Promise<void>) {
    setFeedback("");
    setError("");
    setBusy(true);
    try { await operation(); }
    catch (error) { setError((error as Error).message); }
    finally { setBusy(false); }
  }

  function upload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    data.set("kind", "cad");
    void manage(async () => {
      const { name } = await engineering("", data);
      setFiles(previous => [...new Set([...(previous ?? []), name])].sort((a, b) => a.localeCompare(b, "zh-CN")));
      setQuery("");
      setResult(null);
      setFeedback(`已上传 ${name}`);
      form.reset();
      if (uploadPanel.current) {
        uploadPanel.current.open = false;
        uploadPanel.current.querySelector("summary")?.focus();
      }
    });
  }

  function remove(name: string) {
    if (!window.confirm(`删除知识库中的「${name}」？`)) return;
    void manage(async () => {
      await engineering("", { action: "delete-standard", name });
      setFiles(previous => previous.filter(file => file !== name));
      setResult(previous => previous?.hits ? { ...previous, hits: previous.hits.filter(hit => hit.name !== name) } : previous);
      setFeedback(`已删除 ${name}`);
      managePanel.current?.querySelector("summary")?.focus();
    });
  }

  return <ResourcePage page="library" tutorial headingAside={<ResourceLink className="knowledge-manage-link" href="#standards-management">管理规范</ResourceLink>}>
    <div className="knowledge-layout">
      <div className="resource-surface">
        <section className="resource-group" aria-labelledby="standards-title">
          <div className="resource-section-head"><h2 id="standards-title">CAD 制图规范</h2>
            {files && <span className="resource-muted">{files.length} 份文件</span>}</div>
          <form className="knowledge-search" onSubmit={search}>
            <input className="resource-field" type="search" aria-label="搜索规范" data-tutorial-target="knowledge-query" value={query} maxLength={1500}
              placeholder="搜索文件名或规范内容" onChange={event => setQuery(event.target.value)} />
            <Button type="submit" variant="primary" data-tutorial-target="knowledge-submit" disabled={searching || busy || !term}>
              {searching ? "检索中…" : "检索正文"}
            </Button>
          </form>
          {currentResult && <div className="knowledge-results" aria-label="正文检索结果">
            <div className="resource-section-head" data-tutorial-target="knowledge-results"><h3>正文检索结果</h3>
              {currentResult.hits && <span className="resource-muted" role="status">{currentResult.hits.length} 条结果</span>}</div>
            {currentResult.error && <p className="resource-feedback error" role="alert">{currentResult.error}</p>}
            {searching && <p className="resource-muted" role="status">正在检索规范正文…</p>}
            {currentResult.hits?.length === 0 && <EmptyState icon="books" title="没有找到相关正文" />}
            {currentResult.hits?.map((hit, index) => <article className="knowledge-hit" key={index} data-tutorial-target="knowledge-hit">
              <div><h4>{hit.name}</h4>{hit.section && <p className="resource-muted">{hit.section}</p>}</div>
              <a href={fileUrl(hit.name)} aria-label={`下载原文 ${hit.name}`}>下载原文</a>
              <p className="knowledge-excerpt"><SearchExcerpt text={hit.text} query={currentResult.query} /></p>
            </article>)}
          </div>}
        </section>
        <section className="resource-group knowledge-files" aria-labelledby="standards-files"
          hidden={Boolean(currentResult?.hits?.length && files && !visible.length)}>
          <div className="resource-section-head" data-tutorial-target="knowledge-files"><h2 id="standards-files">{term ? "匹配的文件名" : "规范文件"}</h2>
            {term && files && <span className="resource-muted">{visible.length} 份文件</span>}</div>
          {loadError && <div className="resource-feedback error" role="alert">{loadError} <Button size="sm"
            onClick={() => { setLoadError(""); setReload(value => value + 1); }}>重试</Button></div>}
          {!files && !loadError && <p className="resource-muted" role="status">正在读取规范…</p>}
          {files && !visible.length && <EmptyState icon="books" title={files.length ? "没有匹配的文件名" : "知识库暂无规范"}
            action={term ? <Button size="sm" onClick={() => { setQuery(""); setResult(null); }}>清除筛选</Button> : null} />}
          {visible.length > 0 && <ul className="resource-file-list">{visible.map(name => <li key={name} className="resource-file-row">
            <span className="resource-file-icon"><Icon name="file" /></span>
            <span className="resource-file-title"><strong>{name}</strong></span>
            <a href={fileUrl(name)} aria-label={`下载原文 ${name}`}>下载原文</a>
          </li>)}</ul>}
        </section>
      </div>
      <aside className="resource-surface knowledge-management" aria-labelledby="standards-management">
        <div className="resource-sticky-content">
          <div className="resource-section-head"><h2 id="standards-management" tabIndex={-1}>管理规范</h2></div>
          <details className="resource-disclosure" ref={uploadPanel}>
            <summary>上传规范</summary>
            <form className="resource-form" onSubmit={upload}>
              <label>规范文件 <input type="file" name="file" required disabled={!files || busy || searching} /></label>
              <small>单个文件最大 20 MB。PDF、DOCX、XLSX 和常见文本支持正文检索。</small>
              <Button type="submit" variant="primary" icon="plus" disabled={!files || busy || searching}>上传文件</Button>
            </form>
          </details>
          <details className="resource-disclosure" ref={managePanel}>
            <summary>删除规范</summary>
            {files?.length ? <ul className="resource-file-list">{files.map(name => <li key={name} className="resource-management-row">
              <span>{name}</span>
              <Button size="sm" variant="danger" disabled={busy || searching} aria-label={`删除 ${name}`}
                onClick={() => remove(name)}>删除</Button>
            </li>)}</ul> : <p className="resource-muted">{files ? "暂无可删除的文件" : "请先加载规范"}</p>}
          </details>
          {busy && <p className="resource-muted" role="status">正在更新知识库…</p>}
          {feedback && <p className="resource-feedback success" role="status">{feedback}</p>}
          {error && <p className="resource-feedback error" role="alert">{error}</p>}
        </div>
      </aside>
    </div>
  </ResourcePage>;
}
