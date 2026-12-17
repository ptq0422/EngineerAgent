import assert from "node:assert/strict";
import test from "node:test";
import { commitConversationDraft, conversationScope, restoreConversations, startConversationDraft,
  updateConversation } from "../app/lib/conversation-state.mjs";

const project = { id: "project", binding: { id: "project-folder" } };
const previous = { id: "previous", name: "旧对话" };
const saved = { current: previous.id, list: [previous], projects: [project] };

test("opening or replacing a draft keeps the conversation list intact", () => {
  const draft = startConversationDraft(saved, "blank");
  assert.equal(draft.current, "blank");
  assert.deepEqual(draft.list, [previous]);
  const projectDraft = startConversationDraft(draft, "project-blank", project.id);
  assert.deepEqual(projectDraft.list, [previous]);
  assert.equal(conversationScope(projectDraft, "blank").thread, undefined);
  assert.equal(conversationScope(projectDraft).binding, project.binding);
});

test("first send saves the existing draft id, project and workspace once", () => {
  const draft = startConversationDraft(saved, "draft", project.id);
  const binding = { id: "specific-folder" };
  const prepared = updateConversation(draft, "draft", item => ({ ...item, binding, cadTemplate: "part.dwt" }));
  const committed = commitConversationDraft(prepared, "draft", "设计定位支架", 8);
  assert.equal(committed.current, "draft");
  assert.equal(committed.draft, null);
  assert.deepEqual(committed.list[1], {
    id: "draft", name: "新对话", title: "设计定位支架", updatedAt: 8, projectId: project.id, binding, cadTemplate: "part.dwt",
  });
  assert.equal(commitConversationDraft(committed, "draft", "重复发送", 9), committed);
});

test("restore keeps blank projects out of the list and recovers a saved first send", () => {
  const draft = startConversationDraft(saved, "draft", project.id);
  assert.deepEqual(restoreConversations(draft, "unused", () => []), draft);
  const createdAt = new Date("2026-12-16T08:00:00Z");
  const restored = restoreConversations(draft, "unused", () => [
    { role: "user", content: [{ type: "text", text: " 设计\n定位支架 " }], createdAt },
  ]);
  assert.equal(restored.current, "draft");
  assert.equal(restored.list.at(-1).title, "设计 定位支架");
  assert.equal(restored.list.at(-1).updatedAt, createdAt.getTime());
  assert.equal(conversationScope(restored).binding, project.binding);
});
