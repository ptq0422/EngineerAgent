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
import { LiveActivity, OpenPreview } from "../lib/chat-context";
import { WorkspaceBrowser, LocalFileContent } from "./workspace-browser";
import { conversationScope, conversationsKey } from "../lib/local-workspace";
import { ProjectSidebar, ScopeEditor } from "./project-sidebar";
import ThemeToggle from "./theme-toggle";
import useCadAnalysis from "../hooks/use-cad-analysis";
import useWorkspaceFiles from "../hooks/use-workspace-files";
import useCadDocument from "../hooks/use-cad-document";
import useAttachments from "../hooks/use-attachments";
import useLayout from "../hooks/use-layout";
import { createChatAdapter } from "../lib/chat-adapter";
import { defaultSelection, modelChoices } from "../lib/model-choices";

const ModelPreview = dynamic(() => import("./model-preview"), { ssr: false });
const selectionKey = "engineering-chat:last-connection";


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
      localStorage.setItem(`engineering-chat:thread:${id}`, JSON.stringify(history));
      const title = history.find(message => message.role === "user")?.content
        .map(part => part.text).join(" ").replace(/\s+/g, " ").trim().slice(0, 60);
      if (title) onTitle(id, title);
    } catch {}
  }, [id, enabled, running, messages, onTitle]);
  return null;
}

function Preview({ setActive, local, generatedCad, generatedName, onReference, onImport,
  analysis, analysisBusy, analysisError, analyzeCurrentDwg, threadId, cadDisplay, setCadDisplay, hidden }) {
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
  return <section id="workbench-preview" className={`preview workspace-panel${isDrawing && inspectorOpen ? " preview-inspector-open" : ""}`} aria-label="成果预览" hidden={hidden}>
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
          <a href={`/api/cad-analysis/${encodeURIComponent(analysis.reportId)}?thread=${encodeURIComponent(threadId)}`}>下载 Excel 报告</a>
        </section>}
        <div className="viewer">
          {local ? <LocalFileContent key={local.path} entry={local} ModelPreview={ModelPreview} inspector={inspector} displayFilters={cadDisplay} /> :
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

function WorkspaceLinks() {
  return <nav className="workspace-links" aria-label="工作台导航">
    <a className="icon-label" href="/library"><Icon name="books" />知识库</a>
    <a className="icon-label" href="/templates"><Icon name="file" />模板库</a>
    <a className="icon-label" href="/settings"><Icon name="sliders" />设置</a>
  </nav>;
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

export default function Workspace({ initialSettings }) {
  const [settings, setSettings] = useState(initialSettings);
  const layout = useLayout();
  const [selection, setSelection] = useState(() => defaultSelection(initialSettings));
  const [threads, setThreads] = useState(defaultThreads);
  const [restored, setRestored] = useState(false);
  const [editor, setEditor] = useState(null);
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
      const last = localStorage.getItem(selectionKey);
      if (modelChoices(initialSettings).some(item => item.value === last)) setSelection(last);
      else if (defaultSelection(initialSettings)) localStorage.setItem(selectionKey, defaultSelection(initialSettings));
      const stored = JSON.parse(localStorage.getItem(conversationsKey) ?? "null");
      if (Array.isArray(stored?.list) && stored.list.some(thread => thread.id === stored.current)) {
        setThreads({ ...stored, projects: Array.isArray(stored.projects) ? stored.projects : [] });
      }
    } catch {}
    setRestored(true);
  }, [initialSettings]);

  function selectConnection(value) {
    setSelection(value);
    try { localStorage.setItem(selectionKey, value); } catch {}
  }

  useEffect(() => {
    if (restored) try { localStorage.setItem(conversationsKey, JSON.stringify(threads)); } catch {}
  }, [threads, restored]);
  useEffect(() => {
    if ((drawer === "nav" && !layout.mobile) || (drawer === "files" && !layout.compact)) closeDrawer();
  }, [drawer, layout.mobile, layout.compact, closeDrawer]);

  return <div className="workbench-shell">
    <header className="top workbench-top">
      <div className="mark"><Icon name="drawing" /></div><h1>工程成果工作台</h1>
      <WorkspaceLinks />
      <div className="layout-switches" role="group" aria-label="面板显示">
        <IconButton icon="panel" label="项目导航" aria-pressed={layout.nav} onClick={() => layout.toggle("nav")} />
        <IconButton icon="folder" label="工程文件" aria-pressed={layout.compact ? drawer === "files" : layout.files}
          aria-haspopup={layout.compact ? "dialog" : undefined} aria-controls={layout.compact ? (drawer === "files" ? "workspace-drawer" : undefined) : "workspace-files"}
          onClick={() => layout.compact ? setDrawer("files") : layout.toggle("files")} />
        <IconButton icon="chat" label="AI 助手" aria-pressed={layout.agent} onClick={() => layout.toggle("agent")} />
        <IconButton icon="expand" label="画布最大化" aria-pressed={layout.maximized} onClick={layout.toggleMaximized} />
      </div>
      <ThemeToggle />
      <ConnectionSettings settings={settings} onSaved={(next, savedMode, reset, profileId) => {
        const updated = { ...next, presets: settings.presets, preferredPreset: settings.preferredPreset };
        setSettings(updated);
        const target = `model:${profileId}`;
        if (!reset) selectConnection(target);
        else if (selection === target) selectConnection(defaultSelection(updated));
      }} />
    </header>
    <div className="workspace-mobile-bar">
      <IconButton icon="panel" label="项目导航" aria-haspopup="dialog" onClick={() => setDrawer("nav")} />
      <div className="workspace-views" role="group" aria-label="工作台视图">
        <Button variant="ghost" icon="drawing" aria-controls="workbench-preview" aria-pressed={mobileView === "preview"} onClick={() => setMobileView("preview")}>图纸</Button>
        <Button variant="ghost" icon="chat" aria-controls="workbench-conversation" aria-pressed={mobileView === "chat"} onClick={() => setMobileView("chat")}>对话</Button>
      </div>
      <IconButton icon="folder" label="工程文件" aria-haspopup="dialog" onClick={() => setDrawer("files")} />
    </div>
    <Conversation key={`${threads.current}:${binding?.id ?? ""}:${restored}`} threadId={threads.current} state={threads}
      project={project} binding={binding} edit={setEditor}
      changeBinding={value => setThreads(previous => ({ ...previous, list: previous.list.map(item =>
        item.id === previous.current ? { ...item, binding: value } : item) }))}
      restored={restored} selection={selection} setSelection={selectConnection} settings={settings}
      layout={layout} mobileView={mobileView} setMobileView={setMobileView} drawer={drawer} closeDrawer={closeDrawer} drawerDialog={drawerDialog}
      onTitle={(id, title) => setThreads(previous => {
        if (previous.list.find(thread => thread.id === id)?.title) return previous;
        return { ...previous, list: previous.list.map(thread => thread.id === id ? { ...thread, title } : thread) };
      })}
      switchThread={id => setThreads(previous => ({ ...previous, current: id }))}
      newThread={projectId => {
        const id = crypto.randomUUID();
        setThreads(previous => ({ ...previous, current: id,
          list: [...previous.list, { id, name: `对话 ${previous.list.length + 1}`, projectId }] }));
      }} remove={item => {
        if (!window.confirm(`删除本地对话「${item.title || item.name}」？`)) return;
        localStorage.removeItem(`engineering-chat:thread:${item.id}`);
        const replacement = { id: crypto.randomUUID(), name: "新对话" };
        setThreads(previous => {
          const list = previous.list.filter(thread => thread.id !== item.id);
          return { ...previous, list: list.length ? list : [replacement],
            current: previous.current === item.id ? (list[0]?.id ?? replacement.id) : previous.current };
        });
      }} />
    {editor && <ScopeEditor editor={editor} projects={threads.projects} close={() => setEditor(null)} save={item => {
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
  project, binding, changeBinding, layout, mobileView, setMobileView, drawer, closeDrawer, drawerDialog }) {
  const currentThread = state.list.find(item => item.id === threadId);
  const [run, setRun] = useState(null);
  const [webSearch, setWebSearch] = useState(false);
  const [cadDisplay, setCadDisplay] = useState(defaultCadDisplay);
  const [history] = useState(() => restored ? threadHistory(threadId) : []);
  const showPreview = useCallback(() => setMobileView("preview"), [setMobileView]);
  const { setActive, generatedCad, generatedName, setGeneratedCad, setGeneratedName,
    activeDwg, local, setLocal, rememberDwg, importDwg } = useCadDocument({ threadId, onOpenArtifact: showPreview });
  const { folder, defaultFolder, files, picked, setPicked, limited, folderBusy, note, setNote,
    loadFolder, folderChange } = useWorkspaceFiles({
    restored, bindingId: binding?.id, threadId, hasThreadBinding: Boolean(currentThread.binding), changeBinding,
  });
  const { references, attachments, busy: attachmentBusy, error: attachmentError,
    setDraftReferences, setAttachments, addReference, removeReference, clearDrafts, clearAll,
    attachFiles } = useAttachments({ picked, setPicked, importDwg });
  const { analysis: cadAnalysis, busy: analysisBusy, error: analysisError,
    analyze: analyzeCurrentDwg } = useCadAnalysis({ activeDwg, threadId, bindingId: binding?.id });

  // 目录变化后由这里统一清理关联状态：换目录清空引用与预览，同目录则保留仍存在的文件。
  useEffect(() => {
    if (!folderChange) return;
    const { nextFiles, folderChanged } = folderChange;
    if (folderChanged) { clearDrafts(); setLocal(null); }
    else setLocal(entry => nextFiles.find(file => file.path === entry?.path) ?? null);
  }, [folderChange?.seq]);

  useEffect(() => {
    if (!restored || folderBusy || !activeDwg) return;
    if (activeDwg.kind === "artifact" && activeDwg.id) {
      setLocal(null);
      setGeneratedCad(activeDwg.id);
      return;
    }
    if (activeDwg.kind === "workspace" && activeDwg.path) {
      const entry = activeDwg.root === folder
        ? files.find(file => file.path === activeDwg.path && /\.dwg$/i.test(file.path)) : null;
      if (entry) {
        setLocal(entry);
        setGeneratedCad(null);
        setGeneratedName(null);
      } else rememberDwg(null);
    }
  }, [restored, folderBusy, folder, files, activeDwg?.kind, activeDwg?.id, activeDwg?.path, activeDwg?.root]);

  const adapter = useMemo(() => createChatAdapter({
    threadId, selection, settings, references, attachments, folder, picked, files,
    bindingId: binding?.id, projectDescription: project?.description, cadTemplate: currentThread.cadTemplate,
    activeDwg, webSearch,
    setDraftReferences, setAttachments, setRun, setActive, setLocal,
    setGeneratedCad, setGeneratedName, rememberDwg, loadFolder,
  }), [selection, folder, picked, files, attachments, binding?.id, project?.description, local, generatedCad, activeDwg, currentThread.cadTemplate, settings, references, webSearch, threadId]);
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
    const entry = files.find(file => file.path === localPath);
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

  // 拖动分隔条调整栏宽；AI 助手在右侧，位移方向取反。
  function startResize(key, event) {
    if (event.button !== 0) return;
    event.preventDefault();
    const startX = event.clientX;
    const startWidth = event.currentTarget.parentElement.getBoundingClientRect().width;
    const invert = key === "agent";
    const move = next => layout.resize(key, startWidth + (invert ? -(next.clientX - startX) : next.clientX - startX));
    const finish = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", finish);
      window.removeEventListener("pointercancel", finish);
      document.body.style.removeProperty("cursor");
      document.body.style.removeProperty("user-select");
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", finish);
    window.addEventListener("pointercancel", finish);
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";
  }

  // 键盘调整：方向键移动分隔条，Shift 加大步长；语义与拖拽一致。
  function nudge(key, event) {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    const current = event.currentTarget.parentElement.getBoundingClientRect().width;
    const step = event.shiftKey ? 40 : 10;
    const delta = (event.key === "ArrowRight" ? step : -step) * (key === "agent" ? -1 : 1);
    layout.resize(key, current + delta);
  }


  const projectSidebar = <ProjectSidebar state={state} restored={restored} remove={remove}
    edit={value => { closeDrawer(); edit(value); }}
    switchThread={id => { closeDrawer(); setMobileView("chat"); switchThread(id); }}
    newThread={id => { closeDrawer(); setMobileView("chat"); newThread(id); }} />;
  const filePanel = <FilePanel folder={folder} defaultFolder={defaultFolder} hasWorkspace={Boolean(binding)}
    files={files} limited={limited} picked={picked} setPicked={setPicked} note={note} folderBusy={folderBusy}
    referenced={references.filter(reference => reference.path && reference.kind !== "entity").map(reference => reference.path)}
    currentPath={local?.path} open={entry => openPreview(null, entry.path)}
    onReference={path => {
      referenceInChat(fileReference(path));
      closeDrawer();
    }}
    resetLabel={currentThread.binding ? "清除对话目录" : undefined}
    choose={() => loadFolder("choose")} reset={() => loadFolder("reset")} refresh={() => loadFolder()} />;
  const drawerOpen = drawer === "nav" ? layout.mobile : drawer === "files" && layout.compact;

  return <AssistantRuntimeProvider runtime={runtime}>
    <RememberHistory id={threadId} enabled={restored} onTitle={onTitle} />
    <LiveActivity.Provider value={{ run, setRun }}>
    <OpenPreview.Provider value={openPreview}>
      <main className={`cad-workspace${layout.mobile ? " cad-workspace--mobile" : ""}`}
        style={layout.mobile ? undefined : { gridTemplateColumns: layout.columns }}>
        {layout.nav && <div className="panel-slot">
          {projectSidebar}
          <span className="panel-resizer" role="separator" aria-orientation="vertical" tabIndex={0} aria-label="调整项目导航宽度"
            aria-valuenow={layout.navWidth} aria-valuemin={layout.limits.nav.min} aria-valuemax={layout.limits.nav.max}
            onPointerDown={event => startResize("nav", event)} onKeyDown={event => nudge("nav", event)} />
        </div>}
        {layout.files && <div className="panel-slot">
          {filePanel}
          <span className="panel-resizer" role="separator" aria-orientation="vertical" tabIndex={0} aria-label="调整工程文件宽度"
            aria-valuenow={layout.filesWidth} aria-valuemin={layout.limits.files.min} aria-valuemax={layout.limits.files.max}
            onPointerDown={event => startResize("files", event)} onKeyDown={event => nudge("files", event)} />
        </div>}
        <Preview hidden={layout.mobile && mobileView !== "preview"} setActive={openPreview} local={local} generatedCad={generatedCad} generatedName={generatedName} onReference={referenceInChat} onImport={importDwg}
          analysis={cadAnalysis} analysisBusy={analysisBusy} analysisError={analysisError} analyzeCurrentDwg={analyzeCurrentDwg} threadId={threadId}
          cadDisplay={cadDisplay} setCadDisplay={setCadDisplay} />
        {layout.agent && <div id="workbench-conversation" className="panel-slot" hidden={layout.mobile && mobileView !== "chat"}>
          {!layout.mobile && <span className="panel-resizer panel-resizer--left" role="separator" aria-orientation="vertical" tabIndex={0} aria-label="调整 AI 助手宽度"
            aria-valuenow={layout.agentWidth} aria-valuemin={layout.limits.agent.min} aria-valuemax={layout.limits.agent.max}
            onPointerDown={event => startResize("agent", event)} onKeyDown={event => nudge("agent", event)} />}
          <AgentPanel threadId={threadId} selection={selection} setSelection={setSelection} settings={settings}
            references={references} attachments={attachments}
            attachmentBusy={attachmentBusy} attachmentError={attachmentError} onAttach={attachFiles} removeReference={removeReference}
            onDelivered={loadFolder} webSearch={webSearch} setWebSearch={setWebSearch}
            folderBusy={folderBusy} project={project}
            openSettings={() => edit({ thread: currentThread })} />
        </div>}
      </main>
      {drawerOpen && <WorkspaceDrawer key={drawer} dialog={drawerDialog} title={drawer === "nav" ? "项目导航" : "工程文件"} onClose={closeDrawer} mobile={layout.mobile}>
        {drawer === "nav" ? projectSidebar : filePanel}
      </WorkspaceDrawer>}
    </OpenPreview.Provider>
    </LiveActivity.Provider>
  </AssistantRuntimeProvider>;
}
