"use client";

import { ThreadPrimitive, useAuiState } from "@assistant-ui/react";
import EngineeringPanel from "../engineering-panel";
import { AttachmentBusy, ThreadTasks } from "../../lib/chat-context";
import ThreadHeader from "./thread-header";
import MessageList from "./message-list";
import Composer from "./composer";

const prompts = [
  "帮我生成一张二维图纸，先和我核对所需参数",
  "修改已有 DWG，请先核对来源和修改目标",
  "查找项目制图规范",
];

// 右侧智能体面板与图纸检查器共用当前对话的任务数据。
export default function AgentPanel({ threadId, threadTasks, selection, setSelection, settings, folderBusy, project,
  openSettings, references, attachments, attachmentBusy, attachmentError, onAttach, removeReference,
  onDelivered, webSearch, setWebSearch, onStartTutorial, onTutorial }) {
  const running = useAuiState(state => state.thread.isRunning);
  const pending = threadTasks.tasks.filter(task => !task.reportOutdated && ["awaiting_confirmation", "queued", "executing", "verifying"].includes(task.status)).length;

  return <ThreadPrimitive.Root className="chat workspace-panel agent-panel">
    <ThreadTasks.Provider value={threadTasks}>
      <AttachmentBusy.Provider value={attachmentBusy}>
        <ThreadHeader project={project} running={running} pending={pending} disabled={folderBusy}
          onOpenSettings={openSettings} onTutorial={onTutorial} />
        <MessageList prompts={prompts} selection={selection} folderBusy={folderBusy} onStartTutorial={onStartTutorial} />
        <EngineeringPanel threadId={threadId} onDelivered={onDelivered} tasks={threadTasks} />
        <Composer selection={selection} setSelection={setSelection} settings={settings} folderBusy={folderBusy}
          running={running} references={references} removeReference={removeReference}
          attachmentError={attachmentError} onAttach={onAttach}
          webSearch={webSearch} setWebSearch={setWebSearch} />
      </AttachmentBusy.Provider>
    </ThreadTasks.Provider>
  </ThreadPrimitive.Root>;
}
