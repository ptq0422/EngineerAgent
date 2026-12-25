"use client";

import Icon from "./ui-icon";
import Button from "./ui/button";

const kinds = { sldprt: "SLDPRT", sldasm: "SLDASM", slddrw: "SLDDRW", step: "STEP", stp: "STEP", dwg: "DWG", pdf: "PDF", docx: "DOCX", xlsx: "XLSX", file: "文件" };

// 工程产物卡片：图纸、文档等结果统一呈现，操作按钮按实际可用能力出现。
export default function ArtifactCard({ name, kind = "dwg", meta, status, onOpen, openAction, onAcceptance, acceptanceLabel = "查看验收", downloadHref, cadId, children }) {
  const label = kinds[kind] || kinds.file;
  return <article className="artifact-card">
    <span className={`artifact-icon artifact-icon--${kind}`} aria-hidden="true">
      <Icon name={kind === "dwg" ? "drawing" : ["sldprt", "sldasm", "step", "stp"].includes(kind) ? "component" : kind === "xlsx" ? "table" : "file"} />
    </span>
    <div className="artifact-body">
      <strong title={name}>{name}</strong>
      <small>{label}{meta ? ` · ${meta}` : ""}{status && <span className="artifact-version"> · {status}</span>}</small>
    </div>
    <div className="artifact-actions" data-tutorial-artifact={cadId} data-tutorial-target={onAcceptance && kind === "dwg" ? "acceptance-delivery" : undefined}>
      {openAction}
      {onOpen && <Button size="sm" variant="primary" icon="eye" onClick={onOpen}>
        {kind === "dwg" ? "打开图纸" : "查看文件"}
      </Button>}
      {onAcceptance && <Button size="sm" aria-haspopup="dialog" data-tutorial-target={kind === "dwg" ? "acceptance-open" : undefined}
        onClick={onAcceptance}>{acceptanceLabel}</Button>}
      {children}
      {downloadHref && <a className="ui-button ui-button--sm ui-button--ghost" href={downloadHref} download aria-label={`下载 ${name}`}><Icon name="download" />下载</a>}
    </div>
  </article>;
}
