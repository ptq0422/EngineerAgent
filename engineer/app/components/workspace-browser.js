"use client";

import { useEffect, useState } from "react";
import { contextCount, isTextFile, splitWorkspaceFileName } from "../lib/workspace-files";
import { fileTypes, workspaceFileKind } from "../lib/workspace-file-kind.mjs";
import DwgPreview from "./dwg-preview";
import { RemoteFilePreview } from "./file-preview";
import Icon from "./ui-icon";
import Button from "./ui/button";
import EmptyState from "./ui/empty-state";
import IconButton from "./ui/icon-button";
import CadComponentLibrary from "./cad-component-library";

const imageTypes = { png: "image/png", jpg: "image/jpeg", jpeg: "image/jpeg",
  gif: "image/gif", webp: "image/webp", bmp: "image/bmp", avif: "image/avif" };

function EmptyFolder() {
  return <svg viewBox="0 0 100 76" className="empty-folder-art" aria-hidden="true" fill="none"
    stroke="var(--draft-ink)" strokeWidth="1.2" strokeLinejoin="round" strokeLinecap="round">
    <path d="M12 70h78M6 64h6m77-6h7M17 14V6m-4 4h8m60 3v-8m-4 4h8" stroke="var(--draft-line)" />
    <path d="M17 63 10 22q-.5-4 4-4h21l7 7h35q4 0 4 4l2 34Z" fill="var(--draft-side)" />
    <path d="m28 57-5-39 43-6 6 40Z" fill="var(--draft-face)" />
    <path d="M35 54V13h30l10 10v33Z" fill="var(--draft-face)" />
    <path d="M65 13v10h10" fill="var(--draft-mint)" />
    <path d="M43 22h11m-11 5h19m-19 5h11" stroke="var(--draft-line)" />
    <path d="m17 63 5-27q.5-4 5-4h59q4 0 3.5 4L85 61q-.5 4-5 4H21q-4 0-4-2Z" fill="var(--draft-mint)" />
    <path d="M32 40h16" strokeWidth="2" />
  </svg>;
}

export function WorkspaceBrowser({ id, folder, defaultFolder, hasWorkspace, files, directory, navigate, picked, setPicked,
  referenced = picked, onReference, open, choose, reset, resetLabel, refresh, busy, folderBusy, note, currentPath, projectBindingId }) {
  const [filter, setFilter] = useState("");
  const query = filter.trim().toLocaleLowerCase();
  const [type, setType] = useState("");
  const types = new Set(files.map(workspaceFileKind));
  const visible = files.filter(file => (!type || workspaceFileKind(file) === type) &&
    file.name.toLocaleLowerCase().includes(query));
  const filtered = Boolean(query || type);
  useEffect(() => { setFilter(""); setType(""); }, [folder, directory]);
  const segments = directory.split("/").filter(Boolean);
  const outputPath = folder ?? defaultFolder ?? "文档 / EngineerAgent 成果";
  const workspaceTitle = hasWorkspace && folder ? folder.split(/[/\\]/).filter(Boolean).at(-1) : "对话工作区";
  return <section className="file-browser workspace-panel" id={id} aria-label="工作区文件">
    <div className="file-tools">
      <div className="file-heading">
        <Icon name="folder" />
        <strong title={outputPath}>{workspaceTitle}</strong>
        {folder && <IconButton icon={folderBusy ? <span className="progress-spinner" aria-hidden="true" /> : "refresh"} label="刷新文件" onClick={refresh} disabled={busy || folderBusy} />}
      </div>
      <div className="file-actions">
        <Button size="sm" icon="open" onClick={choose} disabled={busy || folderBusy} data-tutorial-target="workspace" title={hasWorkspace ? "更换工作区" : "选择工作区"}>
          {hasWorkspace ? "更换目录" : "选择目录"}
        </Button>
        <CadComponentLibrary key={projectBindingId ?? "local"} binding={projectBindingId} />
      </div>
    </div>
    {note && <p className="file-note" role="status">{note}</p>}
    {folder ? <>
      <label className="file-search">
        <Icon name="search" />
        <input type="search" aria-label="筛选工作区文件" data-tutorial-target="file-filter"
          placeholder="搜索当前目录" value={filter} onChange={event => setFilter(event.target.value)} />
      </label>
      {segments.length > 0 && <nav className="workspace-breadcrumb" aria-label="工作区路径">
        <button type="button" disabled={folderBusy} onClick={() => navigate("")}>工作区</button>
        {segments.map((part, index) => <span key={index}>
          <Icon name="chevron" />
          {index === segments.length - 1 ? <strong aria-current="page">{part}</strong>
            : <button type="button" disabled={folderBusy} onClick={() => navigate(segments.slice(0, index + 1).join("/"))}>{part}</button>}
        </span>)}
      </nav>}
      {(files.length > 0 || filtered || picked.length > 0) && <div className="file-toolbar">
        <label className="file-kind">
          <span>{fileTypes[type] || "全部"} · {visible.length}</span><Icon name="down" />
          <select value={type} onChange={event => setType(event.target.value)} aria-label="筛选文件类型">
            <option value="">全部类型</option>
            {Object.entries(fileTypes).filter(([id]) => types.has(id) || type === id)
              .map(([id, label]) => <option key={id} value={id}>{label}</option>)}
          </select>
        </label>
        <span title="勾选文本文件作为对话上下文">文本引用 {picked.length}/{contextCount}</span>
      </div>}
      {visible.length > 0 ? <ul className="workspace-file-list" aria-label="工程文件列表">
        {visible.map(file => {
          const kind = workspaceFileKind(file);
          if (kind === "folder") return <li key={file.path} data-kind={kind}>
            <button type="button" className="workspace-file-open" title={file.path} disabled={folderBusy} onClick={() => navigate(file.path)}>
              <span className="workspace-file-name"><Icon name="folder" /><span>{file.name}</span><Icon name="chevron" /></span>
            </button>
          </li>;
          const text = isTextFile(file.path);
          const isReferenced = referenced.includes(file.path) || (text && picked.includes(file.path));
          const parent = file.path === file.name ? "" : file.path.slice(0, -(file.name.length + 1));
          const [nameStart, nameEnd] = splitWorkspaceFileName(file.name);
          return <li key={file.path} data-kind={kind} className={isReferenced ? "workspace-file-referenced" : undefined}>
            <button className="workspace-file-open" data-tutorial-target="file-open" title={file.path} aria-label={file.path}
              aria-description={isReferenced ? "已引用到当前对话" : undefined}
              aria-current={file.path === currentPath ? "true" : undefined} onClick={() => open(file)}>
              <span className="workspace-file-name">
                <Icon name={kind} />
                <span className="workspace-file-label">
                  {nameStart && <span className="workspace-file-name-start">{nameStart}</span>}
                  <span className="workspace-file-name-end">{nameEnd}</span>
                </span>
              </span>
              {((parent && parent !== directory) || isReferenced) && <span className="workspace-file-meta">
                {parent && parent !== directory && <small>{parent}</small>}
                {isReferenced && <small className="workspace-file-reference-state">已引用</small>}
              </span>}
            </button>
            {text ? <label className="workspace-text-pick" title={isReferenced ? "取消文本引用" : "引用到对话"}><input type="checkbox" data-tutorial-target="file-reference" aria-label={`发送给模型：${file.path}`}
              disabled={busy || (!picked.includes(file.path) && picked.length >= contextCount)}
              checked={picked.includes(file.path)} onChange={event => setPicked(event.target.checked
                ? [...picked, file.path] : picked.filter(path => path !== file.path))} /></label>
              : <IconButton className="workspace-reference-button" size="sm" data-tutorial-target="file-reference" icon={isReferenced ? "check" : "clip"}
                  label={`${isReferenced ? "已引用" : "引用"} ${file.path}`} title={isReferenced ? "已引用到对话" : "引用到对话"}
                  disabled={busy || isReferenced} onClick={() => onReference(file.path)} />}
          </li>;
        })}
      </ul> : folderBusy ? <p className="file-loading" role="status">正在读取文件…</p> : !note && <EmptyState className="workspace-file-empty"
        icon={filtered ? "search" : <EmptyFolder />}
        title={filtered ? "没有匹配的文件" : "这里还没有文件"}
        description={filtered ? "试试其他文件名或类型。" : segments.length ? "当前文件夹为空。" : "生成的图纸和文档会显示在这里。"}
        action={filtered ? <Button size="sm" onClick={() => { setFilter(""); setType(""); }}>清除筛选</Button>
          : segments.length ? <Button size="sm" icon="back" onClick={() => navigate(segments.slice(0,-1).join("/"))}>返回上一级</Button> : null} />}
    </> : !folderBusy && !note && <EmptyState className="workspace-file-empty" icon={<EmptyFolder />}
      title="选择工程文件夹" description="选择目录后即可浏览图纸和文档。" />}
    <details className="workspace-output-path">
      <summary title={outputPath}><Icon name="folder" />保存位置<Icon name="chevron" /></summary>
      <p>{outputPath}</p>
      {resetLabel && <Button size="sm" variant="ghost" icon="back" onClick={reset} disabled={busy || folderBusy}>{resetLabel}</Button>}
    </details>
  </section>;
}

export function LocalFileContent(props) {
  const { entry, onReference } = props;
  if (/\.(?:sldprt|sldasm|slddrw|step|stp|docx|xlsx|pdf)$/i.test(entry.name)) {
    return <RemoteFilePreview key={entry.previewUrl} url={entry.previewUrl} name={entry.name}
      snapshotUrl={entry.snapshotUrl} referencePath={entry.path} onReference={onReference} />;
  }
  return <BrowserFileContent {...props} />;
}

function BrowserFileContent({ entry, ModelPreview, inspector, displayFilters }) {
  const [preview, setPreview] = useState({ type: "loading" });
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    let objectUrl;
    (async () => {
      const signal = controller.signal;
      let file;
      if (entry.getFile) {
        file = await entry.getFile(signal);
      } else {
        const response = await fetch(entry.previewUrl, { signal });
        if (!response.ok) {
          const result = await response.json().catch(() => null);
          throw new Error(result?.error || result?.detail || "无法读取预览文件。");
        }
        file = new File([await response.blob()], entry.name);
      }
      if (controller.signal.aborted) return;
      const ext = entry.name.split(".").at(-1).toLowerCase();
      if (ext === "dwg") { setPreview({ type: "dwg", file }); return; }
      const mime = Object.hasOwn(imageTypes, ext) ? imageTypes[ext] :
        ext === "glb" ? "model/gltf-binary" : "";
      if (ext === "glb" && file.size > 100_000_000) {
        setPreview({ type: "large" });
        return;
      }
      if (mime) {
        objectUrl = URL.createObjectURL(file.slice(0, file.size, mime));
        setPreview({ type: ext === "glb" ? ext : "image", url: objectUrl });
      } else if (isTextFile(entry.name)) {
        const content = await file.slice(0, 160_000).text();
        if (!controller.signal.aborted) setPreview({ type: "text", content, shortened: file.size > 160_000 });
      } else {
        setPreview({ type: "unsupported" });
      }
    })().catch(error => { if (!controller.signal.aborted) setPreview({ type: "error", detail: error.message }); });
    return () => {
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [entry, retry]);

  if (preview.type === "dwg") return <DwgPreview file={preview.file} inspector={inspector} displayFilters={displayFilters}
    highlights={entry.highlights} componentResources={entry.componentResources} />;
  if (preview.type === "glb") return <ModelPreview url={preview.url} format="glb" />;
  if (preview.type === "image") return <img className="local-image" src={preview.url} alt={entry.name} />;
  if (preview.type === "text") return <pre className="local-text">{preview.content}{preview.shortened && "\n\n[仅显示前 160 KB]"}</pre>;
  if (preview.type === "loading") return <p className="preview-message" role="status">正在读取文件…</p>;
  if (preview.type === "error") return <EmptyState icon="alert" title="无法读取文件"
    description={preview.detail || "请确认文件仍在工作区，并检查目录授权。"}
    action={<Button size="sm" icon="refresh" onClick={() => {
      setPreview({ type: "loading" });
      setRetry(count => count + 1);
    }}>重试读取</Button>} />;
  return <EmptyState icon="file" title={preview.type === "large" ? "模型超出预览上限" : "此格式暂无网页预览"}
    description={preview.type === "large" ? "请导出小于 100 MB 的简化 GLB 后再打开。"
      : "可用原应用打开，或导出为 PDF、图片或 GLB 后预览。"} />;
}
