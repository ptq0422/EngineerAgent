"use client";

import { useEffect, useRef, useState } from "react";
import { useReferences } from "./references";
import ModelPreview from "../components/model-preview";
import Icon from "../components/ui-icon";
import { WebReferences } from "../components/web-reference";
import ContextMeter from "../components/agent/context-meter";
import { readStoredConversation } from "../lib/chat-history.mjs";
import styles from "./live.module.css";
import Files, { liveContext } from "./files";

const labels = { face: "面", edge: "边", vertex: "顶点", point: "点" };
const empty = [];

function startContext() {
  const context = liveContext();
  const saved = window.history.state?.livePart;
  if (saved?.url === location.href) {
    delete context.task;
    delete context.part;
    context.source = saved.filename;
  }
  let messages;
  if (context.thread) {
    messages = readStoredConversation(context.thread).map(({ role, content }) => ({ role, content }));
  }
  return { context, messages };
}

async function control(action, session, text, selection, attachments, webSearch) {
  let modelProfile;
  if (action === "send") {
    try { modelProfile = localStorage.getItem("engineering-chat:last-connection"); } catch {}
  }
  const images = attachments?.filter(item => item.data);
  const documents = attachments?.filter(item => !item.data);
  const picks = selection?.map(({mesh, face, kind, point}) => ({mesh, face, kind, point}));
  const response = await fetch("/api/live", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ action, session, text, picks, images, documents, modelProfile, webSearch, ...(action === "start" && startContext()) }),
    keepalive: action === "close",
  });
  const body = await response.json();
  if (!response.ok) throw new Error(body.error || body.detail || "连接失败");
  return body;
}

export default function Live() {
  const [state, setState] = useState({});
  const [attempt, retry] = useState(0);
  const [webSearch, setWebSearch] = useState(true);
  const [text, setText] = useState("");
  const [picked, select] = useState(empty);
  const [messages, setMessages] = useState([]);
  const sequence = useRef(0);
  const picks = picked[0]?.mesh === state.mesh ? picked : empty;
  const [error, setError] = useState("");
  const [previewError, setPreviewError] = useState("");
  const input = useRef(null);
  const sending = useRef(false);
  const refs = useReferences(input, setError);
  const hasInput = text.trim() || refs.items.length;
  useEffect(() => {
    if (!picks.length || !state.session || state.busy) return;
    const timer = setTimeout(() => control("inspect", state.session, "", picks).catch(() => {}), 120);
    return () => clearTimeout(timer);
  }, [picks, state.session, state.busy]);

  function choose(value, append) {
    setError("");
    if (!value) select(empty);
    else if (!append) select([value]);
    else if (picks.some(p => p.key === value.key)) select(picks.filter(p => p.key !== value.key));
    else if (picks.length < 12) select([...picks, value]);
    else setError("一次最多选择 12 个对象");
    input.current?.focus();
  }

  useEffect(() => {
    let disposed = false, stream, id;
    setState({ busy: true, status: "正在准备建模环境…" });
    setMessages([]);
    select(empty);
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
          if (disposed) return;
          const update = JSON.parse(event.data);
          setState(update);
          if (update.saved && update.filename && window.history.state?.livePart?.filename !== update.filename) {
            // Keep refresh/reconnect tied to this tab's last saved copy, never the global /live URL.
            window.history.replaceState({ ...window.history.state,
              livePart: { url: location.href, filename: update.filename } }, "");
          }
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
    if (!state.session || sending.current || refs.loading) return;
    const query = text.trim() || (refs.hasDocuments ? "根据所附文档和参数建模" : refs.items.length ? "根据参考图建模" : "");
    if (!stop && !query) return;
    sending.current = true;
    setError("");
    try {
      await control(stop ? "stop" : "send", state.session, stop ? "" : query, stop ? undefined : picks, stop ? undefined : refs.items, webSearch);
      if (!stop) {
        const message = { id: ++sequence.current, query, attachments: refs.items, kind: picks.map(p => labels[p.kind]).join("·") };
        setMessages(items => [...items.slice(-4), message]);
        setText(value => value === text ? "" : value);
        refs.clear(refs.items);
        select(empty);
      }
    } catch (e) { setError(e.message); }
    finally { sending.current = false; input.current?.focus(); }
  }

  const mesh = state.mesh && `/api/live?session=${state.session}&mesh=${state.mesh}`;
  const recent = [...(state.restored || []).map((query, i) => ({ id: "saved-" + i, query })), ...messages].slice(-5);
  const stop = state.busy && !hasInput && !state.failed;
  const status = (refs.loading && "正在读取附件…") || error || previewError || state.status || (state.mesh && !state.native ? "简化预览，暂不支持点选" : "");
  return <main className={styles.page} onDragOver={e => e.preventDefault()} onDrop={refs.onDrop}>
    <ModelPreview url={mesh} format="stl" live rememberView onStatusChange={setPreviewError}
      selected={picks} onSelect={choose} />
    <Files state={state} onAttach={refs.fromFolder} />
    <ol className={styles.messages} aria-label="最近指令">
      {recent.map(m => <li key={m.id} title={m.query}>
        {m.attachments?.map((item,i) => <button key={i} type="button" title={"再次引用 " + item.name}
          onClick={() => refs.reuse([item])}>
          {item.data ? <><img src={"data:image/jpeg;base64," + item.data} alt="" />参考图</> : item.name}
        </button>)}
        {m.kind && <b>{m.kind}</b>}{m.query}
      </li>)}
    </ol>
    <form className={styles.bar} onSubmit={e => { e.preventDefault(); send(stop); }}>
      <div className={styles.sources}><WebReferences sources={state.webSources} /></div>
      {refs.button}
      <button type="button" className={styles.attach} aria-label="联网搜索" aria-pressed={webSearch}
        title={webSearch ? "联网搜索已开启，按需搜索" : "开启后按需联网搜索"}
        onClick={() => setWebSearch(value => !value)}><Icon name="web" /></button>
      {refs.strip}
      <div className={styles.field}>
        {picks.length > 0 && <div className={styles.picks}>
          {picks.map((p,i) => <button type="button" key={p.key} title={p.point.join(", ")+" mm · 点击移除"}
            onClick={() => choose(p,true)}>{i+1} {labels[p.kind]} ×</button>)}
          {picks.length === 1 && <small>Ctrl 多选 · Alt 取点 · Esc 清空</small>}
        </div>}
        {status && <span role="status" title={status}>{status}</span>}
        <input ref={input} autoFocus aria-label="建模指令" autoComplete="off"
          value={text} maxLength={4000} onChange={e => setText(e.target.value)}
          onKeyDown={e => {
            if (e.nativeEvent.isComposing) return;
            if (e.key === "Escape") { if (picks.length) select(empty); else if (state.busy) send(true); }
            if (e.key === "Enter" && !hasInput && !state.failed) e.preventDefault();
          }}
          placeholder={state.failed ? "按回车重试" : refs.hasDocuments ? "指定型号、参数或要修改的部位…" : refs.items.length ? "描述如何使用参考图…" : picks.length > 1 ? "例如，在面 1 和面 2 之间添加连接梁…" : picks.length ? "描述相对位置、尺寸或修改方式…" : "描述模型，或添加参数文档和图片…"} />
      </div>
      {state.contextUsage && <ContextMeter usage={state.contextUsage} />}
      <button type="submit" disabled={!state.failed && (refs.loading || !state.session || (!stop && !hasInput))}
        aria-label={state.failed ? "重新连接" : stop ? "停止执行" : "发送指令"}>
        <svg width="21" height="21" viewBox="0 0 24 24" aria-hidden="true">
          {stop ? <rect x="6" y="6" width="12" height="12" rx="2" fill="currentColor" />
            : <path d="M12 20V4M5 11l7-7 7 7" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" />}
        </svg>
      </button>
    </form>
  </main>;
}
