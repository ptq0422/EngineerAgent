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
import { WorkbenchBrand, WorkspaceLinks } from "./workbench-navigation";
import DesktopApps from "./desktop-apps";
import WorkbenchPanel from "./workbench-panel";
import { FilePreviewDialog } from "./file-preview";
import useCadAnalysis from "../hooks/use-cad-analysis";
import useWorkspaceFiles from "../hooks/use-workspace-files";
import useCadDocument from "../hooks/use-cad-document";
import useAttachments from "../hooks/use-attachments";
import useLayout from "../hooks/use-layout";
import { createChatAdapter } from "../lib/chat-adapter";
import useWorkbenchConnection from "../hooks/use-workbench-connection";
import useThreadTasks from "../hooks/use-thread-tasks";
import useDrawingComponentGroups from "../hooks/use-drawing-component-groups";
import { drawingSourceTask } from "../lib/drawing-components.mjs";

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
      localStorage.setItem(`engineering-chat:thread:${id}`, JSON.stringify(history));
      const title = history.find(message => message.role === "user")?.content
        .map(part => part.text).join(" ").replace(/\s+/g, " ").trim().slice(0, 60);
      if (title) onTitle(id, title);
    } catch {}
  }, [id, enabled, running, messages, onTitle]);
  return null;
}

function Preview({ setActive, local, generatedCad, generatedName, onReference, onImport,
  analysis, analysisBusy, analysisError, analyzeCurrentDwg, threadId, cadDisplay, setCadDisplay, tasks, componentBinding }) {
  const [entityResult, setEntityResult] = useState(null);
  const [selectedEntity, setSelectedEntity] = useState(null);
  const [visibleLayer, setVisibleLayer] = useState("");
  const [componentLocateVersion, setComponentLocateVersion] = useState(0);
  const locateComponent = useCallback(index => {
    setSelectedEntity(index);
    setComponentLocateVersion(version => version + 1);
  }, []);
  const inspector = { selected: selectedEntity, onSelect: setSelectedEntity, onResult: setEntityResult,
    layer: visibleLayer, componentLocateVersion };
  const busy = useAuiState(state => state.thread.isRunning);
  const [cadFile, setCadFile] = useState(null);
  const [generated, setGenerated] = useState(null);
  const [previewError, setPreviewError] = useState("");
  const [sourceError, setSourceError] = useState("");
  const [importing, setImporting] = useState(false);
  const [inspectorOpen, setInspectorOpen] = useState(false);
  const [inspectorView, setInspectorView] = useState("entities");
  const [retry, setRetry] = useState(0);
  const inspectorTrigger = useRef(null);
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
  const drawingTask = drawingSourceTask(tasks, generatedCad, local?.path);
  const inventory = useDrawingComponentGroups(entityResult?.allEntities, drawingTask?.plan?.componentResources,
    { open: isDrawing && inspectorOpen && inspectorView === "components", sourceKey, binding: componentBinding });
  const componentCount = inventory.reduce((count, group) => count + group.instances.length, 0);
  useEffect(() => {
    setSelectedEntity(null);
    setVisibleLayer("");
  }, [local?.path, generatedCad, cadFile]);

  function toggleInspector(view, event) {
    inspectorTrigger.current = event.currentTarget;
    setInspectorOpen(!inspectorOpen || inspectorView !== view);
    setInspectorView(view);
  }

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
            {isDrawing && <Button size="sm" icon="entity" className="inspector-toggle"
              aria-expanded={inspectorOpen && inspectorView === "entities"} aria-controls="workbench-inspector"
              onClick={event => toggleInspector("entities", event)}>图元信息</Button>}
            {isDrawing && componentCount > 0 && <Button size="sm" icon="component" className="inspector-toggle"
              aria-expanded={inspectorOpen && inspectorView === "components"} aria-controls="workbench-inspector"
              onClick={event => toggleInspector("components", event)}>图中组件 <span className="drawing-component-count">{componentCount}</span></Button>}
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
        layer={visibleLayer} onLayerChange={setVisibleLayer} componentGroups={inventory} view={inspectorView}
        onViewChange={setInspectorView} onLocate={locateComponent}
        onClose={() => {
          setInspectorOpen(false);
          inspectorTrigger.current?.focus();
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
  project, binding, changeBinding, layout, mobileView, setMobileView, drawer, closeDrawer, drawerDialog }) {
  const currentThread = state.list.find(item => item.id === threadId);
  const threadTasks = useThreadTasks(threadId);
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
    bindingId: binding?.id, projectBindingId: project?.binding?.id, projectDescription: project?.description, cadTemplate: currentThread.cadTemplate,
    activeDwg, webSearch,
    setDraftReferences, setAttachments, setRun, setActive, setLocal,
    setGeneratedCad, setGeneratedName, rememberDwg, loadFolder,
  }), [selection, folder, picked, files, attachments, binding?.id, project?.binding?.id, project?.description, local, generatedCad, activeDwg, currentThread.cadTemplate, settings, references, webSearch, threadId]);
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

  const projectSidebar = <ProjectSidebar state={state} restored={restored} remove={remove}
    edit={value => { closeDrawer(); edit(value); }}
    switchThread={id => { closeDrawer(); setMobileView("chat"); switchThread(id); }}
    newThread={id => { closeDrawer(); setMobileView("chat"); newThread(id); }} />;
  const filePanel = <FilePanel folder={folder} defaultFolder={defaultFolder} hasWorkspace={Boolean(binding)}
    files={files} limited={limited} picked={picked} setPicked={setPicked} note={note} folderBusy={folderBusy}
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

  return <AssistantRuntimeProvider runtime={runtime}>
    <RememberHistory id={threadId} enabled={restored} onTitle={onTitle} />
    <LiveActivity.Provider value={{ run, setRun }}>
    <OpenPreview.Provider value={openPreview}>
      <main className="cad-workspace" data-view={mobileView}>
        {layout.nav && <WorkbenchPanel panel="nav" width={layout.navWidth} resize={layout.resize}>
          {projectSidebar}
        </WorkbenchPanel>}
        {layout.files && <WorkbenchPanel panel="files" width={layout.filesWidth} resize={layout.resize}>
          {filePanel}
        </WorkbenchPanel>}
        <Preview setActive={openPreview} local={local} generatedCad={generatedCad} generatedName={generatedName} onReference={referenceInChat} onImport={importDwg}
          analysis={cadAnalysis} analysisBusy={analysisBusy} analysisError={analysisError} analyzeCurrentDwg={analyzeCurrentDwg} threadId={threadId}
          cadDisplay={cadDisplay} setCadDisplay={setCadDisplay} tasks={threadTasks.tasks}
          componentBinding={project?.binding?.id ?? binding?.id} />
        {layout.agent && <WorkbenchPanel id="workbench-conversation" panel="agent" width={layout.agentWidth} resize={layout.resize} resizable={!layout.mobile}>
          <AgentPanel threadId={threadId} threadTasks={threadTasks} selection={selection} setSelection={setSelection} settings={settings}
            references={references} attachments={attachments}
            attachmentBusy={attachmentBusy} attachmentError={attachmentError} onAttach={attachFiles} removeReference={removeReference}
            onDelivered={loadFolder} webSearch={webSearch} setWebSearch={setWebSearch}
            folderBusy={folderBusy} project={project}
            openSettings={() => edit({ thread: currentThread })} />
        </WorkbenchPanel>}
      </main>
      {drawerOpen && <WorkspaceDrawer key={drawer} dialog={drawerDialog} title={drawer === "nav" ? "项目导航" : "工程文件"} onClose={closeDrawer} mobile={layout.mobile}>
        {drawer === "nav" ? projectSidebar : filePanel}
      </WorkspaceDrawer>}
    </OpenPreview.Provider>
    </LiveActivity.Provider>
  </AssistantRuntimeProvider>;
}
