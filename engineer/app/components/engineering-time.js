const dateTimeFormat = new Intl.DateTimeFormat("zh-CN", {
  year: "numeric", month: "2-digit", day: "2-digit",
  hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
});

export function MessageTime({ value }) {
  if (!value) return null;
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return null;
  const label = dateTimeFormat.format(date);
  const clock = date.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", hour12: false });
  const day = date.toDateString() === new Date().toDateString() ? "" : label.split(" ")[0] + " ";
  return <time className="message-time" dateTime={date.toISOString()} title={label} aria-label={label}>{day}{clock}</time>;
}

function latestExecution(task) {
  const recorded = task.executionAttempts?.at(-1);
  if (recorded) return recorded;
  const events = task.events || [];
  const index = events.findLastIndex(event => event.status === "executing");
  if (index < 0) return null;
  const startedAt = events[index].at;
  const finishedAt = events.slice(index + 1).find(event =>
    ["completed", "failed", "interrupted", "superseded", "queued"].includes(event.status))?.at;
  const durationMs = finishedAt ? Date.parse(finishedAt) - Date.parse(startedAt) : null;
  return { startedAt, finishedAt, durationMs };
}

function durationLabel(milliseconds) {
  if (milliseconds < 1000) return `${(milliseconds / 1000).toFixed(1)} 秒`;
  const seconds = Math.floor(milliseconds / 1000);
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor(seconds / 60) % 60;
  return [hours && `${hours} 小时`, (hours || minutes) && `${minutes} 分`, `${seconds % 60} 秒`]
    .filter(Boolean).join(" ");
}

export function TaskExecutionTime({ task, details = false }) {
  const execution = latestExecution(task);
  if (!execution) return null;
  const { startedAt, finishedAt, durationMs } = execution;
  const started = dateTimeFormat.format(new Date(startedAt));
  const finished = finishedAt ? dateTimeFormat.format(new Date(finishedAt)) : "";
  const elapsed = Number.isFinite(durationMs) && durationMs >= 0 ? durationLabel(durationMs) : "";
  const label = elapsed ? `执行耗时 ${elapsed}` : `开始于 ${started}`;
  return <small className="task-execution-time" title={finished ? `开始 ${started} · 结束 ${finished}` : `开始 ${started}`}>
    {label}{details && finished && ` · 开始 ${started} · 结束 ${finished}`}
  </small>;
}
