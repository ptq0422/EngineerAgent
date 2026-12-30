"use client";

import { useEffect, useId, useRef, useState } from "react";
import { ThreadPrimitive, useAui, useAuiState } from "@assistant-ui/react";
import EngineeringPanel from "../engineering-panel";
import Button from "../ui/button";
import { AttachmentBusy, ThreadTasks, useLiveActivity } from "../../lib/chat-context";
import { activeTaskStatuses } from "../../hooks/use-thread-tasks";
import ToolCallList, { isPlanning } from "../tool-call-card";
import ThreadHeader from "./thread-header";
import MessageList from "./message-list";
import Composer, { StopRunButton } from "./composer";
import DesignPulse from "./design-pulse";

const parameterSample = "XS-842.xlsx";
const prompts = [
  { icon: "books", label: "查资料", text: "帮我查一下资料库里有哪些设计规范，列出来源和适用范围" },
  { icon: "block", label: "SolidWorks 建模", text: "帮我基于该参数文档单零件建模", sample: parameterSample },
  { icon: "drawing", label: "绘制二维图纸", text: "帮我基于该参数文档绘制三视图", sample: parameterSample },
  { icon: "create", label: "修改已有 DWG", text: "修改已有 DWG，请先核对来源和修改目标" },
  { icon: "file", label: "编写 WPS 文档", text: "依据该参数文档帮我设计文档", sample: parameterSample },
];

const desktopModes = [{ id: "chat", label: "对话", icon: "chat" }];
const mobileModes = [{ id: "preview", label: "图纸", icon: "drawing" }, ...desktopModes];

// 右侧智能体面板：头部、消息列表、工程任务、输入区，任务数据在此拉取一次向下共享。
export default function AgentPanel({ referenceIntent, threadId, selection, setSelection, settings, reasoningEffort, setReasoningEffort, folderBusy,
  openSettings, references, attachments, attachmentBusy, attachmentError, onAttach, removeReference,
  onDelivered, threadTasks, webSearch, setWebSearch, contextUsage,
  onStartTutorial, onTutorial, mobileView, setMobileView }) {
  const running = useAuiState(state => state.thread.isRunning);
  const aui = useAui();
  const { run, setRun } = useLiveActivity();
  const continuationRuns = threadTasks.tasks
    .filter(task => (!task.thread || task.thread === threadId) && task.continuation?.status === "planning")
    .map(task => Object.values(task.activityRuns ?? {}).findLast(run => run.id.startsWith("continuation:")))
    .filter(run => run?.status === "running");
  const pending = threadTasks.tasks.filter(task => !task.reportOutdated && activeTaskStatuses.includes(task.status)).length;
  const backgroundRunning = threadTasks.tasks.some(task => !task.stopRequestedAt &&
    (["queued", "executing", "verifying"].includes(task.status) ||
      task.backgroundReview === "running" || task.continuation?.status === "planning")) ||
    threadTasks.conversationNotes?.some(note => note.status === "pending");
  const stopRequest = useRef(false);
  const [stopping, setStopping] = useState(false);
  const [stopError, setStopError] = useState("");
  const [desktopMode, setDesktopMode] = useState("chat");
  const modes = mobileView ? mobileModes : desktopModes;
  const mode = mobileView ?? desktopMode;
  const setMode = mobileView ? setMobileView : setDesktopMode;
  const panelId = useId();
  const canStop = running || run?.status === "running" || backgroundRunning || stopping || Boolean(stopError);
  const stopButton = canStop && <StopRunButton stopping={stopping} onStop={stopConversation} />;
  const stopFeedback = stopError && <p className="agent-note" role="alert">{stopError}</p>;

  async function stopConversation() {
    if (stopRequest.current) return;
    stopRequest.current = true;
    setStopping(true);
    setStopError("");
    try {
      if (aui.thread().getState().isRunning) aui.thread().cancelRun();
      setRun(current => current?.status === "running" ? { ...current, status: "stopped" } : current);
      const response = await fetch("/api/tasks", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "stop_thread", thread_id: threadId }),
        signal: AbortSignal.timeout(10_000),
      });
      if (!response.ok) {
        const result = await response.json().catch(() => null);
        throw new Error(result?.error || result?.detail || "停止请求未完成。");
      }
      await threadTasks.refresh().catch(() => {});
    } catch (error) {
      setStopError(error.message || "停止请求未完成。");
    } finally {
      stopRequest.current = false;
      setStopping(false);
    }
  }
  const lastIntent = useRef(0);
  useEffect(() => {
    if (!referenceIntent || lastIntent.current === referenceIntent) return;
    setDesktopMode("chat");
    const frame = requestAnimationFrame(() => {
      lastIntent.current = referenceIntent;
      document.getElementById(panelId + "-chat")?.querySelector(".composer-input")?.focus({preventScroll:true});
    });
    return () => cancelAnimationFrame(frame);
  },[referenceIntent,panelId]);

  return <ThreadPrimitive.Root className="chat workspace-panel agent-panel">
    <ThreadTasks.Provider value={threadTasks}>
    <AttachmentBusy.Provider value={attachmentBusy}>
      <ThreadHeader running={running} disabled={folderBusy} onOpenSettings={openSettings} onTutorial={onTutorial}>
        <div className="agent-mode-tabs" role="tablist" aria-label={mobileView ? "工作台视图" : "助手面板"}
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
            id={`${panelId}-tab-${item.id}`} aria-selected={mode === item.id}
            aria-controls={item.id === "preview" ? "workbench-preview" : `${panelId}-${item.id}`}
            data-tutorial-target={mobileView ? `${item.id}-toggle` : undefined}
            tabIndex={mode === item.id ? 0 : -1} onClick={() => setMode(item.id)}>
            {item.label}{item.id === "chat" && pending > 0 && <span className="tab-count">{pending}</span>}
          </Button>)}
        </div>
      </ThreadHeader>
      <div className="agent-mode-body" id={`${panelId}-chat`} role="tabpanel"
        aria-labelledby={`${panelId}-tab-chat`} hidden={mode !== "chat"}>
        <MessageList prompts={prompts} selection={selection} folderBusy={folderBusy} onStartTutorial={onStartTutorial}
          attachments={attachments} onAttach={onAttach} />
        <EngineeringPanel threadId={threadId} onDelivered={onDelivered} tasks={threadTasks}
          stopButton={stopButton} stopFeedback={stopFeedback} />
        <div className="agent-activity">
          <DesignPulse tasks={threadTasks.tasks.filter(task => !task.thread || task.thread === threadId)}
            threadId={threadId} stale={threadTasks.error} />
          {run?.status === "running" && !run.streaming && !isPlanning(run) &&
            <ToolCallList key={run.id} run={run} model={run.model} setRun={setRun} label="处理中" progress />}
          {continuationRuns.map(run => <ToolCallList key={run.id}
            run={{ ...run, startedAt: run.events[0]?.startedAt }} label={run.model} progress />)}
        </div>
        {stopFeedback}
        <Composer selection={selection} setSelection={setSelection} settings={settings} folderBusy={folderBusy}
          reasoningEffort={reasoningEffort} setReasoningEffort={setReasoningEffort} visible={mode === "chat"}
          running={running} references={references} removeReference={removeReference}
          canStop={canStop} stopping={stopping} onStop={stopConversation}
          attachmentBusy={attachmentBusy} attachmentError={attachmentError} onAttach={onAttach}
          webSearch={webSearch} setWebSearch={setWebSearch}
          contextUsage={contextUsage} />
      </div>
      {mode !== "chat" && canStop && <div className={`agent-stop-dock agent-stop-dock--${mode}`}>
        {stopFeedback}{stopButton}
      </div>}
    </AttachmentBusy.Provider>
    </ThreadTasks.Provider>
  </ThreadPrimitive.Root>;
}
