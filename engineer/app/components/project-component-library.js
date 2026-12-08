
"use client";

import { useId, useRef, useState } from "react";
import Button from "./ui/button";
import IconButton from "./ui/icon-button";

export default function ProjectComponentLibrary({ binding }) {
  const dialog = useRef(null);
  const title = useId();
  const [data, setData] = useState(null);
  const [query, setQuery] = useState("");
  const [search, setSearch] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [offset, setOffset] = useState(0);

  async function load(term, start) {
    setBusy(true);
    setError("");
    try {
      const params = new URLSearchParams({ action: "project-components", binding, query: term, offset: start });
      const response = await fetch("/api/engineering?" + params);
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || "无法读取项目组件。");
      setData(result);
      setSearch(term);
      setOffset(start);
    } catch (failure) {
      setError(failure.message);
    } finally {
      setBusy(false);
    }
  }

  return <>
    <Button size="sm" variant="ghost" icon="block" aria-haspopup="dialog" onClick={() => {
      dialog.current.showModal();
      if (!busy) void load(query, 0);
    }}>组件库</Button>
    <dialog ref={dialog} className="task-review-dialog" aria-labelledby={title}>
      <div className="task-review-frame">
        <header className="task-review-header">
          <h2 id={title}>AutoCAD 项目组件库</h2>
          <IconButton icon="close" label="关闭组件库" onClick={() => dialog.current.close()} />
        </header>
        <div className="task-review-content">
          <form onSubmit={event => { event.preventDefault(); void load(query.trim(), 0); }}>
            <label>搜索组件 <input type="search" value={query} maxLength={100} onChange={event => setQuery(event.target.value)} /></label>
            <Button size="sm" type="submit" disabled={busy}>搜索</Button>
          </form>
          {busy && <p role="status">正在读取 compenent 组件库…</p>}
          {error && <p role="alert">{error}</p>}
          {!busy && data && <>
            <p>{data.total ? "共 " + data.total + " 项组件" : "未找到项目组件"}</p>
            {data.components.map(component => <details key={component.component_id}>
              <summary>{component.name} · {component.unit}</summary>
              {component.spec && <p>{component.spec}</p>}
              <p>组件 ID <code>{component.component_id}</code></p>
              <p>插入基点 {component.base_point.join(", ")}</p>
              {Object.keys(component.ports).length > 0 && <ul>{Object.entries(component.ports).map(([name, point]) =>
                <li key={name}>{name} · {point.join(", ")}</li>)}</ul>}
            </details>)}
          </>}
        </div>
        {(offset > 0 || data?.next_offset != null) && <footer className="task-review-footer">
          <Button size="sm" disabled={busy || offset === 0} onClick={() => void load(search, Math.max(0, offset - 25))}>上一页</Button>
          <Button size="sm" disabled={busy || data?.next_offset == null} onClick={() => void load(search, data.next_offset)}>下一页</Button>
        </footer>}
      </div>
    </dialog>
  </>;
}
