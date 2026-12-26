"use client";

import Link from "next/link";

import { useEffect, useRef, useState } from "react";
import Icon from "./ui-icon";

const apps = [
  ["cad", "AutoCAD", "drawing"], ["wps", "WPS", "file"], ["solidworks", "SolidWorks", "block"],
];
const labels = {
  connected: "已连接", running: "已运行 · 待连接", starting: "启动中",
  stopped: "未启动", unavailable: "未找到安装", unknown: "待检测",
};

export default function DesktopApps() {
  const menu = useRef(null);
  const [open, setOpen] = useState(false);
  const [states, setStates] = useState({});
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const connected = apps.filter(([id]) => states[id]?.state === "connected").length;

  async function update(app, signal = AbortSignal.timeout(9000)) {
    const response = await fetch("/api/desktop-apps", app ? {
      method: "POST", signal, headers: { "Content-Type": "application/json" }, body: JSON.stringify({ app }),
    } : { cache: "no-store", signal });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "暂时无法检查桌面软件。");
    setStates(data.apps);
    setError("");
  }

  useEffect(() => {
    const controller = new AbortController();
    const refresh = () => void update(undefined, AbortSignal.any([controller.signal, AbortSignal.timeout(9000)]))
      .catch(err => { if (!controller.signal.aborted) { setError(err.message); setStates({}); } });
    refresh();
    const timer = open ? setInterval(refresh, 6000) : undefined;
    return () => { controller.abort(); clearInterval(timer); };
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const element = menu.current;
    const dismiss = event => {
      if (!element.contains(event.target)) element.open = false;
    };
    const escape = event => {
      if (event.key !== "Escape" || !element.open) return;
      element.open = false;
      element.querySelector("summary").focus();
    };
    document.addEventListener("pointerdown", dismiss);
    document.addEventListener("focusin", dismiss);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("pointerdown", dismiss);
      document.removeEventListener("focusin", dismiss);
      document.removeEventListener("keydown", escape);
    };
  }, [open]);

  async function start(app) {
    setBusy(app);
    try { await update(app); }
    catch (err) { setError(err.message); }
    finally { setBusy(""); }
  }

  return <details ref={menu} className="desktop-apps" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary className="icon-label" aria-label={`桌面软件 ${connected}/${apps.length}`} title="桌面软件连接">
      <Icon name="monitor" /><span className="desktop-label">桌面软件</span>
      <span className="desktop-count" data-connected={connected > 0} title={`${connected} 个软件已连接`}>{connected}/{apps.length}</span>
      <Icon name="down" />
    </summary>
    <div className="desktop-apps-panel" aria-label="桌面软件连接">
      <div className="desktop-panel-heading"><strong>桌面软件</strong>
        <button className="icon-label" type="button" aria-label="刷新软件状态" title="刷新软件状态"
          disabled={Boolean(busy)} onClick={() => void update().catch(err => setError(err.message))}><Icon name="refresh" /></button>
      </div>
      <ul>{apps.map(([id, name, icon]) => {
        const state = states[id]?.state || "unknown";
        return <li key={id}>
          <span className="desktop-app-icon"><Icon name={icon} /></span>
          <div><strong>{name}</strong><small className={`desktop-status ${state}`}><span aria-hidden="true" />{labels[state]}</small></div>
          <button type="button" aria-label={`启动 ${name}`} disabled={Boolean(busy) || !states[id]?.canStart}
            onClick={() => void start(id)}>{state === "starting" || busy === id ? "启动中" : "启动"}</button>
        </li>;
      })}</ul>
      <Link className="icon-label" href="/settings#solidworks-instances">管理 SolidWorks 实例</Link>
      {error && <small role="alert">{error}</small>}
    </div>
  </details>;
}
