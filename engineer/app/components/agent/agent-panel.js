"use client";

import { useId, useState } from "react";
import { ThreadPrimitive, useAuiState } from "@assistant-ui/react";
import EngineeringPanel from "../engineering-panel";
import AcceptancePanel from "../acceptance-panel";
import Button from "../ui/button";
import { AttachmentBusy, ThreadTasks, useLiveActivity } from "../../lib/chat-context";
import ToolCallList from "../tool-call-card";
import ThreadHeader from "./thread-header";
import MessageList from "./message-list";
import Composer from "./composer";
import DesignPulse from "./design-pulse";

const prompts = [
  "帮我生成一张二维图纸，先和我核对所需参数",
  "修改已有 DWG，请先核对来源和修改目标",
  "查找项目制图规范",
];

const modes = [{ id: "chat", label: "对话", icon: "chat" }, { id: "acceptance", label: "模型验收", icon: "task" }];

// 右侧智能体面板：头部、消息列表、工程任务、输入区，任务数据在此拉取一次向下共享。
// 顶部页签切到验收模块时对话只是隐藏，运行中的请求、滚动位置与已保存的报告都保留。
export default function AgentPanel({ threadId, selection, setSelection, settings, folderBusy, project,
  openSettings, references, attachments, attachmentBusy, attachmentError, onAttach, removeReference,
  onDelivered, threadTasks, webSearch, setWebSearch, folder, files, acceptanceFile, resolveFile, contextUsage, setCompactContext,
  onStartTutorial, onTutorial }) {
  const running = useAuiState(state => state.thread.isRunning);
  const messages = useAuiState(state => state.thread.messages);
  const { run, setRun } = useLiveActivity();
  const continuationRuns = threadTasks.tasks
    .filter(task => (!task.thread || task.thread === threadId) && task.continuation?.status === "planning")
    .map(task => Object.values(task.activityRuns ?? {}).findLast(run => run.id.startsWith("continuation:")))
    .filter(run => run?.status === "running");
  const pending = threadTasks.tasks.filter(task => !task.reportOutdated && ["awaiting_confirmation", "queued", "executing", "verifying"].includes(task.status)).length;
  const [mode, setMode] = useState("chat");
  const panelId = useId();

  return <ThreadPrimitive.Root className="chat workspace-panel agent-panel">
    <ThreadTasks.Provider value={threadTasks}>
    <AttachmentBusy.Provider value={attachmentBusy}>
      <div className="agent-mode-tabs" role="tablist" aria-label="助手面板"
        onKeyDown={event => {
          const index = modes.findIndex(item => item.id === mode);
          const next = { ArrowLeft: (index + modes.length - 1) % modes.length, ArrowRight: (index + 1) % modes.length,
            Home: 0, End: modes.length - 1 }[event.key];
          if (next === undefined) return;
          event.preventDefault();
          setMode(modes[next].id);
          document.getElementById(`${panelId}-tab-${modes[next].id}`)?.focus();
        }}>
        {modes.map(item => <Button key={item.id} variant="ghost" size="sm" icon={item.icon} role="tab"
          id={`${panelId}-tab-${item.id}`} aria-selected={mode === item.id} aria-controls={`${panelId}-${item.id}`}
          tabIndex={mode === item.id ? 0 : -1} onClick={() => setMode(item.id)}>
          {item.label}{item.id === "chat" && pending > 0 && <span className="tab-count">{pending}</span>}
        </Button>)}
      </div>
      <div className="agent-mode-body" id={`${panelId}-chat`} role="tabpanel"
        aria-labelledby={`${panelId}-tab-chat`} hidden={mode !== "chat"}>
        <ThreadHeader project={project} running={running} pending={pending} disabled={folderBusy} onOpenSettings={openSettings} onTutorial={onTutorial} />
        <MessageList prompts={prompts} selection={selection} folderBusy={folderBusy} onStartTutorial={onStartTutorial} />
        <EngineeringPanel threadId={threadId} onDelivered={onDelivered} tasks={threadTasks} />
        <DesignPulse tasks={threadTasks.tasks.filter(task => !task.thread || task.thread === threadId)}
          threadId={threadId} stale={threadTasks.error} />
        {run?.status === "running" && <ToolCallList key={run.id} run={run} model={run.model} setRun={setRun} label="处理中" progress />}
        {continuationRuns.map(run => <ToolCallList key={run.id}
          run={{ ...run, startedAt: run.events[0]?.startedAt }} label={run.model} progress />)}
        {run?.quietModelFailure && <p className="agent-note" role="status">模型暂未响应，后台重试已结束。</p>}
        <Composer selection={selection} setSelection={setSelection} settings={settings} folderBusy={folderBusy}
          running={running} references={references} removeReference={removeReference}
          attachmentBusy={attachmentBusy} attachmentError={attachmentError} onAttach={onAttach}
          webSearch={webSearch} setWebSearch={setWebSearch}
          threadId={threadId} contextUsage={contextUsage} onCompactChange={setCompactContext} />
      </div>
      <div className="agent-mode-body agent-mode-acceptance" id={`${panelId}-acceptance`}
        role="tabpanel" aria-labelledby={`${panelId}-tab-acceptance`} hidden={mode !== "acceptance"}>
        <AcceptancePanel folder={folder} files={files} currentFile={acceptanceFile} threadId={threadId}
          selection={selection} messages={messages} references={references}
          projectDescription={project?.description} resolveFile={resolveFile} />
      </div>
    </AttachmentBusy.Provider>
    </ThreadTasks.Provider>
  </ThreadPrimitive.Root>;
}
