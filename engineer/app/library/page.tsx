"use client";

import { useEffect, useRef, useState, type DragEvent, type FormEvent } from "react";
import { DocumentReader, useDocuments } from "./reader";
import ResourcePage from "../components/resource-page";
import { ResourceLink } from "../components/workbench-navigation";
import Button from "../components/ui/button";
import EmptyState from "../components/ui/empty-state";
import Icon from "../components/ui-icon";
import { engineering } from "../lib/engineering-client";

type Hit = { block?: number; name: string; section: string; text: string };
type SearchResult = { query: string; hits?: Hit[]; skipped?: string[]; error?: string };
const libraries = { standards: "规范库", design: "设计知识库" } as const;
type Library = keyof typeof libraries;
const fileUrl = (kind: Library, name: string) => "/api/engineering?" + new URLSearchParams({ kind, name });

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
  const [library, setLibrary] = useState<Library>("standards");
  return <ResourcePage page="library" tutorial headingAside={<ResourceLink className="knowledge-upload-link" href="#library-upload">上传资料</ResourceLink>}>
    <div className="template-tabs" role="group" aria-label="资料库" data-tutorial-target="knowledge-libraries">
      {(Object.keys(libraries) as Library[]).map(kind => <Button key={kind} type="button"
        variant="ghost" aria-pressed={kind === library}
        onClick={() => setLibrary(kind)}>{libraries[kind]}</Button>)}
    </div>
    <LibraryContents key={library} kind={library} />
  </ResourcePage>;
}

function LibraryContents({ kind }: { kind: Library }) {
  const [files, setFiles] = useState<string[] | null>(null);
  const [opened, setOpened] = useState<{name:string; block?:number;chapter?:boolean} | null>(null);
  const { states, refresh, notice } = useDocuments(kind, files);
  const [loadError, setLoadError] = useState("");
  const [reload, setReload] = useState(0);
  const [query, setQuery] = useState("");
  const [result, setResult] = useState<SearchResult | null>(null);
  const [searching, setSearching] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [removing, setRemoving] = useState<string | null>(null);
  const [uploadFeedback, setUploadFeedback] = useState({ message: "", errors: [] as string[] });
  const [deleteFeedback, setDeleteFeedback] = useState({ message: "", error: false });
  const [dragging, setDragging] = useState(false);
  const dragDepth = useRef(0);
  const pending = useRef(false);
  const uploadInput = useRef<HTMLInputElement>(null);
  const fileHeading = useRef<HTMLHeadingElement>(null);

  useEffect(() => {
    let active = true;
    engineering("?" + new URLSearchParams({ kind })).then(data => { if (active) setFiles(data.files); })
      .catch(error => { if (active) setLoadError(error.message); });
    return () => { active = false; };
  }, [kind, reload]);

  const term = query.trim();
  const busy = uploading || Boolean(removing);
  const visible = files?.filter(name => name.toLocaleLowerCase().includes(term.toLocaleLowerCase())) ?? [];
  const currentResult = result?.query === term ? result : null;

  const pattern = searchPattern(currentResult?.query ?? "");
  // 同组内沿用服务端的相关性顺序。
  const hits = currentResult?.hits?.slice();
  if (pattern) hits?.sort((a, b) => Number(pattern.test(b.text)) - Number(pattern.test(a.text)));

  async function search(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!term || searching || pending.current) return;
    setSearching(true);
    setResult({ query: term });
    try {
      const data = await engineering("", { action: "standards", kind, query: term });
      setResult({ query: term, hits: data.hits ?? [], skipped: data.skipped });
    } catch (error) {
      setResult({ query: term, error: (error as Error).message });
    } finally { setSearching(false); }
  }

  async function upload(batch: File[]) {
    if (!batch.length || !files || searching || pending.current) return;
    pending.current = true;
    setUploading(true);
    setUploadFeedback({ message: "", errors: [] });
    const names: string[] = [];
    const errors: string[] = [];
    try {
      for (const file of batch) {
        const data = new FormData();
        data.set("kind", kind);
        data.set("file", file);
        try {
          const { name } = await engineering("", data);
          names.push(name);
        } catch (error) {
          errors.push(`${file.name}：${(error as Error).message}`);
        }
      }
      if (names.length) {
        setFiles(previous => [...new Set([...(previous ?? []), ...names])].sort((a, b) => a.localeCompare(b, "zh-CN")));
        setQuery("");
        setResult(null);
      }
      setUploadFeedback({ message: names.length ? `已上传 ${names.length} 份资料` : "", errors });
    } finally {
      pending.current = false;
      setUploading(false);
    }
  }

  function drop(event: DragEvent<HTMLElement>) {
    event.preventDefault();
    dragDepth.current = 0;
    setDragging(false);
    void upload(Array.from(event.dataTransfer.files));
  }

  async function remove(name: string) {
    if (searching || pending.current || !window.confirm(`删除${libraries[kind]}中的「${name}」？`)) return;
    pending.current = true;
    setRemoving(name);
    setDeleteFeedback({ message: "", error: false });
    try {
      await engineering("", { action: "delete-library-file", kind, name });
      setFiles(previous => previous?.filter(file => file !== name) ?? []);
      setResult(null);
      setReload(value => value + 1);
      setDeleteFeedback({ message: `已删除 ${name}`, error: false });
      fileHeading.current?.focus();
    } catch (error) {
      setDeleteFeedback({ message: (error as Error).message, error: true });
    } finally {
      pending.current = false;
      setRemoving(null);
    }
  }

  return <div className="knowledge-layout">
    {opened && <DocumentReader chapter={opened.chapter} key={opened.name} onSource={(name,block)=>setOpened({name,block})} name={opened.name} block={opened.block} kind={kind} url={fileUrl(kind, opened.name)}
      onExit={() => {setOpened(null); refresh();}} />}
      <div className="resource-surface">
        <section className="resource-group" aria-labelledby="standards-title">
          <div className="resource-section-head"><h2 id="standards-title">{libraries[kind]}</h2>
            {files && <span className="resource-muted">{files.length} 份文件</span>}</div>
          <form className="knowledge-search" onSubmit={search}>
            <Icon name="search" />
            <input className="resource-field" type="search" aria-label={`搜索${libraries[kind]}`} data-tutorial-target="knowledge-query" value={query} maxLength={1500}
              placeholder={kind === "standards" ? "搜索标准编号、文件名或条款" : "搜索文件名、选型手册或设计方法"} onChange={event => setQuery(event.target.value)} />
            <Button type="submit" variant="primary" data-tutorial-target="knowledge-submit" disabled={searching || busy || !term}>
              {searching ? "检索中…" : "检索正文"}
            </Button>
          </form>
          {currentResult && <div className="knowledge-results" aria-label="正文检索结果">
            <div className="resource-section-head" data-tutorial-target="knowledge-results"><h3>正文检索结果</h3>
              {currentResult.hits && <span className="resource-muted" role="status">{currentResult.hits.length} 条结果</span>}</div>
            {currentResult.error && <p className="resource-feedback error" role="alert">{currentResult.error}</p>}
            {searching && <p className="resource-muted" role="status">正在检索正文…</p>}
            {currentResult.hits?.length === 0 && <EmptyState icon="books" title="没有找到相关正文"
              action={<Button size="sm" onClick={() => { setQuery(""); setResult(null); }}>清除筛选</Button>} />}
            {!!currentResult.skipped?.length && <p className="resource-muted">未能索引正文的文件：{currentResult.skipped.join("、")}</p>}
            {hits?.map((hit, index) => <article className="knowledge-hit" key={index} data-tutorial-target="knowledge-hit">
              <div><h4><button className="ir-open" onClick={() => setOpened({...hit,chapter:true})}>{hit.name}</button></h4>{hit.section && <p className="resource-muted">{hit.section}</p>}</div>
              <a href={fileUrl(kind, hit.name)} aria-label={`下载原文 ${hit.name}`}><Icon name="download" />下载原文</a>
              <SearchExcerpt text={hit.text} pattern={pattern} />
            </article>)}
          </div>}
        </section>
        <section className="resource-group knowledge-files" aria-labelledby="standards-files"
          hidden={Boolean(currentResult?.hits?.length && files && !visible.length)}>
          <div className="resource-section-head" data-tutorial-target="knowledge-files"><h2 id="standards-files" ref={fileHeading} tabIndex={-1}>{term ? "匹配的文件名" : "资料文件"}</h2>
            {term && files && <span className="resource-muted">{visible.length} 份文件</span>}</div>
          {notice && <p className="resource-muted" role="status">{notice}</p>}
          {deleteFeedback.message && <p className={`resource-feedback ${deleteFeedback.error ? "error" : "success"}`}
            role={deleteFeedback.error ? "alert" : "status"}>{deleteFeedback.message}</p>}
          {loadError && <div className="resource-feedback error" role="alert">{loadError} <Button size="sm"
            onClick={() => { setLoadError(""); setReload(value => value + 1); }}>重试</Button></div>}
          {!files && !loadError && <p className="resource-muted" role="status">正在读取资料…</p>}
          {files && !visible.length && term && files.length > 0 && !currentResult &&
            <p className="resource-muted" role="status">文件名中没有这个关键词。按回车或点击「检索正文」查找文件内容。</p>}
          {files && !visible.length && (!term || !files.length || currentResult) && <EmptyState icon="books" title={files.length ? "没有匹配的文件名" : "暂无资料"}
            action={term ? <Button size="sm" onClick={() => { setQuery(""); setResult(null); }}>清除筛选</Button> : null} />}
          {visible.length > 0 && <ul className="resource-file-list">{visible.map(name => <li key={name} className="resource-file-row knowledge-file-row" data-tutorial-target="knowledge-file-row">
            <span className="resource-file-icon"><Icon name="file" /></span>
            <span className="resource-file-title"><button className="ir-open" onClick={() => setOpened({name})}>
              <strong>{name}</strong></button><small>{states[name]}</small></span>
            <a href={fileUrl(kind, name)} aria-label={`下载原文 ${name}`}><Icon name="download" />下载原文</a>
            <Button type="button" className="knowledge-file-delete" size="sm" variant="ghost" icon="trash"
              aria-label={`删除 ${name}`} title={removing === name ? "正在删除…" : "删除资料"}
              disabled={busy || searching} onClick={() => void remove(name)}>{null}</Button>
          </li>)}</ul>}
        </section>
      </div>
      <aside className="resource-surface knowledge-upload" id="library-upload" aria-labelledby="library-upload-title">
        <div className="resource-sticky-content">
          <div className="resource-section-head"><h2 id="library-upload-title">上传资料</h2></div>
          <div className="knowledge-dropzone" data-dragging={dragging} data-tutorial-target="knowledge-upload"
            onDragEnter={event => {
              if (!event.dataTransfer.types.includes("Files")) return;
              event.preventDefault();
              dragDepth.current += 1;
              if (files && !busy && !searching) setDragging(true);
            }}
            onDragOver={event => {
              event.preventDefault();
              event.dataTransfer.dropEffect = files && !busy && !searching ? "copy" : "none";
            }}
            onDragLeave={() => {
              dragDepth.current = Math.max(0, dragDepth.current - 1);
              if (!dragDepth.current) setDragging(false);
            }}
            onDrop={drop}>
            <Icon name="upload" />
            <p>拖入文件以上传至{libraries[kind]}</p>
            <Button type="button" variant="secondary" disabled={!files || busy || searching}
              aria-describedby="library-upload-formats" onClick={() => uploadInput.current?.click()}>选择文件</Button>
            <input ref={uploadInput} type="file" multiple hidden disabled={!files || busy || searching}
              accept=".pdf,.docx,.xlsx,.md,.txt,.csv,.tsv,.json,.xml,.log,.rst"
              onChange={event => {
                const batch = Array.from(event.currentTarget.files ?? []);
                event.currentTarget.value = "";
                void upload(batch);
              }} />
            <small className="resource-muted" id="library-upload-formats">支持文本 PDF、DOCX、XLSX 和常见文本，每份最多 20 MB。</small>
          </div>
          {uploading && <p className="resource-muted" role="status">正在上传资料…</p>}
          {uploadFeedback.message && <p className="resource-feedback success" role="status">{uploadFeedback.message}</p>}
          {uploadFeedback.errors.length > 0 && <ul className="resource-feedback error knowledge-upload-errors" role="alert">
            {uploadFeedback.errors.map((message, index) => <li key={index}>{message}</li>)}
          </ul>}
        </div>
      </aside>
  </div>;
}
