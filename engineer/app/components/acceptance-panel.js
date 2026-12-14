"use client";

import { useEffect, useState } from "react";
import Button from "./ui/button";
import Badge from "./ui/badge";
import IconButton from "./ui/icon-button";
import EmptyState from "./ui/empty-state";
import SwParameterTable from "./sw-parameter-table";
import { isAssembly, readSolidWorks } from "../lib/solidworks";

const checks = [
  { op: "interference", label: "干涉检查", icon: "entity", assemblyOnly: true },
  { op: "mass", label: "质量与重心", icon: "block" },
  { op: "dimensions", label: "尺寸读取", icon: "ruler" },
  { op: "inspect", label: "全部参数", icon: "sliders" },
];
const checkLabel = op => checks.find(check => check.op === op)?.label ?? op;
const absolute = (folder, path) => `${folder.replace(/[\\/]+$/, "")}/${path}`;
const baseName = path => path.split(/[\\/]/).at(-1);
const reportScope = report => report.component || (isAssembly(report.path) ? "整个装配体" : "零件本身");
const REPORT_LIMIT = 20;

// 独立验收模块：选定零件后直接调用 SolidWorks COM 做干涉、质量/重心与尺寸读取。
// 每项检查跑一次就存成报告，之后随时切换查看，不必重复读 COM。
export default function AcceptancePanel({ folder, files, currentFile, threadId }) {
  const models = (files ?? []).filter(file => file.kind === "file" && /\.(sldprt|sldasm)$/i.test(file.name));
  const [path, setPath] = useState("");
  const [component, setComponent] = useState("");
  const [components, setComponents] = useState(null);
  const [includeHidden, setIncludeHidden] = useState(false);
  const [reports, setReports] = useState([]);
  const [activeKey, setActiveKey] = useState("");
  const [hydrated, setHydrated] = useState(false);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const assembly = isAssembly(path);
  const storageKey = `engineering-chat:sw-reports:${threadId}`;
  const active = reports.find(report => report.key === activeKey) ?? null;

  useEffect(() => {
    try {
      const stored = JSON.parse(localStorage.getItem(storageKey) ?? "[]");
      if (Array.isArray(stored)) setReports(stored);
    } catch {}
    setHydrated(true);
  }, [storageKey]);

  useEffect(() => {
    if (!hydrated) return;
    try { localStorage.setItem(storageKey, JSON.stringify(reports.slice(-REPORT_LIMIT))); } catch {}
  }, [reports, storageKey, hydrated]);

  useEffect(() => {
    if (!path) { setComponents(null); return; }
    setComponent("");
    if (!isAssembly(path)) { setComponents(null); return; }
    const abort = new AbortController();
    setComponents(null);
    readSolidWorks(path, { op: "components" }, abort.signal)
      .then(data => { if (!abort.signal.aborted) setComponents(data.components ?? []); })
      .catch(failure => { if (!abort.signal.aborted) { setComponents([]); setError(failure.message); } });
    return () => abort.abort();
  }, [path]);

  async function run(op, target) {
    const source = target?.path ?? path;
    const part = target?.component ?? component;
    const key = `${source}|${part}|${op}`;
    setBusy(op);
    setError("");
    try {
      const data = await readSolidWorks(source, {
        op, include_hidden: includeHidden,
        component: isAssembly(source) && part ? part : undefined,
        components: op === "interference" && part ? [part] : [],
      });
      setReports(previous => [...previous.filter(report => report.key !== key),
        { key, path: source, component: part, op, data, at: Date.now() }]);
      setActiveKey(key);
    } catch (failure) { setError(failure.message); }
    finally { setBusy(""); }
  }

  function forget(key) {
    setReports(previous => previous.filter(report => report.key !== key));
    if (activeKey === key) setActiveKey("");
  }

  if (!folder) return <EmptyState icon="folder" title="先选择工程文件夹"
    description="验收模块读取工作区中的 SolidWorks 零件与装配体。请在「工程文件」面板选择或绑定文件夹。" />;

  return <section className="sw-acceptance" aria-label="模型验收">
    <div className="sw-acceptance-fields">
      <label>模型
        <select value={path} onChange={event => setPath(event.target.value)} disabled={Boolean(busy)}>
          <option value="">选择零件或装配体</option>
          {currentFile && !models.some(file => absolute(folder, file.path) === currentFile) &&
            <option value={currentFile}>{baseName(currentFile)}（当前预览）</option>}
          {models.map(file => <option key={file.path} value={absolute(folder, file.path)}>{file.name}</option>)}
        </select>
      </label>
      <label>零部件
        <select value={component} onChange={event => setComponent(event.target.value)}
          disabled={!assembly || Boolean(busy) || components === null}>
          <option value="">{assembly ? (components === null ? "正在读取零部件…" : "整个装配体") : "零件本身"}</option>
          {(components ?? []).map(item => <option key={item.name} value={item.name}>{item.name}</option>)}
        </select>
      </label>
    </div>
    {assembly && <label className="sw-acceptance-hidden">
      <input type="checkbox" checked={includeHidden} disabled={Boolean(busy)}
        onChange={event => setIncludeHidden(event.target.checked)} />
      干涉检查包含隐藏零部件
    </label>}
    <div className="sw-acceptance-actions">
      {checks.filter(check => !check.assemblyOnly || assembly).map(check =>
        <Button key={check.op} size="sm" icon={busy === check.op ? <span className="progress-spinner" aria-hidden="true" /> : check.icon}
          disabled={!path || Boolean(busy)} onClick={() => run(check.op)}>{check.label}</Button>)}
    </div>
    {reports.length > 0 && <section className="sw-reports" aria-label="已保存的报告">
      <h3>已保存的报告 <small>{reports.length}</small></h3>
      <ul className="sw-report-list">
        {reports.map(report => <li key={report.key} className={report.key === activeKey ? "sw-report-active" : undefined}>
          <button type="button" aria-pressed={report.key === activeKey} onClick={() => { setActiveKey(report.key); setError(""); }}>
            <strong>{checkLabel(report.op)}</strong>
            <small title={report.path}>{baseName(report.path)} · {reportScope(report)}</small>
          </button>
          <IconButton size="sm" icon="close" label={`删除报告 ${checkLabel(report.op)}`} onClick={() => forget(report.key)} />
        </li>)}
      </ul>
    </section>}
    {active && <p className="sw-acceptance-target" title={active.path}>
      <Badge tone="info">{isAssembly(active.path) ? "装配体" : "零件"}</Badge>
      <span>{baseName(active.path)} · {reportScope(active)} · {new Date(active.at).toLocaleString("zh-CN")}</span>
    </p>}
    <SwParameterTable data={active?.data} loading={Boolean(busy)} error={error}
      onRetry={active ? () => run(active.op, active) : undefined}
      empty={path ? "选择一项检查开始读取。" : "先选择模型，再选择检查项。"} />
  </section>;
}