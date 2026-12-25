"use client";

import { useState } from "react";
import { replanningUnit, retryRequest } from "../lib/task-progress.mjs";
import Button from "./ui/button";

export default function SolidWorksRetry({ task, unit = "_model", name }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const request = retryRequest(task, unit);
  const pending = replanningUnit(task) === unit;
  const retry = task.continuation;
  const failed = retry?.status === "failed" && (retry.retryUnit ?? "_model") === unit && retry.reason;
  if (!request && !pending && !busy && !failed) return null;

  async function submit() {
    if (busy || !request) return;
    setBusy(true);
    setError("");
    const detail = { threadId: task.thread };
    try {
      const response = await fetch("/api/tasks", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(request) });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || data.detail || "重试提交失败。");
      detail.task = data;
    } catch (e) {
      setError(e.message);
    } finally {
      window.dispatchEvent(new CustomEvent("engineering-task-updated", { detail }));
      setBusy(false);
    }
  }

  const title = name ? `重新规划并执行「${name}」，其余已完成零件继续复用` : "重新规划并执行任务单";
  return <div className="sw-retry">
    {!pending && (error || failed) && <small role="alert">{error || failed}</small>}
    {(request || busy || pending) && <Button size="sm" icon="refresh" disabled={busy || pending || !request}
      aria-label={name ? "重试 " + name : "重试"} title={title} onClick={submit}>
      {busy ? "提交中…" : pending ? task.status === "executing" ? "已安排重试" : "重新规划中…" : "重试"}
    </Button>}
  </div>;
}
