"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import Badge from "../components/ui/badge";
import Button from "../components/ui/button";
import EmptyState from "../components/ui/empty-state";
import Icon from "../components/ui-icon";
import { ResourceLink } from "../components/workbench-navigation";
import { engineering } from "../lib/engineering-client";
import { templateProfileLabel } from "../lib/cad-template-profile";

type CadResources = {
  components: { name: string; metadataPresent: boolean; metadataValid: boolean; metadataErrors: string[] }[];
  templates: { name: string; size: number; dwgVersion: string; sha256: string; profilePresent: boolean;
    profileComplete: boolean; missingProfileFields: string[]; profileErrors: string[]; profile: Record<string, unknown> | null }[];
};
type ComponentReport = { valid: boolean; dwg_count: number; sidecar_count: number; component_count: number;
  errors: { message: string }[]; warnings: { message: string }[] };

function editableProfile(item?: CadResources["templates"][number]) {
  return JSON.stringify(item?.profile?.__error ? {} : item?.profile ?? {}, null, 2);
}

export default function CadResourceSettings() {
  const [resources, setResources] = useState<CadResources | null>(null);
  const [loadError, setLoadError] = useState("");
  const [reload, setReload] = useState(0);
  const [busy, setBusy] = useState<"upload" | "validate" | "profile" | null>(null);
  const [componentFeedback, setComponentFeedback] = useState("");
  const [componentError, setComponentError] = useState("");
  const [report, setReport] = useState<ComponentReport | null>(null);
  const [profileName, setProfileName] = useState("");
  const [profileJson, setProfileJson] = useState("");
  const [profileFeedback, setProfileFeedback] = useState("");
  const [profileError, setProfileError] = useState("");
  const profileSection = useRef<HTMLElement>(null);

  useEffect(() => {
    let active = true;
    engineering("?action=cad-resources").then((data: CadResources) => {
      if (!active) return;
      setResources(data);
      const requested = new URLSearchParams(location.search).get("template");
      const selected = requested ? data.templates.find(item => item.name === requested) : data.templates[0];
      setProfileName(selected?.name ?? "");
      setProfileJson(editableProfile(selected));
      if (requested && selected?.name !== requested) setProfileError(`找不到模板「${requested}」。`);
    }).catch(error => { if (active) setLoadError(error.message); });
    return () => { active = false; };
  }, [reload]);

  useEffect(() => {
    if (!resources || location.hash !== "#cad-template-profiles") return;
    const frame = requestAnimationFrame(() => profileSection.current?.scrollIntoView({ block: "start" }));
    return () => cancelAnimationFrame(frame);
  }, [Boolean(resources)]);

  const selected = resources?.templates.find(item => item.name === profileName);
  const savedProfile = editableProfile(selected);

  async function upload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    data.set("kind", "components");
    setBusy("upload");
    setComponentFeedback("");
    setComponentError("");
    try {
      const { name } = await engineering("", data);
      form.reset();
      setReport(null);
      setComponentFeedback(`已保存 ${name} 及其元数据`);
      const updated: CadResources = await engineering("?action=cad-resources");
      setResources(previous => ({ ...previous, components: updated.components }));
    } catch (error) { setComponentError((error as Error).message); }
    finally { setBusy(null); }
  }

  async function validate() {
    setBusy("validate");
    setComponentError("");
    setComponentFeedback("");
    setReport(null);
    try { setReport(await engineering("", { action: "validate-components" })); }
    catch (error) { setComponentError((error as Error).message); }
    finally { setBusy(null); }
  }

  async function saveProfile(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!selected) return;
    setProfileError("");
    setProfileFeedback("");
    let profile: unknown;
    try { profile = JSON.parse(profileJson); }
    catch { setProfileError("档案 JSON 格式有误，请检查括号、引号和逗号。"); return; }
    setBusy("profile");
    try {
      const result = await engineering("", { action: "cad-template-profile", template: selected.name, profile });
      setProfileFeedback(`已保存 ${result.profileName}`);
      const updated: CadResources = await engineering("?action=cad-resources");
      setResources(previous => ({ ...previous, templates: updated.templates }));
      setProfileJson(JSON.stringify(profile, null, 2));
    } catch (error) { setProfileError((error as Error).message); }
    finally { setBusy(null); }
  }

  return <section id="cad-resources" className="resource-stack" aria-labelledby="cad-resources-title">
    <div className="resource-section-head"><h2 id="cad-resources-title">CAD 资源</h2><ResourceLink href="/templates">返回模板库</ResourceLink></div>
    {loadError && <div className="resource-feedback error" role="alert">{loadError} <Button size="sm"
      onClick={() => { setLoadError(""); setReload(value => value + 1); }}>重试</Button></div>}
    {!resources && !loadError && <p className="resource-muted" role="status">正在读取 CAD 资源…</p>}
    <div className="settings-grid">
      <section id="cad-components" className="resource-surface">
        <h3><Icon name="block" />CAD 自定义组件</h3>
        {resources && (resources.components.length ? <ul className="resource-file-list">{resources.components.map(item =>
          <li className="resource-management-row" key={item.name}>
            <div><strong>{item.name}</strong>{item.metadataErrors.length > 0 && <p className="resource-muted">{item.metadataErrors.join("、")}</p>}</div>
            <Badge tone={item.metadataValid ? "success" : "warning"}>
              {item.metadataValid ? "元数据有效" : item.metadataPresent ? "格式有误" : "缺少同名元数据"}
            </Badge>
          </li>)}</ul> : <p className="resource-muted">暂无自定义组件</p>)}
        <details className="resource-disclosure">
          <summary>上传组件</summary>
          <form className="resource-form" onSubmit={upload}>
            <small>上传 DWG 及同名的 <code>.components.json</code> 文件。</small>
            <label>组件 DWG <input type="file" name="file" accept=".dwg" required disabled={!resources || Boolean(busy)} /></label>
            <label>组件元数据 <input type="file" name="metadata" accept=".json" required disabled={!resources || Boolean(busy)} /></label>
            <Button type="submit" variant="primary" icon="plus" disabled={!resources || Boolean(busy)}>
              {busy === "upload" ? "上传中…" : "上传组件"}
            </Button>
          </form>
        </details>
        <div className="resource-actions"><Button icon="check" disabled={!resources || Boolean(busy)} onClick={() => void validate()}>
          {busy === "validate" ? "校验中…" : "校验自定义组件库"}
        </Button></div>
        {componentFeedback && <p className="resource-feedback success" role="status">{componentFeedback}</p>}
        {componentError && <p className="resource-feedback error" role="alert">{componentError}</p>}
        {report && <div className={`resource-feedback ${report.valid ? "success" : "error"}`} role="status">
          <strong>{report.valid ? "校验通过" : "校验失败"}</strong>
          <p>{report.dwg_count} 个 DWG · {report.sidecar_count} 个元数据文件 · {report.component_count} 个组件</p>
          <p>错误 {report.errors.length} 项 · 警告 {report.warnings.length} 项</p>
          {[...report.errors, ...report.warnings].map((item, index) => <p key={index}>{item.message}</p>)}
        </div>}
      </section>
      <section id="cad-template-profiles" className="resource-surface" ref={profileSection}>
        <h3><Icon name="drawing" />CAD 模板档案</h3>
        <p className="resource-muted">档案用于记录图幅、单位、图层、布局、标题栏和打印信息。DWG 和 DWT 文件可以单独选用。</p>
        {resources?.templates.length ? <form className="resource-form" onSubmit={saveProfile}>
          <label>选择模板 <select value={profileName} disabled={Boolean(busy)} onChange={event => {
            const item = resources.templates.find(template => template.name === event.target.value);
            setProfileName(item.name);
            setProfileJson(editableProfile(item));
            setProfileFeedback("");
            setProfileError("");
          }}>{!selected && <option value="" disabled>请选择模板</option>}
            {resources.templates.map(item => <option key={item.name} value={item.name}>{item.name}</option>)}</select></label>
          {selected && <>
          <div className="settings-profile-status">
            <Badge tone={!selected.profileErrors.length && selected.profileComplete ? "success" : "neutral"}>
              {selected.profileErrors.length ? "格式有误" : !selected.profilePresent ? "暂无档案" : selected.profileComplete ? "档案完整" : "档案待补充"}
            </Badge>
            <span className="resource-muted" title={selected.sha256}>{selected.dwgVersion} · {(selected.size / 1024).toFixed(1)} KB</span>
          </div>
          {selected.profileErrors.length > 0 ? <p className="resource-muted">{selected.profileErrors.join("、")}</p>
            : selected.profilePresent && selected.missingProfileFields.length > 0 && <p className="resource-muted">
              待补充 {selected.missingProfileFields.map(templateProfileLabel).join("、")}
            </p>}
          <label>模板档案 JSON<textarea rows={8} spellCheck={false} value={profileJson} disabled={Boolean(busy)}
            onChange={event => { setProfileJson(event.target.value); setProfileFeedback(""); setProfileError(""); }} /></label>
          <Button type="submit" variant="primary" icon="check"
            disabled={Boolean(busy) || (selected.profilePresent && !selected.profileErrors.length && profileJson === savedProfile)}>
            {busy === "profile" ? "保存中…" : "保存模板档案"}
          </Button>
          </>}
        </form> : resources && <EmptyState icon="drawing" title="暂无 CAD 模板" action={<ResourceLink href="/templates">前往模板库上传</ResourceLink>} />}
        {profileFeedback && <p className="resource-feedback success" role="status">{profileFeedback}</p>}
        {profileError && <p className="resource-feedback error" role="alert">{profileError}</p>}
      </section>
    </div>
  </section>;
}
