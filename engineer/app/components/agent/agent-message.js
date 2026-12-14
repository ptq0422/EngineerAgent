"use client";

import { MessagePrimitive, useAuiState } from "@assistant-ui/react";
import { fileReference, ReferenceChip } from "../reference-chip";
import Icon from "../ui-icon";
import { WebReferences } from "../web-reference";
import OpenOutput from "../../lib/open-output";
import { useLiveActivity, useOpenPreview, useThreadTasks } from "../../lib/chat-context";
import ToolCallList from "../tool-call-card";
import TaskTimeline, { openTaskReview } from "../task-timeline";
import ArtifactCard from "../artifact-card";
import { FilePreviewDialog } from "../file-preview";
import WorkflowConfirmation from "./workflow-confirmation";
import { markdownParts } from "./markdown-text";
import { MessageTime } from "../engineering-time";

const unitNames = { mm: "毫米", cm: "厘米", m: "米", in: "英寸", ft: "英尺" };

// 助手消息：工具调用、正文、任务进度、工程产物、来源与校验信息按阅读顺序排列。
export default function AgentMessage() {
  const open = useOpenPreview();
  const live = useLiveActivity();
  const { tasks, parameters } = useThreadTasks();
  const { id, metadata, createdAt, content } = useAuiState(state => state.message);
  const activeReply = useAuiState(state => Boolean(live?.run) && state.thread.isRunning &&
    state.thread.messages.at(-1)?.id === id && state.thread.messages.at(-2)?.id === live?.run?.userMessageId);

  const { cadId, cadVerification, sources, drawingUnit, savedPath, saveError, outputReceipt,
    savedOutputs, workflowClarification, cadClarification, activity, webSources, webWarning,
    threadId, engineeringTaskIds, engineeringTaskId, progressNoteId, failureNoteId, failureTaskId, failureAttempt,
    failurePartialModel, failurePartialFilename } = metadata?.custom ?? {};
  const automatic = Boolean(progressNoteId || failureNoteId);
  const automaticFinished = Boolean(progressNoteId?.endsWith(":complete"));
  const failedTask = failureTaskId && tasks.find(item => item.id === failureTaskId && item.attempt === failureAttempt &&
    ["failed", "interrupted", "superseded"].includes(item.status));
  const savedVerification = failedTask?.verificationFailure?.savedModel;
  const verificationName = savedVerification?.path.split(/[\\/]/).at(-1);
  const verificationUrl = savedVerification && "/api/tasks?" + new URLSearchParams({
    thread: failedTask.thread, file: failedTask.id, verification: "1",
  });

  // 任务优先按 id 关联；历史消息没有 id 时退回用产物 id 匹配。
  const ids = engineeringTaskIds?.length ? engineeringTaskIds : engineeringTaskId ? [engineeringTaskId] : [];
  const messageTasks = ids.length ? ids.map(taskId => tasks.find(item => item.id === taskId)).filter(Boolean)
    : cadId ? tasks.filter(item => item.result?.cadId === cadId) : [];
  const allTasksCompleted = messageTasks.length > 0 && (!ids.length || messageTasks.length === ids.length) &&
    messageTasks.every(item => item.status === "completed");
  const staleConfirmation = allTasksCompleted && content.length === 1 && content[0].type === "text" && [
    "已生成工程任务单，请核对参数、目标和影响范围后点击确认执行。",
    "已准备 WPS 文档任务单。核对后点击确认执行，完成后可在对话中下载 DOCX。",
    `已准备 ${messageTasks.length} 项工程任务，按指定顺序确认执行。`,
    `已准备 ${messageTasks.length} 项工程任务，可分别确认并并行执行。`,
  ].includes(content[0].text.trim());
  const task = messageTasks.find(item => item.kind === "create" || item.kind === "modify");
  const documents = messageTasks.filter(item => item.kind === "wps" && item.status === "completed");
  const drawingId = task?.kind !== "wps" && task?.status === "completed" ? task.result?.cadId || cadId : cadId;
  const artifactName = task?.result?.filename
    || ((task?.result?.savedPath || savedPath) ? fileReference(task?.result?.savedPath || savedPath).label : "DWG 图纸");
  const artifactMeta = cadVerification
    ? [cadVerification.unit, `${cadVerification.entities} 个实体`].filter(Boolean).join(" · ")
    : task?.plan?.unit;
  const taskArtifact = task?.kind !== "wps" && task?.status === "completed" &&
    (!task.result?.cadId || task.result.cadId === drawingId);
  const artifactVersion = taskArtifact ? task.result?.parameterVersion ?? task.parameterVersion : undefined;
  const oldArtifact = artifactVersion != null && parameters?.version != null && artifactVersion !== parameters.version;

  if (!activeReply && !content?.length && !messageTasks.length && !drawingId && !workflowClarification && !cadClarification) {
    return null;
  }
  return <MessagePrimitive.Root className={`message assistant agent-message${automatic ? " automation-message" : ""}`}>
    {!automatic ? <header className="agent-message-head">
      <span className="agent-avatar" aria-hidden="true"><Icon name="spark" /></span>
      <strong>工程助手</strong>
      <MessageTime value={createdAt} />
    </header> : automaticFinished && <div className="automation-completed"><MessageTime value={createdAt} /></div>}

    {activity && !activeReply && <ToolCallList run={activity} model={activity.model} />}

    {workflowClarification || cadClarification
      ? <WorkflowConfirmation id={id} confirmation={workflowClarification} legacy={cadClarification} />
      : !staleConfirmation && <div className="agent-text"><MessagePrimitive.Parts components={markdownParts} /></div>}

    {failedTask && failurePartialModel && <ArtifactCard kind="sldprt" name={failurePartialFilename || "部分模型.sldprt"}
      meta="已校验的部分成果"
      downloadHref={"/api/tasks?" + new URLSearchParams({ thread: failedTask.thread, file: failedTask.id, partial: "1" })} />}
    {verificationUrl && <ArtifactCard kind={/\.sldasm$/i.test(verificationName) ? "sldasm" : "sldprt"}
      name={verificationName} meta="验收失败时保存的模型" downloadHref={verificationUrl}>
      <FilePreviewDialog name={verificationName} url={verificationUrl + "&preview=1"} />
    </ArtifactCard>}

    {drawingId && <ArtifactCard name={artifactName} kind="dwg" meta={artifactMeta} cadId={drawingId}
      status={oldArtifact ? `旧参数版本 ${artifactVersion}` : undefined}
      onAcceptance={taskArtifact ? () => openTaskReview(task, threadId, "acceptance") : undefined}
      onOpen={() => open("cad", null, drawingId, artifactName)} downloadHref={`/api/cad/${encodeURIComponent(drawingId)}`} />}
    {messageTasks.filter(item => item.kind === "solidworks" && item.status === "completed").map(part => {
      const name = part.result?.filename || part.plan.outputTitle + ".sldprt";
      const url = "/api/tasks?" + new URLSearchParams({ thread: threadId || part.thread, file: part.id });
      return <ArtifactCard key={part.id} kind="sldprt" name={name} downloadHref={url}>
        <div className="message-output-actions">
          <FilePreviewDialog name={name} url={url + "&preview=1"} />
          <OpenOutput receipt={part.result?.outputReceipt} />
        </div>
      </ArtifactCard>;
    })}
    {documents.map(document => {
      const url = "/api/tasks?" + new URLSearchParams({ thread: threadId || document.thread, file: document.id });
      return <ArtifactCard key={document.id} kind="docx" name={document.result?.filename || document.plan.outputTitle || "WPS 文档"}
        meta="WPS 文档" downloadHref={url}>
        <div className="message-output-actions">
          <FilePreviewDialog name={document.result?.filename || document.plan.outputTitle || "WPS 文档"} url={url + "&preview=1"} />
          <OpenOutput receipt={document.result?.outputReceipt} />
        </div>
      </ArtifactCard>;
    })}
    {messageTasks.filter(item => item.kind === "solidworks_mcp" && item.status === "completed").map(task => {
      const result = task.result;
      const name = result?.filename || "SolidWorks 执行报告.json";
      const kind = name.split(".").at(-1)?.toLowerCase();
      const url = "/api/tasks?" + new URLSearchParams({ thread: threadId || task.thread, file: task.id });
      return <ArtifactCard key={task.id} kind={kind} name={name} downloadHref={url}
        meta={(result?.stepCount || 0) + " 个 SolidWorks MCP 步骤已完成"}>
        <div className="message-output-actions">
          {/\.(sldprt|sldasm|slddrw|step|stp|pdf)$/i.test(name) && <FilePreviewDialog name={name} url={url + "&preview=1"} />}
          <OpenOutput receipt={result?.outputReceipt} />
        </div>
      </ArtifactCard>;
    })}
    {messageTasks.map(item => <TaskTimeline key={item.id} task={item} threadId={threadId} afterArtifact={item.id === task?.id && Boolean(drawingId)} />)}

    <WebReferences sources={webSources} />
    {webWarning && <p role="status" className="agent-note">{webWarning}</p>}
    {drawingUnit && <small className="agent-note">默认图纸单位：{unitNames[drawingUnit] || drawingUnit}</small>}

    {sources?.length > 0 && <div className="reference-list" aria-label="规范来源">
      {sources.map(({ kind, name, section }) => <ReferenceChip key={`${kind}/${name}/${section}`}
        reference={{ ...fileReference(name), label: `${name} · ${section}`, path: `${name} · ${section}` }}
        href={`/api/engineering?${new URLSearchParams({ kind, name })}`} />)}
    </div>}

    {outputReceipt && <div className="message-output-actions"><OpenOutput receipt={outputReceipt} /></div>}
    {saveError && <p role="status" className="agent-note">{saveError}</p>}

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
  </MessagePrimitive.Root>;
}
