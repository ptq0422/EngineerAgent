"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { engineering } from "../lib/engineering-client";
import { templateProfileLabel, templateProfileSummary } from "../lib/cad-template-profile";
import Badge from "../components/ui/badge";
import Button from "../components/ui/button";
import EmptyState from "../components/ui/empty-state";
import Icon from "../components/ui-icon";
import { ResourceLink } from "../components/workbench-navigation";
import type { TemplateThread } from "./page";

type CadTemplate = {
  name: string; size: number; dwgVersion: string; profilePresent: boolean; profileComplete: boolean;
  missingProfileFields: string[]; profileErrors: string[]; profile: Record<string, unknown> | null;
};
type Catalog = { files: string[]; profiles: Map<string, CadTemplate>; profileError: boolean };
const defaultName = "AutoCAD 默认空白图纸";
const format = (name: string) => name.slice(-3).toUpperCase();
const profileText = (value: unknown) => typeof value === "string" && value.trim() ? value : "未登记";

async function readCatalog(): Promise<Catalog> {
  const [files, resource] = await Promise.all([
    engineering("?kind=cad-templates").then(data => data.files as string[]),
    engineering("?action=cad-resources").catch(() => null),
  ]);
  const profiles = new Map<string, CadTemplate>((resource?.templates ?? []).map((item: CadTemplate) => [item.name, item]));
  return { files, profiles, profileError: !resource };
}

function profileState(item?: CadTemplate) {
  if (!item) return "档案未加载";
  if (item.profileErrors.length) return "档案格式有误";
  if (!item.profilePresent) return "暂无档案";
  return item.profileComplete ? "档案完整" : "档案待补充";
}

export default function CadTemplates({ thread, bind }: { thread: TemplateThread | null; bind: (name: string) => void }) {
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [query, setQuery] = useState("");
  const [browsing, setBrowsing] = useState<string | null>(null);
  const [loadError, setLoadError] = useState("");
  const [feedback, setFeedback] = useState("");
  const [error, setError] = useState("");
  const [uploading, setUploading] = useState(false);
  const [reload, setReload] = useState(0);
  const uploadForm = useRef<HTMLDetailsElement>(null);
  const detailHeading = useRef<HTMLHeadingElement>(null);

  useEffect(() => {
    let active = true;
    readCatalog().then(next => { if (active) setCatalog(next); })
      .catch(error => { if (active) setLoadError(error.message); });
    return () => { active = false; };
  }, [reload]);

  const selected = thread?.cadTemplate ?? "";
  const inspected = browsing ?? selected;
  const item = catalog?.profiles.get(inspected);
  const validProfile = item?.profile && !item.profileErrors.length ? item.profile : null;
  const missing = Boolean(inspected && catalog && !catalog.files.includes(inspected));
  const term = query.trim().toLocaleLowerCase();
  const visible = catalog?.files.filter(name => {
    const metadata = catalog.profiles.get(name);
    const profile = metadata?.profileErrors.length ? null : metadata?.profile;
    return [name, profile?.title, profile?.page_size, profile?.unit].some(
      value => typeof value === "string" && value.toLocaleLowerCase().includes(term));
  }) ?? [];

  function choose(name: string) {
    setError("");
    setFeedback("");
    try {
      bind(name);
      setFeedback(name ? `已为「${thread?.title}」选用 ${name}` : `「${thread?.title}」已恢复默认模板`);
    } catch (error) { setError((error as Error).message); }
  }

  async function upload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    data.set("kind", "cad-templates");
    const profile = data.get("profile");
    if (profile instanceof File && !profile.name) data.delete("profile");
    setUploading(true);
    setError("");
    setFeedback("");
    try {
      const { name } = await engineering("", data);
      form.reset();
      if (uploadForm.current) {
        uploadForm.current.open = false;
        uploadForm.current.querySelector("summary")?.focus();
      }
      setQuery("");
      setBrowsing(name);
      setFeedback(`已上传 ${name}`);
      setCatalog(previous => {
        const files = [...new Set([...(previous?.files ?? []), name])].sort((a, b) => a.localeCompare(b, "zh-CN"));
        return { files, profiles: previous?.profiles ?? new Map(), profileError: previous?.profileError ?? false };
      });
      try { setCatalog(await readCatalog()); setLoadError(""); }
      catch { setLoadError("模板已保存，暂时无法刷新列表。"); }
    } catch (error) { setError((error as Error).message); }
    finally { setUploading(false); }
  }

  function browse(name: string) {
    setBrowsing(name);
    if (window.matchMedia("(max-width: 740px)").matches) requestAnimationFrame(() => {
      detailHeading.current?.focus({ preventScroll: true });
      detailHeading.current?.scrollIntoView({ block: "start", behavior: "instant" });
    });
  }

  return <section className="template-category" aria-label="AutoCAD 图纸模板">
    <div className="template-binding">
      <Icon name="drawing" />
      <div data-tutorial-target="template-current"><span>本对话 CAD 模板</span><strong>{thread ? selected || defaultName : "请先打开对话"}</strong></div>
      {selected && catalog && !catalog.files.includes(selected) && <Badge tone="warning">原件缺失</Badge>}
    </div>
    <div className="template-catalog-layout">
      <section className="resource-surface">
        <div className="resource-section-head">
          <h2>图纸模板</h2>
          <Button size="sm" icon="plus" onClick={() => {
            if (uploadForm.current) uploadForm.current.open = true;
            uploadForm.current?.querySelector("input")?.focus();
          }}>上传模板</Button>
        </div>
        <div className="template-search">
          <Icon name="search" />
          <input type="search" aria-label="搜索 CAD 模板" data-tutorial-target="template-search"
            placeholder="按名称、图幅或单位搜索" value={query} onChange={event => setQuery(event.target.value)} />
          {catalog && <span>{visible.length} 个文件</span>}
        </div>
        {loadError && <div className="resource-feedback error" role="alert">{loadError} <Button size="sm"
          onClick={() => { setLoadError(""); setReload(value => value + 1); }}>重试</Button></div>}
        {!catalog && !loadError && <p role="status" className="resource-muted">正在读取模板…</p>}
        {catalog?.profileError && <p role="status" className="resource-feedback">档案暂不可用，仍可选用模板文件。</p>}
        <ul className="resource-file-list">
          {!term && <li><button type="button" className="template-file" aria-pressed={inspected === ""} onClick={() => browse("")}>
            <span className="resource-file-icon"><Icon name="drawing" /></span>
            <span className="resource-file-title"><strong>{defaultName}</strong><small>不使用自定义模板</small></span>
            {thread && !selected && <Badge tone="brand">当前选用</Badge>}
          </button></li>}
          {visible.map(name => {
            const metadata = catalog?.profiles.get(name);
            const profile = metadata?.profileErrors.length ? null : metadata?.profile;
            const details = [format(name), profile?.page_size, profile?.unit].filter(value => typeof value === "string" && value);
            return <li key={name}><button type="button" className="template-file" data-tutorial-target="template-option"
              aria-pressed={inspected === name} onClick={() => browse(name)}>
              <span className="resource-file-icon"><Icon name="drawing" /></span>
              <span className="resource-file-title"><strong>{name}</strong><small>{details.join(" · ")}</small></span>
              {selected === name && <Badge tone="brand">当前选用</Badge>}
            </button></li>;
          })}
        </ul>
        {catalog && visible.length === 0 && <EmptyState icon="drawing" title={term ? "没有匹配的模板" : "还没有上传 CAD 模板"}
          action={term && <Button size="sm" onClick={() => setQuery("")}>清除筛选</Button>} />}
        <details ref={uploadForm} className="template-upload resource-disclosure">
          <summary>添加 DWG 或 DWT</summary>
          <form className="resource-form" onSubmit={upload}>
            <label>模板文件 <input type="file" name="file" accept=".dwg,.dwt" required disabled={uploading} /></label>
            <label>配套档案（可选） <input type="file" name="profile" accept=".json" disabled={uploading} /></label>
            <small>模板最大 20 MB。档案文件名需与模板同名，后缀为 .cad-template.json。</small>
            <Button type="submit" variant="primary" icon="plus" disabled={uploading}>{uploading ? "上传中…" : "上传 CAD 模板"}</Button>
          </form>
        </details>
      </section>
      <aside className="resource-surface template-detail" aria-label="CAD 模板档案">
        <div className="resource-sticky-content">
          <div className="resource-section-head"><h2 ref={detailHeading} tabIndex={-1}>模板详情</h2>
            {inspected && <Badge tone={item?.profileComplete && !item.profileErrors.length ? "success" : "neutral"}>{missing ? "原件缺失" : profileState(item)}</Badge>}
          </div>
          <h3>{inspected || defaultName}</h3>
          {thread && inspected !== selected && <p className="resource-muted">正在查看详情，尚未更改本对话的模板。</p>}
          {inspected ? <>
            {missing ? <p className="resource-feedback">文件已移出模板库。请选择其他模板或恢复默认。</p> : <>
              <dl className="resource-facts">
                {templateProfileSummary(validProfile).filter(([label]) => label === "档案名称").map(([label, value]) =>
                  <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
                <div><dt>图幅</dt><dd>{profileText(validProfile?.page_size)}</dd></div>
                <div><dt>档案单位</dt><dd>{profileText(validProfile?.unit)}</dd></div>
                <div><dt>文件格式</dt><dd>{format(inspected)}{item?.dwgVersion && ` · ${item.dwgVersion}`}</dd></div>
                {item && <div><dt>文件大小</dt><dd>{(item.size / 1024).toFixed(1)} KB</dd></div>}
              </dl>
              {validProfile && <details className="template-profile-details">
                <summary>查看图层、布局和打印设置</summary>
                <dl className="resource-facts">
                  {["layers", "layouts", "title_block", "plot"].map(key => {
                    const value = validProfile[key];
                    const text = Array.isArray(value) ? value.join("、") : value && typeof value === "object"
                      ? Object.entries(value).map(([field, entry]) => `${field} ${String(entry)}`).join(" · ") : "";
                    return <div key={key}><dt>{templateProfileLabel(key)}</dt><dd>{text || "—"}</dd></div>;
                  })}
                </dl>
                {item?.missingProfileFields.length > 0 && <p className="resource-muted">待补充 {item.missingProfileFields.map(templateProfileLabel).join("、")}</p>}
              </details>}
              {item?.profileErrors.length > 0 && <p className="resource-muted">{item.profileErrors.join(" ")}</p>}
            </>}
          </> : <p className="resource-muted">使用默认图纸创建新图，无需上传模板。</p>}
          <div className="resource-actions">
            <Button variant="primary" icon="check" data-tutorial-target="template-bind"
              disabled={!thread || uploading || missing || selected === inspected || Boolean(inspected && !catalog)}
              onClick={() => choose(inspected)}>{!thread ? "打开对话后可选用" : selected === inspected ? "当前对话已选用" : inspected ? "选用于当前对话" : "恢复默认模板"}</Button>
            {inspected && catalog?.files.includes(inspected) && <a href={"/api/engineering?" + new URLSearchParams({ kind: "cad-templates", name: inspected })} download>下载模板</a>}
            {inspected && catalog?.files.includes(inspected) && <ResourceLink href={`/settings?${new URLSearchParams({ template: inspected, ...(thread ? { thread: thread.id } : {}) })}#cad-template-profiles`}>管理档案</ResourceLink>}
          </div>
        </div>
      </aside>
    </div>
    {feedback && <p className="resource-feedback success" role="status">{feedback}</p>}
    {error && <p className="resource-feedback error" role="alert">{error}</p>}
  </section>;
}
