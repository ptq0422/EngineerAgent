"use client";

import { MessagePrimitive, ThreadPrimitive, useAui, useAuiState } from "@assistant-ui/react";
import { useEffect, useRef, useState } from "react";
import { ReferenceChip, referenceKey } from "../reference-chip";
import Icon from "../ui-icon";
import Button from "../ui/button";
import { useAttachmentBusy, useLiveActivity, useOpenPreview, useThreadTasks } from "../../lib/chat-context";
import AgentMessage from "./agent-message";
import { markdownParts } from "./markdown-text";
import { MessageTime } from "../engineering-time";
import { MotionHistory, SolidWorksRequirements } from "../engineering-panel";
import ToolCallList, { isPlanning } from "../tool-call-card";
import { referencesByMessage } from "../../lib/chat-history.mjs";

function UserMessage() {
  const open = useOpenPreview();
  const live = useLiveActivity();
  const id = useAuiState(state => state.message.id);
  const savedReferences = useAuiState(state => referencesByMessage(state.thread.messages).get(id));
  const inputReferences = savedReferences ?? (live?.run?.userMessageId === id ? live.run.inputReferences : undefined);
  return <MessagePrimitive.Root className="message user">
    {inputReferences?.length > 0 && <div className="reference-list">
      {inputReferences.map(reference => <ReferenceChip key={referenceKey(reference)} reference={reference}
        onOpen={reference.cadId ? () => open("cad", null, reference.cadId) : reference.path ? () => open(null, reference.path) : undefined} />)}
    </div>}
    <div className="user-text"><MessagePrimitive.Parts components={markdownParts} /></div>
  </MessagePrimitive.Root>;
}

function ConversationTime() {
  const latest = useAuiState(state => state.thread.messages.at(-1)?.createdAt);
  return <MessageTime value={latest} />;
}

function FailureConversationNotes() {
  const aui = useAui();
  const { conversationNotes } = useThreadTasks();
  const messages = useAuiState(state => state.thread.messages);
  const running = useAuiState(state => state.thread.isRunning);
  const appended = useRef(new Set());

  useEffect(() => {
    if (running || !conversationNotes?.length) return;
    const seen = new Set(messages.map(message => message.metadata?.custom?.progressNoteId ?? message.metadata?.custom?.failureNoteId));
    const historyCutoff = messages[0] ? new Date(messages[0].createdAt).getTime() : 0;
    const next = conversationNotes.find(note => note.status === "ready" && note.text &&
      !seen.has(note.id) && !appended.current.has(note.id) && new Date(note.createdAt).getTime() >= historyCutoff);
    if (!next) return;

    appended.current.add(next.id);
    aui.thread().append({
      role: "assistant",
      startRun: false,
      content: [{ type: "text", text: next.text }],
      createdAt: new Date(next.createdAt),
      metadata: { custom: next.kind === "progress" ? { progressNoteId: next.id } : { failureNoteId: next.id, failureTaskId: next.taskId, failureAttempt: next.attempt,
        failureModel: next.model, failurePartialModel: next.hasPartialModel, failurePartialFilename: next.partialFilename,
        engineeringTaskId: next.repairTaskId } },
    });
  }, [aui, conversationNotes, messages, running]);

  const pending = conversationNotes?.filter(note => note.status === "pending");
  return pending?.length
    ? <p className="agent-note" role="status">模型正在整理建模失败说明…</p>
    : null;
}

// 消息列表：独立滚动，空态给出可直接发送的起点。
export default function MessageList({ prompts, selection, folderBusy, onStartTutorial, attachments, onAttach }) {
  const aui = useAui();
  const attachmentBusy = useAttachmentBusy();
  const { tasks } = useThreadTasks();
  const messages = useAuiState(state => state.thread.messages);
  const [pendingPrompt, setPendingPrompt] = useState(null);

  async function sendPrompt({ text, sample }) {
    const message = { role: "user", content: [{ type: "text", text }] };
    if (!sample) return aui.thread().append(message);
    const [attachment] = await onAttach([], sample);
    if (attachment) setPendingPrompt({ message, attachment });
  }

  // 等待聊天适配器收到本轮附件后再发送。
  useEffect(() => {
    if (!pendingPrompt || attachmentBusy || folderBusy) return;
    const frame = requestAnimationFrame(() => {
      setPendingPrompt(null);
      if (selection && !messages.length && attachments.includes(pendingPrompt.attachment)) {
        aui.thread().append(pendingPrompt.message);
      }
    });
    return () => cancelAnimationFrame(frame);
  }, [pendingPrompt, attachmentBusy, folderBusy, selection, messages.length, attachments, aui]);
  const { run, setRun } = useLiveActivity();
  const planning = run?.status === "running" && isPlanning(run) && messages.some(message => message.id === run.userMessageId);
  const preview = run?.requirementsPreview;
  const linked = new Set(messages.flatMap(message => {
    const meta = message.metadata?.custom;
    return meta?.engineeringTaskIds?.length ? meta.engineeringTaskIds : [meta?.engineeringTaskId];
  }));
  return <ThreadPrimitive.Viewport className="messages">
    <ThreadPrimitive.Empty>
      <div className="welcome">
        <svg className="welcome-mark" viewBox="0 0 48 44" aria-hidden="true" fill="currentColor">
          <path d="M19 4C20.5 16.5 25.5 21.5 38 23 25.5 24.5 20.5 29.5 19 42 17.5 29.5 12.5 24.5 0 23 12.5 21.5 17.5 16.5 19 4Z" />
          <path d="M38 0Q39 8 47 9 39 10 38 18 37 10 29 9 37 8 38 0Z" />
        </svg>
        <h3>今天想解决什么问题？</h3>
        <p className="welcome-hint">可以直接提问，也可以引用资料，让我规划建模、绘图或文档任务。</p>
        <div className="suggestions">{prompts.map(prompt =>
          <button key={prompt.label} title={prompt.sample ? `${prompt.text}（${prompt.sample}）` : prompt.text}
            disabled={folderBusy || !selection || attachmentBusy || !!pendingPrompt} onClick={() => sendPrompt(prompt)}>
            <Icon name={prompt.icon} />{prompt.label}<Icon name="arrowCorner" /></button>)}</div>
        {onStartTutorial && <Button className="welcome-tutorial" variant="ghost" size="sm"
          onClick={onStartTutorial}>使用教程 <Icon name="chevron" /></Button>}
      </div>
    </ThreadPrimitive.Empty>
    <ThreadPrimitive.Messages components={{ UserMessage, AssistantMessage: AgentMessage }} />
    {planning && <div className="message assistant agent-message">
      <ToolCallList key={run.id} run={run} model={run.model} setRun={setRun} progress>
        {preview && <div className="requirements-preview">
          <p role="status">已整理 {preview.parameters.length} 项参数，正在生成建模步骤…</p>
          <SolidWorksRequirements requirements={preview} title="建模参数预览" />
        </div>}
      </ToolCallList>
    </div>}
    <FailureConversationNotes />
    <MotionHistory tasks={tasks} linked={linked} />
    <ConversationTime />
    <div className="message-jump">
      <ThreadPrimitive.ScrollToBottom title="回到最新消息" aria-label="回到最新消息"><Icon name="arrowUp" /></ThreadPrimitive.ScrollToBottom>
    </div>
  </ThreadPrimitive.Viewport>;
}
