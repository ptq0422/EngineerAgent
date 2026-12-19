"use client";

import ArtifactCard from "./artifact-card";
import { WorkbenchPreviewButton } from "./file-preview";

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

export function SolidWorksFilePreview({ file, variant }) {
  const model = modelKinds.includes(file.kind);
  if (!model && !["slddrw", "pdf"].includes(file.kind)) return null;
  return <WorkbenchPreviewButton name={file.name} path={file.path} label={model ? "查看模型" : "查看文件"}
    url={file.url + "&preview=1"} snapshotUrl={file.snapshot ? file.url + "&snapshot=1" : undefined} variant={variant} />;
}

export default function SolidWorksResult({ task, threadId, onAcceptance }) {
  const files = solidWorksResultFiles(task, threadId);
  const primary = files[0];
  const modelChecks = task.result?.modelChecks ?? [];
  const verdicts = modelChecks.map(check => check.result?.verdict);
  const recorded = new Set(modelChecks.flatMap(check => (check.result?.checks ?? []).map(row => row.basis?.id)));
  const waiting = Object.keys(task.plan.sharedSpecifications ?? {}).some(id => !recorded.has(id));
  const status = verdicts.includes("fail") ? "验收未通过"
    : verdicts.includes("inconclusive") || waiting ? "验收待核对"
    : verdicts.includes("pass") ? "已记录的验收通过" : undefined;
  const meta = files.length > 1 ? `共 ${files.length} 个文件` : undefined;
  return <ArtifactCard name={primary?.name || task.plan.outputTitle || "SolidWorks 执行报告"}
    kind={primary?.kind || "file"} meta={meta} status={status} downloadHref={primary?.url}
    openAction={primary && <SolidWorksFilePreview file={primary} variant="primary" />}
    onAcceptance={onAcceptance} />;
}
