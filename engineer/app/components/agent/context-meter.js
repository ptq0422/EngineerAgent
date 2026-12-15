"use client";

import { useEffect, useId, useRef, useState } from "react";
import Button from "../ui/button";
import { contextSettings, formatTokens, saveContextSettings, usageDetail } from "../../lib/context-budget";

// 用量环保留精确读数，点击或键盘打开后可设置压缩与上限。
export default function ContextMeter({ threadId, usage, onChange }) {
  const [settings, setSettings] = useState(() => contextSettings(threadId));
  const [open, setOpen] = useState(false);
  const popId = useId();
  const trigger = useRef(null);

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

  return <div className={`context-meter${over ? " context-meter--over" : ""}${settings.compact ? " context-meter--compact" : ""}`}
    onBlur={event => { if (!event.currentTarget.contains(event.relatedTarget)) setOpen(false); }}
    onKeyDown={event => {
      if (event.key === "Escape" && open) {
        event.stopPropagation();
        setOpen(false);
        trigger.current?.focus();
      }
    }}>
    <button type="button" className="context-meter-pill" ref={trigger} aria-expanded={open} aria-controls={popId}
      title={`上下文 ${formatTokens(tokens)} / ${formatTokens(settings.limit)} · 点击设置`}
      aria-label={`上下文占用 ${tokens.toLocaleString("zh-CN")} tokens，上限 ${settings.limit.toLocaleString("zh-CN")}`}
      onClick={() => setOpen(value => !value)}>
      <svg viewBox="0 0 20 20" fill="none" strokeWidth="2.5" aria-hidden="true">
        <circle cx="10" cy="10" r="7.5" className="context-meter-track" />
        <circle cx="10" cy="10" r="7.5" className="context-meter-value" pathLength="100" strokeDasharray={`${ratio * 100} 100`} />
      </svg>
      <span>{formatTokens(tokens)}/{formatTokens(settings.limit)}</span>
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
