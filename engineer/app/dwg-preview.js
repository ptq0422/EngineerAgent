"use client";

import { useEffect, useState } from "react";

const labels = {
  type: "类型", handle: "标识", layer: "图层", colorIndex: "颜色索引", colorName: "颜色",
  lineType: "线型", lineweight: "线宽编码", center: "圆心", radius: "半径",
  startPoint: "起点", endPoint: "终点", startAngle: "起始角（弧度）", endAngle: "结束角（弧度）",
  vertices: "顶点（最多显示 200 个）", numberOfVertices: "顶点数", position: "位置", insertionPoint: "插入点",
  text: "文字", textHeight: "字高", name: "名称", rotation: "旋转角（弧度）", elevation: "高程", thickness: "厚度",
  extrusionDirection: "挤出方向",
};

function EntityInspector({ entities, total }) {
  const [filter, setFilter] = useState("");
  const [selected, setSelected] = useState(null);
  const visible = entities.map((entity, index) => ({ entity, index })).filter(({ entity }) =>
    `${entity.type} ${entity.layer ?? ""} ${entity.handle ?? ""}`.toLowerCase().includes(filter.trim().toLowerCase()));
  const current = visible.find(item => item.index === selected) ?? visible[0];
  return <div className="dwg-inspector">
    <div className="dwg-entity-controls">
      <input type="search" aria-label="筛选图元" placeholder="按类型、图层或标识筛选" value={filter}
        onChange={event => setFilter(event.target.value)} />
      <select aria-label="选择图元" value={current?.index ?? ""} disabled={!current}
        onChange={event => setSelected(Number(event.target.value))}>
        {!current && <option value="">没有匹配图元</option>}
        {visible.map(({ entity, index }) => <option key={index} value={index}>
          {`${entity.type} · ${entity.layer || "—"} · #${entity.handle || index + 1}`}
        </option>)}
      </select>
    </div>
    {entities.length < total && <p>共 {total} 个图元，面板列出前 {entities.length} 个。</p>}
    {current && <dl>{Object.entries(current.entity).filter(([, value]) => value !== "").map(([key, value]) =>
      <div key={key}><dt>{labels[key]}</dt><dd>{typeof value === "object" ? JSON.stringify(value) : String(value)}</dd></div>)}</dl>}
  </div>;
}

export default function DwgPreview({ file }) {
  const [result, setResult] = useState({});
  const [zoom, setZoom] = useState(100);
  const [inspect, setInspect] = useState(false);
  useEffect(() => {
    setResult({});
    setZoom(100);
    setInspect(false);
    if (!file) return;
    if (file.size > 50_000_000) {
      setResult({ error: "DWG 超出 50 MB 预览上限。" });
      return;
    }
    const worker = new Worker("/dwg-worker.js", { type: "module" });
    let active = true;
    let url;
    const timeout = setTimeout(() => {
      worker.terminate();
      setResult({ error: "DWG 解析超时，请尝试较小的图纸。" });
    }, 30_000);
    function finish(message) {
      if (!active) return;
      clearTimeout(timeout);
      worker.terminate();
      setResult(message);
    }
    worker.onmessage = ({ data }) => {
      if (data.svg) {
        url = URL.createObjectURL(new Blob([data.svg], { type: "image/svg+xml" }));
        finish({ ...data, svg: undefined, url });
      } else finish(data);
    };
    worker.onerror = () => finish({ error: "DWG 解析器加载失败，请刷新后重试。" });
    file.arrayBuffer().then(buffer => {
      if (active) worker.postMessage(buffer, [buffer]);
    }).catch(() => finish({ error: "无法读取 DWG 文件。" }));
    return () => {
      active = false;
      clearTimeout(timeout);
      worker.terminate();
      if (url) URL.revokeObjectURL(url);
    };
  }, [file]);

  if (!file || result.error || !result.entities) return <p className="preview-message" role="status">
    {result.error || (file ? "正在解析 DWG…" : "选择 DWG 文件，或从工作区列表中点击图纸。")}
  </p>;
  return <div className="dwg-view">
    <div className="dwg-toolbar" aria-label="DWG 缩放">
      <button className="dwg-inspector-toggle" aria-expanded={inspect}
        onClick={() => setInspect(!inspect)}>图元信息（{result.total}）</button>
      {result.url && <>
      <button aria-label="缩小图纸" disabled={zoom <= 50} onClick={() => setZoom(zoom - 25)}>−</button>
      <button aria-label="重置缩放" onClick={() => setZoom(100)}>{zoom}%</button>
      <button aria-label="放大图纸" disabled={zoom >= 400} onClick={() => setZoom(zoom + 25)}>＋</button>
      </>}
    </div>
    {inspect && <EntityInspector entities={result.entities} total={result.total} />}
    <div className="dwg-canvas">
      {result.url ? <img alt={file.name} src={result.url} draggable={false} style={{ width: `${zoom}%`, height: `${zoom}%` }} /> :
        <p className="preview-message" role="status">{result.renderNote}</p>}
    </div>
  </div>;
}
