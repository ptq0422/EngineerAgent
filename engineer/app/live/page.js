"use client";

import { useEffect, useRef, useState } from "react";
import ModelPreview from "../components/model-preview";
import styles from "./live.module.css";

async function control(action, session, text) {
  const response = await fetch("/api/live", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ action, session, text }), keepalive: action === "close",
  });
  const body = await response.json();
  if (!response.ok) throw new Error(body.error || body.detail || "连接失败");
  return body;
}

export default function Live() {
  const [state, setState] = useState({});
  const [attempt, retry] = useState(0);
  const [text, setText] = useState("");
  const [error, setError] = useState("");
  const [previewError, setPreviewError] = useState("");
  const input = useRef(null);
  const sending = useRef(false);

  useEffect(() => {
    let disposed = false, stream, id;
    setState({ busy: true, status: "正在准备建模环境…" });
    setError("");
    const close = () => {
      disposed = true;
      stream?.close();
      if (id) control("close", id).catch(() => {});
    };
    // Defer creation across React's development mount/unmount probe.
    const timer = setTimeout(async () => {
      try {
        const initial = await control("start");
        id = initial.session;
        if (disposed) return close();
        setState(initial);
        stream = new EventSource("/api/live?session=" + id);
        stream.onmessage = event => {
          const update = JSON.parse(event.data);
          setState(update);
          if (update.failed) stream.close();
        };
        stream.onerror = () => {
          if (stream.readyState === EventSource.CLOSED) {
            setState(old => ({ ...old, failed: true, busy: false, status: "连接已断开" }));
          }
        };
      } catch (e) {
        if (!disposed) setState({ failed: true, status: e.message });
      }
    }, 0);
    window.addEventListener("pagehide", close);
    return () => {
      clearTimeout(timer);
      window.removeEventListener("pagehide", close);
      close();
    };
  }, [attempt]);

  async function send(stop = false) {
    if (state.failed) return retry(n => n + 1);
    if (!state.session || sending.current) return;
    const query = text.trim();
    if (!stop && !query) return;
    sending.current = true;
    setError("");
    try {
      await control(stop ? "stop" : "send", state.session, query);
      if (!stop) setText(value => value === text ? "" : value);
    } catch (e) { setError(e.message); }
    finally { sending.current = false; input.current?.focus(); }
  }

  const mesh = state.mesh && `/api/live?session=${state.session}&mesh=${state.mesh}`;
  const stop = state.busy && !text.trim() && !state.failed;
  const status = error || previewError || state.status;
  return <main className={styles.page}>
    <ModelPreview url={mesh} format="stl" live rememberView onStatusChange={setPreviewError} />
    <form className={styles.bar} onSubmit={e => { e.preventDefault(); send(stop); }}>
      <div className={styles.field}>
        {status && <span role="status" title={status}>{status}</span>}
        <input ref={input} autoFocus aria-label="建模指令" autoComplete="off"
          value={text} maxLength={4000} onChange={e => setText(e.target.value)}
          onKeyDown={e => {
            if (e.nativeEvent.isComposing) return;
            if (e.key === "Escape" && state.busy) send(true);
            if (e.key === "Enter" && !text.trim() && !state.failed) e.preventDefault();
          }}
          placeholder={state.failed ? "按回车新建会话" : "描述你想创建或修改的模型…"} />
      </div>
      <button type="submit" disabled={!state.failed && (!state.session || (!stop && !text.trim()))}
        aria-label={state.failed ? "重新连接" : stop ? "停止执行" : "发送指令"}>
        <svg width="21" height="21" viewBox="0 0 24 24" aria-hidden="true">
          {stop ? <rect x="6" y="6" width="12" height="12" rx="2" fill="currentColor" />
            : <path d="M12 20V4M5 11l7-7 7 7" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" />}
        </svg>
      </button>
    </form>
  </main>;
}
