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

function searchPattern(query: string) {
  const terms = [...new Set(query.match(/[\p{L}\p{N}]+/gu) ?? [])].sort((a, b) => b.length - a.length);
  const pattern = terms.join("|");
  return pattern ? new RegExp(pattern, "iu") : null;
}

function SearchExcerpt({ text, pattern }: { text: string; pattern: RegExp | null }) {
  const [expanded, setExpanded] = useState(false);
  const first = pattern?.exec(text);
  const limit = Math.max(180, (first?.[0].length ?? 0) + 80);
  const startAt = Math.min(Math.max(0, (first?.index ?? 0) - 60), Math.max(0, text.length - limit));
  const excerpt = expanded ? text : first ? text.slice(startAt, startAt + limit) : "";
  const parts = [];
  let cursor = 0;
  for (const entry of pattern ? excerpt.matchAll(new RegExp(pattern.source, "giu")) : []) {
    const start = entry.index;
    parts.push(excerpt.slice(cursor, start), <mark key={start}>{entry[0]}</mark>);
    cursor = start + entry[0].length;
  }
  parts.push(excerpt.slice(cursor));
  return <>
    {!first && <span className="knowledge-indirect">返回的片段中未找到原词</span>}
    {excerpt && <p className="knowledge-excerpt">{!expanded && startAt > 0 && "…"}{parts}
      {!expanded && startAt + limit < text.length && "…"}</p>}
    {(!first || text.length > limit) && <button type="button" className="knowledge-expand" aria-expanded={expanded}
      onClick={() => setExpanded(value => !value)}>{expanded ? "收起片段" : "展开完整片段"}</button>}
  </>;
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

  const pattern = searchPattern(currentResult?.query ?? "");
  // 同组内沿用服务端的相关性顺序。
  const hits = currentResult?.hits?.slice();
  if (pattern) hits?.sort((a, b) => Number(pattern.test(b.text)) - Number(pattern.test(a.text)));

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
            <Icon name="search" />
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
            {currentResult.hits?.length === 0 && <EmptyState icon="books" title="没有找到相关正文"
              action={<Button size="sm" onClick={() => { setQuery(""); setResult(null); }}>清除筛选</Button>} />}
            {hits?.map((hit, index) => <article className="knowledge-hit" key={index} data-tutorial-target="knowledge-hit">
              <div><h4>{hit.name}</h4>{hit.section && <p className="resource-muted">{hit.section}</p>}</div>
              <a href={fileUrl(hit.name)} aria-label={`下载原文 ${hit.name}`}><Icon name="download" />下载原文</a>
              <SearchExcerpt text={hit.text} pattern={pattern} />
            </article>)}
          </div>}
        </section>
        <section className="resource-group knowledge-files" aria-labelledby="standards-files"
          hidden={Boolean(currentResult && files && !visible.length)}>
          <div className="resource-section-head" data-tutorial-target="knowledge-files"><h2 id="standards-files">{term ? "匹配的文件名" : "规范文件"}</h2>
            {term && files && <span className="resource-muted">{visible.length} 份文件</span>}</div>
          {loadError && <div className="resource-feedback error" role="alert">{loadError} <Button size="sm"
            onClick={() => { setLoadError(""); setReload(value => value + 1); }}>重试</Button></div>}
          {!files && !loadError && <p className="resource-muted" role="status">正在读取规范…</p>}
          {files && !visible.length && term && files.length > 0 && !currentResult &&
            <p className="resource-muted" role="status">文件名中没有这个关键词。按回车或点击「检索正文」查找文件内容。</p>}
          {files && !files.length && <EmptyState icon="books" title="知识库暂无规范" />}
          {visible.length > 0 && <ul className="resource-file-list">{visible.map(name => <li key={name} className="resource-file-row">
            <span className="resource-file-icon"><Icon name="file" /></span>
            <span className="resource-file-title"><strong>{name}</strong></span>
            <a href={fileUrl(name)} aria-label={`下载原文 ${name}`}><Icon name="download" />下载原文</a>
          </li>)}</ul>}
        </section>
      </div>
      <aside className="resource-surface knowledge-management" aria-labelledby="standards-management">
        <div className="resource-sticky-content">
          <div className="resource-section-head"><h2 id="standards-management" tabIndex={-1}>管理规范</h2></div>
          <p className="resource-muted">PDF、DOCX、XLSX 和常见文本支持正文检索。单个文件最大 20 MB。</p>
          <details className="resource-disclosure" ref={uploadPanel}>
            <summary><Icon name="plus" />上传规范</summary>
            <form className="resource-form" onSubmit={upload}>
              <label>规范文件 <input type="file" name="file" required disabled={!files || busy || searching} /></label>
              <Button type="submit" variant="primary" icon="plus" disabled={!files || busy || searching}>上传文件</Button>
            </form>
          </details>
          <details className="resource-disclosure" ref={managePanel}>
            <summary><Icon name="trash" />删除规范</summary>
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
