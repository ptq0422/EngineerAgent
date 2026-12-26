"use client";

import { useEffect, useRef, useState } from "react";
import Button from "../components/ui/button";
import Icon from "../components/ui-icon";

type Instance = {
  pid: number; created: number; visible: boolean; worker: number | null; task: string | null;
  state: "busy" | "idle" | "closing" | "external"; idleSeconds: number | null;
};
type Snapshot = { limit: number; analysisLimit: number; instances: Instance[] };
const labels = { busy: "使用中", idle: "空闲", closing: "正在关闭", external: "外部状态未知" };

async function loadInstances(action?: object, signal?: AbortSignal): Promise<Snapshot> {
  const response = await fetch("/api/solidworks-instances", { cache: "no-store", signal,
    ...(action && { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(action) }) });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "无法读取 SolidWorks 实例。");
  return data;
}

export default function SolidWorksInstances() {
  const [data, setData] = useState<Snapshot | null>(null);
  const [limit, setLimit] = useState<number | null>(null);
  const [analysisLimit, setAnalysisLimit] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [pollError, setPollError] = useState("");
  const mutation = useRef(false);
  const generation = useRef(0);

  useEffect(() => {
    const controller = new AbortController();
    let polling = false;
    async function refresh() {
      if (polling || mutation.current) return;
      const current = generation.current;
      polling = true;
      try {
        const snapshot = await loadInstances(undefined, controller.signal);
        if (!controller.signal.aborted && generation.current === current) {
          setData(snapshot);
          setPollError("");
        }
      } catch (err) {
        if (!controller.signal.aborted && generation.current === current) setPollError((err as Error).message);
      } finally { polling = false; }
    }
    void refresh();
    const timer = window.setInterval(() => { void refresh(); }, 4000);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, []);

  async function saveLimit(selected: number, analysis = false) {
    mutation.current = true;
    generation.current++;
    setBusy(true);
    setMessage("");
    setError("");
    try {
      const updated = await loadInstances({ action: analysis ? "analysis-limit" : "limit", limit: selected });
      setData(updated);
      if (analysis) setAnalysisLimit(null);
      else setLimit(null);
      setMessage(analysis ? `需求分析并发数已设为 ${updated.analysisLimit}。` : `并行实例上限已设为 ${updated.limit}。`);
    } catch (err) { setError((err as Error).message); }
    finally { mutation.current = false; setBusy(false); }
  }

  const selected = limit ?? data?.limit ?? 2;
  const analysis = analysisLimit ?? data?.analysisLimit ?? 3;
  return <section className="resource-surface preference-card settings-wide" id="solidworks-instances">
    <h2><Icon name="monitor" />SolidWorks 实例</h2>
    <p className="resource-muted">SolidWorks 仅在前台运行。普通任务共用一个主实例，工作台不会关闭主实例或外部实例。</p>
    <p className="resource-muted">多零件、静态建模等并行任务按需启动额外实例。上限包含主实例。额外实例空闲约两分钟且文档均已保存时，系统会自动关闭。</p>
    <form className="resource-form resource-actions preference-unit-form" onSubmit={event => {
      event.preventDefault(); void saveLimit(selected);
    }}>
      <label>并行实例上限 <select value={selected} disabled={!data || busy} onChange={event => setLimit(Number(event.target.value))}>
        {[1, 2, 3, 4].map(value => <option key={value} value={value}>{value}</option>)}
      </select></label>
      <Button type="submit" disabled={!data || selected === data.limit || busy}>保存上限</Button>
    </form>
    <p className="resource-muted">分零件建模和分零件总装建模时，每个任务默认同时分析 3 批需求。此设置从下一次分析生效，不占用 SolidWorks 实例。</p>
    <form className="resource-form resource-actions preference-unit-form" onSubmit={event => {
      event.preventDefault(); void saveLimit(analysis, true);
    }}>
      <label>需求分析并发数 <select value={analysis} disabled={!data || busy} onChange={event => setAnalysisLimit(Number(event.target.value))}>
        {[1, 2, 3, 4].map(value => <option key={value} value={value}>{value}</option>)}
      </select></label>
      <Button type="submit" disabled={!data || analysis === data.analysisLimit || busy}>保存并发数</Button>
    </form>
    <div className="sw-instance-table">
      <table><thead><tr><th>PID</th><th>归属</th><th>状态</th><th>当前任务</th></tr></thead>
        <tbody>{data?.instances.map(row => <tr key={`${row.pid}:${row.created}`}>
          <td>{row.pid}</td><td>{row.worker === 1 ? "主实例" : row.worker ? `额外实例 ${row.worker}` : "外部实例"}</td>
          <td>{labels[row.state]}{row.idleSeconds != null && ` · ${row.idleSeconds} 秒`}</td>
          <td>{row.task || "—"}</td>
        </tr>)}</tbody>
      </table>
    </div>
    {data?.instances.length === 0 && <p className="resource-muted">当前没有 SolidWorks 实例。</p>}
    {!data && !pollError && <p className="resource-muted" role="status">正在读取实例…</p>}
    {(error || pollError) && <p className="resource-feedback error" role="alert">{error || pollError}</p>}
    {message && <p className="resource-feedback sw-instance-message" role="status">{message}</p>}
  </section>;
}
