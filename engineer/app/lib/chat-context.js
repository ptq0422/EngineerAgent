"use client";

import { createContext, useContext } from "react";

// 画布打开动作：预览区与消息里的图纸/文件引用共用。
export const OpenPreview = createContext(null);
// 当前运行记录：聊天适配器写入，消息与任务面板读取。
export const LiveActivity = createContext(null);
// 线程任务：AgentPanel 拉取一次，消息里的任务进度与工程任务面板共用。
export const ThreadTasks = createContext({ tasks: [], parameters: { version: 0, rows: [] }, refresh: async () => {} });
export const AttachmentBusy = createContext(false);

export function useOpenPreview() { return useContext(OpenPreview); }
export function useLiveActivity() { return useContext(LiveActivity); }
export function useThreadTasks() { return useContext(ThreadTasks); }
export function useAttachmentBusy() { return useContext(AttachmentBusy); }
