"use client";

import { useCallback, useEffect, useRef, useState } from "react";

// 工程任务的活跃状态：处于这些状态时按固定间隔轮询，其余情况只在事件触发时刷新。
export const activeTaskStatuses = ["awaiting_confirmation", "queued", "executing", "verifying"];
const emptyParameters = { version: 0, rows: [] };
const emptyNotes = [];
const emptySnapshot = { tasks: [], conversationNotes: emptyNotes, parameters: emptyParameters, loaded: false, error: "" };

export async function readThreadTasks(threadId, signal) {
  const response = await fetch(`/api/tasks?${new URLSearchParams({ thread: threadId })}`, { cache: "no-store", signal });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "任务列表读取失败。");
  return data;
}

function keepNewestTask(current, incoming) {
  // The task store writes UTC ISO timestamps with up to microsecond precision.
  if (current?.updatedAt && incoming.updatedAt && current.updatedAt > incoming.updatedAt) return current;
  return incoming;
}

// 一个线程的任务与共享参数。所有面板共用同一份数据，避免各自轮询。
export default function useThreadTasks(threadId, { kind, refreshKey, pollInterval = 1200 } = {}) {
  const [snapshot, setSnapshot] = useState(emptySnapshot);
  const scopeRef = useRef(null);
  const { tasks, parameters, conversationNotes, loaded, error } = snapshot.threadId === threadId ? snapshot : emptySnapshot;

  const refresh = useCallback(async () => {
    const scope = scopeRef.current;
    if (!scope || scope.threadId !== threadId) return;
    scope.request?.abort();
    const request = new AbortController();
    scope.request = request;
    const isCurrent = () => scopeRef.current === scope && scope.request === request && !request.signal.aborted;
    try {
      const data = await readThreadTasks(threadId, request.signal);
      if (!isCurrent()) return;
      setSnapshot(previous => {
        const current = previous.threadId === threadId ? previous : emptySnapshot;
        const byId = new Map(current.tasks.map(task => [task.id, task]));
        const incomingParameters = data.parameters ?? emptyParameters;
        return { threadId, conversationNotes: data.conversationNotes ?? emptyNotes, tasks: (data.tasks ?? []).map(task => keepNewestTask(byId.get(task.id), task)),
          parameters: current.parameters.version > incomingParameters.version ? current.parameters : incomingParameters,
          loaded: true, error: "" };
      });
      return data;
    } catch (error) {
      if (!isCurrent()) return;
      setSnapshot(previous => ({ ...(previous.threadId === threadId ? previous : emptySnapshot), threadId,
        error: error.message + " 正在尝试重新连接。" }));
      throw error;
    } finally {
      if (scope.request === request) scope.request = null;
    }
  }, [threadId]);

  const pending = tasks.some(task => !task.reportOutdated && (!kind || task.kind === kind) &&
    (activeTaskStatuses.includes(task.status) || task.modelCheck?.status === "running" || task.backgroundReview === "running" || task.continuation?.status === "planning")) ||
    conversationNotes.some(note => note.status === "pending");
  const shouldPoll = pending || Boolean(error);

  useEffect(() => {
    if (!threadId) return;
    const scope = { threadId, request: null };
    scopeRef.current = scope;
    const load = () => { void refresh().catch(() => {}); };
    // detail 既可能是线程 id（旧格式），也可能是 { threadId, task }（新版由适配器带出任务快照）。
    const updated = event => {
      const detail = event.detail;
      const target = typeof detail === "string" ? detail : detail?.threadId;
      if (target !== threadId) return;
      const incoming = detail?.tasks ?? (detail?.task?.id ? [detail.task] : []);
      if (incoming.length) {
        setSnapshot(previous => {
          const current = previous.threadId === threadId ? previous : emptySnapshot;
          const byId = new Map(current.tasks.map(task => [task.id, task]));
          const changed = new Map();
          for (const task of incoming) {
            const latest = changed.get(task.id) ?? byId.get(task.id);
            if (keepNewestTask(latest, task) !== latest) changed.set(task.id, task);
          }
          if (!changed.size) return previous;
          return { ...current, threadId, tasks: [...changed.values(), ...current.tasks.filter(task => !changed.has(task.id))] };
        });
      }
      load();
    };
    window.addEventListener("engineering-task-updated", updated);
    window.addEventListener("online", load);
    load();
    return () => {
      scopeRef.current = null;
      scope.request?.abort();
      window.removeEventListener("engineering-task-updated", updated);
      window.removeEventListener("online", load);
    };
  }, [refresh, threadId, refreshKey]);

  useEffect(() => {
    if (!threadId || !shouldPoll) return;
    const timer = setInterval(() => {
      if (!scopeRef.current?.request) void refresh().catch(() => {});
    }, pollInterval);
    return () => clearInterval(timer);
  }, [refresh, threadId, shouldPoll, pollInterval]);

  return { tasks, parameters, conversationNotes, loaded, error, refresh, pending };
}
