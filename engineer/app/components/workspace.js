"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AssistantRuntimeProvider, useAuiState, useLocalRuntime } from "@assistant-ui/react";
import dynamic from "next/dynamic";
import ConnectionSettings from "./connection-settings";
import { TaskReviewDialog } from "./engineering-panel";
import DwgPreview from "./dwg-preview";
import LiveLaunch from "./live-launch";
import CadPlayback from "./cad-playback";
import { inspectDrawing } from "../lib/cad-inspection.mjs";
import { cadSequence } from "../lib/cad-sequence.mjs";
import EntityInspector from "./entity-inspector";
import { annotationReview } from "../lib/cad-audit.mjs";
import { fileReference } from "./reference-chip";
import Icon from "./ui-icon";
import CadDrawingTools, { defaultCadDisplay } from "./cad-drawing-tools";
import AgentPanel from "./agent/agent-panel";
import WorkbenchTutorial from "./workbench-tutorial";
import WorkbenchLessons from "./workbench-lessons";
import { workbenchTutorialChapters } from "../lib/workbench-tutorial-chapters";
import useWorkbenchTutorial from "../hooks/use-workbench-tutorial";
import DrawingStart from "./drawing-start";
import EmptyState from "./ui/empty-state";
import Button from "./ui/button";
import IconButton from "./ui/icon-button";
import { LiveActivity, OpenPartPreview, OpenPreview, markThreadRunning } from "../lib/chat-context";
import { liveModelEntries, solidWorksResultFiles } from "./solidworks-result";
import { currentTask, deliveredModelFile, hasNativeMotion, replanningUnit } from "../lib/task-progress.mjs";
import { WorkspaceBrowser, LocalFileContent } from "./workspace-browser";
import { commitConversationDraft, conversationScope, conversationsKey, conversationTitle, restoreConversations,
  startConversationDraft, updateConversation } from "../lib/conversation-state.mjs";
import { ProjectSidebar, ScopeEditor } from "./project-sidebar";
import ThemeToggle from "./theme-toggle";
import { WorkbenchBrand } from "./workbench-navigation";
import DesktopApps from "./desktop-apps";
import WorkbenchPanel from "./workbench-panel";
import { FilePreviewDialog, RemoteFilePreview } from "./file-preview";
import useCadAnalysis from "../hooks/use-cad-analysis";
import useWorkspaceFiles from "../hooks/use-workspace-files";
import useCadDocument from "../hooks/use-cad-document";
import useAttachments from "../hooks/use-attachments";
import useLayout from "../hooks/use-layout";
import { createChatAdapter } from "../lib/chat-adapter";
import { readStoredMessages, referencesByMessage } from "../lib/chat-history.mjs";
import useWorkbenchConnection from "../hooks/use-workbench-connection";
import useThreadTasks from "../hooks/use-thread-tasks";
import useDrawingComponentGroups from "../hooks/use-drawing-component-groups";
import { drawingSourceTask } from "../lib/drawing-components.mjs";

const SolidWorksMotion = dynamic(() => import("./solidworks-motion"), { ssr: false });
const ModelPreview = dynamic(() => import("./model-preview"), { ssr: false });


const defaultThreads = startConversationDraft({ list: [], projects: [] }, "initial");



function threadHistory(id) {
  return readStoredMessages(id).filter(message => {
    if (!message || !Array.isArray(message.content)) return false;
      const noteId = message.metadata?.custom?.progressNoteId;
      return !noteId?.endsWith(":continuation:queued") &&
        !(noteId?.endsWith(":continuation:planning") && message.content?.[0]?.text?.startsWith("正在自动规划第 "));
  }).map(message => ({ ...message, createdAt: new Date(message.createdAt) }));
}

function savedMessage({ id, role, content, metadata, createdAt }, references) {
  const custom = references ? { ...metadata?.custom, inputReferences: references } : metadata?.custom;
  return { id, role, content: content.filter(part => part.type === "text"), metadata: { custom }, createdAt };
}

function writeThreadHistory(id, messages, recorded) {
  const references = referencesByMessage(messages, recorded);
  const history = messages.map(message => savedMessage(message, references.get(message.id)));
  const key = `engineering-chat:thread:${id}`;
  const serialized = JSON.stringify(history);
  if (localStorage.getItem(key) !== serialized) localStorage.setItem(key, serialized);
}

// 跟随会话运行时保存历史，切换会话后也能保存已经完成的回复。
function RememberHistory({ id, enabled, saveHistory, onTitle }) {
  const messages = useAuiState(state => state.thread.messages);
  const running = useAuiState(state => state.thread.isRunning);
  useEffect(() => {
    if (!enabled || running || !messages.length) return;
    saveHistory(messages);
    onTitle?.(id, conversationTitle(messages.find(message => message.role === "user")));
  }, [id, enabled, running, messages, onTitle, saveHistory]);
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

function Preview({ references, threadTasks, active, setActive, local, generatedCad, generatedName, partSnapshot, onReference, onImport,
  analysis, analysisBusy, analysisError, analyzeCurrentDwg, threadId, cadDisplay, setCadDisplay, tasks, componentBinding,
  tutorialSample, openSample, closeSample, bindingId }) {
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
  const [remoteDrawing, setRemoteDrawing] = useState(null);
  const [failedUrl, setFailedUrl] = useState(null);
  const [sourceError, setSourceError] = useState("");
  const [importing, setImporting] = useState(false);
  const [review, setReview] = useState(null);
  const [inspectorOpen, setInspectorOpen] = useState(false);
  const [pickVersion, setPickVersion] = useState(0);
  const [collapsed, setCollapsed] = useState(false);
  const [inspectorView, setInspectorView] = useState("entities");
  const [retry, setRetry] = useState(0);
  const inspectorTrigger = useRef(null);
  const fileInput = useRef(null);
  const drawingUrl = tutorialSample ? "/samples/tutorial-plate.dwg?v=7f815f91"
    : generatedCad ? `/api/cad/${encodeURIComponent(generatedCad)}` : null;
  const remoteName = tutorialSample ? "M15-K 三轴数控铣床 · 零位总装三视图.dwg" : `图纸-${generatedCad}.dwg`;
  useEffect(() => {
    if (!drawingUrl) return;
    const controller = new AbortController();
    setRemoteDrawing(null);
    setFailedUrl(null);
    fetch(drawingUrl, { signal: controller.signal }).then(response => {
      if (!response.ok) throw new Error();
      return response.blob();
    }).then(blob => {
      if (controller.signal.aborted) return;
      setRemoteDrawing({ url: drawingUrl, file: new File([blob], remoteName) });
    }).catch(() => { if (!controller.signal.aborted) setFailedUrl(drawingUrl); });
    return () => controller.abort();
  }, [drawingUrl, remoteName, retry]);
  const remoteFile = remoteDrawing?.url === drawingUrl ? remoteDrawing.file : null;
  const cad = !partSnapshot && !local && Boolean(drawingUrl || cadFile);
  const isDrawing = cad || /\.dwg$/i.test(local?.name || "");
  const name = partSnapshot?.name ?? local?.name ?? (tutorialSample ? remoteName : generatedCad ? generatedName || remoteFile?.name : cadFile?.name);
  const [, nameStart, nameEnd] = /^(.+?)(.{0,4}\.[a-z0-9]{1,8})$/iu.exec(name ?? "") ?? [];
  const sourceKey = partSnapshot?.key || local?.previewUrl || local?.path || drawingUrl || cadFile?.name;
  const drawingTask = drawingSourceTask(tasks, generatedCad, local?.path);
  const inspection = useMemo(() => inspectDrawing(local || !generatedCad || tutorialSample ? null : drawingTask, entityResult?.entities?.[selectedEntity]),
    [drawingTask, local, generatedCad, tutorialSample, entityResult, selectedEntity]);
  inspector.related = inspection?.related;
  inspector.modelHandles = !local && drawingTask?.result?.geometryHandles;
  inspector.pick = index => {
    setPickVersion(n => n+1);
    setSelectedEntity(index);
    setInspectorView(entityResult?.entities?.[index]?.type === "INSERT" ? "components" : "entities");
    setCollapsed(false);
    setInspectorOpen(true);
  };
  const [playback, setPlayback] = useState(null);
  const playTrigger = useRef(null);
  const running = tasks.find(t => t.thread === threadId && t.kind === "create" && ["executing", "verifying"].includes(t.status));
  const sequence = !tutorialSample && !partSnapshot && cadSequence(running || (isDrawing && drawingTask));
  const playing = sequence && (playback?.key === sequence.key ? playback.open && playback.source === sourceKey : sequence.live);
  function showSequence(open) {
    setPlayback({ key: sequence.key, open, source: sourceKey });
    if (!open) requestAnimationFrame(() => playTrigger.current?.querySelector(".cad-play-trigger")?.focus({preventScroll:true}));
  }
  useEffect(() => {
    if (sequence?.live) setPlayback({ key: sequence.key, open: true, source: sourceKey });
    else setPlayback(null);
  }, [sequence?.key, sequence?.live]);
  const inventory = useDrawingComponentGroups(entityResult?.allEntities, drawingTask?.plan?.componentResources,
    { open: isDrawing && inspectorOpen && inspectorView === "components", sourceKey, binding: componentBinding });
  const componentCount = inventory.reduce((count, group) => count + group.instances.length, 0);
  useEffect(() => {
    setSelectedEntity(null);
    setAuditIndex(null);
    setVisibleLayer("");
    setInspectorOpen(false);
    setCollapsed(false);
    setReview(null);
  }, [sourceKey, cadFile]);

  function toggleInspector(view, event) {
    inspectorTrigger.current = event.currentTarget;
    setInspectorOpen(collapsed || !inspectorOpen || inspectorView !== view);
    setCollapsed(false);
    setInspectorView(view);
  }

  async function importFile(file) {
    if (!file || importing || busy) return;
    setActive("cad");
    setCadFile(file);
    setSourceError("");
    setImporting(true);
    try { await onImport(file); }
    catch (error) { setSourceError(error.message || "DWG 导入失败。"); }
    finally { setImporting(false); }
  }

  const empty = !local && !cad && !partSnapshot;
  const layerCount = useMemo(() => new Set(entityResult?.allEntities?.map(e => e.layer)).size, [entityResult?.allEntities]);
  const filtered = entityResult?.allEntities?.length - entityResult?.total;
  const reviewable = !tutorialSample && !local && generatedCad && ["create","modify"].includes(drawingTask?.kind);
  const [auditIndex, setAuditIndex] = useState(null);
  const findings = useMemo(() => reviewable ? annotationReview(drawingTask) : [], [drawingTask, reviewable]);
  const finding = reviewable && !playing && auditIndex != null ? findings[auditIndex] ?? {
    label: "标注审图", text: drawingTask.result.laneAuditVersion
      ? "本次检查没有记录标注问题。仍请核对图面可读性。" : "没有可定位的标注记录，未完成新版穿越检查。"
  } : null;
  const auditEntity = finding?.handle && entityResult?.entities?.find(e => e.handle === finding.handle);
  const hiddenFinding = finding?.handle && entityResult?.allEntities?.some(e => e.handle === finding.handle);
  inspector.auditHandle = auditEntity?.handle;
  const checked = reviewable && drawingTask.result.verified;
  const issues = drawingTask?.result?.requirements?.filter(r => r.passed === false).length;
  useEffect(() => {
    if (!active || review || (!inspectorOpen && !playing && !finding)) return;
    function escape(event) {
      if (event.key !== "Escape" || event.isComposing || event.defaultPrevented ||
          event.target.closest?.(".agent-panel") || document.querySelector("dialog[open],:popover-open")) return;
      event.stopImmediatePropagation();
      if (playing) showSequence(false);
      else if (finding) setAuditIndex(null);
      else { setInspectorOpen(false); inspectorTrigger.current?.focus(); }
    }
    document.addEventListener("keydown",escape);
    return () => document.removeEventListener("keydown",escape);
  });
  const emptyTitle = "二维绘图工作台";
  const openDrawing = <Button size={empty ? "md" : "sm"} variant={empty ? "primary" : "secondary"}
    className="cad-open" title="打开本地 DWG 文件" aria-label="打开 DWG" icon="open" data-tutorial-target="open-dwg" disabled={importing || busy}
    onClick={() => fileInput.current?.click()}><span>打开 DWG</span></Button>;
  const reportUrl = analysis && `/api/cad-analysis/${encodeURIComponent(analysis.reportId)}?${new URLSearchParams({ thread: threadId })}`;
  return <section id={active ? "workbench-preview" : undefined} tabIndex={-1} data-mono={cadDisplay.mono || undefined} data-drawing={isDrawing || undefined} className={`preview workspace-panel${isDrawing && inspectorOpen && !playing ? " preview-inspector-open" : ""}`} aria-label="成果预览">
    <div className="preview-body">
      <div className={`preview-document${empty ? " preview-document--empty" : ""}`}>
        {playing && <CadPlayback key={sequence.key} sequence={sequence} drawing={entityResult} close={() => showSequence(false)} />}
        <div ref={playTrigger} inert={playing ? true : undefined} className="asset-title" data-tutorial-target="preview-header">
          <div className="asset-heading">
            <Icon name={partSnapshot ? "block" : empty ? "layers" : isDrawing ? "drawing" : "file"} />
            {name && <small className="asset-context">{partSnapshot?.motion ? "运动视图" : partSnapshot?.file ? "模型预览" : partSnapshot ? "建模快照" : tutorialSample ? "内置教学示例" : isDrawing ? checked ? `DWG 已回读${issues ? " · " + issues + " 项未通过" : ""}` : "当前图纸" : "当前文件"}</small>}
            <h2 title={local?.path || name} aria-label={name}>
              <span className="asset-name-start">{nameStart || name || (generatedCad ? "正在加载图纸…" : emptyTitle)}</span>
              {nameEnd && <span className="asset-name-end">{nameEnd}</span>}
            </h2>
          </div>
          <div className="asset-actions" role="group" aria-label="预览工具">
            <LiveLaunch thread={threadId} binding={bindingId} local={local} snapshot={partSnapshot} />
            {sequence && <Button size="sm" className="cad-play-trigger" icon="playRing" title={sequence.live ? "查看绘制过程" : "绘图回放"}
              aria-label={sequence.live ? "绘制中" : "绘图回放"} onClick={() => showSequence(true)}><span>{sequence.live ? "绘制中" : "绘图回放"}</span></Button>}
            {isDrawing && <CadDrawingTools value={cadDisplay} onChange={setCadDisplay}
              entities={entityResult?.allEntities || entityResult?.entities}
              disabled={!entityResult?.svgSource} />}
            {((local && isDrawing) || generatedCad) && <Button size="sm" className="cad-analysis-trigger" data-tutorial-target="analysis-start"
              icon={analysisBusy ? <span className="progress-spinner" aria-hidden="true" /> : "task"}
              disabled={busy || analysisBusy} aria-busy={analysisBusy || undefined} onClick={analyzeCurrentDwg}
              aria-label="分析图纸" title="只读分析当前图纸并生成报告">
              <span>{analysisBusy ? "分析中…" : "分析图纸"}</span>
            </Button>}
            {isDrawing && <Button size="sm" variant="ghost" icon="entity" className="inspector-toggle"
              aria-expanded={inspectorOpen && inspectorView === "entities"} aria-controls="workbench-inspector" data-tutorial-target="entities"
              title="图元信息与资料依据" aria-label="图元信息" onClick={event => toggleInspector("entities", event)}><span>图元信息</span></Button>}
            {isDrawing && componentCount > 0 && <Button size="sm" variant="ghost" icon="component" className="inspector-toggle"
              aria-expanded={inspectorOpen && inspectorView === "components"} aria-controls="workbench-inspector"
              title="图中组件" aria-label={`图中组件 ${componentCount}`} onClick={event => toggleInspector("components", event)}><span>图中组件</span> <span className="drawing-component-count">{componentCount}</span></Button>}
            {!empty && openDrawing}
            {tutorialSample && <IconButton icon="close" label="关闭示例图纸" onClick={closeSample} />}
            <input ref={fileInput} type="file" accept=".dwg" hidden aria-label="选择 DWG 文件" onChange={event => {
              const file = event.currentTarget.files?.[0];
              event.currentTarget.value = "";
              void importFile(file);
            }} />
          </div>
        </div>
        {importing && <p className="preview-message" role="status">正在导入图纸，使其可用于当前对话…</p>}
        {sourceError && <p className="preview-message" role="alert">{sourceError} 当前文件仍可预览，但暂不能用于修改。</p>}
        {analysisError && <p className="preview-message" role="alert">{analysisError}</p>}
        {analysis && <section className="cad-analysis-summary" aria-label="图纸分析摘要">
          <div className="cad-analysis-info" role="status" data-tutorial-target="analysis-summary">
            <strong>分析结果</strong>
            <span>{analysis.unit} · {analysis.layerCount} 个图层 · {analysis.entityCount} 个实体
              {analysis.truncated ? `（共 ${analysis.matchedCount} 个，报告已截断）` : ""}</span>
            {analysis.reused && <small>已复用既有报告</small>}
          </div>
          <div className="cad-analysis-actions">
            <FilePreviewDialog name="CAD 分析报告.xlsx" description={analysis.sourceName}
              url={reportUrl + "&preview=1"} download={reportUrl} triggerLabel="查看报告" downloadLabel="下载 Excel"
              dialogClassName="cad-analysis-report-dialog" tutorialTarget="analysis-report" />
            <a className="ui-button ui-button--sm ui-button--secondary" href={reportUrl} data-tutorial-target="analysis-download"><Icon name="download" />下载 Excel</a>
          </div>
        </section>}
        <div className="viewer" inert={playing ? true : undefined} data-tutorial-target={/\.docx$/i.test(local?.name || "") ? "wps-result-preview" : undefined}>
          {partSnapshot?.motion ? <SolidWorksMotion key={sourceKey} task={partSnapshot.motion} compact /> :
            partSnapshot?.file ? <RemoteFilePreview key={sourceKey + partSnapshot.file.url}
              url={partSnapshot.file.url + "&preview=1"} name={partSnapshot.file.name}
              referencePath={partSnapshot.file.path} onReference={onReference}
              meshSnapshot={<ModelPreview url={partSnapshot.url} format="stl" rememberView />} /> :
            partSnapshot ? <ModelPreview key={sourceKey} url={partSnapshot.url} format="stl" rememberView /> :
            local ? <LocalFileContent key={sourceKey} entry={local} ModelPreview={ModelPreview} inspector={inspector} displayFilters={cadDisplay} onReference={onReference} /> :
            cad ? (drawingUrl && !remoteFile ? failedUrl === drawingUrl
              ? <EmptyState icon="alert" title={tutorialSample ? "无法加载示例图纸。" : "无法加载生成的图纸。"}
                action={<Button size="sm" icon="refresh" onClick={() => setRetry(count => count + 1)}>重新加载</Button>} />
              : <p className="preview-message" role="status">{tutorialSample ? "正在加载示例图纸…" : "正在加载生成的 DWG…"}</p>
              : <DwgPreview key={sourceKey} file={drawingUrl ? remoteFile : cadFile} inspector={inspector} displayFilters={cadDisplay} />)
              : <DrawingStart openDrawing={openDrawing} openSample={openSample} onImport={importFile} busy={importing || busy} />}
        </div>
        {finding && <div className="cad-audit-row" role="region" aria-label="标注审图">
          <div aria-live="polite"><strong>{finding.label}{finding.handle && " · #" + finding.handle}</strong>
            <span>{finding.text}</span>
            {findings.length > 0 && !auditEntity && (hiddenFinding ? <button onClick={() => {setVisibleLayer("");setCadDisplay({...cadDisplay,...defaultCadDisplay});}}>显示全部图元</button> :
              <span>缺少可定位的图元编号</span>)}</div>
          {findings.length > 1 && <>
            <IconButton icon="chevron" label="上一处标注" onClick={() => setAuditIndex((auditIndex+findings.length-1)%findings.length)} />
            <small>{auditIndex+1} / {findings.length}</small>
            <IconButton icon="chevron" label="下一处标注" onClick={() => setAuditIndex((auditIndex+1)%findings.length)} /></>}
          <IconButton icon="close" label="退出标注审图" onClick={() => setAuditIndex(null)} />
        </div>}
        {isDrawing && entityResult?.svgSource && <div className="cad-status-strip" inert={playing ? true : undefined}>
          <span><Icon name="layers" />{layerCount} 图层</span>
          <span>{entityResult.total} 图元</span>
          {filtered > 0 && <button type="button" onClick={() => { setVisibleLayer(""); setCadDisplay({...cadDisplay,...defaultCadDisplay}); }}>
            已隐藏 {filtered} · 全部显示</button>}
          {reviewable && <button type="button" className="cad-review-link" data-alert={issues > 0 || undefined}
            onClick={() => setReview("acceptance")}><Icon name="task" />查看验收</button>}
          {reviewable && drawingTask.kind === "create" && <button className="cad-audit-toggle" aria-pressed={Boolean(finding)}
            onClick={() => setAuditIndex(finding ? null : 0)}><Icon name="alert" />标注审图{findings.length ? " " + findings.length : ""}</button>}
          <span className="cad-color-key">{cadDisplay.mono ? "单色阅读" : "彩色审图"}</span>
        </div>}
      </div>
      {review && reviewable && active && <TaskReviewDialog key={drawingTask.id} task={drawingTask} tasks={threadTasks.tasks}
        threadId={threadId} currentVersion={threadTasks.parameters.version} refresh={threadTasks.refresh}
        view={review} setView={setReview} onClose={() => setReview(null)} />}
      <EntityInspector dock pickVersion={pickVersion} collapsed={collapsed} setCollapsed={setCollapsed}
        referenced={references.some(ref => ref.kind === "entity" && ref.handle === entityResult?.entities?.[selectedEntity]?.handle &&
          (local ? ref.path === local.path : ref.cadId === generatedCad))}
        inspection={inspection} id={active ? "workbench-inspector" : undefined} key={sourceKey || "empty"} result={entityResult} selected={selectedEntity} onSelect={setSelectedEntity}
        layer={visibleLayer} onLayerChange={setVisibleLayer} componentGroups={inventory} view={inspectorView}
        onViewChange={setInspectorView} onLocate={locateComponent}
        onClose={() => {
          setInspectorOpen(false);
          inspectorTrigger.current?.focus();
        }}
        openInChat={!busy && (local || generatedCad) ? (entity, label) => {
          onReference({
            kind: "entity", path: local?.path, cadId: local ? undefined : generatedCad,
            layer: entity.layer, handle: entity.handle, entityType: entity.type,
            label: `${label || entity.type} #${entity.handle}`,
          });
        } : undefined} />
    </div>
  </section>;
}

function WorkspaceDrawer({ title, children, onClose, dialog }) {
  useEffect(() => { dialog.current.showModal(); }, []);
  return <dialog id="workspace-drawer" className="workspace-drawer" ref={dialog} aria-labelledby="workspace-drawer-title"
    onClose={event => { if (event.target === event.currentTarget) onClose(); }}
    onClick={event => { if (event.target === event.currentTarget) dialog.current.close(); }}>
    <div className="workspace-drawer-body">
      <header><h2 id="workspace-drawer-title">{title}</h2><IconButton icon="close" label="关闭面板"
        data-tutorial-target="workspace-drawer-close" onClick={() => dialog.current.close()} /></header>
      {children}
      <div className="workbench-tutorial-slot" data-tutorial-slot />
    </div>
  </dialog>;
}

// Keep deep links to the walkthrough, and let users open it on demand from the chat.
function TutorialEntry({ onStart }) {
  useEffect(() => {
    const url = new URL(window.location.href);
    if (url.searchParams.get("tutorial") !== "1") return;
    url.searchParams.delete("tutorial");
    window.history.replaceState(window.history.state, "", url);
    onStart();
  }, [onStart]);
  return null;
}

export default function Workspace({ initialSettings, loadPresets, visible = true }) {
  const { settings, selection, selectConnection, connectionSaved, reasoningEffort, selectReasoning } = useWorkbenchConnection(initialSettings, loadPresets);
  const layout = useLayout();
  useEffect(() => {
    if (!visible || !layout.maximized) return;
    const restore = e => {
      if (e.key === "Escape" && !e.defaultPrevented && !document.querySelector("dialog[open],:popover-open"))
        layout.toggleMaximized();
    };
    window.addEventListener("keydown",restore);
    return () => window.removeEventListener("keydown",restore);
  }, [visible,layout.maximized,layout.toggleMaximized]);
  const [threads, setThreads] = useState(defaultThreads);
  const [restored, setRestored] = useState(false);
  const [editor, setEditor] = useState(null);
  // 已打开过的对话实例常驻内存：切换只切换显示，不卸载运行中的请求。
  const [mounted, setMounted] = useState([]);
  useEffect(() => {
    if (!restored) return;
    const available = new Set(threads.list.map(item => item.id));
    available.add(threads.current);
    setMounted(previous => {
      const next = previous.filter(id => available.has(id));
      if (!next.includes(threads.current)) next.push(threads.current);
      return next.length === previous.length && next.every((id, index) => id === previous[index]) ? previous : next;
    });
  }, [restored, threads.current, threads.list]);
  const [mobileView, setMobileView] = useState("preview");
  const [drawer, setDrawer] = useState(null);
  const tutorialState = useWorkbenchTutorial(threads.current);
  const { ready: tutorialReady, active: tutorial, openEntry: beginTutorial, move: moveTutorial } = tutorialState;
  const workspaceRoot = useRef(null);
  const drawerDialog = useRef(null);
  const revealChat = useCallback(() => {
    layout.showAgent();
    setMobileView("chat");
  }, [layout.showAgent]);
  const closeDrawer = useCallback(() => {
    drawerDialog.current?.close();
    setDrawer(null);
  }, []);
  const { thread, project } = conversationScope(threads);
  const onDraftSend = useCallback((id, message) => {
    const title = conversationTitle(message);
    const updatedAt = Date.now();
    try {
      const key = `engineering-chat:thread:${id}`;
      if (!localStorage.getItem(key)) localStorage.setItem(key, JSON.stringify([savedMessage(message)]));
    } catch {}
    setThreads(previous => commitConversationDraft(previous, id, title, updatedAt));
  }, []);
  const updateConversationTitle = useCallback((id, title) => {
    setThreads(previous => {
      const target = previous.list.find(thread => thread.id === id);
      if (!target) return previous;
      const nextTitle = target.title || title;
      if (!nextTitle || nextTitle === target.title) return previous;
      return { ...previous, list: previous.list.map(thread => thread.id === id
        ? { ...thread, title: nextTitle, updatedAt: Date.now() } : thread) };
    });
  }, []);
  useEffect(() => {
    let stored;
    try {
      stored = JSON.parse(localStorage.getItem(conversationsKey) ?? "null");
    } catch {}
    setThreads(restoreConversations(Array.isArray(stored?.list) ? stored : null, crypto.randomUUID(), threadHistory));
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
        if (stored.draft) byId.set(stored.draft.id, stored.draft);
        setThreads(current => {
          let changed = false;
          const sync = thread => {
            const saved = byId.get(thread.id);
            if (!saved || ((saved.cadTemplate || "") === (thread.cadTemplate || "") &&
                (saved.wpsTemplate || "") === (thread.wpsTemplate || ""))) return thread;
            changed = true;
            return { ...thread, cadTemplate: saved.cadTemplate, wpsTemplate: saved.wpsTemplate };
          };
          const list = current.list.map(sync);
          const draft = current.draft && sync(current.draft);
          return changed ? { ...current, list, draft } : current;
        });
      } catch {}
    }
    if (visible) syncTemplateBindings();
    function onStorage(event) { if (event.key === conversationsKey) syncTemplateBindings(); }
    function onPageShow(event) { if (event.persisted) syncTemplateBindings(); }
    window.addEventListener("storage", onStorage);
    window.addEventListener("pageshow", onPageShow);
    return () => {
      window.removeEventListener("storage", onStorage);
      window.removeEventListener("pageshow", onPageShow);
    };
  }, [visible]);
  useEffect(() => {
    if (!visible) closeDrawer();
  }, [visible, closeDrawer]);
  useEffect(() => {
    if (drawer === "nav" && !layout.navDrawer) closeDrawer();
  }, [drawer, layout.navDrawer, closeDrawer]);

  const editedThread = editor?.thread && conversationScope(threads, editor.thread.id).thread;
  const instances = restored ? [...new Set([...mounted, threads.current])] : [];

  return <div className="workbench-shell" ref={workspaceRoot}>
    {visible && restored && tutorialReady && <TutorialEntry onStart={beginTutorial} />}
    <header className="workbench-top">
      <div className="workbench-heading">
        <h1><WorkbenchBrand /></h1>
        <IconButton icon="panel" label="项目导航" aria-pressed={layout.navDrawer ? undefined : layout.nav}
          aria-haspopup={layout.navDrawer ? "dialog" : undefined}
          title={layout.nav ? "收起项目导航" : "展开项目导航"} onClick={() => layout.navDrawer ? setDrawer("nav") : layout.toggle("nav")} />
      </div>
      <div className="workbench-toolbar">
        <Button variant="ghost" className="files-toggle" icon="folder" aria-label="工程文件" title="工程文件"
          data-tutorial-target="files-toggle" aria-expanded={drawer === "files"}
          aria-haspopup="dialog" aria-controls={drawer === "files" ? "workspace-drawer" : undefined}
          onClick={() => setDrawer("files")}><span>工程文件</span></Button>
        <div className="workspace-trail">
          {project && <><span title={project.name}>{project.name}</span><Icon name="chevron" /></>}
          <strong title={thread.title || thread.name}>{thread.title || thread.name}</strong>
        </div>
        <DesktopApps />
        <ConnectionSettings settings={settings} onSaved={connectionSaved}
          onModelConfigured={() => moveTutorial(threads.current, 1, 2)} />
        <ThemeToggle />
        <div className="layout-switches" role="group" aria-label="面板显示">
          <IconButton icon={layout.maximized ? "collapse" : "expand"} label="画布最大化"
            title={layout.maximized ? "恢复布局 · Esc" : "专注看图 · 最大化画布"} aria-pressed={layout.maximized} onClick={layout.toggleMaximized} />
          <IconButton className="assistant-toggle" icon="panel" label="AI 助手" title={layout.agent ? "收起 AI 助手" : "展开 AI 助手"}
            data-tutorial-target="chat-toggle" aria-pressed={layout.agent} onClick={layout.maximized ? layout.showAgent : () => layout.toggle("agent")} />
        </div>
      </div>
    </header>
    {instances.map(id => {
      const scope = conversationScope(threads, id);
      if (!scope.thread) return null;
      const active = visible && id === threads.current;
      return <div key={id} className="conversation-instance" hidden={!active}>
        <Conversation threadId={id} currentThread={scope.thread} state={threads} active={active}
          onDraftSend={threads.draft?.id === id ? onDraftSend : undefined}
          project={scope.project} binding={scope.binding} edit={setEditor}
          changeBinding={value => {
            setThreads(previous => updateConversation(previous, id, item => ({ ...item, binding: value })));
            if (value && active && tutorial?.threadId === id && tutorial.chapter === "intro" && tutorial.step === 0) {
              closeDrawer();
              moveTutorial(id, 0, 1);
            }
          }}
          restored={restored} selection={selection} setSelection={value => {
            selectConnection(value);
            if (active && value) moveTutorial(id, 1, 2);
          }} settings={settings} reasoningEffort={reasoningEffort} setReasoningEffort={selectReasoning}
          tutorialState={tutorialState} workspaceRoot={workspaceRoot} revealChat={revealChat}
          layout={layout} mobileView={mobileView} setMobileView={setMobileView} drawer={drawer} closeDrawer={closeDrawer} drawerDialog={active ? drawerDialog : { current: null }}
          onTitle={active ? updateConversationTitle : undefined}
          switchThread={threadId => setThreads(previous => ({ ...previous, current: threadId, draft: null }))}
          newThread={projectId => {
            const newId = crypto.randomUUID();
            setThreads(previous => startConversationDraft(previous, newId, projectId));
            revealChat();
          }} remove={item => {
            if (!window.confirm(`删除本地对话「${item.title || item.name}」？`)) return;
            localStorage.removeItem(`engineering-chat:thread:${item.id}`);
            setMounted(previous => previous.filter(threadId => threadId !== item.id));
            const replacementId = crypto.randomUUID();
            setThreads(previous => {
              const list = previous.list.filter(thread => thread.id !== item.id);
              const remaining = { ...previous, list };
              if (previous.current !== item.id) return remaining;
              return list.length ? { ...remaining, current: list[0].id } : startConversationDraft(remaining, replacementId);
            });
          }} />
      </div>;
    })}
    {(editor?.project || editedThread) && <ScopeEditor editor={editedThread ? { thread: editedThread } : editor}
      projects={threads.projects} close={() => setEditor(null)} save={item => {
      if (editor.project) {
        const draftId = crypto.randomUUID();
        setThreads(previous => editor.project.id
          ? { ...previous, projects: previous.projects.map(value => value.id === item.id ? item : value) }
          : startConversationDraft({ ...previous, projects: [...previous.projects, item] }, draftId, item.id));
        if (!editor.project.id) revealChat();
      } else setThreads(previous => updateConversation(previous, item.id, () => item));
      setEditor(null);
    }} />}
  </div>;
}

function FilePanel(props) {
  const busy = useAuiState(state => state.thread.isRunning);
  return <WorkspaceBrowser {...props} busy={busy} />;
}

function Conversation({ threadId, currentThread, restored, selection, setSelection, settings, state, switchThread, newThread, remove, edit, onTitle, onDraftSend,
  project, binding, changeBinding, layout, mobileView, setMobileView, drawer, closeDrawer, drawerDialog, reasoningEffort, setReasoningEffort,
  tutorialState, workspaceRoot, revealChat, active }) {
  const threadTasks = useThreadTasks(threadId);
  const [run, setRun] = useState(null);
  const [webSearch, setWebSearch] = useState(true);
  const [contextUsage, setContextUsage] = useState(null);
  const [cadDisplay, setCadDisplay] = useState(defaultCadDisplay);
  const [referenceIntent, setReferenceIntent] = useState(0);
  const [history] = useState(() => restored ? threadHistory(threadId) : []);
  const recordedReferences = useRef(new Map());
  const saveHistory = useCallback(messages => {
    try { writeThreadHistory(threadId, messages, recordedReferences.current); } catch {}
  }, [threadId]);
  const [sampleOpen, setSampleOpen] = useState(false);
  const [previewChoice, setPreviewChoice] = useState(null);
  const partSnapshot = useMemo(() => {
    if (previewChoice?.kind === "file") return null;
    const byId = new Map(threadTasks.tasks.map(task => [task.id, task]));
    if (previewChoice?.partId === "_motion") {
      const task = byId.get(previewChoice.taskId);
      if (task?.thread === threadId && hasNativeMotion(task)) {
        return { key: task.id + ":native", name: task.plan.outputTitle, motion: task };
      }
    }
    const chosen = byId.get(previewChoice?.taskId);
    const selectedId = chosen?.plan?.deliveryId ? chosen.id : currentTask(previewChoice?.taskId, byId)?.id;
    let latest = null;
    for (const task of threadTasks.tasks) {
      if (task.thread !== threadId || (byId.get(task.continuation?.taskId)?.manualRetry &&
          !(task.plan?.deliveryId && task.id === selectedId))) continue;
      const retrying = replanningUnit(task);
      const motion = (task.status === "verifying" ? task.acceptanceProgress : task.result)?.motionStudies;
      if (!retrying && motion?.some(run => run.frames.length) && task.status === "verifying" && !previewChoice) {
        return { key: task.id + ":motion", name: task.plan.outputTitle, motion: task };
      }
      for (const part of liveModelEntries(task)) {
        if (retrying && [retrying, "_assembly"].includes(part.id)) continue;
        const preview = task.parallelProgress?.[part.id]?.preview;
        if (!preview?.version) continue;
        const selected = selectedId === task.id && previewChoice?.partId === part.id;
        const publishedAt = preview.publishedAt ?? 0;
        if (!selected && latest && latest.publishedAt >= publishedAt) continue;
        const snapshot = {
          key: `${task.id}:${part.id}`, name: part.filename, publishedAt,
          url: `/api/tasks?${new URLSearchParams({ thread: threadId, file: task.id, livePart: part.id, v: preview.version })}`,
        };
        if (selected) {
          const file = deliveredModelFile(task, part, solidWorksResultFiles(task, threadId));
          return file ? { ...snapshot, file, name: file.name } : snapshot;
        }
        latest = snapshot;
      }
    }
    return latest;
  }, [previewChoice, threadTasks.tasks, threadId]);
  const tutorial = tutorialState.active?.threadId === threadId ? tutorialState.active : null;
  const tutorialChapter = tutorial?.chapter;
  const tutorialEnabled = restored && tutorialState.ready;
  const showPreview = useCallback(() => {
    setSampleOpen(false);
    setMobileView("preview");
  }, [setMobileView]);
  const onOpenArtifact = useCallback(() => {
    setPreviewChoice({ kind: "file" });
    showPreview();
    closeDrawer();
    requestAnimationFrame(() => document.getElementById("workbench-preview")?.focus({ preventScroll: true }));
  }, [showPreview, closeDrawer]);
  const { setActive, generatedCad, generatedName, setGeneratedCad, setGeneratedName,
    activeDwg, local, setLocal, rememberDwg, importDwg: importCadDocument } = useCadDocument({ threadId, onOpenArtifact });
  function importDwg(file) {
    setPreviewChoice({ kind: "file" });
    setSampleOpen(false);
    return importCadDocument(file);
  }
  const { folder, defaultFolder, files, directory, resolveFile, picked, setPicked, folderBusy, note, setNote,
    loadFolder, folderChange, archiveAttachment } = useWorkspaceFiles({
    restored, bindingId: binding?.id, threadId, hasThreadBinding: Boolean(currentThread.binding), changeBinding,
  });
  const { references, attachments, busy: attachmentBusy, error: attachmentError,
    addReference, removeReference, clearDrafts, clearAll,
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
    threadId, selection, settings, reasoningEffort, references, attachments, folder, picked, resolveFile,
    onDraftSend, recordedReferences, saveHistory,
    bindingId: binding?.id, projectBindingId: project?.binding?.id, projectDescription: project?.description, cadTemplate: currentThread.cadTemplate,
    activeDwg, activeModel: partSnapshot ? undefined : /\.(sldasm|sldprt)$/i.test(local?.path || "") ? local.path : undefined,
    webSearch, setContextUsage,
    clearAll, setRun, setActive, setLocal,
    setGeneratedCad: id => {
      if (id) setPreviewChoice({ kind: "file" });
      setGeneratedCad(id);
    }, setGeneratedName, rememberDwg, loadFolder,
  }), [selection, reasoningEffort, folder, picked, resolveFile, attachments, binding?.id, project?.binding?.id, project?.description, local, partSnapshot, generatedCad, activeDwg, currentThread.cadTemplate, settings, references, webSearch, threadId, onDraftSend, saveHistory, clearAll]);
  const runtime = useLocalRuntime(adapter, { initialMessages: history });

  function openPreview(sample, localPath, drawingId = null, drawingName = null, moveFocus = true) {
    if (sample?.previewUrl) {
      setLocal({ ...sample, path: sample.path || sample.previewUrl });
      setGeneratedCad(null);
      setGeneratedName(null);
      rememberDwg(null);
    } else if (sample) {
      setActive(sample);
      setLocal(null);
      setGeneratedCad(drawingId);
      setGeneratedName(drawingName);
      rememberDwg(drawingId ? { kind: "artifact", id: drawingId } : null);
    } else {
      const entry = resolveFile(localPath);
      if (!entry) {
        setNote("当前工作区找不到该文件。请选择原工作区，再刷新文件列表。");
        return;
      }
      setLocal(entry);
      setGeneratedCad(null);
      setGeneratedName(null);
      rememberDwg(/\.dwg$/i.test(entry.path) ? { kind: "workspace", path: entry.path, root: folder } : null);
    }
    setPreviewChoice({ kind: "file" });
    showPreview();
    closeDrawer();
    if (moveFocus) requestAnimationFrame(() => document.getElementById("workbench-preview")?.focus({ preventScroll: true }));
  }

  function openPartPreview(taskId, partId) {
    setPreviewChoice({ taskId, partId });
    showPreview();
    closeDrawer();
    requestAnimationFrame(() => document.getElementById("workbench-preview")?.focus({ preventScroll: true }));
  }

  function referenceInChat(reference) {
    addReference(reference);
    if (reference.kind === "entity") setReferenceIntent(n => n + 1);
    if (layout.mobile) setMobileView("chat");
    else layout.showAgent();
  }

  function previewDelivery(task) {
    if (!active) return false;
    const result = task.result || {};
    if (["create", "modify"].includes(task.kind) && result.cadId) {
      openPreview("cad", null, result.cadId, result.filename, false);
      return true;
    }
    if (!["solidworks", "solidworks_mcp", "wps"].includes(task.kind)) return false;
    if (hasNativeMotion(task)) {
      setPreviewChoice({ taskId: task.id, partId: "_motion" });
      showPreview();
      return true;
    }
    // Automatic preview must not reopen a delivered part on the next batch's worker.
    if (task.partBatch || liveModelEntries(task).length) return false;
    if (task.kind.startsWith("solidworks")) {
      const [file] = solidWorksResultFiles(task, threadId);
      if (!file || !/\.(sldprt|sldasm|slddrw|step|stp|pdf)$/i.test(file.name)) return false;
      openPreview({ name: file.name, path: file.path, previewUrl: file.url + "&preview=1",
        snapshotUrl: file.snapshot ? file.url + "&snapshot=1" : undefined }, null, null, null, false);
      return true;
    }
    const path = result.primaryFile || result.savedPath;
    const name = result.filename || path?.split(/[\\/]/).at(-1);
    if (!name || !/\.(sldprt|sldasm|slddrw|step|stp|pdf|docx|xlsx)$/i.test(name)) return false;
    const query = new URLSearchParams({ thread: threadId, file: task.id, preview: "1" });
    openPreview({ name, path, previewUrl: "/api/tasks?" + query }, null, null, null, false);
    return true;
  }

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
    const observed = observedDeliveries.current;
    observed.sources ??= new Map();
    const viewing = sampleOpen ? "sample" : local?.path || generatedCad || "";
    for (const task of tasks) {
      if (task.kind === "create" && ["executing","verifying"].includes(task.status) && !observed.sources.has(task.id))
        observed.sources.set(task.id,viewing);
    }
    const completed = observed.completed;
    const deliveries = tasks.filter(task => task.status === "completed" && !completed.has(task.id));
    deliveries.forEach(task => completed.add(task.id));
    for (const task of deliveries) {
      if (observed.sources.has(task.id) && observed.sources.get(task.id) !== viewing) {
        setNote("新图纸已完成，可从工程任务中打开。");
        continue;
      }
      if (previewDelivery(task)) break;
    }
  });
  const openTutorialSample = useCallback(() => {
    setSampleOpen(true);
    setMobileView("preview");
  }, [setMobileView]);

  function closeTutorialSample() {
    if (sampleOpen) { setSampleOpen(false); revealChat(); }
  }

  function prepareTutorialChapter(chapter) {
    if (drawer === "files") closeDrawer();
    closeTutorialSample();
    if (chapter === "drawing" || chapter === "analysis") setMobileView("preview");
    if (chapter === "acceptance") setMobileView("chat");
  }

  function selectTutorialChapter(chapter) {
    prepareTutorialChapter(chapter);
    tutorialState.openChapter(chapter);
  }

  function resumeTutorial() {
    if (!tutorialState.resume) return;
    prepareTutorialChapter(tutorialState.resume.chapter);
    tutorialState.resumeChapter();
  }

  function finishTutorial(next) {
    if (!tutorialState.finish(tutorial, next)) return;
    if (next) prepareTutorialChapter(next);
    else closeTutorialSample();
  }

  const chapterIndex = workbenchTutorialChapters.findIndex(chapter => chapter.id === tutorialChapter);
  const upcomingChapter = chapterIndex >= 0 ? workbenchTutorialChapters[chapterIndex + 1] : undefined;
  const nextChapter = upcomingChapter && { label: upcomingChapter.label, onOpen: () => finishTutorial(upcomingChapter.id) };

  function exitTutorial() {
    closeTutorialSample();
    tutorialState.exit();
  }

  const projectSidebar = <ProjectSidebar state={state} restored={restored} remove={remove}
    edit={value => { closeDrawer(); edit(value); }}
    switchThread={id => { closeDrawer(); setMobileView("chat"); switchThread(id); }}
    newThread={id => { closeDrawer(); setMobileView("chat"); newThread(id); }} />;
  const filePanel = <FilePanel id={active ? "workspace-files" : undefined} folder={folder} defaultFolder={defaultFolder} hasWorkspace={Boolean(binding)}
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
  const drawerOpen = drawer === "nav" ? layout.navDrawer : drawer === "files";

  return <AssistantRuntimeProvider runtime={runtime}>
    <TrackRunning id={threadId} />
    <RememberHistory id={threadId} enabled={restored} saveHistory={saveHistory} onTitle={active ? onTitle : undefined} />
    <LiveActivity.Provider value={{ run, setRun }}>
    <OpenPreview.Provider value={openPreview}>
    <OpenPartPreview.Provider value={openPartPreview}>
      <main className="cad-workspace" data-tutorial-active={Boolean(tutorial) || undefined} data-focus={layout.maximized || undefined} data-view={mobileView} hidden={!active}>
        {layout.nav && <WorkbenchPanel panel="nav" width={layout.navWidth} resize={layout.resize}>
          {projectSidebar}
        </WorkbenchPanel>}
        <Preview references={references} threadTasks={threadTasks} active={active} setActive={openPreview} local={sampleOpen || partSnapshot ? null : local}
          generatedCad={sampleOpen || partSnapshot ? null : generatedCad} partSnapshot={sampleOpen ? null : partSnapshot}
          generatedName={generatedName} onReference={referenceInChat} onImport={importDwg} tutorialSample={sampleOpen}
          openSample={openTutorialSample} closeSample={() => setSampleOpen(false)}
          analysis={sampleOpen || partSnapshot ? null : cadAnalysis} analysisBusy={analysisBusy} analysisError={sampleOpen || partSnapshot ? "" : analysisError}
          analyzeCurrentDwg={analyzeCurrentDwg} threadId={threadId} bindingId={binding?.id}
          cadDisplay={cadDisplay} setCadDisplay={setCadDisplay} tasks={threadTasks.tasks}
          componentBinding={project?.binding?.id ?? binding?.id} />
        {layout.agent && <WorkbenchPanel id={active ? "workbench-conversation" : undefined} panel="agent" width={layout.agentWidth} resize={layout.resize} resizable={!layout.mobile}>
          <AgentPanel referenceIntent={referenceIntent} threadId={threadId} threadTasks={threadTasks} selection={selection} setSelection={setSelection} settings={settings}
            reasoningEffort={reasoningEffort} setReasoningEffort={setReasoningEffort}
            mobileView={layout.mobile ? mobileView : null} setMobileView={setMobileView}
            references={references} attachments={attachments}
            attachmentBusy={attachmentBusy} attachmentError={attachmentError} onAttach={attachFiles} removeReference={removeReference}
            onDelivered={loadFolder} webSearch={webSearch} setWebSearch={setWebSearch}
            folderBusy={folderBusy}
            contextUsage={contextUsage}
            onStartTutorial={tutorialEnabled && !tutorial ? tutorialState.openEntry : undefined}
            onTutorial={tutorialEnabled ? () => selectTutorialChapter("chapters") : undefined}
            openSettings={() => edit({ thread: currentThread })} />
        </WorkbenchPanel>}
      </main>
      {tutorial && tutorialChapter === "intro" && <WorkbenchTutorial threadId={threadId} threadTasks={threadTasks} workspaceRoot={workspaceRoot}
        tutorial={tutorial} moveTutorial={tutorialState.move}
        folder={folder} folderBusy={folderBusy} folderNote={note} selection={selection} settings={settings} attachmentBusy={attachmentBusy}
        onClose={exitTutorial} onComplete={() => finishTutorial()}
        onChapters={() => selectTutorialChapter("chapters")} nextChapter={nextChapter} />}
      {tutorial && tutorialChapter !== "intro" && <WorkbenchLessons rootRef={workspaceRoot}
        chapter={tutorialChapter} step={tutorial.step} onChapter={selectTutorialChapter} onClose={exitTutorial} onComplete={() => finishTutorial()}
        completed={tutorialState.completed} resume={tutorialState.resume} onResume={resumeTutorial}
        fileOpen={Boolean(local)} hasFiles={files.length > 0}
        drawingOpen={sampleOpen || Boolean(generatedCad || /\.dwg$/i.test(local?.name ?? ""))}
        entityInChat={layout.mobile && mobileView === "chat" && references.some(reference => reference.kind === "entity")}
        sample={sampleOpen} openSample={openTutorialSample} nextChapter={nextChapter}
        onStep={next => {
          if (tutorialChapter === "files" && next === 3) {
            closeDrawer();
            setMobileView("chat");
          }
          tutorialState.move(threadId, tutorial.step, next, tutorialChapter);
        }} />}
      {active && drawerOpen && <WorkspaceDrawer key={drawer} dialog={drawerDialog} title={drawer === "nav" ? "项目导航" : "工程文件"} onClose={closeDrawer}>
        {drawer === "nav" ? projectSidebar : filePanel}
      </WorkspaceDrawer>}
    </OpenPartPreview.Provider>
    </OpenPreview.Provider>
    </LiveActivity.Provider>
  </AssistantRuntimeProvider>;
}
