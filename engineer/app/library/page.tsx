"use client";

import { useEffect, useState, type FormEvent } from "react";
import Link from "next/link";
import { conversationScope, conversationsKey } from "../local-workspace";

const unitNames = { mm: "毫米", cm: "厘米", m: "米", in: "英寸", ft: "英尺" };
const collections = { cad: "CAD 制图规范", wps: "WPS 文档规范", components: "CAD 组件库", "cad-templates": "CAD 模板库" };
type Collection = keyof typeof collections;
type Hit = { kind: "cad" | "wps"; name: string; section: string; text: string };
type Component = { component_id: string; name: string; block_name: string; category: string; spec?: string | null;
  library: "components" | "custom" };

async function api(query = "", body?: FormData | Record<string, string>) {
  const init = body instanceof FormData ? { method: "POST", body }
    : body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }
    : undefined;
  const response = await fetch(`/api/engineering${query}`, init);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error);
  return data;
}

const fileLink = (kind: string, name: string) => `/api/engineering?${new URLSearchParams({ kind, name })}`;

export default function Library() {
  const [collection, setCollection] = useState<Collection>("cad");
  const [files, setFiles] = useState<string[]>([]);
  const [unit, setUnit] = useState("");
  const [templates, setTemplates] = useState<string[]>([]);
  const [cadTemplate, setCadTemplate] = useState("");
  const [outputFolder, setOutputFolder] = useState("");
  const [defaultOutputFolder, setDefaultOutputFolder] = useState("");
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<Hit[]>([]);
  const [blocks, setBlocks] = useState<Component[]>([]);
  const [note, setNote] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [activeWorkspace, setActiveWorkspace] = useState("");

  useEffect(() => {
    try {
      const scope = conversationScope(JSON.parse(localStorage.getItem(conversationsKey) ?? "null"));
      setActiveWorkspace(scope.binding?.path ?? "");
    } catch {}
    Promise.all([api("?action=preferences"), api("?kind=cad-templates")]).then(([preferences, library]) => {
      setUnit(preferences.unit ?? "");
      setCadTemplate(preferences.cadTemplate ?? "");
      setOutputFolder(preferences.outputFolder ?? "");
      setDefaultOutputFolder(preferences.defaultOutputFolder ?? "");
      setTemplates(library.files);
    }).catch(e => setError(e.message));
  }, []);
  useEffect(() => {
    let active = true;
    api(`?kind=${collection}`).then(data => { if (active) setFiles(data.files); })
      .catch(e => { if (active) setError(e.message); });
    return () => { active = false; };
  }, [collection]);

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError("");
    setNote("");
    try { await action(); } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }

  function upload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    data.set("kind", collection);
    void run(async () => {
      const uploaded = await api("", data);
      setFiles(current => [...current, uploaded.name].sort((a, b) => a.localeCompare(b, "zh-CN")));
      if (collection === "cad-templates") {
        setTemplates(current => [...current, uploaded.name].sort((a, b) => a.localeCompare(b, "zh-CN")));
        setCadTemplate(uploaded.name);
      }
      setNote(`已保存 ${uploaded.name}`);
      form.reset();
    });
  }

  function search(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setHits([]);
    setBlocks([]);
    void run(async () => {
      if (collection === "components") {
        const result = await api("", { action: "components", query });
        setBlocks(result.components);
        setNote([result.total ? `找到 ${result.total} 个具名图块，最多显示 25 项。` : "没有匹配的具名图块。",
          ...(result.warnings ?? [])].join(" "));
      } else {
        const result = await api("", { action: "standards", kind: collection, query });
        setHits(result.hits);
        setNote([result.hits.length ? "" : "当前资料库没有可检索的片段。",
          result.skipped.length ? `无法提取文字的文件：${result.skipped.join("、")}` : ""].filter(Boolean).join(" "));
      }
    });
  }

  return <>
    <header className="top"><a href="/">返回工作台</a><h1>工程资料库</h1><a href="/templates">WPS 模板库</a></header>
    <div className="wps-library">
      <section><h2>长期记忆</h2>
        <form onSubmit={event => {
          event.preventDefault();
          void run(async () => {
            await api("", { action: "preferences", unit });
            setNote("默认图纸单位已保存，对新对话生效。");
          });
        }}>
          <label>默认图纸单位<select value={unit} onChange={event => setUnit(event.target.value)} required>
            <option value="">未设置（新图按毫米）</option>
            {Object.entries(unitNames).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select></label>
          <button type="submit" disabled={busy || !unit}>保存默认单位</button>
        </form>
      </section>
      <section><h2>默认 CAD 模板</h2>
        <form onSubmit={event => {
          event.preventDefault();
          void run(async () => {
            const result = await api("", { action: "cad-template", template: cadTemplate });
            setCadTemplate(result.cadTemplate ?? "");
            setNote(result.cadTemplate ? `后续新图使用 ${result.cadTemplate}` : "已恢复 AutoCAD 默认模板。");
          });
        }}>
          <label>新图使用的模板<select value={cadTemplate} onChange={event => setCadTemplate(event.target.value)}>
            <option value="">使用 AutoCAD 默认模板</option>
            {cadTemplate && !templates.includes(cadTemplate) && <option value={cadTemplate}>{cadTemplate}（文件缺失）</option>}
            {templates.map(name => <option key={name} value={name}>{name}</option>)}
          </select></label>
          <button type="submit" disabled={busy}>保存 CAD 模板</button>
        </form>
        <p>选择「CAD 模板库」可上传 DWT 或 DWG。保存设置后，后续从工作台新建的图纸都基于该模板。</p>
      </section>
      <section id="output-folder"><h2>成果保存位置</h2>
        <p><code>{activeWorkspace || outputFolder || defaultOutputFolder || "Windows 文档 / EngineerAgent 成果"}</code></p>
        <Link href="/#workspace-files">前往工作台选择工作区</Link>
      </section>
      <section><h2>本机文件</h2>
        <label>资料类别<select value={collection} disabled={busy} onChange={event => {
          setCollection(event.target.value as Collection);
          setFiles([]); setHits([]); setBlocks([]); setNote(""); setError("");
        }}>
          {Object.entries(collections).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select></label>
        <form onSubmit={upload} key={collection}>
          <label>资料文件<input type="file" name="file" required
            accept={collection === "components" ? ".dwg" : collection === "cad-templates" ? ".dwt,.dwg" : ".md,.txt,.pdf,.docx,.xlsx"} /></label>
          <button disabled={busy}>{collection === "components" ? "上传 DWG" : collection === "cad-templates" ? "上传 CAD 模板" : "上传规范资料"}</button>
        </form>
        {files.length ? <ul>{files.map(name => <li key={name}><a href={fileLink(collection, name)}>{name}</a></li>)}</ul>
          : <p>该目录暂无文件。</p>}
      </section>
      {collection !== "cad-templates" && <section><h2>{collection === "components" ? "查找 CAD 图块" : "检索规范"}</h2>
        <form onSubmit={search}>
          <label>{collection === "components" ? "图块名称或规格" : "规范问题"}
            <input value={query} maxLength={collection === "components" ? 100 : 1500}
              onChange={event => setQuery(event.target.value)} required={collection !== "components"} />
          </label>
          <button className="primary" disabled={busy}>搜索</button>
        </form>
        {hits.map((hit, index) => <article key={`${hit.name}:${hit.section}:${index}`}>
          <a href={fileLink(hit.kind, hit.name)}>{hit.name}</a> · {hit.section}
          <p>{hit.text}</p>
        </article>)}
        {blocks.length > 0 && <ul>{blocks.map(block => <li key={block.component_id}>
          {[block.name, block.spec, block.category, block.library === "components" ? "项目组件库" : "自定义图块库",
            block.name === block.block_name ? undefined : block.block_name].filter(Boolean).join(" · ")}
        </li>)}</ul>}
      </section>}
      {(note || error) && <section>
        {note && <p role="status">{note}</p>}
        {error && <p role="alert">{error}</p>}
      </section>}
    </div>
  </>;
}
