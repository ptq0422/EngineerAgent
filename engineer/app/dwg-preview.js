"use client";

import { useEffect, useMemo, useState } from "react";
import EntityInspector, { entityShape } from "./entity-inspector";

const noHighlights = [];
export default function DwgPreview({ file, highlights = noHighlights, inspector }) {
  const [result, setResult] = useState({});
  const [zoom, setZoom] = useState(100);
  const [inspect, setInspect] = useState(false);
  const [internalSelection, setInternalSelection] = useState(null);
  const selected = inspector ? inspector.selected : internalSelection;
  const onSelect = inspector ? inspector.onSelect : setInternalSelection;
  const onResult = inspector?.onResult;
  const hitShapes = useMemo(() => result.entities?.map((entity, index) => {
    const shape = entityShape(entity);
    if (!shape) return null;
    const { tag: Shape, ...props } = shape;
    return <Shape key={index} {...props} data-entity={index} className="dwg-hit-shape" vectorEffect="non-scaling-stroke" />;
  }), [result.entities]);
  const { tag: SelectedShape, ...selectedShapeProps } = result.entities?.[selected] && entityShape(result.entities[selected]) || {};

  useEffect(() => {
    onResult?.(result);
    return () => onResult?.(null);
  }, [onResult, result]);
  useEffect(() => {
    setResult({});
    setZoom(100);
    setInspect(false);
    setInternalSelection(null);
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
      if (active) worker.postMessage({ buffer, highlights }, [buffer]);
    }).catch(() => finish({ error: "无法读取 DWG 文件。" }));
    return () => {
      active = false;
      clearTimeout(timeout);
      worker.terminate();
      if (url) URL.revokeObjectURL(url);
    };
  }, [file, JSON.stringify(highlights)]);

  if (!file || result.error || !result.entities) return <p className="preview-message" role="status">
    {result.error || (file ? "正在解析 DWG…" : "选择 DWG 文件，或从工作区列表中点击图纸。")}
  </p>;
  return <div className="dwg-view">
    {highlights.length > 0 && <p className="highlight-legend">橙色轮廓为本任务修改目标（{new Set(highlights.map(row => row.handle)).size} 个实体）。图块以整体包围框定位。</p>}
    <div className="dwg-toolbar" aria-label="DWG 缩放">
      {!inspector && <button className="dwg-inspector-toggle" aria-expanded={inspect}
        onClick={() => setInspect(!inspect)}>图元信息（{result.total}）</button>}
      {result.url && <>
      <button aria-label="缩小图纸" disabled={zoom <= 50} onClick={() => setZoom(zoom - 25)}>−</button>
      <button aria-label="重置缩放" onClick={() => setZoom(100)}>{zoom}%</button>
      <button aria-label="放大图纸" disabled={zoom >= 400} onClick={() => setZoom(zoom + 25)}>＋</button>
      </>}
    </div>
    {inspect && <EntityInspector result={result} selected={selected} onSelect={onSelect} />}
    <div className="dwg-canvas">
      {result.url ? <div className="dwg-image-stack" style={{ width: `${zoom}%`, height: `${zoom}%` }}>
        <img alt={file.name} src={result.url} draggable={false} />
        {result.viewBox && <svg className="dwg-pick-layer" viewBox={result.viewBox} preserveAspectRatio="xMinYMin meet"
          fill="none" aria-label="图元定位" onClick={event => {
            const index = event.target.getAttribute("data-entity");
            if (index !== null) onSelect(Number(index));
          }}>
          {hitShapes}
          {SelectedShape && <SelectedShape {...selectedShapeProps} data-entity={selected}
            className="dwg-selected-shape" vectorEffect="non-scaling-stroke" />}
        </svg>}
      </div> : <p className="preview-message" role="status">{result.renderNote}</p>}
    </div>
  </div>;
}
