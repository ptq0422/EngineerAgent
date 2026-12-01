"use client";

import { useEffect, useRef, useState } from "react";
import { useAuiState } from "@assistant-ui/react";
import { workspaceRequest } from "./local-workspace";

export function ProjectSidebar({ state, switchThread, newThread, edit, remove, restored }) {
  const disabled = useAuiState(value => value.thread.isRunning) || !restored;
  const rows = projectId => state.list.filter(item => (item.projectId ?? null) === projectId).map(item => <div className="thread-row" key={item.id}>
    <button className="thread-name" aria-current={item.id === state.current ? "page" : undefined}
      disabled={disabled} onClick={() => switchThread(item.id)} title={item.title || item.name}>{item.title || item.name}</button>
    <button className="thread-icon" aria-label={`设置对话：${item.title || item.name}`} title="对话设置" disabled={disabled}
      onClick={() => edit({ thread: item })}>···</button>
    <button className="thread-icon delete-thread" aria-label={`删除对话：${item.title || item.name}`} title="删除本地对话"
      disabled={disabled} onClick={() => remove(item)}>×</button>
  </div>);
  return <aside className="conversation-sidebar" aria-label="项目和对话">
    <div className="conversation-heading"><h2>项目和对话</h2>
      <button onClick={() => newThread(null)} disabled={disabled}>＋ 新对话</button>
      <button onClick={() => edit({ project: {} })} disabled={disabled}>新建项目</button>
    </div>
    <nav aria-label="切换对话">
      {state.projects.map(project => <section className="project-group" key={project.id}>
        <div className="project-label"><button title={project.name} disabled={disabled} onClick={() => edit({ project })}>{project.name}</button>
          <button className="thread-icon" title="项目中新建对话" aria-label={`在项目 ${project.name} 中新建对话`}
            disabled={disabled} onClick={() => newThread(project.id)}>＋</button></div>
        {rows(project.id)}
      </section>)}
      <section className="project-group"><h3>独立对话</h3>{rows(null)}</section>
    </nav>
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
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => { dialog.current.showModal(); }, []);
  const inherited = projects.find(value => value.id === projectId)?.binding;
  async function choose() {
    setBusy(true); setError("");
    try {
      const result = await workspaceRequest("choose-workspace", binding?.id ?? inherited?.id);
      if (result.binding) setBinding(result.binding);
    } catch (error) { setError(error.message); }
    finally { setBusy(false); }
  }
  return <dialog ref={dialog} aria-labelledby="scope-dialog-title" className="settings-dialog scope-dialog" onCancel={event => {
    event.preventDefault(); if (!busy) close();
  }}>
    <form className="connection-form" onSubmit={event => {
      event.preventDefault();
      if (project && (!name.trim() || !binding)) return;
      save(project ? { id: item.id ?? crypto.randomUUID(), name: name.trim(), description: description.trim(), binding }
        : { ...item, projectId: projectId || null, binding });
    }}>
      <h2 id="scope-dialog-title">{project ? (item.id ? "项目设置" : "新建项目") : "对话设置"}</h2>
      {project ? <>
        <label>项目名称<input value={name} maxLength={80} required onChange={event => setName(event.target.value)} /></label>
        <label>项目介绍<textarea value={description} rows={5} maxLength={4000} onChange={event => setDescription(event.target.value)} /></label>
        <p>项目介绍会随项目内的对话发给所选模型。</p>
      </> : <label>所属项目<select value={projectId} onChange={event => setProjectId(event.target.value)}>
        <option value="">独立对话</option>{projects.map(value => <option key={value.id} value={value.id}>{value.name}</option>)}
      </select></label>}
      <div className="scope-folder"><strong>{project ? "项目文件夹" : "对话工作区"}</strong>
        <p>{binding?.path ?? inherited?.path ?? (project ? "请选择项目文件夹" : "使用默认成果目录")}</p>
        <button type="button" disabled={busy} onClick={choose}>{busy ? "等待 Windows 选择…" : "选择文件夹"}</button>
        {!project && binding && <button type="button" disabled={busy} onClick={() => setBinding(undefined)}>恢复继承</button>}
      </div>
      {error && <p role="alert">{error}</p>}
      <div className="settings-actions"><button type="button" disabled={busy} onClick={close}>取消</button>
        <button className="primary" disabled={busy || Boolean(project && (!name.trim() || !binding))}>保存</button></div>
    </form>
  </dialog>;
}
