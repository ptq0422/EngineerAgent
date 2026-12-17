"use client";

import { useEffect, useRef, useState } from "react";
import Button from "../components/ui/button";
import Icon from "../components/ui-icon";

type Instance = {
  pid: number; created: number; visible: boolean; worker: number | null; task: string | null;
  state: "busy" | "idle" | "closing" | "external"; idleSeconds: number | null;
};
type Snapshot = { limit: number; instances: Instance[]; results?: { pid: number; status: string; message: string }[] };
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

  async function submit(action: object, fallback: string) {
    mutation.current = true;
    generation.current++;
    setBusy(true);
    setMessage("");
    setError("");
    try {
      const updated = await loadInstances(action);
      setData(updated);
      setLimit(null);
      setMessage(updated.results?.length ? updated.results.map(row => `PID ${row.pid} · ${row.message}`).join("\n") : fallback);
    } catch (err) { setError((err as Error).message); }
    finally { mutation.current = false; setBusy(false); }
  }

  function close(row: Instance) {
    if (window.confirm(`关闭 SolidWorks 实例 PID ${row.pid}？请先保存该实例中打开的文档。`)) {
      void submit({ action: "close", pid: row.pid, created: row.created }, "已提交关闭请求。");
    }
  }

  const selected = limit ?? data?.limit ?? 2;
  const idle = data?.instances.filter(row => row.state === "idle").length ?? 0;
  return <section className="resource-surface preference-card settings-wide" id="solidworks-instances">
    <h2><Icon name="monitor" />SolidWorks 实例</h2>
    <form className="resource-form resource-actions preference-unit-form" onSubmit={event => {
      event.preventDefault(); void submit({ action: "limit", limit: selected }, `后台实例上限已设为 ${selected}。`);
    }}>
      <label>后台实例上限 <select value={selected} disabled={!data || busy} onChange={event => setLimit(Number(event.target.value))}>
        {[1, 2, 3, 4].map(value => <option key={value} value={value}>{value}</option>)}
      </select></label>
      <Button type="submit" disabled={!data || selected === data.limit || busy}>保存上限</Button>
      <Button type="button" disabled={busy || idle === 0}
        onClick={() => void submit({ action: "reclaim" }, "当前没有可回收的空闲后台实例。")}>回收空闲实例</Button>
    </form>
    <div className="sw-instance-table">
      <table><thead><tr><th>PID</th><th>归属</th><th>状态</th><th>当前任务</th><th>操作</th></tr></thead>
        <tbody>{data?.instances.map(row => <tr key={`${row.pid}:${row.created}`}>
          <td>{row.pid}</td><td>{row.worker ? `系统执行器 ${row.worker}` : row.visible ? "外部前台" : "外部后台"}</td>
          <td>{labels[row.state]}{row.idleSeconds != null && ` · ${row.idleSeconds} 秒`}</td>
          <td>{row.task || "—"}</td>
          <td><Button size="sm" disabled={busy || row.state === "busy" || row.state === "closing"}
            aria-label={`关闭 PID ${row.pid}`} onClick={() => close(row)}>关闭</Button></td>
        </tr>)}</tbody>
      </table>
    </div>
    {data?.instances.length === 0 && <p className="resource-muted">当前没有 SolidWorks 实例。</p>}
    {!data && !pollError && <p className="resource-muted" role="status">正在读取实例…</p>}
    {(error || pollError) && <p className="resource-feedback error" role="alert">{error || pollError}</p>}
    {message && <p className="resource-feedback sw-instance-message" role="status">{message}</p>}
  </section>;
}
