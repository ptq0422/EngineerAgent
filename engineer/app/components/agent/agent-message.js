"use client";

import { MessagePrimitive, useAuiState } from "@assistant-ui/react";
import { fileReference, ReferenceChip } from "../reference-chip";
import Icon from "../ui-icon";
import { DocumentRecommendation, WebReferences } from "../web-reference";
import OpenOutput from "../../lib/open-output";
import { useLiveActivity, useOpenPreview, useThreadTasks } from "../../lib/chat-context";
import ToolCallList from "../tool-call-card";
import TaskTimeline, { openTaskReview } from "../task-timeline";
import ArtifactCard from "../artifact-card";
import CadClarification from "./cad-clarification";

const unitNames = { mm: "毫米", cm: "厘米", m: "米", in: "英寸", ft: "英尺" };

// 助手消息：工具调用、正文、任务进度、工程产物、来源与校验信息按阅读顺序排列。
export default function AgentMessage() {
  const open = useOpenPreview();
  const live = useLiveActivity();
  const { tasks, parameters } = useThreadTasks();
  const { id, metadata } = useAuiState(state => state.message);
  const activeReply = useAuiState(state => Boolean(live?.run) && state.thread.isRunning &&
    state.thread.messages.at(-1)?.id === id && state.thread.messages.at(-2)?.id === live?.run?.userMessageId);

  const { cadId, cadVerification, sources, drawingUnit, savedPath, saveError, outputReceipt,
    savedOutputs, cadClarification, activity, webRecommendation, webSources, webWarning,
    threadId, engineeringTaskId } = metadata?.custom ?? {};

  // 任务优先按 id 关联；历史消息没有 id 时退回用产物 id 匹配。
  const task = engineeringTaskId
    ? tasks.find(item => item.id === engineeringTaskId)
    : cadId ? tasks.find(item => item.result?.cadId === cadId) : undefined;

  const replyActivity = activity ?? (activeReply ? live.run : null);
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

  return <MessagePrimitive.Root className="message assistant agent-message">
    <header className="agent-message-head">
      <span className="agent-avatar" aria-hidden="true"><Icon name="spark" /></span>
      <strong>工程助手</strong>
    </header>

    {replyActivity && <ToolCallList run={replyActivity} model={replyActivity.model} setRun={live.setRun} />}

    {cadClarification
      ? <CadClarification id={id} clarification={cadClarification} />
      : <div className="agent-text"><MessagePrimitive.Parts /></div>}

    {drawingId && <ArtifactCard name={artifactName} kind="dwg" meta={artifactMeta}
      status={oldArtifact ? `旧参数版本 ${artifactVersion}` : undefined}
      onAcceptance={taskArtifact ? () => openTaskReview(task, threadId, "acceptance") : undefined}
      onOpen={() => open("cad", null, drawingId, artifactName)} downloadHref={`/api/cad/${encodeURIComponent(drawingId)}`} />}
    {task && <TaskTimeline task={task} threadId={threadId} afterArtifact={Boolean(drawingId)} />}

    <WebReferences sources={webSources} />
    {webRecommendation && <DocumentRecommendation reference={webRecommendation} threadId={threadId} />}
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
