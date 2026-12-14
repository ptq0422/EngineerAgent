"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AssistantRuntimeProvider, useAuiState, useLocalRuntime } from "@assistant-ui/react";
import dynamic from "next/dynamic";
import ConnectionSettings from "./connection-settings";
import DwgPreview from "./dwg-preview";
import EntityInspector from "./entity-inspector";
import { fileReference } from "./reference-chip";
import Icon from "./ui-icon";
import CadDrawingTools, { defaultCadDisplay } from "./cad-drawing-tools";
import AgentPanel from "./agent/agent-panel";
import EmptyState from "./ui/empty-state";
import Button from "./ui/button";
import IconButton from "./ui/icon-button";
import { LiveActivity, OpenPreview, markThreadRunning } from "../lib/chat-context";
import { WorkspaceBrowser, LocalFileContent } from "./workspace-browser";
import { conversationScope, conversationsKey } from "../lib/local-workspace";
import { ProjectSidebar, ScopeEditor } from "./project-sidebar";
import ThemeToggle from "./theme-toggle";
import { WorkbenchBrand, WorkspaceLinks } from "./workbench-navigation";
import DesktopApps from "./desktop-apps";
import WorkbenchPanel from "./workbench-panel";
import { FilePreviewDialog } from "./file-preview";
import useCadAnalysis from "../hooks/use-cad-analysis";
import useWorkspaceFiles from "../hooks/use-workspace-files";
import useCadDocument from "../hooks/use-cad-document";
import useAttachments from "../hooks/use-attachments";
import useLayout from "../hooks/use-layout";
import useThreadTasks from "../hooks/use-thread-tasks";
import { createChatAdapter } from "../lib/chat-adapter";
import useWorkbenchConnection from "../hooks/use-workbench-connection";

const ModelPreview = dynamic(() => import("./model-preview"), { ssr: false });


const defaultThreads = { current: "initial", list: [{ id: "initial", name: "对话 1" }], projects: [] };



function threadHistory(id) {
  try {
    const value = JSON.parse(localStorage.getItem(`engineering-chat:thread:${id}`) ?? "[]");
    if (!Array.isArray(value)) return [];
    return value.map(message => ({ ...message, createdAt: new Date(message.createdAt) }));
  } catch { return []; }
}

// 跟随会话运行时保存历史，隐藏助手面板时也能保存已经完成的回复。
function RememberHistory({ id, enabled, onTitle }) {
  const messages = useAuiState(state => state.thread.messages);
  const running = useAuiState(state => state.thread.isRunning);
  useEffect(() => {
    if (!enabled || running || !messages.length) return;
    try {
      const history = messages.slice(-100).map(({ id, role, content, metadata, createdAt }) =>
        ({ id, role, content: content.filter(part => part.type === "text"), metadata: { custom: metadata?.custom }, createdAt }));
      const serialized = JSON.stringify(history);
      const key = `engineering-chat:thread:${id}`;
      if (localStorage.getItem(key) === serialized) return;
      localStorage.setItem(key, serialized);
      const title = history.find(message => message.role === "user")?.content
        .map(part => part.text).join(" ").replace(/\s+/g, " ").trim().slice(0, 60);
      onTitle(id, title);
    } catch {}
  }, [id, enabled, running, messages, onTitle]);
  return null;
}

// 后台完成的对话（当前未打开）也把最终回复补写进本地历史。
function PersistFinishedHistory({ id, enabled }) {
  const messages = useAuiState(state => state.thread.messages);
  const running = useAuiState(state => state.thread.isRunning);
  useEffect(() => {
    if (!enabled || running || !messages.length) return;
    try {
      const key = `engineering-chat:thread:${id}`;
      const stored = JSON.parse(localStorage.getItem(key) ?? "[]");
      if (Array.isArray(stored) && stored.length >= messages.length) return;
      const history = messages.slice(-100).map(({ id: messageId, role, content, metadata, createdAt }) =>
        ({ id: messageId, role, content: content.filter(part => part.type === "text"), metadata: { custom: metadata?.custom }, createdAt }));
      localStorage.setItem(key, JSON.stringify(history));
    } catch {}
  }, [id, enabled, running, messages]);
  return null;
}

// 运行状态登记在会话运行时内部读取：useAuiState 必须在 AssistantRuntimeProvider 之下。
function TrackRunning({ id }) {
  const running = useAuiState(value => value.thread.isRunning);
  useEffect(() => {
    markThreadRunning(id, running);
    return () => markThreadRunning(id, false);
  }, [id, running]);
  return null;
}

function Preview({ setActive, local, generatedCad, generatedName, onReference, onImport,
  analysis, analysisBusy, analysisError, analyzeCurrentDwg, threadId, cadDisplay, setCadDisplay }) {
  const [entityResult, setEntityResult] = useState(null);
  const [selectedEntity, setSelectedEntity] = useState(null);
  const [visibleLayer, setVisibleLayer] = useState("");
  const inspector = { selected: selectedEntity, onSelect: setSelectedEntity, onResult: setEntityResult, layer: visibleLayer };
  const busy = useAuiState(state => state.thread.isRunning);
  const [cadFile, setCadFile] = useState(null);
  const [generated, setGenerated] = useState(null);
  const [previewError, setPreviewError] = useState("");
  const [sourceError, setSourceError] = useState("");
  const [importing, setImporting] = useState(false);
  const [inspectorOpen, setInspectorOpen] = useState(false);
  const [retry, setRetry] = useState(0);
  const inspectorButton = useRef(null);
  const fileInput = useRef(null);
  useEffect(() => {
    if (!generatedCad) return;
    const controller = new AbortController();
    setGenerated(null);
    setPreviewError("");
    fetch(`/api/cad/${encodeURIComponent(generatedCad)}`, { signal: controller.signal }).then(response => {
      if (!response.ok) throw new Error();
      return response.blob();
    }).then(blob => setGenerated(new File([blob], `图纸-${generatedCad}.dwg`)))
      .catch(() => { if (!controller.signal.aborted) setPreviewError("无法加载生成的图纸。"); });
    return () => controller.abort();
  }, [generatedCad, retry]);
  const cad = !local && Boolean(generatedCad || cadFile);
  const isDrawing = cad || /\.dwg$/i.test(local?.path || "");
  const name = local?.name ?? (generatedCad ? generatedName || generated?.name : cadFile?.name);
  const sourceKey = local?.path || generatedCad || cadFile?.name;
  useEffect(() => {
    setSelectedEntity(null);
    setVisibleLayer("");
  }, [local?.path, generatedCad, cadFile]);

  async function importFile(event) {
    const input = event.currentTarget;
    const file = input.files?.[0];
    if (!file) return;
    input.value = "";
    setActive("cad");
    setCadFile(file);
    setSourceError("");
    setImporting(true);
    try { await onImport(file); }
    catch (error) { setSourceError(error.message || "DWG 导入失败。"); }
    finally { setImporting(false); }
  }

  const openDrawing = <Button size="sm" icon="folder" disabled={importing || busy}
    onClick={() => fileInput.current?.click()}>打开 DWG</Button>;
  return <section id="workbench-preview" className={`preview workspace-panel${isDrawing && inspectorOpen ? " preview-inspector-open" : ""}`} aria-label="成果预览">
    <div className="preview-body">
      <div className="preview-document">
        <div className="asset-title">
          <div className="asset-heading">
            {name && <small className="asset-context">{isDrawing ? "当前图纸" : "当前文件"}</small>}
            <h2 title={local?.path || name}>{name || (generatedCad ? "正在加载图纸…" : "成果预览")}</h2>
          </div>
          <div className="asset-actions">
            {isDrawing && <CadDrawingTools value={cadDisplay} onChange={setCadDisplay}
              entities={entityResult?.allEntities || entityResult?.entities}
              disabled={busy || !entityResult?.allEntities} />}
            {((local && isDrawing) || generatedCad) && <Button size="sm" icon="sliders"
              disabled={busy || analysisBusy} onClick={analyzeCurrentDwg} title="只读分析当前图纸">
              {analysisBusy ? "分析中" : "分析图纸"}
            </Button>}
            {isDrawing && <Button ref={inspectorButton} size="sm" icon="entity" className="inspector-toggle"
              aria-expanded={inspectorOpen} aria-controls="workbench-inspector"
              onClick={() => setInspectorOpen(value => !value)}>图元信息</Button>}
            {!local && cad && openDrawing}
            <input ref={fileInput} type="file" accept=".dwg" hidden aria-label="选择 DWG 文件" onChange={importFile} />
          </div>
        </div>
        {importing && <p className="preview-message" role="status">正在导入图纸，使其可用于当前对话…</p>}
        {sourceError && <p className="preview-message" role="alert">{sourceError} 当前文件仍可预览，但暂不能用于修改。</p>}
        {analysisError && <p className="preview-message" role="alert">{analysisError}</p>}
        {analysis && <section className="cad-analysis-summary" aria-label="图纸分析摘要">
          <strong>只读分析</strong>
          <span>{analysis.sourceName} · {analysis.unit} · {analysis.layerCount} 个图层 · {analysis.entityCount} 个实体{analysis.truncated ? `（共 ${analysis.matchedCount} 个，报告已截断）` : ""}{analysis.reused ? " · 已复用既有报告" : ""}</span>
          <FilePreviewDialog name="CAD 分析报告.xlsx"
            url={"/api/cad-analysis/" + encodeURIComponent(analysis.reportId) + "?" + new URLSearchParams({ thread: threadId, preview: "1" })} />
          <a href={`/api/cad-analysis/${encodeURIComponent(analysis.reportId)}?thread=${encodeURIComponent(threadId)}`}>下载 Excel 报告</a>
        </section>}
        <div className="viewer">
          {local ? <LocalFileContent key={local.path} entry={local} ModelPreview={ModelPreview} inspector={inspector} displayFilters={cadDisplay} onReference={onReference} /> :
            cad ? (generatedCad && !generated ? previewError
              ? <EmptyState icon="alert" title={previewError} action={<Button size="sm" icon="refresh"
                onClick={() => { setPreviewError(""); setRetry(count => count + 1); }}>重新加载</Button>} />
              : <p className="preview-message" role="status">正在加载生成的 DWG…</p>
              : <DwgPreview file={generatedCad ? generated : cadFile} inspector={inspector} displayFilters={cadDisplay} />)
              : <EmptyState icon="drawing" title="打开图纸或文件" description="也可以从工程文件中选择成果预览。"
                action={openDrawing} />}
        </div>
      </div>
      <EntityInspector id="workbench-inspector" key={sourceKey || "empty"} result={entityResult} selected={selectedEntity} onSelect={setSelectedEntity}
        layer={visibleLayer} onLayerChange={setVisibleLayer}
        onClose={() => {
          setInspectorOpen(false);
          inspectorButton.current?.focus();
        }}
        openInChat={!busy && (local || generatedCad) ? entity => {
          onReference({
            kind: "entity", path: local?.path, cadId: local ? undefined : generatedCad,
            layer: entity.layer, handle: entity.handle, entityType: entity.type,
            label: `${entity.type} #${entity.handle}`,
          });
        } : undefined} />
    </div>
  </section>;
}

function WorkspaceDrawer({ title, children, onClose, mobile, dialog }) {
  useEffect(() => { dialog.current.showModal(); }, []);
  return <dialog id="workspace-drawer" className="workspace-drawer" ref={dialog} aria-labelledby="workspace-drawer-title"
    onClose={onClose} onClick={event => { if (event.target === event.currentTarget) dialog.current.close(); }}>
    <div className="workspace-drawer-body">
      <header><h2 id="workspace-drawer-title">{title}</h2><IconButton icon="close" label="关闭面板" onClick={() => dialog.current.close()} /></header>
      {children}
      {mobile && <WorkspaceLinks />}
    </div>
  </dialog>;
}

export default function Workspace({ initialSettings, loadPresets }) {
  const { settings, selection, selectConnection, connectionSaved } = useWorkbenchConnection(initialSettings, loadPresets);
  const layout = useLayout();
  const [threads, setThreads] = useState(defaultThreads);
  const [restored, setRestored] = useState(false);
  const [editor, setEditor] = useState(null);
  // 已打开过的对话实例常驻内存：切换只切换显示，不卸载运行中的请求。
  const [mounted, setMounted] = useState([]);
  useEffect(() => {
    if (!restored) return;
    setMounted(previous => previous.includes(threads.current) ? previous : [...previous, threads.current]);
  }, [restored, threads.current]);
  const [mobileView, setMobileView] = useState("preview");
  const [drawer, setDrawer] = useState(null);
  const drawerDialog = useRef(null);
  const closeDrawer = useCallback(() => {
    drawerDialog.current?.close();
    setDrawer(null);
  }, []);
  const { project, binding } = conversationScope(threads);
  useEffect(() => {
    try {
      const stored = JSON.parse(localStorage.getItem(conversationsKey) ?? "null");
      if (Array.isArray(stored?.list) && stored.list.some(thread => thread.id === stored.current)) {
        setThreads({ ...stored, projects: Array.isArray(stored.projects) ? stored.projects : [] });
      }
    } catch {}
    setRestored(true);
  }, []);

  useEffect(() => {
    if (restored) try { localStorage.setItem(conversationsKey, JSON.stringify(threads)); } catch {}
  }, [threads, restored]);
  useEffect(() => {
    function syncTemplateBindings() {
      try {
        const stored = JSON.parse(localStorage.getItem(conversationsKey) ?? "null");
        if (!Array.isArray(stored?.list)) return;
        const byId = new Map(stored.list.map(thread => [thread.id, thread]));
        setThreads(current => {
          let changed = false;
          const list = current.list.map(thread => {
            const saved = byId.get(thread.id);
            if (!saved || ((saved.cadTemplate || "") === (thread.cadTemplate || "") &&
                (saved.wpsTemplate || "") === (thread.wpsTemplate || ""))) return thread;
            changed = true;
            return { ...thread, cadTemplate: saved.cadTemplate, wpsTemplate: saved.wpsTemplate };
          });
          return changed ? { ...current, list } : current;
        });
      } catch {}
    }
    function onStorage(event) { if (event.key === conversationsKey) syncTemplateBindings(); }
    function onPageShow(event) { if (event.persisted) syncTemplateBindings(); }
    window.addEventListener("storage", onStorage);
    window.addEventListener("pageshow", onPageShow);
    return () => {
      window.removeEventListener("storage", onStorage);
      window.removeEventListener("pageshow", onPageShow);
    };
  }, []);
  useEffect(() => {
    if ((drawer === "nav" && !layout.mobile) || (drawer === "files" && !layout.compact)) closeDrawer();
  }, [drawer, layout.mobile, layout.compact, closeDrawer]);

  const editedThread = editor?.thread && conversationScope(threads, editor.thread.id).thread;

  return <div className="workbench-shell">
    <header className="workbench-top">
      <h1 className="workbench-heading"><WorkbenchBrand /></h1>
      <div className="workbench-toolbar">
        <WorkspaceLinks />
        <DesktopApps />
        <div className="layout-switches" role="group" aria-label="面板显示">
          <IconButton icon="panel" label="项目导航" aria-pressed={layout.nav} onClick={() => layout.toggle("nav")} />
          <IconButton icon="folder" label="工程文件" aria-pressed={layout.compact ? drawer === "files" : layout.files}
            aria-haspopup={layout.compact ? "dialog" : undefined} aria-controls={layout.compact ? (drawer === "files" ? "workspace-drawer" : undefined) : "workspace-files"}
            onClick={() => layout.compact ? setDrawer("files") : layout.toggle("files")} />
          <IconButton icon="chat" label="AI 助手" aria-pressed={layout.agent} onClick={() => layout.toggle("agent")} />
          <IconButton icon="expand" label="画布最大化" aria-pressed={layout.maximized} onClick={layout.toggleMaximized} />
        </div>
        <ThemeToggle />
        <ConnectionSettings settings={settings} onSaved={connectionSaved} />
      </div>
    </header>
    <div className="workspace-mobile-bar">
      <IconButton icon="panel" label="项目导航" aria-haspopup="dialog" onClick={() => setDrawer("nav")} />
      <div className="workspace-views" role="group" aria-label="工作台视图">
        <Button variant="ghost" icon="drawing" aria-controls="workbench-preview" aria-pressed={mobileView === "preview"} onClick={() => setMobileView("preview")}>图纸</Button>
        <Button variant="ghost" icon="chat" aria-controls="workbench-conversation" aria-pressed={mobileView === "chat"} onClick={() => setMobileView("chat")}>对话</Button>
      </div>
      <IconButton icon="folder" label="工程文件" aria-haspopup="dialog" onClick={() => setDrawer("files")} />
    </div>
    {mounted.filter(id => threads.list.some(item => item.id === id)).map(id => {
      const scope = conversationScope(threads, id);
      const active = id === threads.current;
      return <div key={id} className="conversation-instance" hidden={!active}>
        <Conversation threadId={id} state={threads} active={active}
          project={scope.project} binding={scope.binding} edit={setEditor}
          changeBinding={value => setThreads(previous => ({ ...previous, list: previous.list.map(item =>
            item.id === id ? { ...item, binding: value } : item) }))}
          restored={restored} selection={selection} setSelection={selectConnection} settings={settings}
          layout={layout} mobileView={mobileView} setMobileView={setMobileView} drawer={drawer} closeDrawer={closeDrawer} drawerDialog={active ? drawerDialog : { current: null }}
          onTitle={(threadId, title) => setThreads(previous => {
            const target = previous.list.find(thread => thread.id === threadId);
            if (!target) return previous;
            const updatedAt = Date.now();
            const nextTitle = target.title || title;
            if (target.updatedAt === updatedAt && nextTitle === target.title) return previous;
            return { ...previous, list: previous.list.map(thread => thread.id === threadId
              ? { ...thread, ...(nextTitle ? { title: nextTitle } : {}), updatedAt } : thread) };
          })}
          switchThread={threadId => setThreads(previous => ({ ...previous, current: threadId }))}
          newThread={projectId => {
            const newId = crypto.randomUUID();
            setThreads(previous => ({ ...previous, current: newId,
              list: [...previous.list, { id: newId, name: `对话 ${previous.list.length + 1}`, projectId, updatedAt: Date.now() }] }));
          }} remove={item => {
            if (!window.confirm(`删除本地对话「${item.title || item.name}」？`)) return;
            localStorage.removeItem(`engineering-chat:thread:${item.id}`);
            setMounted(previous => previous.filter(threadId => threadId !== item.id));
            const replacement = { id: crypto.randomUUID(), name: "新对话" };
            setThreads(previous => {
              const list = previous.list.filter(thread => thread.id !== item.id);
              return { ...previous, list: list.length ? list : [replacement],
                current: previous.current === item.id ? (list[0]?.id ?? replacement.id) : previous.current };
            });
          }} />
      </div>;
    })}
    {(editor?.project || editedThread) && <ScopeEditor editor={editedThread ? { thread: editedThread } : editor}
      projects={threads.projects} close={() => setEditor(null)} save={item => {
      if (editor.project) {
        const first = { id: crypto.randomUUID(), name: "新对话", projectId: item.id };
        setThreads(previous => editor.project.id
          ? { ...previous, projects: previous.projects.map(value => value.id === item.id ? item : value) }
          : { ...previous, projects: [...previous.projects, item], current: first.id, list: [...previous.list, first] });
        if (!editor.project.id) setMobileView("chat");
      } else setThreads(previous => ({ ...previous, list: previous.list.map(value => value.id === item.id ? item : value) }));
      setEditor(null);
    }} />}
  </div>;
}

function FilePanel(props) {
  const busy = useAuiState(state => state.thread.isRunning);
  return <WorkspaceBrowser {...props} busy={busy} />;
}

function Conversation({ threadId, restored, selection, setSelection, settings, state, switchThread, newThread, remove, edit, onTitle,
  project, binding, changeBinding, layout, mobileView, setMobileView, drawer, closeDrawer, drawerDialog, active }) {
  const currentThread = state.list.find(item => item.id === threadId);
  const [run, setRun] = useState(null);
  const [webSearch, setWebSearch] = useState(true);
  const [contextUsage, setContextUsage] = useState(null);
  const [compactContext, setCompactContext] = useState(false);
  const [cadDisplay, setCadDisplay] = useState(defaultCadDisplay);
  const [history] = useState(() => restored ? threadHistory(threadId) : []);
  const showPreview = useCallback(() => setMobileView("preview"), [setMobileView]);
  const { setActive, generatedCad, generatedName, setGeneratedCad, setGeneratedName,
    activeDwg, local, setLocal, rememberDwg, importDwg } = useCadDocument({ threadId, onOpenArtifact: showPreview });
  const { folder, defaultFolder, files, directory, resolveFile, picked, setPicked, folderBusy, note, setNote,
    loadFolder, folderChange, archiveAttachment } = useWorkspaceFiles({
    restored, bindingId: binding?.id, threadId, hasThreadBinding: Boolean(currentThread.binding), changeBinding,
  });
  const { references, attachments, busy: attachmentBusy, error: attachmentError,
    setDraftReferences, setAttachments, addReference, removeReference, clearDrafts, clearAll,
    attachFiles } = useAttachments({ picked, setPicked, importDwg, archiveAttachment, refreshFolder: loadFolder });
  const { analysis: cadAnalysis, busy: analysisBusy, error: analysisError,
    analyze: analyzeCurrentDwg } = useCadAnalysis({ activeDwg, threadId, bindingId: binding?.id });

  // 子目录导航保留预览和引用，仅更换整个工作区时清理。
  useEffect(() => {
    if (!folderChange) return;
    if (folderChange.folderChanged) { clearDrafts(); setLocal(null); }
  }, [folderChange?.seq]);

  useEffect(() => {
    if (!restored || !activeDwg) return;
    if (activeDwg.kind === "artifact" && activeDwg.id) {
      setLocal(null);
      setGeneratedCad(activeDwg.id);
      return;
    }
    if (activeDwg.kind === "workspace" && activeDwg.path) {
      if (!folder) return;
      const entry = activeDwg.root === folder && /\.dwg$/i.test(activeDwg.path) ? resolveFile(activeDwg.path) : null;
      if (entry) {
        setLocal(entry);
        setGeneratedCad(null);
        setGeneratedName(null);
      } else rememberDwg(null);
    }
  }, [restored, folder, resolveFile, activeDwg?.kind, activeDwg?.id, activeDwg?.path, activeDwg?.root]);

  const adapter = useMemo(() => createChatAdapter({
    threadId, selection, settings, references, attachments, folder, picked, resolveFile,
    bindingId: binding?.id, projectBindingId: project?.binding?.id, projectDescription: project?.description, cadTemplate: currentThread.cadTemplate,
    activeDwg, webSearch, compactContext, setContextUsage,
    setDraftReferences, setAttachments, setRun, setActive, setLocal,
    setGeneratedCad, setGeneratedName, rememberDwg, loadFolder,
  }), [selection, folder, picked, resolveFile, attachments, binding?.id, project?.binding?.id, project?.description, local, generatedCad, activeDwg, currentThread.cadTemplate, settings, references, webSearch, compactContext, threadId]);
  const runtime = useLocalRuntime(adapter, { initialMessages: history });

  function openPreview(sample, localPath, drawingId = null, drawingName = null) {
    if (sample) {
      setActive(sample);
      setLocal(null);
      setGeneratedCad(drawingId);
      setGeneratedName(drawingName);
      rememberDwg(drawingId ? { kind: "artifact", id: drawingId } : null);
      showPreview();
      return;
    }
    const entry = resolveFile(localPath);
    if (entry) {
      setLocal(entry);
      setGeneratedCad(null);
      setGeneratedName(null);
      rememberDwg(/\.dwg$/i.test(entry.path) ? { kind: "workspace", path: entry.path, root: folder } : null);
      showPreview();
      closeDrawer();
    }
    else setNote("当前工作区找不到该文件。请选择原工作区，再刷新文件列表。");
  }

  function referenceInChat(reference) {
    addReference(reference);
    if (layout.mobile) setMobileView("chat");
    else layout.showAgent();
  }

  function previewDelivery(task) {
    if (!active) return false;
    const result = task.result || {};
    if (["create", "modify"].includes(task.kind) && result.cadId) {
      openPreview("cad", null, result.cadId, result.filename);
      return true;
    }
    if (!["solidworks", "solidworks_mcp", "wps"].includes(task.kind)) return false;
    const path = result.primaryFile || result.savedPath;
    const name = result.filename || path?.split(/[\\/]/).at(-1);
    if (!name || !/\.(sldprt|sldasm|slddrw|step|stp|pdf|docx|xlsx)$/i.test(name)) return false;
    const query = new URLSearchParams({ thread: threadId, file: task.id, preview: "1" });
    setLocal({ name, path: path || task.id, previewUrl: "/api/tasks?" + query });
    setGeneratedCad(null);
    setGeneratedName(null);
    rememberDwg(null);
    showPreview();
    closeDrawer();
    return true;
  }

  const threadTasks = useThreadTasks(threadId);
  const observedDeliveries = useRef(null);
  useEffect(() => {
    if (!threadTasks.loaded) return;
    const tasks = threadTasks.tasks.filter(task => task.thread === threadId);
    if (observedDeliveries.current?.threadId !== threadId) {
      if (tasks.length || threadTasks.tasks.length === 0) {
        observedDeliveries.current = {
          threadId, completed: new Set(tasks.filter(task => task.status === "completed").map(task => task.id)),
        };
      }
      return;
    }
    const completed = observedDeliveries.current.completed;
    const deliveries = tasks.filter(task => task.status === "completed" && !completed.has(task.id));
    deliveries.forEach(task => completed.add(task.id));
    for (const task of deliveries) {
      if (previewDelivery(task)) break;
    }
  });

  const projectSidebar = <ProjectSidebar state={state} restored={restored} remove={remove}
    edit={value => { closeDrawer(); edit(value); }}
    switchThread={id => { closeDrawer(); setMobileView("chat"); switchThread(id); }}
    newThread={id => { closeDrawer(); setMobileView("chat"); newThread(id); }} />;
  const filePanel = <FilePanel folder={folder} defaultFolder={defaultFolder} hasWorkspace={Boolean(binding)}
    files={files} directory={directory} navigate={path => loadFolder("navigate", path)}
    picked={picked} setPicked={setPicked} note={note} folderBusy={folderBusy}
    referenced={references.filter(reference => reference.path && reference.kind !== "entity").map(reference => reference.path)}
    projectBindingId={project?.binding?.id ?? binding?.id}
    currentPath={local?.path} open={entry => openPreview(null, entry.path)}
    onReference={path => {
      referenceInChat(fileReference(path));
      closeDrawer();
    }}
    resetLabel={currentThread.binding ? "清除对话目录" : undefined}
    choose={() => loadFolder("choose")} reset={() => loadFolder("reset")} refresh={() => loadFolder()} />;
  const drawerOpen = drawer === "nav" ? layout.mobile : drawer === "files" && layout.compact;
  // 验收模块要按绝对路径回读 COM：工作区条目是相对路径，任务产物已是绝对路径。
  const acceptanceFile = local && /\.(sldprt|sldasm)$/i.test(local.name)
    ? (/^[a-z]:[\\/]/i.test(local.path) ? local.path
      : folder ? `${folder.replace(/[\\/]+$/, "")}/${local.path}` : "")
    : "";

  return <AssistantRuntimeProvider runtime={runtime}>
    <TrackRunning id={threadId} />
    {active
      ? <RememberHistory id={threadId} enabled={restored} onTitle={onTitle} />
      : <PersistFinishedHistory id={threadId} enabled={restored} />}
    <LiveActivity.Provider value={{ run, setRun }}>
    <OpenPreview.Provider value={openPreview}>
      <main className="cad-workspace" data-view={mobileView} hidden={!active}>
        {layout.nav && <WorkbenchPanel panel="nav" width={layout.navWidth} resize={layout.resize}>
          {projectSidebar}
        </WorkbenchPanel>}
        {layout.files && <WorkbenchPanel panel="files" width={layout.filesWidth} resize={layout.resize}>
          {filePanel}
        </WorkbenchPanel>}
        <Preview setActive={openPreview} local={local} generatedCad={generatedCad} generatedName={generatedName} onReference={referenceInChat} onImport={importDwg}
          analysis={cadAnalysis} analysisBusy={analysisBusy} analysisError={analysisError} analyzeCurrentDwg={analyzeCurrentDwg} threadId={threadId}
          cadDisplay={cadDisplay} setCadDisplay={setCadDisplay} />
        {layout.agent && <WorkbenchPanel id="workbench-conversation" panel="agent" width={layout.agentWidth} resize={layout.resize} resizable={!layout.mobile}>
          <AgentPanel threadId={threadId} selection={selection} setSelection={setSelection} settings={settings}
            references={references} attachments={attachments}
            attachmentBusy={attachmentBusy} attachmentError={attachmentError} onAttach={attachFiles} removeReference={removeReference}
            onDelivered={loadFolder} threadTasks={threadTasks} webSearch={webSearch} setWebSearch={setWebSearch}
            folderBusy={folderBusy} project={project}
            folder={folder} files={files} acceptanceFile={acceptanceFile} resolveFile={resolveFile}
            contextUsage={contextUsage} setCompactContext={setCompactContext}
            openSettings={() => edit({ thread: currentThread })} />
        </WorkbenchPanel>}
      </main>
      {active && drawerOpen && <WorkspaceDrawer key={drawer} dialog={drawerDialog} title={drawer === "nav" ? "项目导航" : "工程文件"} onClose={closeDrawer} mobile={layout.mobile}>
        {drawer === "nav" ? projectSidebar : filePanel}
      </WorkspaceDrawer>}
    </OpenPreview.Provider>
    </LiveActivity.Provider>
  </AssistantRuntimeProvider>;
}
