"use client";

import { useState } from "react";
import { useOpenPartPreview } from "../lib/chat-context";
import Button from "./ui/button";
import ArtifactCard from "./artifact-card";
import { WorkbenchPreviewButton } from "./file-preview";
import { hasNativeMotion, isStaticAssembly, solidWorksAcceptanceState, solidWorksAssemblyChecks } from "../lib/task-progress.mjs";

const modelKinds = ["sldprt", "sldasm", "step", "stp"];
const fileKind = name => name.split(".").at(-1)?.toLowerCase();
const filename = path => path.split(/[\\/]/).at(-1);

export function solidWorksResultFiles(task, threadId) {
  const result = task.result || {};
  const taskUrl = "/api/tasks?" + new URLSearchParams({ thread: threadId || task.thread, file: task.id });
  if (task.kind === "solidworks") {
    return [{
      path: result.savedPath, name: result.filename || `${task.plan.outputTitle || "SolidWorks 零件"}.sldprt`,
      kind: "sldprt", url: taskUrl, snapshot: result.snapshotDigest,
    }];
  }
  const files = (result.files || []).map((path, index) => ({
    path, name: filename(path), kind: fileKind(path), url: taskUrl + "&model=" + index,
    snapshot: result.modelSnapshots?.[path],
  }));
  const primary = files.find(file => file.path === result.primaryFile) ||
    files.find(file => file.kind === "sldasm") || files.find(file => modelKinds.includes(file.kind)) || files[0];
  return primary ? [primary, ...files.filter(file => file !== primary)] : [];
}

export function liveModelEntries(task) {
  const build = task.plan?.parallelBuild;
  const units = build ? [...build.parts, { id: "_assembly", filename: build.assembly?.filename || "总装" }]
    : [{ id: "_model", filename: task.plan?.outputTitle || "SolidWorks 模型" }];
  return units.filter(unit => task.parallelProgress?.[unit.id]?.preview?.version);
}

export function SolidWorksLiveButton({ task }) {
  const open = useOpenPartPreview();
  if (!["solidworks", "solidworks_mcp"].includes(task.kind)) return null;
  const checking = task.status === "verifying";
  if (!checking && (task.status !== "executing" || task.plan?.parallelBuild)) return null;
  const progress = task.acceptanceProgress;
  const units = liveModelEntries(task);
  const primary = units.find(unit => unit.id === "_assembly" || unit.id === "_model");
  if (checking && progress?.saved && (progress.modelDelivery || !primary || !open)) {
    const [file] = solidWorksResultFiles({ ...task, result: progress });
    if (file) return <SolidWorksFilePreview file={file} label="打开模型" variant="primary" />;
  }
  const unit = primary || units.at(-1);
  if (!unit && !checking) return null;
  return <Button size="sm" icon="eye" variant={checking ? "primary" : "ghost"}
    aria-controls="workbench-preview" disabled={!unit || !open}
    title={unit ? unit.filename : "正在准备模型预览"} onClick={event => {
      event.currentTarget.closest("dialog")?.close();
      open(task.id, unit.id);
    }}>{checking ? "打开模型" : "建模预览"}</Button>;
}

export function SolidWorksFilePreview({ file, variant, label }) {
  const model = modelKinds.includes(file.kind);
  if (!model && !["slddrw", "pdf"].includes(file.kind)) return null;
  return <WorkbenchPreviewButton name={file.name} path={file.path} label={model ? label || "查看模型" : "查看文件"}
    url={file.url + "&preview=1"} snapshotUrl={file.snapshot ? file.url + "&snapshot=1" : undefined} variant={variant} />;
}

export function isBuildInspection(task) {
  return !task.result?.acceptanceCompleted && !task.result?.acceptancePending && task.kind?.startsWith("solidworks") &&
    (!task.plan?.modelRequirements?.parameters?.length && !task.result?.requirementAcceptance?.length && !task.result?.motionAcceptance);
}

export function inspectionLabel(task) {
  if (task.backgroundReview === "running") return "验收中";
  if (task.result?.acceptancePending) return "模型验收";
  return isBuildInspection(task) ? "查看建模检查" : "查看验收";
}

export function AcceptanceButton({ task, threadId, onView, ...props }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function handleClick() {
    if (!task.result?.acceptancePending || task.backgroundReview === "running") return onView();
    setBusy(true);
    setError("");
    try {
      const thread = threadId || task.thread;
      const response = await fetch("/api/tasks", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "model_acceptance", thread_id: thread, task_id: task.id, revision: task.revision }),
      });
      const updated = await response.json();
      if (!response.ok) throw new Error(updated.error || updated.detail || "无法启动模型验收。");
      window.dispatchEvent(new CustomEvent("engineering-task-updated", { detail: { threadId: thread, task: updated } }));
      onView();
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }
  return <>
    <Button size="sm" {...props} disabled={busy} onClick={handleClick}>{busy ? "启动中…" : inspectionLabel(task)}</Button>
    {(error || task.acceptanceError) && <small role="alert">{error || task.acceptanceError}</small>}
  </>;
}

export default function SolidWorksResult({ task, threadId, onAcceptance }) {
  const open = useOpenPartPreview();
  const interactive = open && hasNativeMotion(task);
  const files = solidWorksResultFiles(task, threadId);
  const primary = files[0];
  const isStatic = isStaticAssembly(task);
  const checks = task.result?.requirementAcceptance;
  const states = checks?.map(solidWorksAcceptanceState) ?? [];
  states.push(...solidWorksAssemblyChecks(task).map(({ result }) =>
    result?.verdict === "pass" ? "passed" : ["fail", "failed"].includes(result?.verdict) ? "failed" : "missing"));
  const object = task.plan?.parallelBuild ? "模型" : "必要参数";
  const delivered = task.plan.motionTask ? "运动总装已交付" : isStatic ? "静态总装已交付" : "3D 总装已交付";
  const status = task.result?.acceptancePending ? (isStatic ? delivered : "模型已交付") : task.result?.modelDelivery || (isStatic && task.result?.assemblyReference) ? delivered
    : states.includes("failed") ? `${object}验收未通过`
    : states.includes("missing") ? `${object}验收待复核`
    : states.includes("passed") ? `${object}验收通过` : undefined;
  const motion = task.result?.motionAcceptance?.status;
  const meta = [files.length > 1 && "共 " + files.length + " 个文件",
    task.result?.modelDelivery?.staticOnly ? "固定布局 · 运动配合待补建" :
      motion && ({ passed: "运动验收通过", failed: "运动验收未通过", incomplete: "运动待复核" })[motion],
    isStatic && ({ passed: "静态验收通过", failed: "静态验收未通过", incomplete: "静态验收待复核" })[task.result?.projectAcceptance?.status],
    !motion && !task.result?.projectAcceptance && task.result?.modelDelivery && states.includes("failed") && "有建模检查未通过"
  ].filter(Boolean).join(" · ") || undefined;
  return <ArtifactCard name={primary?.name || task.plan.outputTitle || "SolidWorks 执行报告"}
    kind={primary?.kind || "file"} meta={meta} status={status} downloadHref={primary?.url}
    openAction={interactive ? <Button size="sm" variant="primary" icon="eye" onClick={event => {
      event.currentTarget.closest("dialog")?.close();
      open(task.id, "_motion");
    }}>预览运动</Button> : primary && <SolidWorksFilePreview file={primary} variant="primary" />}
  >
    {onAcceptance && <AcceptanceButton task={task} threadId={threadId} onView={onAcceptance} aria-haspopup="dialog" />}
  </ArtifactCard>;
}
