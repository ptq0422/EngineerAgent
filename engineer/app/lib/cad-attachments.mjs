// Uploaded workbooks already travel in attachmentIds and workspace.files.
// Keep reference chips for display without turning them into extra instructions.
export function messageWithReferences(text, refs, uploads = []) {
  const inline = refs?.filter(ref => !(ref.kind === "document" && ref.attachmentId &&
    /\.xlsx$/i.test(ref.path) && uploads.some(file =>
      file.attachmentId === ref.attachmentId && file.path === ref.path)));
  return inline?.length ? `${text}\n\n引用（文件路径与图元句柄）：${JSON.stringify(inline)}` : text;
}

// Reuse workbook references only for the answer to this specific confirmation.
export function cadAttachmentIds(messages, attachments) {
  const previous = messages.at(-2)?.metadata?.custom?.workflowClarification;
  const answering = messages.at(-1)?.content.some(part =>
    part.type === "text" && part.text.startsWith("工程确认单答复\n"));
  const attachmentIds = attachments.map(file => file.attachmentId).filter(Boolean);
  if (answering && previous?.cadAttachmentIds && !attachmentIds.length) {
    attachmentIds.push(...previous.cadAttachmentIds);
  }
  return attachmentIds;
}
