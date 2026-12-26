import { messageWithReferences } from "./cad-attachments.mjs";

export function referencesByMessage(messages, recorded = new Map()) {
  const replies = new Map();
  for (const message of messages) {
    const meta = message.role === "assistant" && message.metadata?.custom;
    if (meta?.activity?.userMessageId && meta.inputReferences) {
      replies.set(meta.activity.userMessageId, meta.inputReferences);
    }
  }
  const references = new Map();
  for (const [index, message] of messages.entries()) {
    if (message.role !== "user") continue;
    const next = messages[index + 1];
    const legacy = next?.role === "assistant" && !next.metadata?.custom?.activity?.userMessageId
      ? next.metadata?.custom?.inputReferences : undefined;
    const saved = recorded.get(message.id) ?? message.metadata?.custom?.inputReferences ??
      replies.get(message.id) ?? legacy;
    if (saved) references.set(message.id, saved);
  }
  return references;
}

export function chatMessages(messages, references = referencesByMessage(messages), currentUploads = []) {
  const currentUserId = messages.findLast(message => message.role === "user")?.id;
  return messages.filter(message => ["user", "assistant"].includes(message.role)).map(message => {
    const text = message.content.filter(part => part.type === "text").map(part => part.text).join("\n");
    const refs = message.role === "user" ? references.get(message.id) : undefined;
    return {
      role: message.role,
      content: messageWithReferences(text, refs?.filter(ref => !ref.wpsRole), message.id === currentUserId ? currentUploads : []),
      cadId: message.metadata?.custom?.cadId,
      ...(message.role === "user" && { requestId: message.id, references: refs }),
    };
  });
}

export function readStoredMessages(threadId) {
  try {
    const messages = JSON.parse(localStorage.getItem(`engineering-chat:thread:${threadId}`) ?? "[]");
    return Array.isArray(messages) ? messages : [];
  } catch {
    return [];
  }
}

export function readStoredConversation(threadId) {
  const messages = readStoredMessages(threadId);
  const references = referencesByMessage(messages);
  return messages.filter(message => ["user", "assistant"].includes(message.role)).map(message => ({
    role: message.role,
    content: message.content.filter(part => part.type === "text").map(part => part.text).join("\n"),
    ...(message.role === "user" && references.has(message.id) ? { references: references.get(message.id) } : {}),
  }));
}
