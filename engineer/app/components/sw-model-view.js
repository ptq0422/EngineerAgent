"use client";

import dynamic from "next/dynamic";
import { useEffect, useState } from "react";
import Button from "./ui/button";
import Icon from "./ui-icon";
import IconButton from "./ui/icon-button";
import SwParameterTable from "./sw-parameter-table";
import { componentReference } from "./reference-chip";
import { isAssembly, readSolidWorks } from "../lib/solidworks";

const ModelPreview = dynamic(() => import("./model-preview"), { ssr: false });

// 单零件直接读取源文档，装配体按网格对应的实例名读取零部件。
export default function SwModelView({ url, format, source, name, referencePath, onReference, onStatusChange }) {
  const [item, setItem] = useState(null);
  const selected = item?.name || "";
  const assembly = isAssembly(source);
  const partName = /\.sldprt$/i.test(source || "") ? name : "";
  const picking = Boolean(partName || (assembly && format === "glb"));

  return <section className="sw-model-view" aria-label="三维模型与零部件参数">
    <div className="sw-model-canvas">
      <ModelPreview url={url} format={format} partName={partName}
        selected={selected} onSelect={picking ? (key, row) => setItem(key ? row : null) : undefined} onStatusChange={onStatusChange} />
    </div>
    {selected && <section className="sw-model-params dock-detail" aria-label="零件参数">
      <header className="dock-title">
        <Icon name="layers" /><strong title={selected}>{selected}</strong>
        {onReference && referencePath && <Button size="sm" variant="primary" icon="clip"
          onClick={() => onReference(componentReference(referencePath, selected))}>引用到对话</Button>}
        <IconButton size="sm" icon="close" label="清除选择" onClick={() => setItem(null)} />
      </header>
      <div key={selected} className="dock-data" tabIndex={0} aria-label="零件属性与尺寸">
        <div className="dock-meta">
          <span>{assembly ? "装配体零部件" : "零件"}</span>
          {item.configuration && <span>配置　{item.configuration}</span>}
          {item.fixed != null && <span>{item.fixed ? "固定" : "浮动"}</span>}
          {item.suppressed && <span>已压缩</span>}
        </div>
        <Parameters selected={selected} source={source} assembly={assembly} />
      </div>
    </section>}
    {!picking && assembly && <p className="sw-note">当前显示 STL 网格。点选装配体中的零部件需要包含实例名的 GLB 预览。</p>}
    {!source && <p className="sw-note">此预览来自上传的文件，没有可回读的源文档，暂不支持点选取参数。请从工作区打开 {name}。</p>}
  </section>;
}

function Parameters({ selected, source, assembly }) {
  const [params, setParams] = useState(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(true);
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    if (!selected || !source) { setParams(null); setError(""); return; }
    const abort = new AbortController();
    setBusy(true);
    setError("");
    readSolidWorks(source, { op: "inspect", component: assembly ? selected : undefined }, abort.signal)
      .then(result => { if (!abort.signal.aborted) setParams(result); })
      .catch(failure => { if (!abort.signal.aborted) { setParams(null); setError(failure.message); } })
      .finally(() => { if (!abort.signal.aborted) setBusy(false); });
    return () => abort.abort();
  }, [selected, source, assembly, retry]);

  return <SwParameterTable data={params} loading={busy} error={error}
    onRetry={() => setRetry(value => value + 1)} />;
}
