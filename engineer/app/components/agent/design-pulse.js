"use client";

import { designProgress, liveDesign } from "../../lib/design-progress";
import { openTaskReview } from "../task-timeline";

export default function DesignPulse({ tasks, threadId, stale }) {
  const task = liveDesign(tasks);
  if (!task) return null;
  const { label, context, done, total, planning, percent } = designProgress(task);
  const pending = task.status === "queued" || planning || percent == null;
  const title = stale ? "连接中断，等待更新" : label;
  return <section className={"design-pulse" + (stale ? " is-stale" : "")} aria-label="当前建模进度">
    <button type="button" onClick={() => openTaskReview(task, threadId)} aria-haspopup="dialog"
      title={context + " · 打开任务单"}>
      <svg className="design-stack" viewBox="0 0 36 36" aria-hidden="true">
        {[0, 1, 2].map(i => <path key={i} transform={"translate(0 " + (12 - 6 * i) + ")"}
          d="M3 11 18 3 33 11 18 19Z" />)}
      </svg>
      <span className="design-text">
        <small>{context}</small>
        <span aria-live="polite" aria-atomic="true"><strong key={title}>{title}</strong></span>
      </span>
      {!pending && <span className="design-count">{percent}%<small>{done} / {total}</small></span>}
    </button>
    <div className={"design-track" + (pending ? " indeterminate" : "")} role="progressbar"
      aria-label={pending ? title : "当前任务单节点完成比例"} aria-valuenow={pending ? undefined : percent}
      aria-valuetext={pending ? title : "已完成 " + done + " 项，共 " + total + " 项"}>
      <span style={{ width: pending ? "34%" : percent + "%" }} />
    </div>
  </section>;
}
