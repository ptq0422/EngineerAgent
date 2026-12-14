"use client";

import Icon from "./ui-icon";
import Button from "./ui/button";

const kinds = { sldprt: "SLDPRT", sldasm: "SLDASM", slddrw: "SLDDRW", step: "STEP", stp: "STEP", dwg: "DWG", pdf: "PDF", docx: "DOCX", xlsx: "XLSX", file: "文件" };

// 工程产物卡片：图纸、文档等结果统一呈现，操作按钮按实际可用能力出现。
export default function ArtifactCard({ name, kind = "dwg", meta, status, onOpen, onAcceptance, downloadHref, cadId, children }) {
  const label = kinds[kind] || kinds.file;
  return <article className="artifact-card">
    <span className={`artifact-icon artifact-icon--${kind}`} aria-hidden="true">
      <Icon name={kind === "dwg" ? "drawing" : "file"} />
    </span>
    <div className="artifact-body">
      <strong title={name}>{name}</strong>
      <small>{label}{meta ? ` · ${meta}` : ""}{status ? ` · ${status}` : ""}</small>
      {children}
    </div>
    <div className="artifact-actions" data-tutorial-artifact={cadId} data-tutorial-target={onAcceptance && kind === "dwg" ? "acceptance-delivery" : undefined}>
      {onOpen && <Button size="sm" variant="primary" icon="eye" onClick={onOpen}>
        {kind === "dwg" ? "打开图纸" : "查看文件"}
      </Button>}
      {onAcceptance && <Button size="sm" aria-haspopup="dialog" data-tutorial-target={kind === "dwg" ? "acceptance-open" : undefined}
        onClick={onAcceptance}>查看验收</Button>}
      {downloadHref && <a className="icon-label" href={downloadHref} download><Icon name="file" />下载</a>}
    </div>
  </article>;
}
