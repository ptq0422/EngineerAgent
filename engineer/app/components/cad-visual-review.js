"use client";

import { useState } from "react";
import Button from "./ui/button";

export default function CadVisualReview({ task, threadId, refresh }) {
  const [plot, setPlot] = useState(null);
  const [zoom, setZoom] = useState(false);
  const [profile, setProfile] = useState("");
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [stale, setStale] = useState(false);
  const [latest, setLatest] = useState(null);
  const review = latest ?? task.result.visualReview;

  async function run(action, options = plot?.options ?? {}, file = null) {
    setError("");
    setBusy(action);
    try {
      if (file) {
        if (!file.size || file.size > 20_000_000) throw new Error("请选择 20 MB 以内的非空文件。");
        const contentBase64 = await new Promise((resolve, reject) => {
          const reader = new FileReader();
          reader.onload = () => resolve(reader.result.split(",")[1]);
          reader.onerror = () => reject(new Error("对照资料读取失败。"));
          reader.readAsDataURL(file);
        });
        const uploaded = await fetch("/api/chat-attachments", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name: file.name, contentBase64, forReview: true }),
        });
        const attachment = await uploaded.json();
        if (!uploaded.ok || !attachment.attachmentId) throw new Error(attachment.error || "对照资料解析失败。");
        options = { ...options, review_attachment: attachment.attachmentId, review_page: 1 };
      }
      const response = await fetch("/api/tasks", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ...options, action, thread_id: threadId, task_id: task.id,
          ...(action === "cad_review" ? { image_digest: plot.previewDigest ?? plot.imageDigest, model_profile: profile } : {}),
        }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || data.detail || "未能完成图面复核。");
      if (action === "cad_plot") {
        setPlot({ ...data, options });
        setStale(false);
        if (!data.profiles.includes(profile)) setProfile(data.defaultProfile || "");
      } else {
        setLatest(data);
        refresh();
      }
    } catch (e) {
      if (action === "cad_plot") setStale(true);
      setError((action === "cad_plot" && plot ? "预览未更新，仍显示上次内容。" : "") + e.message);
    } finally {
      setBusy("");
    }
  }

  return <section className="cad-request-trace" aria-label="归档图面复核">
    <div className="task-report-heading">
      <strong>归档图面复核</strong>
      <Button size="sm" icon="eye" disabled={!!busy} onClick={() => run("cad_plot")}>
        {busy === "cad_plot" ? "正在打印副本…" : plot ? "重新预览" : "预览归档图"}
      </Button>
    </div>
    <p>预览归档 DWG 的 A3 横向打印效果，不含工作区后续修改。</p>
    {plot && <>
      <details open>
        <summary>模型将看到的全图</summary>
        <Button size="sm" variant="ghost" aria-pressed={zoom} onClick={() => setZoom(!zoom)}>
          {zoom ? "适应窗口" : "按原图大小查看"}
        </Button>
        <p>点击图中任意位置，重新打印该处的三倍局部图。一次可选一处。</p>
        <div style={{ overflow: "auto", maxHeight: "52vh" }}>
          <img alt="归档 DWG 打印预览" onClick={e => {
            if (busy) return;
            const box = e.currentTarget.getBoundingClientRect();
            const focus = [(e.clientX - box.left) / box.width, (e.clientY - box.top) / box.height];
            run("cad_plot", { ...plot.options, plot_focus: focus });
          }} style={{ cursor: busy ? "wait" : "crosshair", width: zoom ? "auto" : "100%", maxWidth: "none", background: "white" }}
            src={"data:image/jpeg;base64," + plot.image} />
        </div>
      </details>
      {plot.detail && <>
        <div className="task-report-heading">
          <strong>成图局部 ×3</strong>
          <Button size="sm" disabled={!!busy} onClick={() => run("cad_plot", { ...plot.options, plot_focus: null })}>移除局部</Button>
        </div>
        <img alt="成图局部" style={{ width: "100%" }} src={"data:image/jpeg;base64," + plot.detail} />
      </>}
      <label>添加对照资料（可选）
        <input type="file" accept=".xlsx,.pdf,.png,.jpg,.jpeg,.webp" disabled={!!busy}
          onChange={event => {
            const file = event.target.files[0];
            event.target.value = "";
            if (file) run("cad_plot", plot.options, file);
          }} />
      </label>
      {plot.reference && <details open>
        <summary>{plot.reference.path} · {plot.reference.matched ? "与任务附件摘要一致" : "补充资料，未确认是原件"}</summary>
        <Button size="sm" disabled={!!busy} onClick={() => run("cad_plot", { plot_focus: plot.focus })}>移除资料</Button>
        {plot.reference.pages > 1 && <label>本次仅对照一页
          <select value={plot.options.review_page} disabled={!!busy}
            onChange={e => run("cad_plot", { ...plot.options, review_page: Number(e.target.value) })}>
            {Array.from({ length: plot.reference.pages }, (_, i) => <option key={i} value={i + 1}>第 {i + 1} 页</option>)}
          </select>
          共 {plot.reference.total} 页{plot.reference.total > plot.reference.pages && "，仅加载前四页"}
        </label>}
        {plot.reference.text && <pre style={{ whiteSpace: "pre-wrap", maxHeight: "32vh", overflow: "auto" }}>{plot.reference.text}</pre>}
        {plot.reference.image && <img alt="资料页" style={{ width: "100%" }} src={"data:image/jpeg;base64," + plot.reference.image} />}
      </details>}
      {plot.profiles.length ? <>
        <p>将发送全图{plot.detail && "、局部图"}{plot.reference && (plot.reference.text ? "和上方表格正文" : "和所选资料页")}给所选模型。复核意见单独保存，不改图、不改变验收结果。</p>
        <div className="task-report-heading">
          <select aria-label="审图模型" value={profile} disabled={!!busy} onChange={e => setProfile(e.target.value)}>
            {plot.profiles.map(name => <option key={name}>{name}</option>)}
          </select>
          <Button variant="primary" size="sm" disabled={!!busy || !profile || stale} onClick={() => run("cad_review")}>
            {busy === "cad_review" ? "正在审图…" : "发送给模型审图"}
          </Button>
        </div>
      </> : <p>尚未配置服务端模型。</p>}
    </>}
    {error && <p role="alert">{error}</p>}
    {review && <details open>
      <summary>最近一次意见 · {review.model} · {new Date(review.time).toLocaleString()}</summary>
      <p>全图{review.focus && "及三倍局部"}{review.source && (" · " + review.source.path + " " + (review.source.location || "") + (review.source.matched ? "（摘要一致）" : "（补充资料）"))}</p>
      {plot && (review.previewDigest ?? review.imageDigest) !== (plot.previewDigest ?? plot.imageDigest) && <p>上次审阅内容与当前预览不同。</p>}
      <p>仅供图面核对。尺寸和原始需求请结合实测证据确认。</p>
      {!review.observations.length && <p>模型未提供可定位的观察，不能据此判定通过。</p>}
      {review.observations.map((row, i) => <p key={i}>
        <strong>{row.status === "uncertain" ? "待核对" : "观察"} · {row.location} · {row.evidence}</strong><br />{row.detail}
      </p>)}
    </details>}
  </section>;
}
