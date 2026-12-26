import test from "node:test";
import assert from "node:assert/strict";
import { chatMessages, referencesByMessage } from "../app/lib/chat-history.mjs";
import { withWpsDefault, wpsContext } from "../app/lib/wps-references.mjs";

test("explicit reference wins, does not inject WPS metadata into prompt, and survives retry", () => {
  const refs = withWpsDefault([{kind:"document", wpsRole:"template", wpsId:"chosen"},
    {kind:"document", wpsRole:"task", wpsId:"source"}], "bound");
  const messages = [{id:"m", role:"user", content:[{type:"text",text:"编制验收报告"}], metadata:{custom:{inputReferences:refs}}}];
  assert.equal(chatMessages(messages)[0].content, "编制验收报告");
  const saved = referencesByMessage(messages).get("m");
  assert.deepEqual(JSON.parse(JSON.stringify(wpsContext(saved))), {templateId:"chosen", taskIds:["source"]});
});

test("ignore is per message, new conversations start unbound", () => {
  assert.equal(wpsContext(withWpsDefault([{wpsRole:"ignore"}], "bound")), undefined);
  assert.equal(wpsContext(withWpsDefault([], "bound")).threadTemplateId, "bound");
  assert.equal(wpsContext(withWpsDefault([], "")), undefined);
});

test("a revision identifies its base separately from a referenced WPS report", () => {
  const ctx = wpsContext([{wpsRole:"base", wpsId:"base-doc"}, {wpsRole:"task", wpsId:"reference-doc"}]);
  assert.equal(ctx.baseId, "base-doc");
  assert.deepEqual(ctx.taskIds, ["reference-doc"]);
});
