"use client";

import { useEffect, useRef, useState } from "react";
import { workspaceRequest } from "../lib/local-workspace";
import { useRunningThreads } from "../lib/chat-context";
import Icon from "./ui-icon";
import Button from "./ui/button";
import { WorkspaceLinks } from "./workbench-navigation";

const THREAD_PAGE_SIZE = 5;

export function ProjectSidebar({ state, switchThread, newThread, edit, remove, restored }) {
  const disabled = !restored;
  const runningThreads = useRunningThreads();
  const [expanded, setExpanded] = useState({});
  const [search, setSearch] = useState("");
  const query = search.trim().toLocaleLowerCase();
  const matches = name => (name || "").toLocaleLowerCase().includes(query);
  const rows = project => {
    const projectId = project?.id ?? null;
    const groupKey = projectId ?? "solo";
    const all = !query || (project && matches(project.name));
    const items = state.list.filter(item => (item.projectId ?? null) === projectId && (all || matches(item.title || item.name)))
      .slice()
      .sort((a, b) => (b.updatedAt ?? 0) - (a.updatedAt ?? 0) ||
        ((b.id === state.current) - (a.id === state.current)) ||
        state.list.indexOf(b) - state.list.indexOf(a));
    const open = Boolean(expanded[groupKey]);
    const visible = open || query ? items : items.slice(0, THREAD_PAGE_SIZE);
    if (!items.length) return null;
    return <>
      {visible.map(item => {
        const running = runningThreads.includes(item.id);
        return <div className="thread-row" key={item.id}>
          <button className="thread-name" aria-current={item.id === state.current ? "page" : undefined}
            disabled={disabled} onClick={() => switchThread(item.id)} title={item.title || item.name}>
            <Icon name="chat" /><span>{item.title || item.name}</span>
          </button>
          {running && <span className="progress-spinner thread-spinner" role="status" aria-label="对话运行中" title="对话运行中" />}
          <button className="thread-icon" aria-label={`设置对话：${item.title || item.name}`} title="对话设置" disabled={disabled}
            onClick={() => edit({ thread: item })}><Icon name="more" /></button>
          <button className="thread-icon delete-thread" aria-label={`删除对话：${item.title || item.name}`} title="删除本地对话"
            disabled={disabled || running} onClick={() => remove(item)}><Icon name="close" /></button>
        </div>;
      })}
      {!query && items.length > THREAD_PAGE_SIZE && <button className="thread-expand" aria-expanded={open}
        onClick={() => setExpanded(previous => ({ ...previous, [groupKey]: !open }))}>
        <Icon name="chevron" />{open ? "收起" : `展开全部 ${items.length} 个对话`}
      </button>}
    </>;
  };
  const projects = state.projects.map(project => ({ project, threads: rows(project) }))
    .filter(({ project, threads }) => threads || matches(project.name));
  const standalone = rows(null);
  return <aside className="conversation-sidebar workspace-panel" aria-label="项目和对话">
    <div className="conversation-heading">
      <Button icon="create" onClick={() => newThread(null)} disabled={disabled}>新对话</Button>
      <Button variant="ghost" icon="folderPlus" onClick={() => edit({ project: {} })} disabled={disabled}>新建项目</Button>
      <label className="sidebar-search">
        <Icon name="search" />
        <input type="search" value={search} onChange={event => setSearch(event.target.value)}
          aria-label="搜索项目和对话" placeholder="搜索对话" />
      </label>
    </div>
    <nav className="thread-list" aria-label="切换对话">
      {projects.map(({ project, threads }) => <section className="project-group" key={project.id}>
        <div className="project-label"><button title={project.name} disabled={disabled} onClick={() => edit({ project })}>
          <Icon name="folder" /><span>{project.name}</span></button>
          <button className="thread-icon" title="项目中新建对话" aria-label={`在项目 ${project.name} 中新建对话`}
            disabled={disabled} onClick={() => newThread(project.id)}><Icon name="plus" /></button></div>
        {threads}
      </section>)}
      {standalone && <section className="project-group"><h3>{query ? "匹配的对话" : "最近对话"}</h3>{standalone}</section>}
      {query && !standalone && !projects.length && <p className="thread-no-matches" role="status">未找到匹配的对话或项目</p>}
    </nav>
    <WorkspaceLinks />
  </aside>;
}

export function ScopeEditor({ editor, projects, save, close }) {
  const project = editor.project;
  const item = project ?? editor.thread;
  const dialog = useRef(null);
  const [name, setName] = useState(project?.name ?? "");
  const [description, setDescription] = useState(project?.description ?? "");
  const [projectId, setProjectId] = useState(item.projectId ?? "");
  const [binding, setBinding] = useState(item.binding);
  const [wpsTemplate, setWpsTemplate] = useState(item.wpsTemplate ?? "");
  const [wpsTemplates, setWpsTemplates] = useState([]);
  const [cadTemplate, setCadTemplate] = useState(item.cadTemplate ?? "");
  const [cadTemplates, setCadTemplates] = useState([]);
  useEffect(() => { setWpsTemplate(item.wpsTemplate ?? ""); }, [item.wpsTemplate]);
  useEffect(() => { setCadTemplate(item.cadTemplate ?? ""); }, [item.cadTemplate]);
  useEffect(() => {
    if (project) return;
    let active = true;
    fetch("/api/wps-library").then(response => response.json())
      .then(data => { if (active) setWpsTemplates(data.templates ?? []); }).catch(() => {});
    fetch("/api/engineering?kind=cad-templates").then(response => response.json())
      .then(data => { if (active) setCadTemplates(data.files ?? []); }).catch(() => {});
    return () => { active = false; };
  }, [project, item.wpsTemplate, item.cadTemplate]);
  const [busy, setBusy] = useState(null);
  const [error, setError] = useState("");
  useEffect(() => { dialog.current.showModal(); }, []);
  const inherited = projects.find(value => value.id === projectId)?.binding;
  async function choose() {
    setBusy("choose"); setError("");
    try {
      const result = await workspaceRequest({ action: "choose-workspace", binding: binding?.id ?? inherited?.id });
      if (result.binding) setBinding(result.binding);
    } catch (error) { setError(error.message); }
    finally { setBusy(null); }
  }
  async function submit(event) {
    event.preventDefault();
    if (busy) return;
    if (!project) {
      save({ ...item, projectId: projectId || null, binding, cadTemplate, wpsTemplate });
      return;
    }
    const projectName = name.trim();
    if (!projectName) return;
    let folder = binding;
    if (!folder) {
      setBusy("save"); setError("");
      try {
        const result = await workspaceRequest({ action: "create-project-workspace", name: projectName });
        folder = result.binding;
        if (!folder) throw new Error("没有收到创建的项目文件夹，请重试。");
      } catch (error) {
        setError(error.message);
        return;
      } finally { setBusy(null); }
    }
    save({ id: item.id ?? crypto.randomUUID(), name: projectName, description: description.trim(), binding: folder });
  }
  return <dialog ref={dialog} aria-labelledby="scope-dialog-title" className="settings-dialog scope-dialog" onCancel={event => {
    event.preventDefault(); if (!busy) close();
  }}>
    <form className="connection-form" onSubmit={submit}>
      <h2 id="scope-dialog-title">{project ? (item.id ? "项目设置" : "新建项目") : "对话设置"}</h2>
      {project ? <>
        <label>项目名称<input value={name} maxLength={80} required disabled={busy === "save"} onChange={event => setName(event.target.value)} /></label>
        <label>项目介绍<textarea value={description} rows={5} maxLength={4000} disabled={busy === "save"} onChange={event => setDescription(event.target.value)} /></label>
        <p>项目介绍会随项目内的对话发给所选模型。</p>
      </> : <label>所属项目<select value={projectId} onChange={event => setProjectId(event.target.value)}>
        <option value="">独立对话</option>{projects.map(value => <option key={value.id} value={value.id}>{value.name}</option>)}
      </select></label>}
      {!project && <>
        <label>本对话 CAD 模板<select value={cadTemplate} onChange={e => setCadTemplate(e.target.value)}>
          <option value="">AutoCAD 默认空白图纸</option>
          {cadTemplates.map(file => {
            const name = typeof file === "string" ? file : file.name;
            return <option key={name} value={name}>{name}</option>;
          })}
        </select></label>
        <label>本对话 WPS 模板<select value={wpsTemplate} onChange={e => setWpsTemplate(e.target.value)}>
          <option value="">尚未绑定</option>
          {wpsTemplates.map(template => <option key={template.id} value={template.id}>{template.title}</option>)}
        </select></label>
        <p>每个对话最多绑定一个 CAD 和一个 WPS 模板。WPS 可从同一模板生成多份文档。</p>
        <a href={`/templates?${new URLSearchParams({ thread: item.id })}`}>管理 AutoCAD 和 WPS 模板 →</a>
      </>}
      <div className="scope-folder"><strong>{project ? "项目文件夹" : "对话工作区"}</strong>
        <p>{binding?.path ?? inherited?.path ?? (project ? "默认在成果总文件夹下创建同名文件夹" : "在保存位置下创建对话文件夹")}</p>
        <button type="button" disabled={Boolean(busy)} onClick={choose}>{busy === "choose" ? "等待 Windows 选择…" : "选择文件夹"}</button>
        {!project && binding && <button type="button" disabled={Boolean(busy)} onClick={() => setBinding(undefined)}>恢复继承</button>}
      </div>
      {error && <p role="alert">{error}</p>}
      <div className="settings-actions"><button type="button" disabled={Boolean(busy)} onClick={close}>取消</button>
        <Button type="submit" variant="primary" disabled={Boolean(busy || (project && !name.trim()))}>
          {busy === "save" ? "正在创建文件夹…" : "保存"}</Button></div>
    </form>
  </dialog>;
}
