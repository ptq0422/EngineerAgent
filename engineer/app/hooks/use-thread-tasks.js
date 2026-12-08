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
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState("");

  const refresh = useCallback(async () => {
    if (!threadId) return undefined;
    const data = await readThreadTasks(threadId);
    setTasks(data.tasks ?? []);
    setParameters(data.parameters ?? { version: 0, rows: [] });
    setLoaded(true);
    return data;
  }, [threadId]);

  const pending = tasks.some(task => activeTaskStatuses.includes(task.status));

  useEffect(() => {
    let alive = true;
    const load = () => { if (alive) refresh().catch(e => { if (alive) setError(e.message); }); };
    load();
    const timer = pending ? setInterval(load, 1200) : null;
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
    return () => { alive = false; if (timer) clearInterval(timer); window.removeEventListener("engineering-task-updated", updated); };
  }, [refresh, threadId, pending]);

  return { tasks, parameters, loaded, error, refresh, pending };
}
