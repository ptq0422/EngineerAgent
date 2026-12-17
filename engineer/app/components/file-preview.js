
"use client";

import { useEffect, useId, useRef, useState } from "react";
import EmptyState from "./ui/empty-state";
import Button from "./ui/button";
import IconButton from "./ui/icon-button";
import SwModelView from "./sw-model-view";
import { useOpenPreview } from "../lib/chat-context";

function WordPreview({ data }) {
  return <article className="office-preview word-preview" aria-label="Word 文档预览">
    <p className="file-preview-note">内容预览，原文件保留完整排版。</p>
    <div className="word-preview-page">
      {data.blocks.map((block, index) => {
        if (block.type === "image") {
          return <img key={index} src={"data:image/jpeg;base64," + block.data} alt="文档插图" />;
        }
        if (block.type === "table") {
          return <div className="word-preview-table" key={index}>
            <table><tbody>{block.rows.map((row, r) => <tr key={r}>
              {row.map((text, c) => <td key={c}>{text}</td>)}
            </tr>)}</tbody></table>
            {block.truncated && <p className="file-preview-note">此表格仅显示前 100 行和前 30 列。</p>}
          </div>;
        }
        const style = block.style.toLowerCase();
        if (style === "title" || /^(heading|标题) 1$/.test(style)) return <h2 key={index}>{block.text}</h2>;
        if (/^(heading|标题) \d/.test(style)) return <h3 key={index}>{block.text}</h3>;
        return <p key={index} className={style.includes("list bullet") ? "word-preview-bullet" : undefined}>{block.text}</p>;
      })}
      {!data.blocks.length && <p>此文档没有可预览的正文。</p>}
      {data.truncated && <p className="file-preview-note">正文较长，预览已截断。</p>}
    </div>
  </article>;
}

function columnName(index) {
  return (index >= 26 ? columnName(Math.floor(index / 26) - 1) : "") + String.fromCharCode(65 + index % 26);
}

function SheetPreview({ data, sheet, onSheetChange, loading }) {
  return <section className="office-preview sheet-preview" aria-label="Excel 工作簿预览">
    <div className="sheet-preview-bar">
      <label>工作表 <select value={sheet} onChange={event => onSheetChange(Number(event.target.value))}>
        {data.sheets.map((name, index) => <option value={index} key={name}>{name}</option>)}
      </select></label>
      {loading ? <span role="status">正在读取工作表…</span> : data.truncated && <span>仅显示前 200 行、40 列</span>}
    </div>
    {!loading && (data.rows.length > 0 ? <div className="sheet-preview-scroll">
      <table aria-label={data.sheets[data.sheet]}>
        <thead><tr><td />{Array.from({ length: data.columns }, (_, index) => <th scope="col" key={index}>{columnName(index)}</th>)}</tr></thead>
        <tbody>{data.rows.map((row, index) => <tr key={index}>
          <th scope="row">{index + 1}</th>
          {row.map((value, column) => <td key={column}>{value}</td>)}
        </tr>)}</tbody>
      </table>
    </div> : <p className="preview-message">此工作表没有可预览的单元格值。</p>)}
  </section>;
}

function PdfPreview({ data, page, onPageChange, loading }) {
  return <section className="office-preview pdf-preview" aria-label="PDF 文档预览">
    <div className="sheet-preview-bar">
      <Button size="sm" disabled={page === 0 || loading} onClick={() => onPageChange(page - 1)}>上一页</Button>
      <span role="status">{page + 1} / {data.pages} 页</span>
      <Button size="sm" disabled={page + 1 === data.pages || loading} onClick={() => onPageChange(page + 1)}>下一页</Button>
    </div>
    {loading ? <p className="preview-message">正在加载页面…</p> : <div className="pdf-preview-page">
      <img src={"data:image/jpeg;base64," + data.image} alt={"PDF 第 " + (data.page + 1) + " 页"} />
    </div>}
  </section>;
}

export function RemoteFilePreview({ url, name, onReference, referencePath }) {
  const [index, setIndex] = useState(0);
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  const excel = /\.xlsx$/i.test(name);
  const loading = !data || (excel && data.sheet !== index) || (data.page != null && data.page !== index);
  useEffect(() => {
    const abort = new AbortController();
    let objectUrl;
    (async () => {
      const route = new URL(url, window.location.origin);
      route.searchParams.set(excel ? "sheet" : "page", index);
      const response = await fetch(route, { signal: abort.signal });
      if (!response.ok) {
        const result = await response.json().catch(() => null);
        throw new Error(result?.error || result?.detail || "预览服务暂不可用。");
      }
      const mime = response.headers.get("content-type") || "";
      if (mime.startsWith("application/json")) {
        const result = await response.json();
        if (!abort.signal.aborted) setData(result);
      } else if (mime.startsWith("model/gltf-binary") || mime.startsWith("model/stl")) {
        const blob = await response.blob();
        if (abort.signal.aborted) return;
        objectUrl = URL.createObjectURL(blob);
        const source = response.headers.get("X-SW-Source");
        setData({ url: objectUrl, format: mime.startsWith("model/gltf-binary") ? "glb" : "stl",
          source: source ? decodeURIComponent(source) : "" });
      } else {
        throw new Error("预览服务返回的格式无法显示。");
      }
    })().catch(error => {
      if (!abort.signal.aborted) setError(error.message);
    });
    return () => { abort.abort(); if (objectUrl) URL.revokeObjectURL(objectUrl); };
  }, [url, index, retry, excel]);

  if (error) return <EmptyState icon="alert" title="无法预览文件" description={error}
    action={<Button size="sm" onClick={() => { setError(""); setRetry(value => value + 1); }}>重试</Button>} />;
  if (excel && data) return <SheetPreview data={data} sheet={index} onSheetChange={setIndex} loading={loading} />;
  if (data?.pages) return <PdfPreview data={data} page={index} onPageChange={setIndex} loading={loading} />;
  if (loading) return <p className="preview-message" role="status">
    {/\.(step|stp)$/i.test(name) ? "正在生成 STEP 三维预览…" : /\.(sldprt|sldasm)$/i.test(name) ? "正在从 SolidWorks 提取三维网格…" :
      /\.slddrw$/i.test(name) ? "正在从 SolidWorks 生成图纸预览…" : "正在准备文件预览…"}
  </p>;
  if (data.format === "stl" || data.format === "glb") {
    return <SwModelView url={data.url} format={data.format} source={data.source} name={name}
      referencePath={referencePath} onReference={onReference} />;
  }
  return <WordPreview data={data} />;
}

export function WorkbenchPreviewButton({ name, url, path, label = "预览", tutorialTarget }) {
  const open = useOpenPreview();
  if (!open) return <FilePreviewDialog name={name} url={url} triggerLabel={label}
    tutorialTarget={tutorialTarget?.replace(/-open$/, "")} />;
  return <Button size="sm" variant="ghost" icon="eye" aria-label={`${label} ${name}`}
    aria-controls="workbench-preview" data-tutorial-target={tutorialTarget}
    onClick={event => {
      event.currentTarget.closest("dialog")?.close();
      open({ name, path, previewUrl: url });
    }}>{label}</Button>;
}

export function FilePreviewDialog({ name, url, download, children, renderPreview, className = "", triggerLabel = "预览",
  downloadLabel = "下载原文件", description, dialogClassName = "", tutorialTarget }) {
  const dialog = useRef(null);
  const heading = useRef(null);
  const titleId = useId();
  const [open, setOpen] = useState(false);
  return <>
    <Button className={className} type="button" size="sm" variant="ghost" icon="eye" aria-haspopup="dialog"
      data-tutorial-target={tutorialTarget && `${tutorialTarget}-open`}
      aria-label={`${triggerLabel} ${name}`} onClick={() => {
        dialog.current.showModal();
        heading.current.focus();
        setOpen(true);
    }}>{triggerLabel}</Button>
    <dialog ref={dialog} className={`task-review-dialog file-preview-dialog ${dialogClassName}`} aria-labelledby={titleId}
      aria-describedby={description ? `${titleId}-description` : undefined}
      onClose={() => { if (!dialog.current.open) setOpen(false); }}>
      <div className="task-review-frame">
        <header className="task-review-header">
          <div>
            <h2 id={titleId} ref={heading} tabIndex={-1}>{name}</h2>
            {description && <p className="file-preview-description" id={`${titleId}-description`}>{description}</p>}
          </div>
          <IconButton icon="close" label="关闭预览" onClick={() => dialog.current.close()} />
        </header>
        <div className="file-preview-dialog-view" data-tutorial-target={tutorialTarget && `${tutorialTarget}-preview`}>
          {open && (renderPreview ? renderPreview() : <RemoteFilePreview key={url} name={name} url={url} />)}
        </div>
        {(download || children) && <footer className="task-review-footer">
          {children}
          {download && <a href={download} data-tutorial-target={tutorialTarget && `${tutorialTarget}-download`}>{downloadLabel}</a>}
        </footer>}
        {tutorialTarget && <div className="workbench-tutorial-slot" data-tutorial-slot />}
      </div>
    </dialog>
  </>;
}
