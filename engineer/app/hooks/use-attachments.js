"use client";

import { useCallback, useMemo, useState } from "react";
import { fileReference, referenceKey } from "../components/reference-chip";
import { isDocumentAttachment, isTextFile } from "../lib/workspace-files";

/**
 * 引用与附件：草稿引用、已上传附件、读取进度与错误，以及发送时清空的入口。
 * DWG 导入交给传入的 importDwg，避免这里再依赖图纸态。
 */
export default function useAttachments({ picked, setPicked, importDwg }) {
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

  async function attachFiles(nextFiles) {
    setPendingBatches(count => count + 1);
    setError("");
    try {
      if (nextFiles.length > 6) throw new Error("一次最多添加 6 个附件。");
      const next = [];
      for (const file of nextFiles) {
        if (!file.size) throw new Error(`「${file.name}」为空文件，无法添加。`);
        if (/\.dwg$/i.test(file.name)) {
          if (file.size > 50_000_000) throw new Error(`「${file.name}」超过 50 MB DWG 上限。`);
          const imported = await importDwg(file);
          next.push({ kind: "drawing", cadId: imported.id, path: `上传/${file.name}`, label: file.name });
          continue;
        }
        const reference = { kind: "document", path: `上传/${file.name}`, label: file.name };
        if (isTextFile(file.name)) {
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
          throw new Error(`「${file.name}」格式暂不支持。可添加 DWG、文本、PDF、DOCX、XLSX、PNG、JPEG 或 WebP。`);
        }
        next.push(reference);
      }
      setAttachments(previous => [...previous, ...next].slice(-8));
    } catch (caught) {
      setError(caught.message || "附件读取失败，请重试。");
    } finally {
      setPendingBatches(count => count - 1);
    }
  }

  return {
    references, attachments, draftReferences, busy: pendingBatches > 0, error,
    addReference, removeReference, clearDrafts, clearAll, attachFiles,
  };
}
