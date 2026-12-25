import assert from "node:assert/strict";
import test from "node:test";
import { fitUpstreamContext } from "../app/lib/upstream-context.mjs";

test("external context below the threshold retains long conversation histories", () => {
  const history = Array.from({ length: 40 }, (_, index) => ({ role: index % 2 ? "assistant" : "user", content: `Message ${index}` }));
  history[1].content = " measurement".repeat(190_000);
  const budget = fitUpstreamContext(history);
  assert.equal(budget.messages, history);
  assert.equal(budget.usage.limit, 250_000);
  assert.equal(budget.usage.compacted, undefined);
});

test("external context shortens older history and preserves the current request", () => {
  const system = { role: "system", content: "回答工程问题" };
  const latest = { role: "user", content: "保留装配基准并验证孔径" };
  const history = [system, { role: "user", content: "约束" },
    { role: "assistant", content: " measurement".repeat(205_000) }, latest];
  const budget = fitUpstreamContext(history);
  assert.equal(budget.messages[0], system);
  assert.equal(budget.messages.at(-1), latest);
  assert.match(budget.messages[2].content, /上下文已压缩/);
  assert.equal(budget.usage.compacted, true);
  assert.ok(budget.usage.tokens <= 180_000);
});

test("an oversized latest request stays intact and is flagged by its token count", () => {
  const latest = { role: "user", content: " measurement".repeat(250_001) };
  const budget = fitUpstreamContext([latest]);
  assert.equal(budget.messages[0], latest);
  assert.ok(budget.usage.tokens > budget.usage.limit);
});
