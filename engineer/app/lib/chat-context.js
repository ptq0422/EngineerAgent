"use client";

import { createContext, useContext, useSyncExternalStore } from "react";

// 画布打开动作：预览区与消息里的图纸/文件引用共用。
export const OpenPreview = createContext(null);
export const OpenPartPreview = createContext(null);
// 当前运行记录：聊天适配器写入，消息与任务面板读取。
export const LiveActivity = createContext(null);
// 线程任务：AgentPanel 拉取一次，消息里的任务进度与工程任务面板共用。
export const ThreadTasks = createContext({ tasks: [], parameters: { version: 0, rows: [] }, refresh: async () => {} });
export const AttachmentBusy = createContext(false);

// 跨对话运行跟踪：切换对话不再中止请求，侧栏据此显示运行中的转圈。
const runningThreads = new Set();
const runningListeners = new Set();
let runningSnapshot = [];

function notifyRunning() {
  runningSnapshot = [...runningThreads];
  runningListeners.forEach(listener => listener());
}

export function markThreadRunning(id, running) {
  if (running === runningThreads.has(id)) return;
  if (running) runningThreads.add(id);
  else runningThreads.delete(id);
  notifyRunning();
}

export function useRunningThreads() {
  return useSyncExternalStore(
    listener => { runningListeners.add(listener); return () => runningListeners.delete(listener); },
    () => runningSnapshot,
    () => runningSnapshot,
  );
}

export function useOpenPreview() { return useContext(OpenPreview); }
export function useOpenPartPreview() { return useContext(OpenPartPreview); }
export function useLiveActivity() { return useContext(LiveActivity); }
export function useThreadTasks() { return useContext(ThreadTasks); }
export function useAttachmentBusy() { return useContext(AttachmentBusy); }
