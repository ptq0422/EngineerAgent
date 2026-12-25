"use client";

import { COMPACTION_TARGET, COMPACTION_THRESHOLD, CONTEXT_LIMIT, formatTokens, usageDetail } from "../../lib/context-budget.mjs";

export default function ContextMeter({ usage }) {
  const tokens = usage?.tokens ?? 0;
  const limit = usage?.limit ?? CONTEXT_LIMIT;
  const ratio = Math.min(1, tokens / limit);
  const label = [
    usage ? `最近一次模型请求约 ${tokens.toLocaleString("zh-CN")} tokens` : "尚无上下文用量",
    `上限 ${formatTokens(limit)}，超过 ${formatTokens(COMPACTION_THRESHOLD)} 时尝试压缩至 ${formatTokens(COMPACTION_TARGET)}`,
    usage?.compacted && "本轮已自动压缩",
    usageDetail(usage),
  ].filter(Boolean).join(" · ");

  return <div className={`context-meter${usage?.compacted ? " context-meter--compact" : ""}`} role="img" aria-label={label} title={label}>
    <svg viewBox="0 0 20 20" fill="none" strokeWidth="2.5" aria-hidden="true">
      <circle cx="10" cy="10" r="7.5" className="context-meter-track" />
      <circle cx="10" cy="10" r="7.5" className="context-meter-value" pathLength="100" strokeDasharray={`${ratio * 100} 100`} />
    </svg>
    <span>{formatTokens(usage?.tokens)}/{formatTokens(limit)}</span>
  </div>;
}
