import { useEffect, useRef, useState } from "react";
import styles from "./live.module.css";

async function prepare(file) {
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
  const [images, update] = useState([]);
  const [loading, setLoading] = useState(false);
  const pending = useRef(false);
  const file = useRef(null);
  async function attach(files) {
    const items = Array.from(files);
    if (!items.length || pending.current) return;
    if (images.length + items.length > 4) return setError("每条指令最多引用 4 张图片");
    pending.current = true;
    setLoading(true);
    setError("");
    try {
      const prepared = [];
      for (const item of items) prepared.push(await prepare(item));
      update(prev => [...prev, ...prepared]);
    } catch (e) {
      setError(e instanceof DOMException ? "无法读取图片，请选择 PNG、JPEG 或 WebP" : e.message);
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
  const button = <>
    <input type="file" hidden multiple ref={file} accept="image/png,image/jpeg,image/webp"
      onChange={e => { attach(e.target.files); e.target.value = ""; }} />
    <button type="button" className={styles.attach} title="引用图片 · 可拖入或粘贴" aria-label="引用图片"
      disabled={loading || images.length >= 4} onClick={() => file.current.click()}>
      <svg width="21" height="21" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
        <path d="M21 12v6a3 3 0 0 1-3 3H6a3 3 0 0 1-3-3V6a3 3 0 0 1 3-3h6M18 2v7m-3.5-3.5h7M3 17l5-5 4 4 4-4 5 5" />
        <circle cx="8" cy="8" r="1.2" />
      </svg>
    </button>
  </>;
  const strip = images.length > 0 && <div className={styles.images}>
    {images.map((image, i) => <button type="button" key={i} title={"移除 " + image.name} aria-label={"移除参考图 " + (i+1)}
      onClick={() => update(prev => prev.filter(item => item !== image))}>
      <img src={"data:image/jpeg;base64," + image.data} alt={image.name} /><b>×</b>
    </button>)}
  </div>;
  function reuse(items) {
    if (pending.current) return;
    const combined = [...new Set([...images, ...items])];
    if (combined.length > 4) return setError("每条指令最多引用 4 张图片");
    update(combined);
    setError("");
    input.current?.focus();
  }
  return {images, button, strip, loading, reuse, clear: sent => update(prev => prev.filter(item => !sent.includes(item))),
    onDrop: e => { e.preventDefault(); attach(e.dataTransfer.files); }};
}
