import Link from "next/link";
import { useEffect, useState } from "react";
import Icon from "../components/ui-icon";
import styles from "./live.module.css";
import { isReference } from "./formats.mjs";

export function liveContext() {
  const query = new URLSearchParams(location.search);
  return Object.fromEntries(["thread", "binding", "task", "part", "source"].filter(key => query.has(key))
    .map(key => [key, query.get(key)]));
}

export default function Files({ state, onAttach }) {
  const [open, toggle] = useState(false);
  const [directory, navigate] = useState("");
  const [data, setData] = useState(null);
  useEffect(() => {
    if (!open) return;
    const abort = new AbortController();
    setData(null);
    fetch("/api/live", { method: "POST", signal: abort.signal, headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "files", context: { ...liveContext(), directory } }),
    }).then(r => r.json()).then(value => { if (!abort.signal.aborted) setData(value); })
      .catch(() => { if (!abort.signal.aborted) setData({ error: "无法读取文件夹" }); });
    return () => abort.abort();
  }, [directory, open, state.busy]);
  function link(source) {
    const { thread, binding } = liveContext();
    return "/live?" + new URLSearchParams({ ...(thread && { thread }), ...(binding && { binding }),
      ...(source && { source }) });
  }
  return <div className={styles.files} onKeyDown={e => { if (e.key === "Escape") toggle(false); }}>
    {open && <div className={styles.dismiss} onClick={() => toggle(false)} />}
    <Link href="/" replace className={styles.toggle} aria-label="返回工作台" title="返回工作台">
      <Icon name="back" />返回
    </Link>
    <button className={styles.toggle} aria-expanded={open} onClick={() => toggle(!open)}>
      <Icon name="folder" />工程文件
    </button>
    {open && <aside className={styles.panel} aria-label="工程文件">
      <strong>{state.filename || "实时建模"}</strong>
      <small>{data?.directory || state.directory}{directory && " / " + directory}</small>
      <nav>
        {directory && <button onClick={() => navigate(directory.split("/").slice(0,-1).join("/"))}>上一级</button>}
        <a href={link()} target="_blank" rel="noopener">新建零件</a>
        <a href="/settings#live-folder" target="_blank" rel="noopener">设置</a>
      </nav>
      <section>
        {!data ? "正在读取…" : data.error || (!data.files?.length && "文件夹为空")}
        {data?.files?.map(entry => {
          const label = <><Icon name={entry.kind === "folder" ? "folder" : "file"} /><span>{entry.name}</span></>;
          if (entry.kind === "folder") return <button key={entry.path} onClick={() => navigate(entry.path)}>{label}</button>;
          if (isReference(entry.name)) return <button key={entry.path} title={"引用 " + entry.name}
            onClick={() => { toggle(false); onAttach(entry, liveContext()); }}>{label}<em>引用</em></button>;
          if (/\.sldprt$/i.test(entry.name) && entry.path !== state.filename)
            return <a key={entry.path} href={link(entry.path)} title="在新页面编辑零件副本" target="_blank" rel="noopener">{label}</a>;
          return <div key={entry.path} aria-current={entry.path === state.filename ? "true" : undefined}>{label}</div>;
        })}
      </section>
    </aside>}
  </div>;
}
