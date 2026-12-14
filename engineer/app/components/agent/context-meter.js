"use client";

import { useEffect, useState } from "react";
import { contextSettings, formatTokens, saveContextSettings, usageDetail } from "../../lib/context-budget";

// 上下文状态条：显示本轮请求实际占用与上限的比例，悬浮看具体 token 与构成，
// 点击切换压缩（优先精简 SolidWorks 工具元数据，它占实测请求的绝大部分）。
export default function ContextMeter({ threadId, usage, onChange }) {
  const [settings, setSettings] = useState(() => contextSettings(threadId));
  const [editing, setEditing] = useState(false);

  useEffect(() => {
    const next = contextSettings(threadId);
    setSettings(next);
    onChange?.(next.compact);
  }, [threadId]);

  function update(next) {
    setSettings(next);
    saveContextSettings(threadId, next);
    onChange?.(next.compact);
  }

  const tokens = usage?.tokens ?? 0;
  const ratio = Math.min(1, tokens / settings.limit);
  const over = tokens > settings.limit;
  const detail = usage
    ? `本轮请求约 ${tokens.toLocaleString("zh-CN")} tokens（上限 ${settings.limit.toLocaleString("zh-CN")}）\n${usageDetail(usage)}`
    : "还没有本轮请求的用量。发送一条消息后显示实际占用。";

  return <div className={`context-meter${over ? " context-meter--over" : ""}${settings.compact ? " context-meter--compact" : ""}`}>
    <button type="button" className="context-meter-bar" title={detail}
      aria-label={`上下文占用 ${tokens} tokens，上限 ${settings.limit}。点击${settings.compact ? "关闭" : "开启"}压缩`}
      aria-pressed={settings.compact} onClick={() => update({ ...settings, compact: !settings.compact })}>
      <span className="context-meter-fill" style={{ width: `${Math.max(ratio * 100, tokens ? 2 : 0)}%` }} />
      <span className="context-meter-text">
        上下文 {formatTokens(tokens)} / {formatTokens(settings.limit)}
        {settings.compact && <em>已压缩</em>}
      </span>
    </button>
    {editing
      ? <input className="context-meter-limit" type="number" min={4000} step={1000} autoFocus
          aria-label="最大上下文 token 数" defaultValue={settings.limit}
          onBlur={event => {
            const value = Number(event.target.value);
            update({ ...settings, limit: Number.isFinite(value) && value >= 4000 ? Math.round(value) : settings.limit });
            setEditing(false);
          }}
          onKeyDown={event => {
            if (event.key === "Enter") event.currentTarget.blur();
            if (event.key === "Escape") setEditing(false);
          }} />
      : <button type="button" className="context-meter-edit" title="设置最大上下文长度"
          aria-label="设置最大上下文长度" onClick={() => setEditing(true)}>上限</button>}
  </div>;
}