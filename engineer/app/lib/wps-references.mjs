export function withWpsDefault(refs, templateId) {
  if (!templateId || refs.some(ref => ref.wpsRole === "template" || ref.wpsRole === "ignore")) return refs;
  return [...refs, { kind: "document", wpsRole: "default", wpsId: templateId, label: "对话 WPS 模板" }];
}

export function wpsContext(refs) {
  const templateId = refs.find(ref => ref.wpsRole === "template")?.wpsId;
  const threadTemplateId = refs.find(ref => ref.wpsRole === "default")?.wpsId;
  const baseId = refs.find(ref => ref.wpsRole === "base")?.wpsId;
  const taskIds = refs.filter(ref => ref.wpsRole === "task").map(ref => ref.wpsId);
  return templateId || threadTemplateId || baseId || taskIds.length ? { templateId, threadTemplateId, baseId, taskIds } : undefined;
}
