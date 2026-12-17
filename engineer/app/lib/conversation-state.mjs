export const conversationsKey = "engineering-chat:conversations";

export function conversationScope(state, threadId = state?.current) {
  const thread = state?.draft?.id && state.draft.id === threadId
    ? state.draft : state?.list?.find(item => item.id === threadId);
  const project = state?.projects?.find(item => item.id === thread?.projectId);
  return { thread, project, binding: thread?.binding ?? project?.binding };
}

export function startConversationDraft(state, id, projectId = null) {
  return { ...state, current: id, draft: { id, name: "新对话", projectId } };
}

export function restoreConversations(state, draftId, readHistory) {
  const list = state?.list ?? [];
  const draft = state?.draft ?? null;
  const projects = Array.isArray(state?.projects) ? state.projects : [];
  const restored = { current: state?.current, list, draft, projects };
  if (!conversationScope(restored).thread) return startConversationDraft(restored, draftId);
  const firstMessage = draft && readHistory(draft.id).find(message => message.role === "user");
  return firstMessage ? commitConversationDraft(restored, draft.id, conversationTitle(firstMessage),
    firstMessage.createdAt.getTime() || Date.now()) : restored;
}

export function conversationTitle(message) {
  return message?.content.filter(part => part.type === "text")
    .map(part => part.text).join(" ").replace(/\s+/g, " ").trim().slice(0, 60);
}

export function updateConversation(state, id, update) {
  if (state.draft?.id === id) return { ...state, draft: update(state.draft) };
  return { ...state, list: state.list.map(thread => thread.id === id ? update(thread) : thread) };
}

export function commitConversationDraft(state, id, title, updatedAt) {
  if (state.draft?.id !== id) return state;
  const thread = { ...state.draft, ...(title && { title }), updatedAt };
  return { ...state, draft: null, list: [...state.list, thread] };
}
