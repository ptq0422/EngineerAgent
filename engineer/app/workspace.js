"use client";

import { createContext, useContext, useEffect, useMemo, useRef, useState } from "react";
import { AssistantRuntimeProvider, ComposerPrimitive, MessagePrimitive, ThreadPrimitive,
  useAui, useAuiState, useLocalRuntime } from "@assistant-ui/react";
import dynamic from "next/dynamic";
import { hasSample, samples } from "./samples";
import EngineeringPanel from "./engineering-panel";
import { streamLines } from "./stream-lines";
import ChatActivity, { fetchChatActivity } from "./chat-activity";
import ConnectionSettings from "./connection-settings";
import DwgPreview from "./dwg-preview";
import EntityInspector from "./entity-inspector";
import { fileReference, ReferenceChip, referenceKey } from "./reference-chip";
import Icon from "./ui-icon";
import { DocumentRecommendation, WebReferences, recommendationPreference } from "./web-reference";
import OpenOutput from "./open-output";
import { WorkspaceBrowser, LocalFileContent } from "./workspace-browser";
import { conversationScope, conversationsKey, readContext, workspaceEntries, workspaceRequest } from "./local-workspace";
import { inputLimit, isTextFile, usableContext } from "./workspace-files";
import { ProjectSidebar, ScopeEditor } from "./project-sidebar";

const ModelPreview = dynamic(() => import("./model-preview"), { ssr: false });
const OpenPreview = createContext(null);
const LiveActivity = createContext(null);
const selectionKey = "engineering-chat:last-connection";

function modelChoices(settings) {
  return [
    ...(settings.presets ?? []).map(name => ({ value: `model:preset/${name}`, name })),
    ...(settings.defaultModel ? [{ value: "model:default", name: settings.defaultModel.name }] : []),
    ...settings.models.filter(model => model.keySet).map(model => ({ value: `model:${model.id}`, name: model.name })),
  ];
}

function defaultSelection(settings) {
  const choices = modelChoices(settings);
  return (choices.find(item => item.value === `model:preset/${settings.preferredPreset}`) ?? choices[0])?.value || "";
}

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
  return <ThreadPrimitive.Root className="chat">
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

function Preview({ active, setActive, local, generatedCad, generatedName, browserProps, onReference, onImport,
  analysis, analysisBusy, analysisError, analyzeCurrentDwg, threadId }) {
  const [entityResult, setEntityResult] = useState(null);
  const [selectedEntity, setSelectedEntity] = useState(null);
  const inspector = { selected: selectedEntity, onSelect: setSelectedEntity, onResult: setEntityResult };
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
  useEffect(() => { setSelectedEntity(null); }, [local?.path, generatedCad, cadFile]);
  return <section className={`preview ${inspectorOpen ? "preview-inspector-open" : ""}`} aria-label="成果预览">
    <div className="panel-header">
      <h2 className="icon-label"><Icon name="eye" />预览</h2>
    </div>
    <div className="preview-layout">
      <WorkspaceBrowser {...browserProps} busy={busy} />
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
        {importing && <p className="preview-message" role="status">正在导入图纸，使其可用于当前对话…</p>}
        {sourceError && <p className="preview-message" role="alert">{sourceError} 当前文件仍可预览，但暂不能用于修改。</p>}
        {analysisError && <p className="preview-message" role="alert">{analysisError}</p>}
        {analysis && <section className="cad-analysis-summary" aria-label="图纸分析摘要">
          <strong>只读分析</strong>
          <span>{analysis.sourceName} · {analysis.unit} · {analysis.layerCount} 个图层 · {analysis.entityCount} 个实体{analysis.truncated ? `（共 ${analysis.matchedCount} 个，报告已截断）` : ""}{analysis.reused ? " · 已复用既有报告" : ""}</span>
          <a href={`/api/cad-analysis/${encodeURIComponent(analysis.reportId)}?thread=${encodeURIComponent(threadId)}`}>下载 Excel 报告</a>
        </section>}
        <div className="viewer">
          {local ? <LocalFileContent key={local.path} entry={local} ModelPreview={ModelPreview} inspector={inspector} /> :
            cad ? (generatedCad && !generated ? <p role="status">{previewError || "正在加载生成的 DWG…"}</p> :
              <DwgPreview file={generatedCad ? generated : cadFile} inspector={inspector} />) : <div className="preview-empty"><Icon name="drawing" /><p>打开文件查看预览</p></div>}
        </div>
      </div>
      <EntityInspector key={sourceKey || "empty"} result={entityResult} selected={selectedEntity} onSelect={setSelectedEntity}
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

function Conversation({ threadId, restored, selection, state, switchThread, newThread, remove, edit, onTitle,
  project, binding, changeBinding, ...chatProps }) {
  const currentThread = state.list.find(item => item.id === threadId);
  const activeDwgKey = `engineering-chat:active-dwg:${threadId}`;
  const [run, setRun] = useState(null);
  const [webSearch, setWebSearch] = useState(false);
  const [history] = useState(() => restored ? threadHistory(threadId) : []);
  const [active, setActive] = useState("cad");
  const [generatedCad, setGeneratedCad] = useState(null);
  const [generatedName, setGeneratedName] = useState(null);
  const [activeDwg, setActiveDwg] = useState(null);
  const [cadAnalysis, setCadAnalysis] = useState(null);
  const [analysisBusy, setAnalysisBusy] = useState(false);
  const [analysisError, setAnalysisError] = useState("");
  const analysisRequest = useRef(0);
  useEffect(() => {
    analysisRequest.current += 1;
    setCadAnalysis(null);
    setAnalysisError("");
    setAnalysisBusy(false);
  }, [activeDwg?.kind, activeDwg?.id, activeDwg?.path]);
  useEffect(() => {
    const opened = event => { if (event.detail.threadId === threadId) {
      setGeneratedCad(event.detail.cadId); setGeneratedName(event.detail.name); setLocal(null);
      rememberDwg({ kind: "artifact", id: event.detail.cadId }); setActive("cad");
    } };
    window.addEventListener("engineering-artifact-open", opened);
    return () => window.removeEventListener("engineering-artifact-open", opened);
  }, [threadId]);
  const [local, setLocal] = useState(null);
  const [folder, setFolder] = useState(null);
  const [defaultFolder, setDefaultFolder] = useState(null);
  const [files, setFiles] = useState([]);
  const [picked, setPicked] = useState([]);
  const [draftReferences, setDraftReferences] = useState([]);
  const [attachments, setAttachments] = useState([]);
  const [attachmentBusy, setAttachmentBusy] = useState(false);
  const [attachmentError, setAttachmentError] = useState("");
  const references = useMemo(() => [...picked.map(fileReference), ...draftReferences, ...attachments], [picked, draftReferences, attachments]);
  const addReference = ref => setDraftReferences(items =>
    items.some(item => referenceKey(item) === referenceKey(ref)) ? items : [...items, ref]);
  const removeReference = ref => {
    setDraftReferences(items => items.filter(item => referenceKey(item) !== referenceKey(ref)));
    setAttachments(items => items.filter(item => referenceKey(item) !== referenceKey(ref)));
    if (ref.kind !== "entity") setPicked(paths => paths.filter(path => path !== ref.path));
  };
  const [limited, setLimited] = useState(false);
  const [folderBusy, setFolderBusy] = useState(true);
  const [note, setNote] = useState("");

  function rememberDwg(source) {
    setActiveDwg(source);
    if (source) localStorage.setItem(activeDwgKey, JSON.stringify(source));
    else localStorage.removeItem(activeDwgKey);
  }

  useEffect(() => {
    const completed = event => {
      const detail = event.detail;
      if (detail.threadId !== threadId) return;
      const current = (activeDwg?.kind === "workspace" ? activeDwg.path : activeDwg?.id) ?? null;
      if (current !== detail.source) return;
      setLocal(null);
      setGeneratedCad(detail.cadId);
      setGeneratedName(detail.name || null);
      rememberDwg({ kind: "artifact", id: detail.cadId });
      setActive("cad");
    };
    window.addEventListener("engineering-artifact-completed", completed);
    return () => window.removeEventListener("engineering-artifact-completed", completed);
  }, [threadId, activeDwg]);

  useEffect(() => {
    try { setActiveDwg(JSON.parse(localStorage.getItem(activeDwgKey) || "null")); }
    catch { setActiveDwg(null); }
  }, [activeDwgKey]);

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

  useEffect(() => {
    if (!restored) return;
    let current = true;
    workspaceRequest(undefined, binding?.id, threadId).then(result => {
      if (current) {
        setFolder(result.outputFolder ?? null);
        setDefaultFolder(result.defaultOutputFolder ?? null);
        setFiles(workspaceEntries(result, binding?.id, threadId));
        setLimited(result.limited);
        setNote(result.error ?? "");
      }
    }).catch(error => { if (current) setNote(error.message); })
      .finally(() => { if (current) setFolderBusy(false); });
    return () => { current = false; };
  }, [restored, binding?.id]);

  async function loadFolder(action) {
    setFolderBusy(true);
    setNote("");
    try {
      if (action === "choose") {
        const selected = await workspaceRequest("choose-workspace", binding?.id);
        if (selected.binding) changeBinding(selected.binding);
        return;
      }
      if (action === "reset") {
        if (currentThread.binding) { changeBinding(undefined); return; }
        return;
      }
      const result = await workspaceRequest(undefined, binding?.id, threadId);
      const nextFiles = workspaceEntries(result, binding?.id, threadId);
      setFolder(result.outputFolder ?? null);
      setDefaultFolder(result.defaultOutputFolder ?? null);
      setFiles(nextFiles);
      setLimited(result.limited);
      setNote(result.error ?? "");
      if ((result.outputFolder ?? null) !== folder) {
        setPicked([]);
        setDraftReferences([]);
        setLocal(null);
      } else {
        setPicked(paths => paths.filter(path => nextFiles.some(file => file.path === path)));
        setLocal(entry => nextFiles.find(file => file.path === entry?.path) ?? null);
      }
    } catch (error) {
      setNote(error.message);
    } finally { setFolderBusy(false); }
  }

  async function analyzeCurrentDwg() {
    if (!activeDwg) return;
    const requestId = ++analysisRequest.current;
    setAnalysisBusy(true);
    setAnalysisError("");
    try {
      const response = await fetch("/api/cad-analysis", {
        method: "POST",
        signal: AbortSignal.timeout(195_000),
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          threadId,
          source: activeDwg.kind === "workspace" ? activeDwg.path : activeDwg.id,
          binding: binding?.id,
        }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || "图纸分析失败。");
      if (requestId === analysisRequest.current) setCadAnalysis(result.analysis);
    } catch (error) {
      if (requestId === analysisRequest.current) {
        setAnalysisError(error.name === "TimeoutError" ? "图纸分析超过程序保护时限（195 秒），这不是对话设置。请确认 AutoCAD 已打开目标 DWG 且处于空闲状态后重试。" : error.message || "图纸分析失败。");
      }
    } finally {
      if (requestId === analysisRequest.current) setAnalysisBusy(false);
    }
  }

  const adapter = useMemo(() => ({
    async *run({ messages, abortSignal }) {
      const id = crypto.randomUUID();
      const [mode, profileId] = selection.split(":");
      const model = modelChoices(chatProps.settings).find(item => item.value === selection)?.name;
      const userMessageId = messages.findLast(message => message.role === "user")?.id;
      let traceStarted = false;
      const inputReferences = references.map(({ content, ...reference }) => reference);
      setDraftReferences([]);
      setAttachments([]);
      const initial = { id, model, userMessageId, inputReferences, status: "running", events: [] };
      setRun(initial);

      async function finish(status) {
        const events = traceStarted && !abortSignal.aborted
          ? await fetchChatActivity(id, AbortSignal.any([abortSignal, AbortSignal.timeout(2000)])).catch(() => undefined)
          : undefined;
        return { ...initial, status, events: events ?? [] };
      }

      try {
        let context = [];
        if (mode !== "demo" && folder && picked.length) {
          try { context = await readContext(files.filter(file => picked.includes(file.path))); }
          catch (error) {
            const text = error.name === "Error" ? error.message : "无法读取所选文件，请刷新工作区列表。";
            yield { content: [{ type: "text", text }], metadata: { custom: { inputReferences, activity: await finish("failed") } } };
            return;
          }
        }
        const attachmentContext = attachments.filter(file => file.content).map(({ path, content }) => ({ path, content }));
        const contextBytes = [...context, ...attachmentContext].reduce((total, file) =>
          total + new TextEncoder().encode(file.content).byteLength, 0);
        if (contextBytes > inputLimit) {
          setAttachments(attachments);
          yield { content: [{ type: "text", text: "所选工作区资料和附件合计超过 48 KB，请减少文件后重试。" }],
            metadata: { custom: { inputReferences, activity: await finish("failed") } } };
          return;
        }
        context = usableContext([...context, ...attachmentContext]);
        if (mode !== "demo") {
          // Establish the local user cookie before the chat and its activity reads race.
          const session = await fetch("/api/chat", { cache: "no-store", signal: abortSignal });
          traceStarted = session.ok;
          setRun(current => current?.id === id ? { ...current, poll: traceStarted } : current);
        }
        const response = await fetch("/api/chat", {
          method: "POST", headers: { "Content-Type": "application/json", Accept: "application/x-ndjson" }, signal: abortSignal,
          body: JSON.stringify({ mode, profileId, activityId: id, messages: messages.map((message, index) => ({
            role: message.role,
            content: (() => {
              const text = message.content.filter(part => part.type === "text").map(part => part.text).join("\n");
              if (message.role !== "user") return text;
              const refs = message.id === userMessageId ? inputReferences : messages[index + 1]?.metadata?.custom?.inputReferences;
              return refs?.length ? `${text}\n\n引用（文件路径与图元句柄）：${JSON.stringify(refs)}` : text;
            })(),
            cadId: message.metadata?.custom?.cadId,
          })), ...((folder || context.length) && { workspace: { enabled: true, files: context } }),
          activeDwg: activeDwg?.kind === "workspace" ? activeDwg.path : activeDwg?.id,
          threadId, requestId: userMessageId, cadTemplate: currentThread.cadTemplate || null, workspaceId: binding?.id, projectDescription: project?.description,
          webSearch, recommendDocuments: localStorage.getItem(recommendationPreference) !== "off" }),
        });
        let data;
        if (response.headers.get("content-type")?.includes("application/x-ndjson")) {
          let partial = "";
          for await (const line of streamLines(response.body)) {
            const frame = JSON.parse(line);
            if (frame.delta) {
              partial += frame.delta;
              yield { content: [{ type: "text", text: partial }] };
            }
            if (frame.final) data = frame.final;
          }
          data ??= { error: "模型输出流提前结束。" };
        } else {
          data = await response.json();
        }
        const ok = response.ok && !data.error;
        if (ok && data.cadId) {
          setActive("cad");
          setLocal(null);
          setGeneratedCad(data.cadId);
           setGeneratedName(data.savedPath ? fileReference(data.savedPath).label : null);
           rememberDwg({ kind: "artifact", id: data.cadId });
        }
        if (ok && data.engineeringTask) window.dispatchEvent(new CustomEvent("engineering-task-updated", { detail: threadId }));
        const text = ok ? data.text : data.error;
        if (ok && folder && data.savedPath) {
          await loadFolder();
        }
        yield { content: [{ type: "text", text }],
          metadata: { custom: { inputReferences, activity: await finish(ok ? "done" : "failed"), fileId: ok ? data.fileId ?? null : null,
            cadId: ok ? data.cadId : undefined,
            cadVerification: ok ? data.cadVerification : undefined,
            cadClarification: ok ? data.cadClarification : undefined,
            savedPath: ok ? data.savedPath : undefined, saveError: ok ? data.saveError : undefined,
            outputReceipt: ok ? data.outputReceipt : undefined,
            workspaceReferences: ok ? data.workspaceReferences : undefined,
            sources: ok ? data.sources : undefined, drawingUnit: ok ? data.drawingUnit : undefined,
            webSources: ok ? data.webSources : undefined, webRecommendation: ok ? data.webRecommendation : undefined,
            webWarning: ok ? data.webWarning : undefined, threadId } } };
      } catch {
        if (abortSignal.aborted) return;
        yield { content: [{ type: "text", text: "请求失败，请检查本地服务后再试。" }],
          metadata: { custom: { inputReferences, activity: await finish("failed") } } };
      }
    },
  }), [selection, folder, picked, files, attachments, binding?.id, project?.description, local, generatedCad, activeDwg, currentThread.cadTemplate, chatProps.settings, references, webSearch, threadId]);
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

  async function importDwg(file) {
    setGeneratedCad(null);
    setGeneratedName(null);
    rememberDwg(null);
    const form = new FormData();
    form.set("file", file);
    const response = await fetch("/api/cad", { method: "POST", body: form });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "DWG 导入失败。");
    setLocal(null);
    setGeneratedCad(data.id);
    setGeneratedName(data.name);
    rememberDwg({ kind: "artifact", id: data.id });
    return data;
  }

  async function attachFiles(nextFiles) {
    setAttachmentBusy(true);
    setAttachmentError("");
    try {
      if (nextFiles.length > 6) throw new Error("一次最多添加 6 个附件。");
      const next = [];
      for (const file of nextFiles) {
        if (!file.size) throw new Error(`「${file.name}」为空文件，无法添加。`);
        if (/\.dwg$/i.test(file.name)) {
          if (file.size > 50_000_000) throw new Error(`「${file.name}」超过 50 MB DWG 上限。`);
          const imported = await importDwg(file);
          next.push({ kind: "drawing", cadId: imported.id, path: `上传/${file.name}`, label: file.name });
          continue;
        }
        const reference = { kind: "document", path: `上传/${file.name}`, label: file.name };
        if (isTextFile(file.name)) {
          if (file.size > 48_000) throw new Error(`「${file.name}」超过 48 KB 文本上下文上限。`);
          try { reference.content = new TextDecoder("utf-8", { fatal: true }).decode(await file.arrayBuffer()); }
          catch { throw new Error(`「${file.name}」不是有效的 UTF-8 文本。`); }
        } else if (/\.(?:pdf|docx|xlsx)$/i.test(file.name)) {
          if (file.size > 20_000_000) throw new Error(`「${file.name}」超过 20 MB 文档上限。`);
          const bytes = new Uint8Array(await file.arrayBuffer());
          let binary = "";
          for (let offset = 0; offset < bytes.length; offset += 0x8000) {
            binary += String.fromCharCode(...bytes.subarray(offset, offset + 0x8000));
          }
          const response = await fetch("/api/chat-attachments", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ name: file.name, contentBase64: btoa(binary) }),
          });
          const result = await response.json();
          if (!response.ok) throw new Error(result.error || `「${file.name}」解析失败。`);
          reference.content = result.content;
        } else {
          throw new Error(`「${file.name}」格式暂不支持。可添加 DWG、文本、PDF、DOCX 或 XLSX。`);
        }
        next.push(reference);
      }
      setAttachments(previous => [...previous, ...next].slice(-8));
    } catch (error) {
      setAttachmentError(error.message || "附件读取失败，请重试。");
    } finally {
      setAttachmentBusy(false);
    }
  }

  return <AssistantRuntimeProvider runtime={runtime}>
    <LiveActivity.Provider value={{ run, setRun }}>
    <OpenPreview.Provider value={openPreview}>
      <RememberHistory id={threadId} enabled={restored} onTitle={onTitle} />
      <main className="cad-workspace">
        <ProjectSidebar {...{ state, switchThread, newThread, edit, remove, restored }} />
        <Chat {...chatProps} threadId={threadId} selection={selection} references={references} attachments={attachments}
          attachmentBusy={attachmentBusy} attachmentError={attachmentError} onAttach={attachFiles} removeReference={removeReference}
          onDelivered={loadFolder} webSearch={webSearch} setWebSearch={setWebSearch}
          folderBusy={folderBusy} project={project}
          openSettings={() => edit({ thread: currentThread })} />
        <Preview active={active} setActive={openPreview} local={local} generatedCad={generatedCad} generatedName={generatedName} onReference={addReference} onImport={importDwg}
          analysis={cadAnalysis} analysisBusy={analysisBusy} analysisError={analysisError} analyzeCurrentDwg={analyzeCurrentDwg} threadId={threadId}
          browserProps={{
          folder, defaultFolder, hasWorkspace: Boolean(binding), files, limited, picked, setPicked, note, folderBusy,
          open: entry => {
            setLocal(entry); setGeneratedCad(null); setGeneratedName(null);
            rememberDwg(/\.dwg$/i.test(entry.path) ? { kind: "workspace", path: entry.path, root: folder } : null);
          },
          onReference: path => addReference(fileReference(path)),
          resetLabel: currentThread.binding ? "清除对话目录" : undefined,
          choose: () => loadFolder("choose"), reset: () => loadFolder("reset"), refresh: () => loadFolder(),
        }} />
      </main>
    </OpenPreview.Provider>
    </LiveActivity.Provider>
  </AssistantRuntimeProvider>;
}
