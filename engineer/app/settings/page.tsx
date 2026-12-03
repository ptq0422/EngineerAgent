"use client";
import { useEffect, useState } from "react";
import { engineering } from "../engineering-client";
import { recommendationPreference } from "../web-reference";

const units = { mm: "毫米", cm: "厘米", m: "米", in: "英寸", ft: "英尺" };

export default function Settings() {
  const [unit, setUnit] = useState("");
  const [folder, setFolder] = useState("");
  const [defaultFolder, setDefaultFolder] = useState("");
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [recommendDocuments, setRecommendDocuments] = useState(true);
  useEffect(() => {
    setRecommendDocuments(localStorage.getItem(recommendationPreference) !== "off");
    engineering("?action=preferences").then(data => {
      setUnit(data.unit || ""); setFolder(data.outputFolder || ""); setDefaultFolder(data.defaultOutputFolder || "");
    }).catch(e => setError(e.message));
  }, []);
  async function save(body: Record<string, string>) {
    setError(""); setNotice(""); setBusy(true);
    try {
      const data = await engineering("", body);
      if (data.cancelled) return;
      if (body.action !== "preferences") setFolder(data.outputFolder || "");
      setNotice("已保存。");
    } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }
  return <>
    <header className="top"><a href="/">← 工作台</a><h1>⚙ 设置</h1><a href="/library">知识库</a><a href="/templates">模板库</a></header>
    <div className="simple-library">
      <section><h2>◷ 长期记忆</h2>
        <form className="library-toolbar" onSubmit={event => { event.preventDefault(); void save({ action: "preferences", unit }); }}>
          <label>默认图纸单位 <select value={unit} onChange={event => setUnit(event.target.value)}>
            <option value="">未设置（按毫米）</option>
            {Object.entries(units).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select></label>
          <button disabled={busy || !unit}>保存单位</button>
        </form>
      </section>
      <section><h2>▱ 保存位置</h2>
        <p>已设置工作区的对话将成果直接写入工作区。其他对话首次产出时，会在此位置创建独立文件夹。</p>
        <p><code>{folder || defaultFolder || "Windows 文档 / EngineerAgent 成果"}</code></p>
        <div className="library-toolbar">
          <button className="primary" disabled={busy} onClick={() => void save({ action: "choose-output" })}>选择保存位置</button>
          <button disabled={busy || !folder} onClick={() => void save({ action: "output-folder", folder: "" })}>恢复默认</button>
        </div>
      </section>
      <section><h2>◎ 联网搜索</h2>
        <label><input type="checkbox" checked={recommendDocuments} onChange={event => {
          const enabled = event.target.checked;
          localStorage.setItem(recommendationPreference, enabled ? "on" : "off");
          setRecommendDocuments(enabled);
        }} /> 推荐官方专业文档</label>
        <p>对话开启联网后，符合条件的官方技术文档会提供预览，由你确认是否加入知识库。</p>
      </section>
      {notice && <p role="status">{notice}</p>}{error && <p role="alert">{error}</p>}
    </div>
  </>;
}
