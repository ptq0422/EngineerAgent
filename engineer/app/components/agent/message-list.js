"use client";

import { MessagePrimitive, ThreadPrimitive, useAui, useAuiState } from "@assistant-ui/react";
import { useEffect, useRef } from "react";
import { ReferenceChip, referenceKey } from "../reference-chip";
import Icon from "../ui-icon";
import Button from "../ui/button";
import { useAttachmentBusy, useLiveActivity, useOpenPreview, useThreadTasks } from "../../lib/chat-context";
import AgentMessage from "./agent-message";
import { markdownParts } from "./markdown-text";
import { MessageTime } from "../engineering-time";

// 用户消息：正文 + 本条消息实际携带的引用（来自下一条助手消息的回落记录）。
function UserMessage() {
  const open = useOpenPreview();
  const live = useLiveActivity();
  const { id, createdAt } = useAuiState(state => state.message);
  const savedReferences = useAuiState(state => state.thread.messages[
    state.thread.messages.findIndex(message => message.id === id) + 1]?.metadata?.custom?.inputReferences);
  const inputReferences = savedReferences ?? (live?.run?.userMessageId === id ? live.run.inputReferences : undefined);
  return <MessagePrimitive.Root className="message user">
    <header className="user-message-head"><strong>你</strong><MessageTime value={createdAt} /></header>
    {inputReferences?.length > 0 && <div className="reference-list">
      {inputReferences.map(reference => <ReferenceChip key={referenceKey(reference)} reference={reference}
        onOpen={reference.cadId ? () => open("cad", null, reference.cadId) : reference.path ? () => open(null, reference.path) : undefined} />)}
    </div>}
    <div className="user-text"><MessagePrimitive.Parts components={markdownParts} /></div>
  </MessagePrimitive.Root>;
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
    const historyCutoff = messages.length >= 100 ? new Date(messages[0].createdAt).getTime() : 0;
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
export default function MessageList({ prompts, selection, folderBusy, onStartTutorial }) {
  const aui = useAui();
  const running = useAuiState(state => state.thread.isRunning);
  const attachmentBusy = useAttachmentBusy();
  return <ThreadPrimitive.Viewport className="messages">
    <ThreadPrimitive.Empty>
      <div className="welcome">
        <span className="welcome-mark" aria-hidden="true"><Icon name="spark" /></span>
        <h3>从工程需求开始</h3>
        <p className="welcome-hint">描述尺寸、材料或要修改的图元，助手会先核对参数再生成图纸。</p>
        <div className="suggestions">{prompts.map(prompt =>
          <button key={prompt} disabled={folderBusy || !selection || attachmentBusy} onClick={() => {
            aui.thread().append({ role: "user", content: [{ type: "text", text: prompt }] });
          }}>{prompt}</button>)}</div>
        {onStartTutorial && <Button className="welcome-tutorial" variant="ghost" size="sm" icon="books"
          onClick={onStartTutorial}>使用教程</Button>}
      </div>
    </ThreadPrimitive.Empty>
    <ThreadPrimitive.Messages components={{ UserMessage, AssistantMessage: AgentMessage }} />
    <FailureConversationNotes />
  </ThreadPrimitive.Viewport>;
}
