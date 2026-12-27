import { useEffect, useRef, useState } from "react";
import styles from "./live.module.css";

import { acceptedFiles, imageFormat, officeFormat, textFormat } from "./formats.mjs";

async function documentReference(file) {
  if (file.size > 20_000_000) throw new Error("文档附件上限为 20 MB");
  if (file.name.length > 120) throw new Error("请将文件名缩短到 120 个字符以内");
  if (textFormat.test(file.name)) {
    if (file.size > 48000) throw new Error("文本附件上限为 48 KB");
    const bytes = await file.arrayBuffer();
    let content;
    try { content = new TextDecoder("utf-8", { fatal:true }).decode(bytes); }
    catch { content = new TextDecoder("gb18030", { fatal:true }).decode(bytes); }
    if (!content.trim() || content.includes("\0")) throw new Error("文件没有有效的参数文本");
    return {name: file.name, content};
  }
  const contentBase64 = await new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result.split(",")[1]);
    reader.onerror = () => reject(new Error("无法读取文档"));
    reader.readAsDataURL(file);
  });
  const response = await fetch("/api/chat-attachments", {
    method: "POST", headers: {"Content-Type":"application/json"},
    body: JSON.stringify({ name:file.name, contentBase64 })
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || result.detail || "文档解析失败");
  return result;
}

async function prepare(file) {
  if (!file.size) throw new Error("附件为空");
  if (officeFormat.test(file.name) || textFormat.test(file.name)) return documentReference(file);
  if (!imageFormat.test(file.name) && !/^image\/(png|jpeg|webp)$/.test(file.type))
    throw new Error("请选择 DOCX、PDF、XLSX、文本参数文件或图片");
  if (file.size > 24 * 1024 * 1024) throw new Error("单张参考图不能超过 24 MB");
  const image = await createImageBitmap(file);
  try {
    const scale = Math.min(1, 2000 / Math.max(image.width, image.height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(image.width * scale));
    canvas.height = Math.max(1, Math.round(image.height * scale));
    const ctx = canvas.getContext("2d");
    ctx.fillStyle = "white";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(image, 0, 0, canvas.width, canvas.height);
    let data = canvas.toDataURL("image/jpeg", 0.91).split(",")[1];
    if (data.length > 3500000) data = canvas.toDataURL("image/jpeg", 0.72).split(",")[1];
    if (data.length > 3500000) throw new Error("参考图过大，请裁剪后重试");
    return {name: file.name.slice(-120) || "参考图", data};
  } finally { image.close(); }
}

export function useReferences(input, setError) {
  const [items, update] = useState([]);
  const [preview, show] = useState(null);
  const [loading, setLoading] = useState(false);
  const pending = useRef(false);
  const file = useRef(null);
  const hasDocuments = items.some(item => !item.data);

  function validate(list) {
    if (list.length > 4) throw new Error("每条指令最多引用 4 个附件");
    if (list.reduce((total, item) => total + new TextEncoder().encode(item.content || "").length, 0) > 48000)
      throw new Error("本轮附件正文合计超过 48 KB，请拆分后发送");
  }
  async function attach(files, context) {
    const batch = Array.from(files);
    if (!batch.length || pending.current) return;
    if (items.length + batch.length > 4) return setError("每条指令最多引用 4 个附件");
    pending.current = true;
    setLoading(true);
    setError("");
    show(null);
    try {
      const prepared = [];
      for (let entry of batch) {
        if (context) {
          const res = await fetch("/api/live", { method: "POST", headers: {"Content-Type":"application/json"},
            body: JSON.stringify({action:"reference", context, path:entry.path}) });
          if (!res.ok) throw new Error((await res.json()).error || "无法读取工程文件");
          entry = new File([await res.blob()], entry.name);
        }
        prepared.push(await prepare(entry));
      }
      validate([...items, ...prepared]);
      update(prev => [...prev, ...prepared]);
    } catch (e) {
      setError(e instanceof DOMException ? "附件读取失败，请检查格式和内容" : e.message);
    } finally {
      pending.current = false;
      setLoading(false);
      input.current?.focus();
    }
  }
  useEffect(() => {
    function paste(e) {
      if (e.clipboardData.files.length) { e.preventDefault(); attach(e.clipboardData.files); }
    }
    window.addEventListener("paste", paste);
    return () => window.removeEventListener("paste", paste);
  });
  function clear(sent) {
    show(null);
    update(prev => prev.filter(item => !sent.includes(item)));
    input.current?.focus();
  }
  const button = <>
    <input type="file" hidden multiple ref={file} accept={acceptedFiles}
      onChange={e => { attach(e.target.files); e.target.value = ""; }} />
    <button type="button" className={styles.attach} title="引用文档或图片 · 支持拖放、粘贴" aria-label="引用文档或图片"
      disabled={loading || items.length >= 4} onClick={() => file.current.click()}>
      <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
        <path d="m20 11-8.6 8.6a5.6 5.6 0 0 1-7.9-7.9l9.2-9.2a3.8 3.8 0 1 1 5.4 5.4l-9.2 9.2a2 2 0 0 1-2.8-2.8l8.4-8.4" />
      </svg>
    </button>
  </>;
  const strip = items.length > 0 && <>
    {preview && <aside className={styles.extracted} aria-label="文档正文预览">
      <strong>{preview.name}</strong>
      <button type="button" aria-label="关闭正文预览" onClick={() => show(null)}>×</button>
      <pre>{preview.content || "未提取到文字，发送后将识读文档图像。"}</pre>
      {preview.attachmentId && !/\.xlsx$/i.test(preview.name) &&
        <small>发送后识读前 4 页 PDF 或前 4 张 Word 插图。</small>}
    </aside>}
    <div className={styles.images}>
      {items.map((item, i) => item.data ?
        <button type="button" key={i} title={"移除 " + item.name} aria-label={"移除参考图 " + (i+1)}
          onClick={() => clear([item])}>
          <img src={"data:image/jpeg;base64," + item.data} alt={item.name} /><b>×</b>
        </button> :
        <div key={i} className={styles.doc}>
          <button type="button" title={"查看正文 · " + item.name} aria-expanded={preview === item}
            onClick={() => show(preview === item ? null : item)}>
            <span>{item.name.split(".").pop().toUpperCase()}</span><small>{item.name}</small>
          </button>
          <button type="button" aria-label={"移除 " + item.name} onClick={() => clear([item])}>×</button>
        </div>)}
    </div>
  </>;
  function reuse(attachments) {
    if (pending.current) return;
    const combined = [...new Set([...items, ...attachments])];
    try { validate(combined); } catch(e) { return setError(e.message); }
    update(combined);
    setError("");
    input.current?.focus();
  }
  return {items, hasDocuments, button, strip, loading, reuse, clear,
    fromFolder: (entry, context) => attach([entry], context),
    onDrop: e => { e.preventDefault(); attach(e.dataTransfer.files); }};
}
