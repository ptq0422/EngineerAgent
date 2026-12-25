import assert from "node:assert/strict";
import test from "node:test";
import { cadAttachmentIds, messageWithReferences } from "../app/lib/cad-attachments.mjs";
import { chatMessages, referencesByMessage } from "../app/lib/chat-history.mjs";

test("only the matching confirmation reuses CAD attachments", () => {
  const form = { metadata: { custom: { workflowClarification: { cadAttachmentIds: ["original"] } } } };
  const message = text => ({ role: "user", content: [{ type: "text", text }] });
  const answer = message("工程确认单答复\nAutoCAD 二维图纸");
  assert.deepEqual(cadAttachmentIds([form, answer], []), ["original"]);
  assert.deepEqual(cadAttachmentIds([form, message("新建另一张图")], []), []);
  assert.deepEqual(cadAttachmentIds([form, answer], [{ attachmentId: "replacement" }]), ["replacement"]);
  assert.deepEqual(cadAttachmentIds([answer], []), []);
});

test("workbook uploads preserve the standalone instruction without losing other references", () => {
  const text = "按新版 Excel 更新当前图纸";
  const file = { kind: "document", path: "上传/M-01.xlsx", label: "M-01.xlsx", attachmentId: "id" };
  const entity = { kind: "entity", handle: "A7" };
  assert.equal(messageWithReferences(text, [file], [file]), text);
  assert.equal(messageWithReferences(text, [file, entity], [file]), messageWithReferences(text, [entity]));
  assert.match(messageWithReferences(text, [file], [{ ...file, attachmentId: "other" }]), /M-01/);
  assert.equal(messageWithReferences(text + "，另改板宽", [file], [file]), text + "，另改板宽");
});

test("all stored messages retain their own references when history is resent", () => {
  const workbook = { kind: "document", path: "外部引用/M15-K.xlsx", label: "M15-K.xlsx", attachmentId: "xlsx-id" };
  const assembly = { kind: "drawing", path: "03_装配/M15-K.SLDASM", label: "M15-K.SLDASM" };
  const user = { id: "user-1", role: "user", content: [{ type: "text", text: "基于参数表完成总装" }] };
  const assistant = { id: "assistant-1", role: "assistant", content: [{ type: "text", text: "完成" }],
    metadata: { custom: { inputReferences: [workbook, assembly], activity: { userMessageId: "user-1" } } } };
  const next = { id: "user-2", role: "user", content: [{ type: "text", text: "现在基于总装添加运动" }] };
  const messages = chatMessages([user, assistant, next]);
  assert.deepEqual(messages[0].references, [workbook, assembly]);
  assert.match(messages[0].content, /M15-K\.xlsx/);
  assert.deepEqual(messages[2].references, undefined);
});

test("legacy adjacent assistant reference records remain associated with their user message", () => {
  const reference = { kind: "document", path: "外部引用/旧版.xlsx", label: "旧版.xlsx" };
  const history = [
    { id: "user-1", role: "user", content: [{ type: "text", text: "读取表格" }] },
    { id: "assistant-1", role: "assistant", content: [{ type: "text", text: "已读取" }],
      metadata: { custom: { inputReferences: [reference] } } },
    { id: "user-2", role: "user", content: [{ type: "text", text: "继续" }] },
  ];
  assert.deepEqual(referencesByMessage(history).get("user-1"), [reference]);
});
