"use client";

import { useEffect, useState } from "react";
import { contextCount, isTextFile } from "./workspace-files";
import DwgPreview from "./dwg-preview";
import Icon from "./ui-icon";

const imageTypes = { png: "image/png", jpg: "image/jpeg", jpeg: "image/jpeg",
  gif: "image/gif", webp: "image/webp", bmp: "image/bmp", avif: "image/avif" };

export function WorkspaceBrowser({ folder, defaultFolder, hasWorkspace, files, limited, picked, setPicked, onReference, open, choose, reset, resetLabel, refresh, busy, folderBusy, note }) {
  const [filter, setFilter] = useState("");
  const visible = files.filter(file => file.path.toLocaleLowerCase().includes(filter.trim().toLocaleLowerCase()));
  return <section className="file-browser" id="workspace-files" aria-label="工作区文件">
    <div className="file-tools">
      <strong title={folder ?? defaultFolder ?? undefined}>{folder?.split(/[/\\]/).filter(Boolean).at(-1) ?? "本地工作区"}</strong>
      <div className="file-actions">
        <button className="icon-label" onClick={choose} disabled={busy || folderBusy} title={hasWorkspace ? "更换工作区" : "选择工作区"}><Icon name="folder" />{hasWorkspace ? "更换" : "选择"}</button>
        {resetLabel && <button className="workspace-reset" onClick={reset} disabled={busy || folderBusy} aria-label={resetLabel} title={resetLabel}><Icon name="close" /></button>}
        {folder && <button className="icon-label workspace-refresh" onClick={refresh} disabled={busy || folderBusy} aria-label="刷新文件" title="刷新文件"><Icon name="refresh" /></button>}
      </div>
    </div>
    <p className="workspace-output-path" title={folder ?? defaultFolder ?? "文档 / EngineerAgent 成果"}>保存位置 <span>{folder ?? defaultFolder ?? "文档 / EngineerAgent 成果"}</span></p>
    {note && <p role="status">{note}</p>}
    {folder && <>
      <div className="file-toolbar">
        <input type="search" aria-label="筛选工作区文件" placeholder="筛选文件" value={filter} onChange={event => setFilter(event.target.value)} />
        <span title="已引用文本 / 上限">{picked.length}/{contextCount}</span>
      </div>
      {limited && <p>文件夹较大，仅列出扫描范围内的文件。可选择更小的子文件夹。</p>}
      <ul className="workspace-file-list">
        {visible.map(file => <li key={file.path}>
          <button title={file.path} aria-label={file.path} onClick={() => open(file)}>
            <span className="workspace-file-name"><Icon name={/\.sldprt$/i.test(file.name) ? "block" : /\.dwg$/i.test(file.name) ? "drawing" : "file"} /><span>{file.name}</span></span>
            {file.path !== file.name && <small>{file.path.slice(0, -(file.name.length + 1))}</small>}
          </button>
          {isTextFile(file.path) ? <input type="checkbox" aria-label={`发送给模型：${file.path}`}
            disabled={busy || (!picked.includes(file.path) && picked.length >= contextCount)}
            checked={picked.includes(file.path)} onChange={event => setPicked(event.target.checked
              ? [...picked, file.path] : picked.filter(path => path !== file.path))} />
            : <button className="workspace-reference-button" disabled={busy} title="引用文件"
                aria-label={`引用 ${file.path}`} onClick={() => onReference(file.path)}><Icon name="clip" /></button>}
        </li>)}
      </ul>
      {!visible.length && <p>{filter ? "没有匹配的文件。" : "文件夹中没有可列出的文件。"}</p>}
    </>}
  </section>;
}

export function LocalFileContent({ entry, ModelPreview, inspector }) {
  const [preview, setPreview] = useState({ type: "loading" });
  useEffect(() => {
    if (/\.sldprt$/i.test(entry.name)) {
      setPreview({ type: "solidworks" });
      return;
    }
    let current = true;
    let objectUrl;
    (async () => {
      const file = await entry.getFile();
      if (!current) return;
      const ext = entry.name.split(".").at(-1).toLowerCase();
      if (ext === "dwg") { setPreview({ type: "dwg", file }); return; }
      const mime = Object.hasOwn(imageTypes, ext) ? imageTypes[ext] :
        ext === "pdf" ? "application/pdf" : ext === "glb" ? "model/gltf-binary" : "";
      if (ext === "glb" && file.size > 100_000_000) {
        setPreview({ type: "large" });
        return;
      }
      if (mime) {
        objectUrl = URL.createObjectURL(file.slice(0, file.size, mime));
        setPreview({ type: ext === "pdf" || ext === "glb" ? ext : "image", url: objectUrl });
      } else if (isTextFile(entry.name)) {
        const content = await file.slice(0, 160_000).text();
        if (current) setPreview({ type: "text", content, shortened: file.size > 160_000 });
      } else {
        setPreview({ type: "unsupported" });
      }
    })().catch(() => { if (current) setPreview({ type: "error" }); });
    return () => {
      current = false;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [entry]);

  if (preview.type === "pdf") return <iframe src={preview.url} title={entry.name} />;
  if (preview.type === "dwg") return <DwgPreview file={preview.file} inspector={inspector} />;
  if (preview.type === "glb") return <ModelPreview url={preview.url} format="glb" />;
  if (preview.type === "image") return <img className="local-image" src={preview.url} alt={entry.name} />;
  if (preview.type === "text") return <pre className="local-text">{preview.content}{preview.shortened && "\n\n[仅显示前 160 KB]"}</pre>;
  const message = { loading: "正在读取文件…", error: "无法读取此文件，请刷新列表或重新授权。",
    large: "GLB 超出 100 MB 预览上限，请导出简化模型。",
    solidworks: "工作台生成的 SolidWorks 零件可在「工程任务 → 成果」查看正视轮廓。原生零件可用桌面 SolidWorks 打开。",
    unsupported: "此格式暂无网页预览。可用原应用打开，或导出为 PDF、图片或 GLB 后预览。" };
  return <p className="preview-message" role="status">{message[preview.type]}</p>;
}
