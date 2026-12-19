export const CONTEXT_LIMIT = 200_000;
export const COMPACTION_THRESHOLD = 150_000;
export const COMPACTION_TARGET = 130_000;

export function formatTokens(value) {
  if (!Number.isFinite(value)) return "—";
  return value >= 1000 ? `${Number((value / 1000).toFixed(1))}K` : String(value);
}

const partLabels = {
  instructions: "系统提示", query: "对话与上下文", tool_schemas: "工具定义", tool_results: "工具结果",
};

export function usageDetail(usage) {
  if (!usage?.parts) return "";
  return Object.entries(usage.parts)
    .sort((a, b) => b[1] - a[1])
    .map(([name, tokens]) => `${partLabels[name] ?? name} ${tokens.toLocaleString("zh-CN")}`)
    .join(" · ");
}
