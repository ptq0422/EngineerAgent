"use client";

import { useCallback, useEffect, useState } from "react";

// 工程任务的活跃状态：处于这些状态时按固定间隔轮询，其余情况只在事件触发时刷新。
export const activeTaskStatuses = ["awaiting_confirmation", "queued", "executing", "verifying"];

export async function readThreadTasks(threadId, signal) {
  const response = await fetch(`/api/tasks?${new URLSearchParams({ thread: threadId })}`, { cache: "no-store", signal });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "任务列表读取失败。");
  return data;
}

// 一个线程的任务与共享参数。所有面板共用同一份数据，避免各自轮询。
export default function useThreadTasks(threadId) {
  const [tasks, setTasks] = useState([]);
  const [parameters, setParameters] = useState({ version: 0, rows: [] });
  const [conversationNotes, setConversationNotes] = useState([]);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState("");

  const refresh = useCallback(async () => {
    if (!threadId) return undefined;
    const data = await readThreadTasks(threadId);
    setTasks(data.tasks ?? []);
    setParameters(data.parameters ?? { version: 0, rows: [] });
    setConversationNotes(data.conversationNotes ?? []);
    setLoaded(true);
    return data;
  }, [threadId]);

  const pending = tasks.some(task => activeTaskStatuses.includes(task.status) || task.continuation?.status === "planning") ||
    conversationNotes.some(note => note.status === "pending");

  useEffect(() => {
    let alive = true;
    let recovering = false;
    let loading = false;
    const load = async () => {
      if (!alive || loading) return;
      loading = true;
      try {
        await refresh();
        recovering = false;
        if (alive) setError("");
      } catch (error) {
        recovering = true;
        if (alive) setError(error.message + " 正在尝试重新连接。");
      } finally {
        loading = false;
      }
    };
    load();
    const timer = setInterval(() => { if (pending || recovering) load(); }, 1200);
    // detail 既可能是线程 id（旧格式），也可能是 { threadId, task }（新版由适配器带出任务快照）。
    const updated = event => {
      const detail = event.detail;
      const target = typeof detail === "string" ? detail : detail?.threadId;
      if (target !== threadId) return;
      const incoming = detail?.tasks ?? (detail?.task?.id ? [detail.task] : []);
      if (incoming.length) {
        const ids = new Set(incoming.map(task => task.id));
        setTasks(previous => [...incoming, ...previous.filter(task => !ids.has(task.id))]);
      }
      load();
    };
    window.addEventListener("engineering-task-updated", updated);
    window.addEventListener("online", load);
    return () => {
      alive = false;
      clearInterval(timer);
      window.removeEventListener("engineering-task-updated", updated);
      window.removeEventListener("online", load);
    };
  }, [refresh, threadId, pending]);

  return { tasks, parameters, conversationNotes, loaded, error, refresh, pending };
}
