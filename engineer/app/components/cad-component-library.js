
"use client";

import { useEffect, useId, useRef, useState } from "react";
import Button from "./ui/button";
import Icon from "./ui-icon";
import { engineering } from "../lib/engineering-client";
import styles from "./cad-component-library.module.css";

const origins = { components: "内置", custom: "用户", project: "当前项目", designcenter: "AutoCAD 示例" };
const filters = [["", "全部"], ["components", origins.components], ["custom", origins.custom]];

export default function CadComponentLibrary({ binding = null }) {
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
      const params = new URLSearchParams({ action: "components", query: term, offset: start });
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
          {busy === "search" && !data && <p className={styles.empty} role="status">正在读取组件…</p>}
          {!busy && data?.total === 0 && <p className={styles.empty}>未找到组件</p>}
          {data?.warnings.map((warning, index) => <p key={index} className={styles.notice}>{warning}</p>)}
          {componentCount > 0 && <ul className={styles.list} aria-label="当前页组件">
            {data.components.map(component => <li className={styles.row} key={component.component_id}>
              <details className={styles.component}>
                <summary>
                  <span className={styles.glyph}><Icon name="component" /></span>
                  <span className={styles.description}>
                    <span className={styles.nameLine}><strong>{component.name}</strong>
                      {component.same_name_count > 1 && <span className={styles.duplicate}>同名 {component.same_name_count} 项</span>}
                    </span>
                    <span className={styles.metadata}><span>{origins[component.library] ?? component.library}</span>
                      {component.spec && <span>{component.spec}</span>}<span>{component.unit === "unitless" ? "未设单位" : component.unit}</span>
                    </span>
                    <span className={styles.source} title={component.source_ref}>{component.source_ref} · {component.block_name}
                      {component.same_name_count > 1 && ` · ${component.component_id.slice(0, 8)}`}</span>
                  </span>
                  <span className={styles.disclosure}><Icon name="chevron" /></span>
                </summary>
                <dl className={styles.details}>
                  <div><dt>组件 ID</dt><dd><code>{component.component_id}</code></dd></div>
                  <div><dt>插入基点</dt><dd>{component.base_point.join(", ")}</dd></div>
                  {Object.entries(component.ports).map(([name, point]) => <div key={name}><dt>{name}</dt><dd>{point.join(", ")}</dd></div>)}
                </dl>
              </details>
              <button type="button" className={styles.copy} data-tutorial-target="components-copy"
                aria-label={`复制「${component.name}」引用`} onClick={() => void copy(component)}>
                <Icon name="copy" /><span>复制引用</span>
              </button>
            </li>)}
          </ul>}
        </div>

        <footer className={styles.footer}>
          <span className={styles.count} role="status">{busy === "search" ? "正在读取组件…" : data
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
  </>;
}
