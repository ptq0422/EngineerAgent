"use client";
import { useEffect, useState, type FormEvent } from "react";
import { engineering } from "../lib/engineering-client";
import { recommendationPreference } from "../components/web-reference";

const units = { mm: "毫米", cm: "厘米", m: "米", in: "英寸", ft: "英尺" };
type CadResources = { components: { name: string; metadataPresent: boolean; metadataValid: boolean; metadataErrors: string[] }[];
  templates: { name: string; size: number; dwgVersion: string; sha256: string; profileName: string; profilePresent: boolean;
    profileComplete: boolean; missingProfileFields: string[]; profileErrors: string[]; profile: Record<string, unknown> | null }[] };
type ComponentReport = { valid: boolean; dwg_count: number; sidecar_count: number; component_count: number;
  errors: { message: string }[]; warnings: { message: string }[] };

export default function Settings() {
  const [unit, setUnit] = useState("");
  const [folder, setFolder] = useState("");
  const [defaultFolder, setDefaultFolder] = useState("");
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [recommendDocuments, setRecommendDocuments] = useState(true);
  const [cadResources, setCadResources] = useState<CadResources | null>(null);
  const [componentReport, setComponentReport] = useState<ComponentReport | null>(null);
  const [profileTemplate, setProfileTemplate] = useState("");
  const [profileJson, setProfileJson] = useState("{}\n");
  useEffect(() => {
    setRecommendDocuments(localStorage.getItem(recommendationPreference) !== "off");
    engineering("?action=preferences").then(data => {
      setUnit(data.unit || ""); setFolder(data.outputFolder || ""); setDefaultFolder(data.defaultOutputFolder || "");
    }).catch(e => setError(e.message));
    engineering("?action=cad-resources").then(setCadResources).catch(e => setError(e.message));
  }, []);
  async function save(body: Record<string, unknown>) {
    setError(""); setNotice(""); setBusy(true);
    try {
      const data = await engineering("", body);
      if (data.cancelled) return;
      if (body.action !== "preferences") setFolder(data.outputFolder || "");
      setNotice("已保存。");
    } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }
  async function uploadComponents(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    data.set("kind", "components");
    setError(""); setNotice(""); setBusy(true);
    try {
      const result = await engineering("", data);
      setCadResources(await engineering("?action=cad-resources"));
      setNotice(`已保存 ${result.name} 及其组件元数据。`);
      form.reset();
    } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }
  async function validateComponents() {
    setError(""); setNotice(""); setBusy(true);
    try {
      const result = await engineering("", { action: "validate-components" }) as ComponentReport;
      setComponentReport(result);
      setNotice(`组件库校验完成：${result.dwg_count} 个 DWG，${result.sidecar_count} 个元数据文件，${result.component_count} 个组件。`);
    } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }
  async function saveTemplateProfile(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(""); setNotice(""); setBusy(true);
    try {
      const template = profileTemplate || cadResources?.templates[0]?.name;
      if (!template) throw new Error("当前没有 CAD 模板。");
      const result = await engineering("", { action: "cad-template-profile", template, profile: JSON.parse(profileJson) });
      setCadResources(await engineering("?action=cad-resources"));
      setNotice(`已保存 ${result.profileName}`);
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
      <section id="cad-components"><h2>CAD 自定义组件</h2>
        <p>内置组件由 AutoCADMCP 管理。自定义组件上传 DWG 时，需要同时提供同名 `.components.json`。</p>
        <form className="library-toolbar" onSubmit={event => void uploadComponents(event)}>
          <label>组件 DWG<input type="file" name="file" accept=".dwg" required /></label>
          <label>组件元数据<input type="file" name="metadata" accept=".json" required /></label>
          <button className="primary" disabled={busy}>上传组件</button>
        </form>
        {cadResources?.components.length ? <ul className="library-files">{cadResources.components.map(item => <li key={item.name}>
          <span>{item.name} · {item.metadataPresent ? (item.metadataValid ? "元数据有效" : item.metadataErrors.join("、")) : "缺少同名元数据"}</span>
        </li>)}</ul> : <p>当前没有自定义组件。</p>}
        <button disabled={busy} onClick={() => void validateComponents()}>校验自定义组件库</button>
        {componentReport && <p role="status">{componentReport.valid ? "校验通过" : "校验失败"}，{componentReport.dwg_count} 个 DWG，{componentReport.component_count} 个组件，错误 {componentReport.errors.length} 项，警告 {componentReport.warnings.length} 项。</p>}
      </section>
      <section id="cad-template-profiles"><h2>CAD 模板档案</h2>
        <p>模板 DWT/DWG 单独即可使用。档案只补充图幅、单位、图层、布局、标题栏和打印信息。</p>
        {cadResources?.templates.length ? <>
          <ul className="library-files">{cadResources.templates.map(item => <li key={item.name}>
            <span>{item.name} · {item.dwgVersion} · {(item.size / 1024).toFixed(1)} KB · SHA-256 {item.sha256.slice(0, 12)}…</span>
            <small>{item.profilePresent ? (item.profileErrors.length ? "档案格式有误，模板仍可使用" : item.profileComplete ? "档案完整" : `待补充 ${item.missingProfileFields.join("、")}`) : "无档案，模板仍可使用"}</small>
          </li>)}</ul>
          <form className="library-toolbar" onSubmit={event => void saveTemplateProfile(event)}>
            <label>选择模板<select value={profileTemplate || cadResources.templates[0].name} onChange={event => {
              setProfileTemplate(event.target.value);
              const selected = cadResources.templates.find(item => item.name === event.target.value);
              setProfileJson(JSON.stringify(selected?.profile ?? {}, null, 2));
            }}>{cadResources.templates.map(item => <option key={item.name} value={item.name}>{item.name}</option>)}</select></label>
            <label>模板档案 JSON<textarea rows={8} value={profileJson} onChange={event => setProfileJson(event.target.value)} /></label>
            <button disabled={busy}>保存模板档案</button>
          </form>
        </> : <p>当前没有 CAD 模板。模板在模板库中上传。</p>}
      </section>
      {notice && <p role="status">{notice}</p>}{error && <p role="alert">{error}</p>}
    </div>
  </>;
}
