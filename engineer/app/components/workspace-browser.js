"use client";

import { useEffect, useState } from "react";
import { contextCount, isTextFile, splitWorkspaceFileName } from "../lib/workspace-files";
import DwgPreview from "./dwg-preview";
import { RemoteFilePreview } from "./file-preview";
import Icon from "./ui-icon";
import Button from "./ui/button";
import EmptyState from "./ui/empty-state";
import IconButton from "./ui/icon-button";
import CadComponentLibrary from "./cad-component-library";

const imageTypes = { png: "image/png", jpg: "image/jpeg", jpeg: "image/jpeg",
  gif: "image/gif", webp: "image/webp", bmp: "image/bmp", avif: "image/avif" };

export function WorkspaceBrowser({ folder, defaultFolder, hasWorkspace, files, directory, navigate, picked, setPicked,
  referenced = picked, onReference, open, choose, reset, resetLabel, refresh, busy, folderBusy, note, currentPath, projectBindingId }) {
  const [filter, setFilter] = useState("");
  const query = filter.trim().toLocaleLowerCase();
  const visible = files.filter(file => file.name.toLocaleLowerCase().includes(query));
  const segments = directory.split("/").filter(Boolean);
  function enter(path) {
    setFilter("");
    navigate(path);
  }
  return <section className="file-browser workspace-panel" id="workspace-files" aria-label="工作区文件">
    <div className="file-tools">
      <strong title={folder ?? defaultFolder ?? undefined}>{folder?.split(/[/\\]/).filter(Boolean).at(-1) ?? "本地工作区"}</strong>
      <div className="file-actions">
        <CadComponentLibrary key={projectBindingId ?? "local"} binding={projectBindingId} />
        <Button size="sm" icon="folder" onClick={choose} disabled={busy || folderBusy} data-tutorial-target="workspace" title={hasWorkspace ? "更换工作区" : "选择工作区"}>
          {hasWorkspace ? "更换" : "选择"}
        </Button>
        {resetLabel && <IconButton className="workspace-reset" size="sm" icon="close" label={resetLabel} onClick={reset} disabled={busy || folderBusy} />}
        {folder && <IconButton className="workspace-refresh" size="sm" icon="refresh" label="刷新文件" onClick={refresh} disabled={busy || folderBusy} />}
      </div>
    </div>
    <p className="workspace-output-path" title={folder ?? defaultFolder ?? "文档 / EngineerAgent 成果"}>保存位置 <span>{folder ?? defaultFolder ?? "文档 / EngineerAgent 成果"}</span></p>
    {note && <p role="status">{note}</p>}
    {folder ? <>
      <nav className="workspace-breadcrumb" aria-label="工作区路径">
        <button type="button" disabled={folderBusy || !directory} onClick={() => enter("")}>工作区</button>
        {segments.map((part, index) => <span key={index}>
          <span aria-hidden="true"> / </span>
          {index === segments.length - 1 ? <strong aria-current="page">{part}</strong>
            : <button type="button" disabled={folderBusy} onClick={() => enter(segments.slice(0, index + 1).join("/"))}>{part}</button>}
        </span>)}
      </nav>
      <div className="file-toolbar">
        <input type="search" aria-label="筛选工作区文件" data-tutorial-target="file-filter"
          placeholder="筛选文件" value={filter} onChange={event => setFilter(event.target.value)} />
        <span>文本引用 {picked.length}/{contextCount}</span>
      </div>
      {visible.length > 0 ? <ul className="workspace-file-list">
        {visible.map(file => {
          if (file.kind === "folder") return <li key={file.path}>
            <button type="button" className="workspace-file-open" disabled={folderBusy} onClick={() => enter(file.path)}>
              <span className="workspace-file-name"><Icon name="folder" /><span>{file.name}</span></span>
            </button>
          </li>;
          const text = isTextFile(file.path);
          const isReferenced = referenced.includes(file.path);
          const directory = file.path === file.name ? "" : file.path.slice(0, -(file.name.length + 1));
          const [nameStart, nameEnd] = splitWorkspaceFileName(file.name);
          return <li key={file.path} className={isReferenced ? "workspace-file-referenced" : undefined}>
            <button className="workspace-file-open" data-tutorial-target="file-open" title={file.path} aria-label={file.path}
              aria-description={isReferenced ? "已引用到当前对话" : undefined}
              aria-current={file.path === currentPath ? "true" : undefined} onClick={() => open(file)}>
              <span className="workspace-file-name">
                <Icon name={/\.(sldprt|sldasm)$/i.test(file.name) ? "block" : /\.(dwg|slddrw)$/i.test(file.name) ? "drawing" : "file"} />
                <span className="workspace-file-label">
                  {nameStart && <span className="workspace-file-name-start">{nameStart}</span>}
                  <span className="workspace-file-name-end">{nameEnd}</span>
                </span>
              </span>
              {(directory || isReferenced) && <span className="workspace-file-meta">
                {directory && <small>{directory}</small>}
                {isReferenced && <small className="workspace-file-reference-state">已引用</small>}
              </span>}
            </button>
            {text ? <input type="checkbox" data-tutorial-target="file-reference" aria-label={`发送给模型：${file.path}`}
              disabled={busy || (!picked.includes(file.path) && picked.length >= contextCount)}
              checked={picked.includes(file.path)} onChange={event => setPicked(event.target.checked
                ? [...picked, file.path] : picked.filter(path => path !== file.path))} />
              : <IconButton className="workspace-reference-button" size="sm" data-tutorial-target="file-reference" icon={isReferenced ? "check" : "clip"}
                  label={`${isReferenced ? "已引用" : "引用"} ${file.path}`} title={isReferenced ? "已引用到对话" : "引用到对话"}
                  disabled={busy || isReferenced} onClick={() => onReference(file.path)} />}
          </li>;
        })}
      </ul> : folderBusy ? <p role="status">正在读取文件…</p> : <EmptyState className="workspace-file-empty"
        title={query ? "没有匹配的文件" : "此文件夹暂无文件"}
        action={query ? <Button size="sm" onClick={() => setFilter("")}>清除筛选</Button>
          : <Button size="sm" icon="refresh" disabled={busy} onClick={refresh}>刷新列表</Button>} />}
    </> : !folderBusy && !note && <EmptyState className="workspace-file-empty"
      title="选择工程文件夹" description="使用上方的「选择」按钮，在这里浏览图纸、文档和生成的成果。" />}
  </section>;
}

export function LocalFileContent(props) {
  const { entry, onReference } = props;
  if (/\.(?:sldprt|sldasm|slddrw|step|stp|docx|xlsx|pdf)$/i.test(entry.name)) {
    return <RemoteFilePreview key={entry.previewUrl} url={entry.previewUrl} name={entry.name}
      referencePath={entry.path} onReference={onReference} />;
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
      const file = await entry.getFile(controller.signal);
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
    })().catch(() => { if (!controller.signal.aborted) setPreview({ type: "error" }); });
    return () => {
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [entry, retry]);

  if (preview.type === "dwg") return <DwgPreview file={preview.file} inspector={inspector} displayFilters={displayFilters} />;
  if (preview.type === "glb") return <ModelPreview url={preview.url} format="glb" />;
  if (preview.type === "image") return <img className="local-image" src={preview.url} alt={entry.name} />;
  if (preview.type === "text") return <pre className="local-text">{preview.content}{preview.shortened && "\n\n[仅显示前 160 KB]"}</pre>;
  if (preview.type === "loading") return <p className="preview-message" role="status">正在读取文件…</p>;
  if (preview.type === "error") return <EmptyState icon="alert" title="无法读取文件"
    description="请确认文件仍在工作区，并检查目录授权。"
    action={<Button size="sm" icon="refresh" onClick={() => {
      setPreview({ type: "loading" });
      setRetry(count => count + 1);
    }}>重试读取</Button>} />;
  return <EmptyState icon="file" title={preview.type === "large" ? "模型超出预览上限" : "此格式暂无网页预览"}
    description={preview.type === "large" ? "请导出小于 100 MB 的简化 GLB 后再打开。"
      : "可用原应用打开，或导出为 PDF、图片或 GLB 后预览。"} />;
}
