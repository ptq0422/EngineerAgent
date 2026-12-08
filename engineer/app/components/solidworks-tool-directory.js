
"use client";

import { useId, useRef, useState } from "react";
import Button from "./ui/button";
import IconButton from "./ui/icon-button";

export default function SolidWorksToolDirectory() {
  const dialog = useRef(null);
  const title = useId();
  const [tools, setTools] = useState(null);
  const [filter, setFilter] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function load() {
    setBusy(true);
    setError("");
    try {
      const response = await fetch("/api/engineering?action=solidworks-tools");
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || "无法读取 SolidWorks MCP 工具。");
      setTools(data.tools);
    } catch (failure) {
      setError(failure.message);
    } finally {
      setBusy(false);
    }
  }

  const query = filter.trim().toLowerCase();
  const visible = (tools || []).filter(tool =>
    (tool.name + " " + tool.description).toLowerCase().includes(query));
  return <>
    <Button type="button" size="sm" variant="ghost" icon="block" aria-haspopup="dialog"
      onClick={() => { dialog.current.showModal(); if (!tools && !busy) void load(); }}>SolidWorks 工具</Button>
    <dialog ref={dialog} className="task-review-dialog solidworks-tool-dialog" aria-labelledby={title}>
      <div className="task-review-frame">
        <header className="task-review-header">
          <h2 id={title}>SolidWorks MCP 工具</h2>
          <IconButton icon="close" label="关闭 SolidWorks 工具" onClick={() => dialog.current.close()} />
        </header>
        <div className="task-review-content">
          {busy && <p role="status">正在读取本机工具目录…</p>}
          {error && <p role="alert">{error} <Button size="sm" onClick={load}>重试</Button></p>}
          {tools && <>
            <label>查找工具 <input type="search" value={filter} onChange={event => setFilter(event.target.value)} /></label>
            <small>{visible.length} / {tools.length} 项</small>
            {visible.map(tool => <details key={tool.name}>
              <summary><code>{tool.name}</code></summary>
              <p>{tool.description}</p>
              <pre className="solidworks-tool-schema">{JSON.stringify(tool.schema, null, 2)}</pre>
            </details>)}
          </>}
        </div>
      </div>
    </dialog>
  </>;
}
