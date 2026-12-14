"use client";

import { useEffect, useId, useState } from "react";
import Button from "../ui/button";
import { contextSettings, formatTokens, saveContextSettings, usageDetail } from "../../lib/context-budget";

// 上下文状态条：发送按钮左侧的一枚小胶囊。悬浮（或点击/聚焦）弹出详情，
// 压缩与上限都在弹窗里操作，胶囊本身只读。
export default function ContextMeter({ threadId, usage, onChange }) {
  const [settings, setSettings] = useState(() => contextSettings(threadId));
  const [open, setOpen] = useState(false);
  const popId = useId();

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

  return <div className={`context-meter${over ? " context-meter--over" : ""}${settings.compact ? " context-meter--compact" : ""}`}>
    <button type="button" className="context-meter-pill" aria-expanded={open} aria-controls={popId}
      aria-label={`上下文占用 ${tokens.toLocaleString("zh-CN")} tokens，上限 ${settings.limit.toLocaleString("zh-CN")}`}
      onClick={() => setOpen(value => !value)}>
      <span className="context-meter-fill" style={{ width: `${Math.max(ratio * 100, tokens ? 3 : 0)}%` }} />
      <span className="context-meter-value">{formatTokens(tokens)}/{formatTokens(settings.limit)}</span>
    </button>
    <div className="context-meter-popover" id={popId} role="dialog" aria-label="上下文用量与设置"
      data-open={open || undefined}>
      <strong>{usage ? `本轮约 ${tokens.toLocaleString("zh-CN")} tokens` : "尚无本轮用量"}</strong>
      <p>{usage ? usageDetail(usage) : "发送一条消息后显示实际占用与构成。"}</p>
      <label>最大上下文
        <input type="number" min={4000} step={1000} value={settings.limit}
          aria-label="最大上下文 token 数"
          onChange={event => {
            const value = Number(event.target.value);
            if (Number.isFinite(value) && value >= 4000) update({ ...settings, limit: Math.round(value) });
          }} />
      </label>
      <Button size="sm" variant={settings.compact ? "secondary" : "primary"} icon="sliders"
        aria-pressed={settings.compact} onClick={() => update({ ...settings, compact: !settings.compact })}>
        {settings.compact ? "关闭压缩" : "压缩上下文"}
      </Button>
      <p className="context-meter-hint">压缩优先精简 SolidWorks 工具元数据，保留你的原话与最近对话。</p>
    </div>
  </div>;
}