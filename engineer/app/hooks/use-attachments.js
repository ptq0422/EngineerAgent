"use client";

import { useCallback, useMemo, useState } from "react";
import { fileReference, referenceKey } from "../components/reference-chip";
import { isDocumentAttachment, isTextFile } from "../lib/workspace-files";

/**
 * 引用与附件：草稿引用、已上传附件、读取进度与错误，以及发送时清空的入口。
 * DWG 导入交给传入的 importDwg，避免这里再依赖图纸态。
 */
export default function useAttachments({ picked, setPicked, importDwg, archiveAttachment, refreshFolder }) {
  const [draftReferences, setDraftReferences] = useState([]);
  const [attachments, setAttachments] = useState([]);
  const [pendingBatches, setPendingBatches] = useState(0);
  const [error, setError] = useState("");

  const references = useMemo(
    () => [...picked.map(fileReference), ...draftReferences, ...attachments],
    [picked, draftReferences, attachments],
  );

  function addReference(reference) {
    setDraftReferences(items => items.some(item => referenceKey(item) === referenceKey(reference))
      ? items
      : [...items, reference]);
  }

  function removeReference(reference) {
    setDraftReferences(items => items.filter(item => referenceKey(item) !== referenceKey(reference)));
    setAttachments(items => items.filter(item => referenceKey(item) !== referenceKey(reference)));
    if (reference.kind !== "entity") setPicked(paths => paths.filter(path => path !== reference.path));
  }

  function clearDrafts() {
    setDraftReferences([]);
  }

  const clearAll = useCallback(() => {
    setDraftReferences([]);
    setAttachments([]);
  }, []);

  async function attachFiles(nextFiles, sample) {
    setPendingBatches(count => count + 1);
    setError("");
    const next = [];
    let copied = false;
    try {
      if (sample) {
        const response = await fetch("/api/parameter-sample");
        if (!response.ok) throw new Error(`无法加载示例文件「${sample}」，请重试。`);
        const blob = await response.blob();
        nextFiles = [new File([blob], sample, { type: blob.type })];
      }
      if (nextFiles.length > 6) throw new Error("一次最多添加 6 个附件。");
      for (const file of nextFiles) {
        if (!file.size) throw new Error(`「${file.name}」为空文件，无法添加。`);
        const reference = { kind: "document", label: file.name };
        if (/\.dwg$/i.test(file.name)) {
          if (file.size > 50_000_000) throw new Error(`「${file.name}」超过 50 MB DWG 上限。`);
          const imported = await importDwg(file);
          Object.assign(reference, { kind: "drawing", cadId: imported.id });
        } else if (isTextFile(file.name)) {
          if (file.size > 48_000) throw new Error(`「${file.name}」超过 48 KB 文本上下文上限。`);
          try { reference.content = new TextDecoder("utf-8", { fatal: true }).decode(await file.arrayBuffer()); }
          catch { throw new Error(`「${file.name}」不是有效的 UTF-8 文本。`); }
        } else if (isDocumentAttachment(file.name)) {
          if (file.size > 20_000_000) throw new Error(`「${file.name}」超过 20 MB 文档上限。`);
          const bytes = new Uint8Array(await file.arrayBuffer());
          let binary = "";
          for (let offset = 0; offset < bytes.length; offset += 0x8000) {
            binary += String.fromCharCode(...bytes.subarray(offset, offset + 0x8000));
          }
          const response = await fetch("/api/chat-attachments", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ name: file.name, contentBase64: btoa(binary) }),
          });
          const result = await response.json();
          if (!response.ok) throw new Error(result.error || `「${file.name}」解析失败。`);
          reference.content = result.content;
          reference.attachmentId = result.attachmentId;
        } else {
          throw new Error(`「${file.name}」格式暂不支持。可添加 DWG、文本、PDF、DOCX、XLSX 或常见图片格式。`);
        }
        const saved = await archiveAttachment(file);
        copied ||= saved.copied;
        next.push({ ...reference, path: saved.path, label: saved.path.split("/").at(-1) });
      }
    } catch (caught) {
      setError(caught.message || "附件读取失败，请重试。");
    } finally {
      if (next.length) {
        setAttachments(previous => {
          const unique = new Map([...previous, ...next].map(item => [referenceKey(item), item]));
          return [...unique.values()].slice(-8);
        });
      }
      if (copied) void refreshFolder();
      setPendingBatches(count => count - 1);
    }
    return next;
  }

  return {
    references, attachments, draftReferences, busy: pendingBatches > 0, error,
    addReference, removeReference, clearDrafts, clearAll, attachFiles,
  };
}
