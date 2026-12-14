export const DEFAULT_CONTEXT_LIMIT = 64_000;
const settingsKey = threadId => `engineering-chat:context:${threadId}`;

export function contextSettings(threadId) {
  try {
    const stored = JSON.parse(localStorage.getItem(settingsKey(threadId)) ?? "{}");
    return {
      limit: Number.isFinite(stored.limit) && stored.limit >= 4000 ? stored.limit : DEFAULT_CONTEXT_LIMIT,
      compact: stored.compact === true,
    };
  } catch { return { limit: DEFAULT_CONTEXT_LIMIT, compact: false }; }
}

export function saveContextSettings(threadId, settings) {
  try { localStorage.setItem(settingsKey(threadId), JSON.stringify(settings)); } catch {}
}

export function formatTokens(value) {
  if (!Number.isFinite(value)) return "—";
  return value >= 1000 ? `${(value / 1000).toFixed(1)}k` : String(value);
}

const partLabels = {
  instructions: "系统提示", query: "对话与上下文", tool_schemas: "工具 schema",
};

export function usageDetail(usage) {
  if (!usage?.parts) return "";
  return Object.entries(usage.parts)
    .sort((a, b) => b[1] - a[1])
    .map(([name, tokens]) => `${partLabels[name] ?? name} ${tokens.toLocaleString("zh-CN")}`)
    .join(" · ");
}