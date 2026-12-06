"use client";
import { useEffect, useState } from "react";
import { engineering } from "../lib/engineering-client";

type Hit = { name: string; section: string; text: string };
const fileUrl = (name: string) => "/api/engineering?" + new URLSearchParams({ kind: "cad", name });

export default function KnowledgeLibrary() {
  const [files, setFiles] = useState<string[]>([]);
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<Hit[] | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  async function load() { setFiles((await engineering("?kind=cad")).files); }
  useEffect(() => { void load().catch(e => setError(e.message)); }, []);
  async function run(action: () => Promise<void>) {
    setBusy(true); setError("");
    try { await action(); } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }
  const visible = files.filter(file => file.toLowerCase().includes(query.trim().toLowerCase()));
  return <>
    <header className="top"><a href="/">← 工作台</a><h1>知识库</h1><a href="/templates">模板库</a><a href="/settings">⚙ 设置</a></header>
    <div className="simple-library">
      <section>
        <h2>CAD 制图规范</h2>
        <p>可上传任意格式，每个文件最多 20 MB。PDF、DOCX、XLSX 和常见文本支持正文检索，其他格式可按文件名查找。</p>
        <form className="library-toolbar" onSubmit={event => {
          event.preventDefault(); const form = event.currentTarget;
          const data = new FormData(form); data.set("kind", "cad");
          void run(async () => { await engineering("", data); form.reset(); await load(); });
        }}>
          <label>选择文件 <input aria-label="上传规范文件" type="file" name="file" required /></label>
          <button className="primary" disabled={busy}>↑ 上传</button>
        </form>
        <form className="library-toolbar" onSubmit={event => {
          event.preventDefault(); setHits(null);
          void run(async () => setHits((await engineering("", { action: "standards", kind: "cad", query: query.trim() })).hits));
        }}>
          <input type="search" aria-label="搜索规范" value={query} maxLength={1500} placeholder="搜索文件名或规范内容" onChange={event => { setQuery(event.target.value); setHits(null); }} />
          <button disabled={busy || !query.trim()}>检索正文</button>
        </form>
        <ul className="library-files">{visible.map(name => <li key={name}>
          <a href={fileUrl(name)}>▤ {name}</a>
          <button type="button" disabled={busy} aria-label={`删除 ${name}`} onClick={() => {
            if (window.confirm(`删除知识库中的「${name}」？`)) void run(async () => {
              await engineering("", { action: "delete-standard", name }); setHits(null); await load();
            });
          }}>删除</button>
        </li>)}</ul>
        {!visible.length && <p>{files.length ? "没有匹配的文件名。" : "知识库为空。"}</p>}
        {hits && <div><h3>正文检索结果</h3>{hits.length ? hits.map((hit, index) => <article key={index}>
          <a href={fileUrl(hit.name)}>{hit.name} · {hit.section}</a><p>{hit.text}</p>
        </article>) : <p>没有找到相关正文。</p>}</div>}
        {error && <p role="alert">{error}</p>}
      </section>
    </div>
  </>;
}
