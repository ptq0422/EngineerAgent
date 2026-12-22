
"use client";

import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import Button from "./ui/button";
import Icon from "./ui-icon";
import { engineering } from "../lib/engineering-client";
import styles from "./cad-component-library.module.css";

const origins = { components: "内置", custom: "用户", project: "当前项目", designcenter: "AutoCAD 示例" };
const filters = [["", "全部"], ["components", origins.components], ["custom", origins.custom]];

function Drawing({ component, large = false }) {
  const svg = useRef(null);
  const preview = component.preview;
  useLayoutEffect(() => {
    const node = svg.current;
    if (!node) return;
    // SVG computes exact extents for arcs, text and arbitrary drawing units.
    function fit() {
      const { x, y, width, height } = node.firstElementChild.getBBox();
      if (!width && !height) return;
      const padding = Math.max(width, height) * (large ? 0.09 : 0.13);
      // getBBox is local to the group, before the CAD Y-axis inversion.
      node.setAttribute("viewBox", [x - padding, -y - height - padding, width + 2 * padding, height + 2 * padding].join(" "));
    }
    fit();
    const observer = new ResizeObserver(fit);
    observer.observe(node);
    return () => observer.disconnect();
  }, [preview, large]);
  return <span className={styles.drawing}>
    {preview ? <svg ref={svg} role="img" aria-label={component.name + " 图块预览"}>
      <g transform="scale(1 -1)" fill="currentColor">
        <path d={preview.lines} fill="none" stroke="currentColor" vectorEffect="non-scaling-stroke"
          strokeWidth={large ? 1.65 : 1.15} strokeLinejoin="round" strokeLinecap="round" />
        <path d={preview.fills} />
        {preview.labels.map((label, i) => <text key={i} textAnchor={label.anchor} fontSize={label.height}
          transform={`translate(${label.x} ${label.y}) rotate(${label.rotation}) scale(1 -1)`}>{label.text}</text>)}
      </g>
    </svg> : <span>暂无图形预览</span>}
    {preview?.partial && <small>部分图元未显示</small>}
  </span>;
}

function ComponentViewer({ items, index, select, copy, message }) {
  const viewer = useRef(null);
  const component = items[index];
  const title = useId();
  useLayoutEffect(() => {
    const node = viewer.current;
    node.showModal();
    return () => node.close();
  }, []);
  function step(delta) {
    const next = items[index + delta];
    if (next) select(next.component_id);
  }
  return <dialog ref={viewer} className={`${styles.dialog} ${styles.viewer}`} aria-labelledby={title}
    onCancel={() => select(null)} onKeyDown={event => {
      if (event.key === "ArrowLeft") step(-1);
      if (event.key === "ArrowRight") step(1);
    }}>
    <header className={styles.header}>
      <h2 id={title}>{component.name}</h2>
      <div className={styles.pagination}>
        <button type="button" className={styles.pageButton} aria-label="上一个组件" disabled={!index} onClick={() => step(-1)}><Icon name="chevron" /></button>
        <span className={styles.count}>{index + 1} / {items.length}</span>
        <button type="button" className={styles.pageButton} aria-label="下一个组件" disabled={index === items.length - 1} onClick={() => step(1)}><Icon name="chevron" /></button>
      </div>
      <button type="button" className={styles.close} aria-label="关闭图块预览" onClick={() => select(null)}><Icon name="close" /></button>
    </header>
    <Drawing component={component} large />
    <div className={styles.info}>
      <dl className={styles.details}>
        <div><dt>来源</dt><dd>{origins[component.library]} · {component.source_ref}</dd></div>
        <div><dt>图块名</dt><dd>{component.block_name}</dd></div>
        {component.spec && <div><dt>规格</dt><dd>{component.spec}</dd></div>}
        <div><dt>单位</dt><dd>{component.unit === "unitless" ? "未设置" : component.unit}</dd></div>
        <div><dt>插入基点</dt><dd>{component.base_point.join(", ")}</dd></div>
        {Object.entries(component.ports).map(([name, point]) => <div key={name}><dt>{name}</dt><dd>{point.join(", ")}</dd></div>)}
      </dl>
      <footer>
        <span className={styles.count}>ID <code>{component.component_id}</code></span>
        <button className={styles.primary} type="button" onClick={() => void copy(component)}><Icon name="copy" />复制引用</button>
      </footer>
      {message && <span role="status" className={styles.toast}>{message}</span>}
    </div>
  </dialog>;
}

export default function CadComponentLibrary({ binding = null }) {
  const [selected, setSelected] = useState(null);
  const dialog = useRef(null);
  const list = useRef(null);
  const session = useRef(0);
  const title = useId();
  const uploadId = useId();
  const reportId = useId();
  const [data, setData] = useState(null);
  const [query, setQuery] = useState("");
  const [search, setSearch] = useState("");
  const [library, setLibrary] = useState("");
  const [error, setError] = useState("");
  const [feedback, setFeedback] = useState("");
  const [report, setReport] = useState(null);
  const [reportOpen, setReportOpen] = useState(false);
  const [uploadOpen, setUploadOpen] = useState(false);
  const [busy, setBusy] = useState("");
  const pageSize = data?.page_size || 25;
  const offset = data?.offset || 0;
  const pages = Math.max(1, Math.ceil((data?.total ?? 0) / pageSize));
  const currentPage = Math.floor(offset / pageSize) + 1;
  const index = data?.components.findIndex(item => item.component_id === selected) ?? -1;
  const componentCount = data?.components.length ?? 0;

  useEffect(() => {
    if (!feedback) return;
    const timeout = window.setTimeout(() => setFeedback(""), 4500);
    return () => window.clearTimeout(timeout);
  }, [feedback]);

  useEffect(() => {
    if (!report?.valid || reportOpen) return;
    const timeout = window.setTimeout(() => setReport(null), 8000);
    return () => window.clearTimeout(timeout);
  }, [report, reportOpen]);

  function close() {
    setSelected(null);
    session.current += 1;
    setReport(null);
    setReportOpen(false);
    setUploadOpen(false);
    setFeedback("");
    setError("");
  }

  async function load(term, start, source = library) {
    setBusy("search");
    setError("");
    setReport(null);
    setReportOpen(false);
    try {
      const params = new URLSearchParams({ action: "components", previews: "1", query: term, offset: start });
      if (binding) params.set("binding", binding);
      if (source) params.set("library", source);
      const result = await engineering("?" + params);
      setData(result);
      setSearch(term);
      if (list.current) list.current.scrollTop = 0;
    } catch (failure) {
      setError(failure.message);
      setData(null);
    } finally {
      setBusy("");
    }
  }

  async function validate() {
    const activeSession = session.current;
    setBusy("validate");
    setError("");
    setFeedback("");
    setReport(null);
    setReportOpen(false);
    try {
      const result = await engineering("", { action: "validate-components", binding, library });
      if (session.current === activeSession) setReport(result);
    } catch (failure) {
      if (session.current === activeSession) setError(failure.message);
    } finally { setBusy(""); }
  }

  async function upload(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const inputs = new FormData(form);
    if (!inputs.get("metadata")?.size) inputs.delete("metadata");
    inputs.set("kind", "components");
    setBusy("upload");
    setError("");
    setFeedback("");
    setReport(null);
    try {
      const result = await engineering("", inputs);
      form.reset();
      setUploadOpen(false);
      setFeedback(`已登记 ${result.name}，包含 ${result.blocks.length} 个图块。`);
      setLibrary("custom");
      const first = result.blocks[0].component_id;
      setQuery(first);
      await load(first, 0, "custom");
    } catch (failure) { setError(failure.message); }
    finally { setBusy(""); }
  }

  async function copy(component) {
    try {
      await navigator.clipboard.writeText(`组件「${component.name}」 ID ${component.component_id}`);
      setFeedback(`已复制「${component.name}」的引用，可粘贴到对话。`);
    } catch { setError("剪贴板不可用，请选中并复制组件 ID。"); }
  }

  const sources = binding ? [...filters, ["project", origins.project]] : filters;
  const reportIssues = report ? [...report.errors, ...report.warnings] : [];
  return <>
    <Button size="sm" icon="component" variant="ghost" aria-haspopup="dialog" data-tutorial-target="components-open" onClick={() => {
      dialog.current.showModal();
      if (!busy) void load(query, 0);
    }}>组件库</Button>
    <dialog ref={dialog} className={styles.dialog} aria-labelledby={title} onClose={close}>
      <div className={styles.frame}>
        <header className={styles.header}>
          <h2 id={title}>AutoCAD 组件库</h2>
          <div className={styles.actions}>
            <button type="button" className={styles.secondary} data-tutorial-target="components-validate"
              disabled={Boolean(busy)} onClick={() => void validate()}>
              {busy === "validate" ? "校验中…" : "校验组件库"}
            </button>
            <button type="button" className={styles.primary} data-tutorial-target="components-upload" aria-expanded={uploadOpen} aria-controls={uploadId}
              disabled={Boolean(busy)} onClick={() => setUploadOpen(open => !open)}><Icon name="plus" />上传组件</button>
          </div>
          <button type="button" className={styles.close} aria-label="关闭组件库" data-tutorial-target="components-close"
            onClick={() => dialog.current.close()}><Icon name="close" /></button>
        </header>

        <div className={styles.toolbar}>
          <div className={styles.segmented} role="group" aria-label="组件来源" data-tutorial-target="components-sources">
            {sources.map(([value, label]) => <button type="button" key={value} aria-pressed={value === library}
              disabled={Boolean(busy)} onClick={() => { setLibrary(value); void load(query.trim(), 0, value); }}>{label}</button>)}
          </div>
          <form className={styles.search} data-tutorial-target="components-search"
            onSubmit={event => { event.preventDefault(); void load(query.trim(), 0); }}>
            <Icon name="search" />
            <input type="search" aria-label="搜索组件" value={query} maxLength={100} placeholder="名称、规格或组件 ID"
              onChange={event => setQuery(event.target.value)} />
            <button type="submit" className={styles.searchButton} disabled={Boolean(busy)}>搜索</button>
          </form>
        </div>

        {uploadOpen && <form id={uploadId} className={styles.upload} data-tutorial-target="components-upload-form" onSubmit={upload}>
          <label>包含命名图块的 DWG<input name="file" type="file" accept=".dwg" required disabled={Boolean(busy)} /></label>
          <label>同名 .components.json（可选）<input name="metadata" type="file" accept=".json" disabled={Boolean(busy)} /></label>
          <button type="submit" className={styles.primary} disabled={Boolean(busy)}>{busy === "upload" ? "登记中…" : "校验并登记"}</button>
        </form>}

        {report && <div className={styles.report} data-valid={report.valid}>
          <div className={styles.reportHeader} data-tutorial-target="components-validation">
            <span className={styles.reportTitle} role="status"><Icon name={report.valid ? "check" : "alert"} />
              {report.valid ? (report.warnings.length ? "校验完成，有警告" : "校验通过") : "校验失败"}</span>
            <span>{report.dwg_count} 个 DWG · {report.errors.length} 个错误 · {report.warnings.length} 个警告</span>
            {reportIssues.length > 0 && <button type="button" className={styles.textButton} aria-expanded={reportOpen}
              aria-controls={reportId} onClick={() => setReportOpen(open => !open)}>{reportOpen ? "收起详情" : "查看详情"}</button>}
            <button type="button" className={styles.close} aria-label="关闭校验结果" onClick={() => setReport(null)}><Icon name="close" /></button>
          </div>
          {reportOpen && <ul id={reportId} className={styles.issues}>
            {reportIssues.map((issue, index) => <li key={index}>
              {origins[issue.library] && `${origins[issue.library]} · `}{issue.message}</li>)}
          </ul>}
        </div>}
        {error && <p className={styles.error} role="alert">{error}</p>}

        <div className={styles.body} ref={list} aria-busy={busy === "search"}>
          {busy === "search" && !data && <div className={styles.list} aria-hidden="true">
            {Array.from({ length: 12 }, (_, i) => <div key={i} className={styles.placeholder} />)}
          </div>}
          {!busy && data?.total === 0 && <p className={styles.empty}>未找到组件</p>}
          {data?.warnings.map((warning, index) => <p key={index} className={styles.notice}>{warning}</p>)}
          {componentCount > 0 && <ul className={styles.list} aria-label="当前页组件">
            {data.components.map(component => <li className={styles.row} key={component.component_id}>
              <button className={styles.card} type="button" aria-haspopup="dialog" disabled={busy === "search"}
                aria-label={`查看「${component.name}」图块`} onClick={() => { setFeedback(""); setSelected(component.component_id); }}>
                <Drawing component={component} />
                <span className={styles.description}>
                  <strong>{component.name}</strong>
                  <span className={styles.metadata}>
                    {[component.category || origins[component.library], component.unit === "unitless" ? "未设单位" : component.unit].filter(Boolean).join(" · ")}
                  </span>
                  {component.same_name_count > 1 && <span className={styles.source}>
                    {component.source_ref} · {component.component_id.slice(0, 8)}
                  </span>}
                </span>
              </button>
              <button type="button" className={styles.copy} disabled={busy === "search"} data-tutorial-target="components-copy"
                title="复制引用" aria-label={`复制「${component.name}」引用`} onClick={() => void copy(component)}>
                <Icon name="copy" />
              </button>
            </li>)}
          </ul>}
        </div>

        <footer className={styles.footer}>
          <span className={styles.count} role="status">{busy === "search" ? "正在读取图块预览…" : data
            ? componentCount ? `第 ${offset + 1}–${offset + componentCount} 项，共 ${data.total} 项` : `共 ${data.total} 项` : ""}</span>
          {pages > 1 && <div className={styles.pagination}>
            <button type="button" className={styles.pageButton} aria-label="上一页" disabled={Boolean(busy) || currentPage <= 1}
              onClick={() => void load(search, offset - pageSize)}><Icon name="chevron" /></button>
            <div className={styles.pagePicker}>
              <select aria-label="跳至页码" value={currentPage} disabled={Boolean(busy)}
                onChange={event => void load(search, (Number(event.target.value) - 1) * pageSize)}>
                {Array.from({ length: pages }, (_, index) => <option key={index} value={index + 1}>第 {index + 1} 页 / 共 {pages} 页</option>)}
              </select>
              <span className={styles.compactPage} aria-hidden="true">{currentPage} / {pages}<Icon name="chevron" /></span>
            </div>
            <button type="button" className={styles.pageButton} aria-label="下一页" disabled={Boolean(busy) || data?.next_offset == null}
              onClick={() => void load(search, data.next_offset)}><Icon name="chevron" /></button>
          </div>}
          {feedback && <span className={styles.toast} role="status">{feedback}</span>}
        </footer>
        <div className="workbench-tutorial-slot" data-tutorial-slot />
      </div>
    </dialog>
    {index >= 0 && <ComponentViewer items={data.components} index={index} copy={copy}
      message={feedback || error} select={id => { setFeedback(""); setSelected(id); }} />}
  </>;
}
