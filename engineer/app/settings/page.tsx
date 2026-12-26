"use client";

import { useEffect, useState } from "react";
import ResourcePage from "../components/resource-page";
import { ResourceLink } from "../components/workbench-navigation";
import Button from "../components/ui/button";
import Icon from "../components/ui-icon";
import { engineering } from "../lib/engineering-client";
import CadResourceSettings from "./cad-resources";
import SolidWorksInstances from "./solidworks-instances";

const units = { mm: "毫米", cm: "厘米", m: "米", in: "英寸", ft: "英尺" };
type Unit = keyof typeof units;
type Preferences = { unit?: Unit; outputFolder?: string; defaultOutputFolder?: string };
type Feedback = { message: string; error?: boolean };

function Status({ feedback }: { feedback: Feedback | null }) {
  return feedback && <p className={`resource-feedback ${feedback.error ? "error" : "success"}`}
    role={feedback.error ? "alert" : "status"}>{feedback.message}</p>;
}

function LiveFolder() {
  const [path, setPath] = useState("");
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState<Feedback | null>(null);
  async function configure(action: string) {
    setBusy(true);
    setFeedback(null);
    try {
      const result = await fetch("/api/live", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action }) });
      const data = await result.json();
      if (!result.ok) throw new Error(data.error);
      if (!data.cancelled) setPath(data.folder);
    } catch (err) { setFeedback({ error: true, message: (err as Error).message }); }
    finally { setBusy(false); }
  }
  useEffect(() => { void configure("settings"); }, []);
  return <section className="resource-surface preference-card" id="live-folder">
    <h2><Icon name="folder" />实时建模</h2>
    <p className="resource-muted">优先使用当前对话的工程文件夹。没有文件夹时，零件会自动保存到以下目录。</p>
    <dl className="resource-facts"><div><dt>默认文件夹</dt><dd>{path || "正在读取…"}</dd></div></dl>
    <div className="resource-actions">
      <Button variant="primary" icon="folder" disabled={busy} onClick={() => void configure("choose")}>选择文件夹</Button>
      <Button disabled={busy} onClick={() => void configure("reset")}>恢复默认</Button>
    </div>
    <Status feedback={feedback} />
  </section>;
}

function PreferenceSettings() {
  const [preferences, setPreferences] = useState<Preferences | null>(null);
  const [loadError, setLoadError] = useState("");
  const [reload, setReload] = useState(0);
  const [unit, setUnit] = useState<Unit | "">("");
  const [unitWorking, setUnitWorking] = useState(false);
  const [unitFeedback, setUnitFeedback] = useState<Feedback | null>(null);
  const [folderWorking, setFolderWorking] = useState(false);
  const [folderFeedback, setFolderFeedback] = useState<Feedback | null>(null);

  useEffect(() => {
    let active = true;
    engineering("?action=preferences").then((data: Preferences) => {
      if (!active) return;
      setPreferences(data);
      setUnit(data.unit ?? "");
    }).catch(error => { if (active) setLoadError(error.message); });
    return () => { active = false; };
  }, [reload]);

  async function saveUnit() {
    if (!unit) return;
    setUnitWorking(true);
    setUnitFeedback(null);
    try {
      const data = await engineering("", { action: "preferences", unit });
      const saved = data.unit || unit;
      setUnit(saved);
      setPreferences(previous => previous && ({ ...previous, unit: saved }));
      setUnitFeedback({ message: `已保存默认图纸单位 ${units[saved]}` });
    } catch (error) { setUnitFeedback({ message: (error as Error).message, error: true }); }
    finally { setUnitWorking(false); }
  }

  async function saveFolder(action: "choose-output" | "output-folder") {
    setFolderWorking(true);
    setFolderFeedback(null);
    try {
      const data = await engineering("", action === "choose-output" ? { action } : { action, folder: "" });
      if (data.cancelled) return;
      setPreferences(previous => previous && ({
        ...previous, outputFolder: data.outputFolder || "", defaultOutputFolder: data.defaultOutputFolder || previous.defaultOutputFolder,
      }));
      setFolderFeedback({ message: action === "choose-output" ? "已更新保存位置" : "已恢复默认保存位置" });
    } catch (error) { setFolderFeedback({ message: (error as Error).message, error: true }); }
    finally { setFolderWorking(false); }
  }

  return <>
    <div className="settings-grid">
      {loadError && <div className="resource-feedback error settings-wide" role="alert">{loadError} <Button size="sm"
        onClick={() => { setLoadError(""); setReload(value => value + 1); }}>重试</Button></div>}
      <section className="resource-surface preference-card" id="output-location">
        <h2><Icon name="folder" />保存位置</h2>
        <p className="resource-muted">有工作区的对话将成果写入工作区。其他对话首次产出时，会在下方位置创建独立文件夹。</p>
        <dl className="resource-facts" data-tutorial-target="settings-output-location"><div><dt>当前保存位置</dt><dd>{preferences
          ? preferences.outputFolder || preferences.defaultOutputFolder || "Windows 文档 / EngineerAgent 成果"
          : loadError ? "暂不可用" : "正在读取…"}</dd></div></dl>
        <div className="resource-actions">
          <Button variant="primary" icon="folder" data-tutorial-target="settings-output-choose" disabled={!preferences || folderWorking}
            onClick={() => void saveFolder("choose-output")}>{folderWorking ? "处理中…" : "选择保存位置"}</Button>
          <Button data-tutorial-target="settings-output-reset" disabled={!preferences?.outputFolder || folderWorking}
            onClick={() => void saveFolder("output-folder")}>恢复默认</Button>
        </div>
        <Status feedback={folderFeedback} />
      </section>
      <LiveFolder />
      <section className="resource-surface preference-card" id="drawing-preferences">
        <h2><Icon name="ruler" />长期记忆</h2>
        <p className="resource-muted">新建图纸时优先采用任务指定的单位，默认单位用于未指定的任务。</p>
        <dl className="resource-facts"><div><dt>当前默认单位</dt><dd>{preferences
          ? units[preferences.unit] || "毫米（默认）" : loadError ? "暂不可用" : "正在读取…"}</dd></div></dl>
        <form className="resource-form resource-actions preference-unit-form" onSubmit={event => { event.preventDefault(); void saveUnit(); }}>
          <label>默认图纸单位 <select value={unit} disabled={!preferences || unitWorking}
            onChange={event => { setUnit(event.target.value as Unit | ""); setUnitFeedback(null); }}>
            <option value="" disabled>未设置（按毫米）</option>
            {Object.entries(units).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select></label>
          <Button type="submit" disabled={!preferences || !unit || unit === preferences.unit || unitWorking}>
            {unitWorking ? "保存中…" : "保存单位"}
          </Button>
        </form>
        <Status feedback={unitFeedback} />
      </section>
      <SolidWorksInstances />
    </div>
  </>;
}

export default function Settings() {
  return <ResourcePage page="settings" tutorial headingAside={
    <ResourceLink className="ui-button ui-button--sm ui-button--secondary" href="/?tutorial=1">工作台教程</ResourceLink>
  }>
    <nav className="resource-jump-nav" aria-label="设置分组">
      <ResourceLink href="#output-location">保存位置</ResourceLink><ResourceLink href="#drawing-preferences">长期记忆</ResourceLink>
      <ResourceLink href="#live-folder">实时建模</ResourceLink>
      <ResourceLink href="#solidworks-instances">SolidWorks 实例</ResourceLink>
      <ResourceLink href="#cad-resources">CAD 资源</ResourceLink>
    </nav>
    <div className="resource-stack">
      <PreferenceSettings />
      <CadResourceSettings />
    </div>
  </ResourcePage>;
}
