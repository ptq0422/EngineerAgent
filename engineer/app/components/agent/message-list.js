"use client";

import { MessagePrimitive, ThreadPrimitive, useAui, useAuiState } from "@assistant-ui/react";
import { ReferenceChip, referenceKey } from "../reference-chip";
import Icon from "../ui-icon";
import Button from "../ui/button";
import { useAttachmentBusy, useLiveActivity, useOpenPreview } from "../../lib/chat-context";
import AgentMessage from "./agent-message";
import { markdownParts } from "./markdown-text";

// 用户消息：正文 + 本条消息实际携带的引用（来自下一条助手消息的回落记录）。
function UserMessage() {
  const open = useOpenPreview();
  const live = useLiveActivity();
  const { id } = useAuiState(state => state.message);
  const savedReferences = useAuiState(state => state.thread.messages[
    state.thread.messages.findIndex(message => message.id === id) + 1]?.metadata?.custom?.inputReferences);
  const inputReferences = savedReferences ?? (live?.run?.userMessageId === id ? live.run.inputReferences : undefined);
  return <MessagePrimitive.Root className="message user">
    <strong>你</strong>
    {inputReferences?.length > 0 && <div className="reference-list">
      {inputReferences.map(reference => <ReferenceChip key={referenceKey(reference)} reference={reference}
        onOpen={reference.cadId ? () => open("cad", null, reference.cadId) : reference.path ? () => open(null, reference.path) : undefined} />)}
    </div>}
    <div className="user-text"><MessagePrimitive.Parts components={markdownParts} /></div>
  </MessagePrimitive.Root>;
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
    {running && <p className="pending chat-progress" role="status"><span className="progress-spinner" aria-hidden="true" />处理中</p>}
  </ThreadPrimitive.Viewport>;
}
