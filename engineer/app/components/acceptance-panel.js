"use client";

import { useEffect, useState } from "react";
import Button from "./ui/button";
import Badge from "./ui/badge";
import IconButton from "./ui/icon-button";
import EmptyState from "./ui/empty-state";
import SwParameterTable from "./sw-parameter-table";
import SwAcceptanceCompare from "./sw-acceptance-compare";
import { readSolidWorks } from "../lib/solidworks";
import { isTextFile } from "../lib/workspace-files";

const checks = [
  { op: "interference", label: "干涉检查", icon: "entity", assemblyOnly: true },
  { op: "mass", label: "质量与重心", icon: "block" },
  { op: "inspect", label: "全部参数", icon: "sliders" },
];
const checkLabel = op => checks.find(check => check.op === op)?.label ?? op;
const absolute = (folder, path) => `${folder.replace(/[\\/]+$/, "")}/${path}`;
const baseName = path => path.split(/[\\/]/).at(-1);
const REPORT_LIMIT = 20;

// 独立验收模块：只针对整个模型，直接调用 SolidWorks COM 读取，不经大模型。
// 单个零部件的参数从三维预览点选获取。每项检查跑一次存成报告，可随时切换查看。
export default function AcceptancePanel({ folder, files, currentFile, threadId, selection, messages, references, projectDescription, resolveFile, openFiles, folderBusy }) {
  const models = (files ?? []).filter(file => file.kind === "file" && /\.(sldprt|sldasm)$/i.test(file.name));
  const [path, setPath] = useState("");
  const [includeHidden, setIncludeHidden] = useState(false);
  const [reports, setReports] = useState([]);
  const [activeKey, setActiveKey] = useState("");
  const [hydrated, setHydrated] = useState(false);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [comparison, setComparison] = useState(null);
  const [compareBusy, setCompareBusy] = useState(false);
  const [compareError, setCompareError] = useState("");
  const assembly = /\.sldasm$/i.test(path);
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

  async function run(op, target) {
    const source = target?.path ?? path;
    const key = `${source}|${op}`;
    setBusy(op);
    setError("");
    try {
      const data = await readSolidWorks(source, { op, include_hidden: includeHidden });
      setReports(previous => [...previous.filter(report => report.key !== key),
        { key, path: source, op, data, at: Date.now() }]);
      setActiveKey(key);
    } catch (failure) { setError(failure.message); }
    finally { setBusy(""); }
  }

  function forget(key) {
    setReports(previous => previous.filter(report => report.key !== key));
    if (activeKey === key) setActiveKey("");
  }

  // 对话里用过的引用存在消息元数据里：references 只是待发送草稿，发送后即清空，
  // 只读它会在验收时漏掉用户当初导入的外部引用。
  function conversationReferences() {
    const historical = (messages ?? []).flatMap(message => message.metadata?.custom?.inputReferences ?? []);
    const merged = [...historical, ...(references ?? [])];
    const seen = new Set();
    return merged.filter(ref => {
      const key = `${ref.kind}|${ref.path}|${ref.component ?? ""}`;
      if (!ref.path || seen.has(key)) return false;
      seen.add(key);
      return true;
    });
  }

  // 用户导入工作区的外部引用正文是一级依据，随请求一起送给模型。
  async function referenceDocuments(refs) {
    const paths = [...new Set(refs.map(ref => ref.path).filter(Boolean))].slice(0, 12);
    const documents = [];
    let remaining = 48_000;
    for (const path of paths) {
      if (remaining <= 0 || !isTextFile(path)) continue;
      const entry = resolveFile?.(path);
      if (!entry) continue;
      try {
        const file = await entry.getFile();
        const text = await file.slice(0, Math.min(file.size, remaining)).text();
        remaining -= text.length;
        documents.push({ path, content: text });
      } catch { /* 读不到的引用只以路径形式出现，不阻断验收 */ }
    }
    return documents;
  }

  // AI 参数验收：期望值来自对话/引用/知识库，用对话中选定的大模型整理；实测值仍走 COM。
  async function compare() {
    setCompareBusy(true);
    setCompareError("");
    setComparison(null);
    try {
      const refs = conversationReferences();
      setComparison(await readSolidWorks(path, {
        op: "acceptance", threadId, profileId: selection?.split(":")[1],
        projectDescription,
        references: refs.map(({ kind, path: refPath, component, label }) => ({ kind, path: refPath, component, label })),
        referenceDocuments: await referenceDocuments(refs),
        messages: (messages ?? []).map(message => ({
          role: message.role,
          content: message.content.filter(part => part.type === "text").map(part => part.text).join("\n"),
        })).filter(message => message.content),
      }));
    } catch (failure) { setCompareError(failure.message); }
    finally { setCompareBusy(false); }
  }

  if (!folder || (!currentFile && !models.length && !reports.length && !busy && !compareBusy && !comparison && !error && !compareError)) {
    return <EmptyState className="acceptance-empty" icon="component"
      title={folderBusy ? "正在读取工作区…" : "选择 SolidWorks 模型"}
      description={folderBusy ? null : "从工程文件中打开零件或装配体，即可检查质量、重心和模型参数。"}
      action={!folderBusy && openFiles && <Button icon="folder" onClick={openFiles}>浏览工程文件</Button>} />;
  }

  return <section className="sw-acceptance" aria-label="模型验收">
    <label className="sw-acceptance-model">SolidWorks 模型
      <select value={path} onChange={event => setPath(event.target.value)} disabled={Boolean(busy)}>
        <option value="">选择零件或装配体</option>
        {currentFile && !models.some(file => absolute(folder, file.path) === currentFile) &&
          <option value={currentFile}>{baseName(currentFile)}（当前预览）</option>}
        {models.map(file => <option key={file.path} value={absolute(folder, file.path)}>{file.name}</option>)}
      </select>
    </label>
    {assembly && <label className="sw-acceptance-hidden">
      <input type="checkbox" checked={includeHidden} disabled={Boolean(busy)}
        onChange={event => setIncludeHidden(event.target.checked)} />
      干涉检查包含隐藏零部件
    </label>}
    <div className="sw-acceptance-actions">
      {checks.filter(check => !check.assemblyOnly || assembly).map(check =>
        <Button key={check.op} size="sm" icon={busy === check.op ? <span className="progress-spinner" aria-hidden="true" /> : check.icon}
          disabled={!path || Boolean(busy) || compareBusy} onClick={() => run(check.op)}>{check.label}</Button>)}
      <Button size="sm" variant="primary" className="sw-compare-trigger"
        icon={compareBusy ? <span className="progress-spinner" aria-hidden="true" /> : "task"}
        disabled={!path || Boolean(busy) || compareBusy} onClick={compare}>AI 参数验收</Button>
    </div>
    {(compareBusy || comparison || compareError) && <section className="sw-compare-block" aria-label="AI 参数验收">
      {compareBusy && <p className="sw-note" role="status"><span className="progress-spinner" aria-hidden="true" />正在整理期望参数并读取 SolidWorks 实测值…</p>}
      {compareError && <p className="sw-note" role="alert">{compareError}</p>}
      {comparison && <SwAcceptanceCompare result={comparison} />}
    </section>}
    {reports.length > 0 && <section className="sw-reports" aria-label="已保存的报告">
      <h3>已保存的报告 <small>{reports.length}</small></h3>
      <ul className="sw-report-list">
        {reports.map(report => <li key={report.key} className={report.key === activeKey ? "sw-report-active" : undefined}>
          <button type="button" aria-pressed={report.key === activeKey} onClick={() => { setActiveKey(report.key); setError(""); }}>
            <strong>{checkLabel(report.op)}</strong>
            <small title={report.path}>{baseName(report.path)}</small>
          </button>
          <IconButton size="sm" icon="close" label={`删除报告 ${checkLabel(report.op)}`} onClick={() => forget(report.key)} />
        </li>)}
      </ul>
    </section>}
    {active && <p className="sw-acceptance-target" title={active.path}>
      <Badge tone="info">{/\.sldasm$/i.test(active.path) ? "装配体" : "零件"}</Badge>
      <span>{baseName(active.path)} · {new Date(active.at).toLocaleString("zh-CN")}</span>
    </p>}
    <SwParameterTable data={active?.data} loading={Boolean(busy)} error={error}
      onRetry={active ? () => run(active.op, active) : undefined}
      empty={path ? "选择一项检查开始读取。" : "先选择模型，再选择检查项。"} />
  </section>;
}
