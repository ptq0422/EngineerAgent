import { Tiktoken } from "js-tiktoken/lite";
import ranks from "js-tiktoken/ranks/cl100k_base";
import { COMPACTION_TARGET, COMPACTION_THRESHOLD, CONTEXT_LIMIT } from "./context-budget.mjs";

const marker = "\n[上下文已压缩，省略部分原文]\n";
let tokenizer;

export function fitUpstreamContext(messages, extra) {
  tokenizer ??= new Tiktoken(ranks);
  const encode = value => tokenizer.encode(value, [], []);
  const encoded = messages.map(message => ({ message, tokens: encode(message.content) }));
  const supplemental = extra ? encode(JSON.stringify(extra)).length : 0;
  const measure = entries => {
    const parts = { query: supplemental };
    for (const { message, tokens } of entries) {
      const name = message.role === "system" ? "instructions" : "query";
      parts[name] = (parts[name] ?? 0) + tokens.length + 12;
    }
    return { tokens: 8 + Object.values(parts).reduce((sum, n) => sum + n, 0), parts, limit: CONTEXT_LIMIT };
  };
  const before = measure(encoded);
  if (before.tokens <= COMPACTION_THRESHOLD) return { messages, usage: before };

  const firstUser = messages.findIndex(message => message.role === "user");
  const lastUser = messages.findLastIndex(message => message.role === "user");
  const markerSize = encode(marker).length;
  let result = encoded;
  let after = before;
  for (const level of [1, 2]) {
    result = encoded.flatMap((entry, index) => {
      const { message, tokens } = entry;
      if (message.role === "system" || index >= lastUser) return [entry];
      if (level === 2 && index !== firstUser && index < lastUser - 18) return [];
      const important = index === firstUser || index >= lastUser - 5;
      const limit = important ? (level === 1 ? 8000 : 4000) : (message.role === "user" ? 1500 : 768);
      if (tokens.length <= limit) return [entry];
      const tail = Math.floor((limit - markerSize) / 4);
      const content = tokenizer.decode(tokens.slice(0, limit - markerSize - tail)) + marker + tokenizer.decode(tokens.slice(-tail));
      return [{ message: { ...message, content }, tokens: encode(content) }];
    });
    after = measure(result);
    if (after.tokens <= COMPACTION_TARGET) break;
  }
  return { messages: result.map(entry => entry.message),
    usage: { ...after, compacted: after.tokens < before.tokens, tokensBefore: before.tokens } };
}
