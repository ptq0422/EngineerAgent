import assert from "node:assert/strict";
import test from "node:test";
import { cadAttachmentIds, messageWithReferences } from "../app/lib/cad-attachments.mjs";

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
