"use client";

import { ThreadPrimitive, useAuiState } from "@assistant-ui/react";
import EngineeringPanel from "../engineering-panel";
import { ThreadTasks } from "../../lib/chat-context";
import useThreadTasks from "../../hooks/use-thread-tasks";
import ThreadHeader from "./thread-header";
import MessageList from "./message-list";
import Composer from "./composer";

const prompts = [
  "帮我生成一张二维图纸，先和我核对所需参数",
  "修改已有 DWG，请先核对来源和修改目标",
  "查找项目制图规范",
];

// 右侧智能体面板：头部、消息列表、工程任务、输入区，任务数据在此拉取一次向下共享。
export default function AgentPanel({ threadId, selection, setSelection, settings, folderBusy, project,
  openSettings, references, attachments, attachmentBusy, attachmentError, onAttach, removeReference,
  onDelivered, webSearch, setWebSearch }) {
  const running = useAuiState(state => state.thread.isRunning);
  const threadTasks = useThreadTasks(threadId);
  const pending = threadTasks.tasks.filter(task => ["awaiting_confirmation", "queued", "executing", "verifying"].includes(task.status)).length;

  return <ThreadPrimitive.Root className="chat workspace-panel agent-panel">
    <ThreadTasks.Provider value={threadTasks}>
      <ThreadHeader project={project} running={running} pending={pending} disabled={folderBusy} onOpenSettings={openSettings} />
      <MessageList prompts={prompts} selection={selection} folderBusy={folderBusy} />
      <EngineeringPanel threadId={threadId} onDelivered={onDelivered} tasks={threadTasks} />
      <Composer selection={selection} setSelection={setSelection} settings={settings} folderBusy={folderBusy}
        running={running} references={references} removeReference={removeReference}
        attachmentBusy={attachmentBusy} attachmentError={attachmentError} onAttach={onAttach}
        webSearch={webSearch} setWebSearch={setWebSearch} />
    </ThreadTasks.Provider>
  </ThreadPrimitive.Root>;
}
