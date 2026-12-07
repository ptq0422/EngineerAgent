"use client";

import { createContext, useContext, useEffect, useMemo, useRef, useState } from "react";
import { AssistantRuntimeProvider, ComposerPrimitive, MessagePrimitive, ThreadPrimitive,
  useAui, useAuiState, useLocalRuntime } from "@assistant-ui/react";
import dynamic from "next/dynamic";
import { hasSample, samples } from "../lib/samples";
import EngineeringPanel from "./engineering-panel";
import ChatActivity from "./chat-activity";
import ConnectionSettings from "./connection-settings";
import DwgPreview from "./dwg-preview";
import EntityInspector from "./entity-inspector";
import { fileReference, ReferenceChip, referenceKey } from "./reference-chip";
import Icon from "./ui-icon";
import CadDrawingTools, { defaultCadDisplay } from "./cad-drawing-tools";
import { DocumentRecommendation, WebReferences } from "./web-reference";
import OpenOutput from "../lib/open-output";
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
const OpenPreview = createContext(null);
const LiveActivity = createContext(null);
const selectionKey = "engineering-chat:last-connection";


const defaultThreads = { current: "initial", list: [{ id: "initial", name: "对话 1" }], projects: [] };

function CadClarification({ id, clarification }) {
  const aui = useAui();
  const enabled = useAuiState(state => !state.thread.isRunning && state.thread.messages.at(-1)?.id === id);
  const { workflow, questions } = clarification;
  const title = { create: "新建图纸", modify: "修改图纸", undetermined: "CAD 任务" }[workflow];
  return <form className="cad-clarification" onSubmit={event => {
    event.preventDefault();
    if (!enabled) return;
    const data = new FormData(event.currentTarget);
    const values = questions.map((_, index) => String(data.get(`answer-${index}`) ?? "").trim());
    if (values.some(value => !value)) return;
    const text = `${title}确认\n` + questions.map((row, index) =>
      `${row.label}（${row.prompt}）：${values[index]}`).join("\n");
    aui.thread().append({ role: "user", content: [{ type: "text", text }] });
  }}>
    <p className="clarification-note">请补充下列信息。提交后助手会重新核对，信息完整后继续执行。</p>
    <div className="confirmation-scroll"><table>
      <caption>{title}待确认</caption>
      <thead><tr><th scope="col">事项</th><th scope="col">答复</th></tr></thead>
      <tbody>{questions.map(({ label, prompt, options }, index) => {
        const field = `${id}-cad-answer-${index}`;
        return <tr key={field}>
          <th scope="row"><label htmlFor={field}>{label}</label><small id={`${field}-prompt`}>{prompt}</small></th>
          <td><input id={field} name={`answer-${index}`} list={options.length ? `${field}-options` : undefined}
            aria-describedby={`${field}-prompt`} required pattern={".*\\S.*"} maxLength={500} disabled={!enabled} />
            {options.length > 0 && <datalist id={`${field}-options`}>
              {options.map((option, index) => <option key={index} value={option} />)}
            </datalist>}
          </td>
        </tr>;
      })}</tbody>
    </table></div>
    <button type="submit" className="primary" disabled={!enabled}>{enabled ? "确认并继续" : "此确认表已结束，请在对话中补充"}</button>
  </form>;
}

function Message() {
  const open = useContext(OpenPreview);
  const live = useContext(LiveActivity);
  const { id, role, metadata } = useAuiState(state => state.message);
  const activeReply = useAuiState(state => Boolean(live?.run) && state.thread.isRunning && state.thread.messages.at(-1)?.id === id &&
    state.thread.messages.at(-2)?.id === live?.run?.userMessageId);
  const { fileId, workspacePaths, cadId, cadVerification, sources, drawingUnit, savedPath, saveError,
    outputReceipt, savedOutputs, workspaceReferences, cadClarification, activity, webRecommendation,
    webSources, webWarning, threadId } = metadata?.custom ?? {};
  const savedReferences = useAuiState(state => role === "user"
    ? state.thread.messages[state.thread.messages.findIndex(message => message.id === id) + 1]?.metadata?.custom?.inputReferences
    : undefined);
  const inputReferences = savedReferences ?? (live?.run?.userMessageId === id ? live.run.inputReferences : undefined);
  function showReference(ref) {
    return <ReferenceChip key={referenceKey(ref)} reference={ref}
      onOpen={ref.cadId ? () => open("cad", null, ref.cadId) : ref.path ? () => open(null, ref.path) : undefined} />;
  }
  const replyActivity = activity ?? (activeReply ? live.run : null);
  return <MessagePrimitive.Root className={`message ${role}`}>
    <strong>{role === "user" ? "你" : "工程助手"}</strong>
    {role === "assistant" && replyActivity && <ChatActivity run={replyActivity} model={replyActivity.model}
      setRun={live.setRun} />}
    {inputReferences?.length > 0 && <div className="reference-list">{inputReferences.map(showReference)}</div>}
    {cadClarification ? <CadClarification id={id} clarification={cadClarification} /> :
      <div><MessagePrimitive.Parts /></div>}
    <WebReferences sources={webSources} />
    {webRecommendation && <DocumentRecommendation reference={webRecommendation} threadId={threadId} />}
    {webWarning && <p role="status">{webWarning}</p>}
    {drawingUnit && <small>默认图纸单位：{{ mm: "毫米", cm: "厘米", m: "米", in: "英寸", ft: "英尺" }[drawingUnit]}</small>}
    {sources?.length > 0 && <div className="reference-list" aria-label="规范来源">
      {sources.map(({ kind, name, section }) => <ReferenceChip key={`${kind}/${name}/${section}`}
        reference={{ ...fileReference(name), label: `${name} · ${section}`, path: `${name} · ${section}` }}
        href={`/api/engineering?${new URLSearchParams({ kind, name })}`} />)}
    </div>}
    {(cadId || outputReceipt) && <div className="message-output-actions">
      {cadId && <ReferenceChip reference={{ kind: "drawing", cadId, label: savedPath ? fileReference(savedPath).label : "DWG 图纸" }}
        onOpen={() => open("cad", null, cadId)} />}
      {cadId && <a href={`/api/cad/${encodeURIComponent(cadId)}`} download>下载</a>}
      <OpenOutput receipt={outputReceipt} />
    </div>}
    {saveError && <p role="status">{saveError}</p>}
    {(savedPath || savedOutputs?.length || cadVerification) && <details className="message-details">
      <summary>成果详情</summary>
      {savedPath && <p>保存位置 <code>{savedPath}</code></p>}
      {savedOutputs?.map(output => <div key={output.name}>
        {output.savedPath && <p>{output.name} · <code>{output.savedPath}</code></p>}
        <OpenOutput receipt={output.outputReceipt} />
        {output.saveError && <p role="status">{output.name} · {output.saveError}</p>}
      </div>)}
      {cadVerification && <p>CAD {cadVerification.workflow === "modify" ? "修改" : "生成"}校验通过 · {cadVerification.unit}
        {cadVerification.workflow === "modify"
          ? ` · 修改 ${cadVerification.entities} 个实体 · 新增 ${cadVerification.added} 个实体 · 来源 ${cadVerification.source}`
          : ` · 新增 ${cadVerification.entities} 个实体`}
        {cadVerification.template && ` · 模板 ${cadVerification.template}`}</p>}
    </details>}
    {false && hasSample(fileId) && <button className="file-card" onClick={() => open(fileId)}>
      <span>{samples[fileId].kind}</span>{samples[fileId].title}<span aria-hidden="true">↗</span>
    </button>}
    {workspacePaths?.length > 0 && <div className="reference-list">{workspacePaths.map(fileReference).map(showReference)}</div>}
    {!!workspaceReferences?.length && <details className="workspace-references"><summary>本次使用的工作区资料</summary>
      <div className="reference-list">{[...new Set(workspaceReferences)].map(fileReference).map(showReference)}</div>
    </details>}
  </MessagePrimitive.Root>;
}

function Chat({ threadId, selection, setSelection, settings, folderBusy, project, openSettings, references, attachments,
  attachmentBusy, attachmentError, onAttach, removeReference, onDelivered, webSearch, setWebSearch }) {
  const aui = useAui();
  const running = useAuiState(state => state.thread.isRunning);
  const fileInput = useRef(null);
  const prompts = ["帮我生成一张二维图纸，先和我核对所需参数", "修改已有 DWG，请先核对来源和修改目标", "查找项目制图规范"];
  return <ThreadPrimitive.Root className="chat workspace-panel">
    <div className="panel-header"><div><h2>对话</h2>{project && <p className="chat-project">{project.name}</p>}</div>
      <button className="icon-label" disabled={running || folderBusy} onClick={openSettings} aria-label="对话设置" title="对话设置"><Icon name="sliders" /></button></div>
    <ThreadPrimitive.Viewport className="messages">
      <ThreadPrimitive.Empty>
        <div className="welcome">
          <h3>从工程需求开始</h3>
          <div className="suggestions">{prompts.map(prompt =>
            <button key={prompt} disabled={folderBusy || !selection} onClick={() => {
              aui.thread().append({ role: "user", content: [{ type: "text", text: prompt }] });
            }}>{prompt}</button>)}</div>
        </div>
      </ThreadPrimitive.Empty>
      <ThreadPrimitive.Messages components={{ UserMessage: Message, AssistantMessage: Message }} />
      {running && <p className="pending chat-progress" role="status"><span className="progress-spinner" aria-hidden="true" />处理中</p>}
    </ThreadPrimitive.Viewport>
    <EngineeringPanel threadId={threadId} onDelivered={onDelivered} />
    <ComposerPrimitive.Root className="composer">
      {references.length > 0 && <div className="reference-list" aria-label="待发送引用">
        {references.map(ref => <ReferenceChip key={referenceKey(ref)} reference={ref}
          onRemove={running ? undefined : () => removeReference(ref)} />)}
      </div>}
      {attachmentError && <p className="composer-attachment-error" role="alert">{attachmentError}</p>}
      <input ref={fileInput} className="composer-file-input" type="file" multiple
        accept=".dwg,.pdf,.docx,.xlsx,.txt,.md,.csv,.tsv,.json,.xml,.yaml,.yml,.toml,.ini,.log,.html,.css,.svg,.js,.jsx,.ts,.tsx,.py,.sql,.dxf,.png,.jpg,.jpeg,.webp"
        aria-label="添加附件" onChange={event => {
          const files = Array.from(event.currentTarget.files ?? []);
          if (files.length) void onAttach(files);
          event.currentTarget.value = "";
        }} />
      <ComposerPrimitive.Input aria-label="消息" disabled={folderBusy || !selection} placeholder="描述你的工程需求…" />
      <div className="composer-actions">
        <button type="button" className="composer-attach icon-label" disabled={running || folderBusy || attachmentBusy}
          onClick={() => fileInput.current?.click()} title="添加图纸或资料"><Icon name="clip" />{attachmentBusy ? "处理中" : "附件"}</button>
        <label className="composer-model"><span>模型</span><select aria-label="对话模型" value={selection} disabled={running || !selection}
          onChange={event => setSelection(event.target.value)}>
          {!selection && <option value="">暂无可用模型</option>}
          {modelChoices(settings).map(({ value, name }) => <option key={value} value={value}>{name}</option>)}
        </select></label>
        <button type="button" className="composer-search" aria-pressed={webSearch} disabled={running}
          title={webSearch ? "联网搜索已开启，按需搜索" : "开启后按需联网搜索"}
          onClick={() => setWebSearch(enabled => !enabled)}><Icon name="web" />联网搜索</button>
        {running ? <ComposerPrimitive.Cancel className="primary">停止</ComposerPrimitive.Cancel> :
          <ComposerPrimitive.Send className="primary" disabled={folderBusy || !selection || undefined}>发送</ComposerPrimitive.Send>}
      </div>
    </ComposerPrimitive.Root>
  </ThreadPrimitive.Root>;
}

function threadHistory(id) {
  try {
    const value = JSON.parse(localStorage.getItem(`engineering-chat:thread:${id}`) ?? "[]");
    if (!Array.isArray(value)) return [];
    return value.map(message => ({ ...message, createdAt: new Date(message.createdAt) }));
  } catch { return []; }
}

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

function Preview({ active, setActive, local, generatedCad, generatedName, onReference, onImport,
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
  }, [generatedCad]);
  const cad = !local && Boolean(generatedCad || cadFile);
  const sourceKey = local?.path || generatedCad || cadFile?.name;
  useEffect(() => { setSelectedEntity(null); setVisibleLayer(""); }, [local?.path, generatedCad, cadFile]);
  return <section className={`preview workspace-panel ${inspectorOpen ? "preview-inspector-open" : ""}`} aria-label="成果预览">
    <div className="panel-header">
      <h2 className="icon-label"><Icon name="eye" />预览</h2>
    </div>
    <div className="preview-body">
      <div className="preview-document">
        <div className="asset-title">
          <div>
            <small className="asset-context">{(local?.path && /\.dwg$/i.test(local.path)) || generatedCad ? "当前图纸" : "预览"}</small>
            <h3 title={local?.path || generatedName}>{local?.name ?? (cad ? (generatedCad ? generatedName || generated?.name : cadFile?.name) : undefined) ?? "未打开文件"}</h3>
          </div>
          {((local?.path && /\.dwg$/i.test(local.path)) || generatedCad) && <button className="icon-label"
            disabled={busy || analysisBusy} onClick={analyzeCurrentDwg} title="只读分析当前图纸">
            <Icon name="sliders" />{analysisBusy ? "分析中" : "分析图纸"}
          </button>}
          {(cad || (local?.path && /\.dwg$/i.test(local.path))) && <button className="icon-label inspector-toggle" type="button" aria-pressed={inspectorOpen}
            onClick={() => setInspectorOpen(value => !value)} title="打开图元检查器">
            <Icon name="entity" />{inspectorOpen ? "收起图元" : "图元信息"}
          </button>}
          {!local && <label className="dwg-picker icon-label"><Icon name="folder" />打开 DWG
              <input type="file" accept=".dwg" aria-label="选择 DWG 文件" onChange={async event => {
                const file = event.currentTarget.files?.[0];
                if (file) {
                  setActive("cad");
                  setCadFile(file);
                  setSourceError("");
                  setImporting(true);
                  try { await onImport(file); }
                  catch (error) { setSourceError(error.message || "DWG 导入失败。"); }
                  finally { setImporting(false); }
                }
                event.currentTarget.value = "";
              }} />
            </label>}
        </div>
        {(cad || (local?.path && /\.dwg$/i.test(local.path))) &&
          <CadDrawingTools value={cadDisplay} onChange={setCadDisplay}
            entities={entityResult?.allEntities || entityResult?.entities} disabled={busy} />}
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
            cad ? (generatedCad && !generated ? <p role="status">{previewError || "正在加载生成的 DWG…"}</p> :
              <DwgPreview file={generatedCad ? generated : cadFile} inspector={inspector} displayFilters={cadDisplay} />) : <div className="preview-empty"><Icon name="drawing" /><p>打开文件查看预览</p></div>}
        </div>
      </div>
      <EntityInspector key={sourceKey || "empty"} result={entityResult} selected={selectedEntity} onSelect={setSelectedEntity}
        layer={visibleLayer} onLayerChange={setVisibleLayer}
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

export default function Workspace({ initialSettings }) {
  const [settings, setSettings] = useState(initialSettings);
  const layout = useLayout();
  const [selection, setSelection] = useState(() => defaultSelection(initialSettings));
  const [threads, setThreads] = useState(defaultThreads);
  const [restored, setRestored] = useState(false);
  const [editor, setEditor] = useState(null);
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

  return <div className="workbench-shell">
    <header className="top workbench-top">
      <div className="mark"><Icon name="drawing" /></div><h1>工程成果工作台</h1>
      <a className="icon-label" href="/library"><Icon name="books" />知识库</a><a className="icon-label" href="/templates"><Icon name="file" />模板库</a><a className="icon-label" href="/settings"><Icon name="sliders" />设置</a>
      <div className="layout-switches" role="group" aria-label="面板显示">
        <button type="button" aria-pressed={layout.nav} onClick={() => layout.toggle("nav")} title="项目导航"><Icon name="panel" /></button>
        <button type="button" aria-pressed={layout.files} onClick={() => layout.toggle("files")} title="工程文件"><Icon name="folder" /></button>
        <button type="button" aria-pressed={layout.agent} onClick={() => layout.toggle("agent")} title="AI 助手"><Icon name="chat" /></button>
        <button type="button" aria-pressed={layout.maximized} onClick={layout.toggleMaximized} title="画布最大化"><Icon name="expand" /></button>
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
    <Conversation key={`${threads.current}:${binding?.id ?? ""}:${restored}`} threadId={threads.current} state={threads}
      project={project} binding={binding} edit={setEditor}
      changeBinding={value => setThreads(previous => ({ ...previous, list: previous.list.map(item =>
        item.id === previous.current ? { ...item, binding: value } : item) }))}
      restored={restored} selection={selection} setSelection={selectConnection} settings={settings}
      layout={layout}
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
  project, binding, changeBinding, layout }) {
  const currentThread = state.list.find(item => item.id === threadId);
  const [run, setRun] = useState(null);
  const [webSearch, setWebSearch] = useState(false);
  const [cadDisplay, setCadDisplay] = useState(defaultCadDisplay);
  const [history] = useState(() => restored ? threadHistory(threadId) : []);
  const { active, setActive, generatedCad, generatedName, setGeneratedCad, setGeneratedName,
    activeDwg, local, setLocal, rememberDwg, importDwg } = useCadDocument({ threadId });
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

  function openPreview(sample, localPath, drawingId = null) {
    if (sample) {
      setActive(sample);
      setLocal(null);
      setGeneratedCad(drawingId);
      setGeneratedName(null);
      rememberDwg(drawingId ? { kind: "artifact", id: drawingId } : null);
      return;
    }
    const entry = files.find(file => file.path === localPath);
    if (entry) {
      setLocal(entry);
      setGeneratedCad(null);
      setGeneratedName(null);
      rememberDwg(/\.dwg$/i.test(entry.path) ? { kind: "workspace", path: entry.path, root: folder } : null);
    }
    else setNote("当前工作区找不到该文件。请选择原工作区，再刷新文件列表。");
  }

  // 拖动分隔条调整栏宽；AI 助手在右侧，位移方向取反。
  function startResize(key, event) {
    event.preventDefault();
    const startX = event.clientX;
    const startWidth = key === "nav" ? layout.navWidth : key === "files" ? layout.filesWidth : layout.agentWidth;
    const invert = key === "agent";
    const move = next => layout.resize(key, startWidth + (invert ? -(next.clientX - startX) : next.clientX - startX));
    const finish = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", finish);
      document.body.style.removeProperty("cursor");
      document.body.style.removeProperty("user-select");
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", finish);
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";
  }

  // 键盘调整：方向键移动分隔条，Shift 加大步长；语义与拖拽一致。
  function nudge(key, event) {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    const current = key === "nav" ? layout.navWidth : key === "files" ? layout.filesWidth : layout.agentWidth;
    const step = event.shiftKey ? 40 : 10;
    const delta = (event.key === "ArrowRight" ? step : -step) * (key === "agent" ? -1 : 1);
    layout.resize(key, current + delta);
  }


  return <AssistantRuntimeProvider runtime={runtime}>
    <LiveActivity.Provider value={{ run, setRun }}>
    <OpenPreview.Provider value={openPreview}>
      <RememberHistory id={threadId} enabled={restored} onTitle={onTitle} />
      <main className={`cad-workspace${layout.stacked ? " cad-workspace--stacked" : ""}`}
        style={layout.stacked ? undefined : { gridTemplateColumns: layout.columns }}>
        {layout.nav && <div className="panel-slot">
          <ProjectSidebar {...{ state, switchThread, newThread, edit, remove, restored }} />
          <span className="panel-resizer" role="separator" aria-orientation="vertical" tabIndex={0} aria-label="调整项目导航宽度"
            aria-valuenow={layout.navWidth} aria-valuemin={layout.limits.nav.min} aria-valuemax={layout.limits.nav.max}
            onPointerDown={event => startResize("nav", event)} onKeyDown={event => nudge("nav", event)} />
        </div>}
        {layout.files && <div className="panel-slot">
          <FilePanel
            folder={folder} defaultFolder={defaultFolder} hasWorkspace={Boolean(binding)}
            files={files} limited={limited} picked={picked} setPicked={setPicked} note={note} folderBusy={folderBusy}
            open={entry => {
              setLocal(entry); setGeneratedCad(null); setGeneratedName(null);
              rememberDwg(/\.dwg$/i.test(entry.path) ? { kind: "workspace", path: entry.path, root: folder } : null);
            }}
            onReference={path => addReference(fileReference(path))}
            resetLabel={currentThread.binding ? "清除对话目录" : undefined}
            choose={() => loadFolder("choose")} reset={() => loadFolder("reset")} refresh={() => loadFolder()} />
          <span className="panel-resizer" role="separator" aria-orientation="vertical" tabIndex={0} aria-label="调整工程文件宽度"
            aria-valuenow={layout.filesWidth} aria-valuemin={layout.limits.files.min} aria-valuemax={layout.limits.files.max}
            onPointerDown={event => startResize("files", event)} onKeyDown={event => nudge("files", event)} />
        </div>}
        <Preview active={active} setActive={openPreview} local={local} generatedCad={generatedCad} generatedName={generatedName} onReference={addReference} onImport={importDwg}
          analysis={cadAnalysis} analysisBusy={analysisBusy} analysisError={analysisError} analyzeCurrentDwg={analyzeCurrentDwg} threadId={threadId}
          cadDisplay={cadDisplay} setCadDisplay={setCadDisplay} />
        {layout.agent && <div className="panel-slot">
          <span className="panel-resizer panel-resizer--left" role="separator" aria-orientation="vertical" tabIndex={0} aria-label="调整 AI 助手宽度"
            aria-valuenow={layout.agentWidth} aria-valuemin={layout.limits.agent.min} aria-valuemax={layout.limits.agent.max}
            onPointerDown={event => startResize("agent", event)} onKeyDown={event => nudge("agent", event)} />
          <Chat threadId={threadId} selection={selection} setSelection={setSelection} settings={settings}
            references={references} attachments={attachments}
            attachmentBusy={attachmentBusy} attachmentError={attachmentError} onAttach={attachFiles} removeReference={removeReference}
            onDelivered={loadFolder} webSearch={webSearch} setWebSearch={setWebSearch}
            folderBusy={folderBusy} project={project}
            openSettings={() => edit({ thread: currentThread })} />
        </div>}
      </main>
    </OpenPreview.Provider>
    </LiveActivity.Provider>
  </AssistantRuntimeProvider>;
}
