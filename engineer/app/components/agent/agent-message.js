"use client";

import { Fragment, useState } from "react";
import { MessagePrimitive, useAuiState } from "@assistant-ui/react";
import { messageBatches, drawingOwner } from "../../lib/task-progress.mjs";
import { fileReference, ReferenceChip } from "../reference-chip";
import Icon from "../ui-icon";
import IconButton from "../ui/icon-button";
import { WebReferences } from "../web-reference";
import OpenOutput from "../../lib/open-output";
import { useLiveActivity, useOpenPreview, useThreadTasks } from "../../lib/chat-context";
import ToolCallList from "../tool-call-card";
import TaskTimeline, { openTaskReview } from "../task-timeline";
import ArtifactCard from "../artifact-card";
import SolidWorksResult from "../solidworks-result";
import { hasTaskAcceptance } from "../task-acceptance";
import { WorkbenchPreviewButton } from "../file-preview";
import WorkflowConfirmation from "./workflow-confirmation";
import { markdownParts } from "./markdown-text";
import CopyButton from "./copy-button";

const unitNames = { mm: "毫米", cm: "厘米", m: "米", in: "英寸", ft: "英尺" };

// 阶段进度与失败说明的第一行纯文本，作为默认收起时的单行摘要。
function noteSummary(text) {
  const line = String(text).split("\n").map(item => item.trim())
    .find(item => item && !/^```/.test(item) && !/^#/.test(item));
  return (line || "").replace(/[*`]/g, "");
}

function DrawingOutput({ task, threadId, drawingId, savedPath, verification, currentVersion }) {
  const open = useOpenPreview();
  const path = task?.result?.savedPath || savedPath;
  const name = task?.result?.filename || (path ? fileReference(path).label : "DWG 图纸");
  const meta = verification
    ? [verification.unit, verification.entities != null && `${verification.entities} 个实体`].filter(Boolean).join(" · ")
    : task?.plan?.unit;
  const version = task?.result?.parameterVersion ?? task?.parameterVersion;
  const outdated = version != null && currentVersion != null && version !== currentVersion;
  return <ArtifactCard name={name} kind="dwg" meta={meta} cadId={drawingId}
    status={outdated ? `旧参数版本 ${version}` : undefined}
    onAcceptance={task ? () => openTaskReview(task, threadId, "acceptance") : undefined}
    onOpen={() => open("cad", null, drawingId, name)} downloadHref={`/api/cad/${encodeURIComponent(drawingId)}`} />;
}

function FileOutput({ task, threadId }) {
  const { kind, plan, result } = task;
  if (kind.startsWith("solidworks")) return <SolidWorksResult task={task} threadId={threadId}
    onAcceptance={hasTaskAcceptance(task) ? () => openTaskReview(task, threadId, "acceptance") : undefined} />;
  const name = result?.filename || plan?.outputTitle || "WPS 文档";
  const url = "/api/tasks?" + new URLSearchParams({ thread: threadId || task.thread, file: task.id });
  return <ArtifactCard kind="docx" name={name} downloadHref={url} meta="WPS 文档">
    <WorkbenchPreviewButton name={name} path={result?.savedPath} url={url + "&preview=1"} />
    <OpenOutput receipt={result?.outputReceipt} />
  </ArtifactCard>;
}

function BatchCard({ batches, threadId }) {
  // Follow new batches until the reader explicitly goes back.
  const [selected, setSelected] = useState(null);
  const index = batches.findIndex(item => item.plan.deliveryProgress.current === selected);
  const position = index < 0 ? batches.length - 1 : index;
  const task = batches[position];
  const { current, titles } = task.plan.deliveryProgress;
  const title = titles[current - 1] || task.plan.outputTitle;
  const complete = task.status === "completed";
  function move(delta) {
    const next = position + delta;
    if (next < 0 || next >= batches.length) return;
    setSelected(next === batches.length - 1 ? null : batches[next].plan.deliveryProgress.current);
  }
  return <section className="batch-card" aria-label="分批建模">
    <div className="batch-navigation" role="group" aria-label="切换建模批次"
      onKeyDown={event => {
        if (!["ArrowLeft", "ArrowRight"].includes(event.key)) return;
        event.preventDefault();
        move(event.key === "ArrowLeft" ? -1 : 1);
      }}>
      <strong title={title}>{title}</strong>
      <IconButton icon="chevron" label="上一批" size="sm" disabled={!position} onClick={() => move(-1)} />
      <span aria-live="polite" aria-atomic="true">第 {current} / {titles.length} 批</span>
      <IconButton icon="chevron" label="下一批" size="sm" disabled={position === batches.length - 1} onClick={() => move(1)} />
    </div>
    <Fragment key={task.id}>
      {complete && <FileOutput task={task} threadId={threadId} />}
      <TaskTimeline task={task} threadId={threadId} afterArtifact={complete} />
    </Fragment>
  </section>;
}

// 助手消息：工具调用、正文、任务进度、工程产物、来源与校验信息按阅读顺序排列。
export default function AgentMessage() {
  const live = useLiveActivity();
  const { tasks, parameters } = useThreadTasks();
  const { id, metadata, content } = useAuiState(state => state.message);
  const activeReply = useAuiState(state => Boolean(live?.run) && state.thread.isRunning &&
    state.thread.messages.at(-1)?.id === id && state.thread.messages.at(-2)?.id === live?.run?.userMessageId);

  const { cadId, cadVerification, sources, drawingUnit, savedPath, saveError, outputReceipt,
    savedOutputs, workflowClarification, cadClarification, activity, webSources, webWarning,
    threadId, engineeringTaskIds, engineeringTaskId, progressNoteId, failureNoteId, failureTaskId, failureAttempt,
    failurePartialModel, failurePartialFilename } = metadata?.custom ?? {};
  const automatic = Boolean(progressNoteId || failureNoteId);
  const failedTask = failureTaskId && tasks.find(item => item.id === failureTaskId && item.attempt === failureAttempt &&
    ["failed", "interrupted", "superseded"].includes(item.status));
  const savedVerification = failedTask?.verificationFailure?.savedModel;
  const verificationName = savedVerification?.path.split(/[\\/]/).at(-1);
  const verificationUrl = savedVerification && "/api/tasks?" + new URLSearchParams({
    thread: failedTask.thread, file: failedTask.id, verification: "1",
  });

  // 任务优先按 id 关联；历史消息没有 id 时退回用产物 id 匹配。
  const ids = engineeringTaskIds?.length ? engineeringTaskIds : engineeringTaskId ? [engineeringTaskId] : [];
  const byId = new Map(tasks.map(task => [task.id, task]));
  const batchesByTask = new Map();
  for (const taskId of ids) {
    const batches = messageBatches(taskId, byId);
    const latest = batches.at(-1);
    if (latest && batches.length > (batchesByTask.get(latest)?.length ?? 0)) batchesByTask.set(latest, batches);
  }
  const messageTasks = ids.length ? [...batchesByTask.keys()]
    : cadId ? tasks.filter(item => item.result?.cadId === cadId) : [];
  const allTasksCompleted = messageTasks.length > 0 && (!ids.length || messageTasks.length === ids.length) &&
    messageTasks.every(item => item.status === "completed");
  const staleConfirmation = allTasksCompleted && content.length === 1 && content[0].type === "text" && [
    "已生成工程任务单，请核对参数、目标和影响范围后点击确认执行。",
    "已准备 WPS 文档任务单。核对后点击确认执行，完成后可在对话中下载 DOCX。",
    `已准备 ${messageTasks.length} 项工程任务，按指定顺序确认执行。`,
    `已准备 ${messageTasks.length} 项工程任务，可分别确认并并行执行。`,
  ].includes(content[0].text.trim());
  const owner = drawingOwner(messageTasks, cadId);
  // 后台自动消息（阶段进度、失败说明）多行时收成一行，点开才展开全文；不提供复制。
  const noteText = automatic && content?.length === 1 && content[0].type === "text" ? content[0].text : "";
  const collapsedNote = noteText.includes("\n") ? noteSummary(noteText) : "";
  const canCopy = !automatic && !activeReply && !workflowClarification && !cadClarification && !staleConfirmation &&
    content?.some(part => part.type === "text" && part.text.trim());

  if (!activeReply && !content?.length && !messageTasks.length && !cadId && !workflowClarification && !cadClarification) {
    return null;
  }
  return <MessagePrimitive.Root className={`message assistant agent-message${automatic ? " automation-message" : ""}`}>
    {activity && !activeReply && <ToolCallList run={activity} model={activity.model} />}

    {workflowClarification || cadClarification
      ? <WorkflowConfirmation id={id} confirmation={workflowClarification} legacy={cadClarification} />
      : !staleConfirmation && (collapsedNote
        ? <details className="automation-note">
          <summary><Icon name="chevron" /><span title={collapsedNote}>{collapsedNote}</span></summary>
          <div className="agent-text"><MessagePrimitive.Parts components={markdownParts} /></div>
        </details>
        : <div className="agent-text"><MessagePrimitive.Parts components={markdownParts} /></div>)}

    {failedTask && failurePartialModel && <ArtifactCard kind="sldprt" name={failurePartialFilename || "部分模型.sldprt"}
      meta="已校验的部分成果"
      downloadHref={"/api/tasks?" + new URLSearchParams({ thread: failedTask.thread, file: failedTask.id, partial: "1" })} />}
    {verificationUrl && <ArtifactCard kind={/\.sldasm$/i.test(verificationName) ? "sldasm" : "sldprt"}
      name={verificationName} meta="验收失败时保存的模型" downloadHref={verificationUrl}>
      <WorkbenchPreviewButton name={verificationName} path={savedVerification.path} url={verificationUrl + "&preview=1"} />
    </ArtifactCard>}

    {cadId && !owner && <DrawingOutput drawingId={cadId} savedPath={savedPath} verification={cadVerification} />}
    {messageTasks.map(task => {
      const batches = batchesByTask.get(task);
      if (task.plan?.deliveryId && task.plan.deliveryProgress?.titles?.length > 1 && batches?.length) {
        return <BatchCard key={task.plan.deliveryId} batches={batches} threadId={threadId} />;
      }
      const complete = task.status === "completed";
      const drawingId = complete && ["create", "modify"].includes(task.kind) &&
        (task.result?.cadId || (owner === task && cadId));
      const file = complete && ["solidworks", "wps", "solidworks_mcp"].includes(task.kind);
      return <Fragment key={task.id}>
        {drawingId && <DrawingOutput task={task} threadId={threadId} drawingId={drawingId}
          currentVersion={parameters?.version} savedPath={owner === task ? savedPath : undefined}
          verification={owner === task ? cadVerification : undefined} />}
        {file && <FileOutput task={task} threadId={threadId} />}
        <TaskTimeline task={task} threadId={threadId} afterArtifact={Boolean(drawingId || file)} />
      </Fragment>;
    })}

    <WebReferences sources={webSources} />
    {webWarning && <p role="status" className="agent-note">{webWarning}</p>}
    {drawingUnit && !messageTasks.some(task => task.kind === "create" && task.plan?.unit) && <small className="agent-note">默认图纸单位：{unitNames[drawingUnit] || drawingUnit}</small>}

    {sources?.length > 0 && <div className="reference-list" aria-label="资料库来源">
      {sources.map(({ kind, name, section }) => <ReferenceChip key={`${kind}/${name}/${section}`}
        reference={{ ...fileReference(name), label: [({ standards: "规范库", design: "设计知识库" })[kind], name, section].filter(Boolean).join(" · "), path: `${name} · ${section}` }}
        href={`/api/engineering?${new URLSearchParams({ kind, name })}`} />)}
    </div>}

    {outputReceipt && <div className="message-output-actions"><OpenOutput receipt={outputReceipt} /></div>}
    {saveError && <p role="status" className="agent-note">{saveError}</p>}

    {(savedPath || savedOutputs?.length || cadVerification) && <details className="message-details">
      <summary><Icon name="chevron" />成果详情</summary>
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
    {canCopy && <div className="message-actions">
      <CopyButton label="复制回复" getText={() => content.filter(part => part.type === "text").map(part => part.text).join("\n")} />
    </div>}
  </MessagePrimitive.Root>;
}
