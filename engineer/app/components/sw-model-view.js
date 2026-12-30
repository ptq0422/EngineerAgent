"use client";

import dynamic from "next/dynamic";
import { useEffect, useState } from "react";
import Button from "./ui/button";
import SwParameterTable from "./sw-parameter-table";
import { componentReference } from "./reference-chip";
import { isAssembly, readSolidWorks } from "../lib/solidworks";

const ModelPreview = dynamic(() => import("./model-preview"), { ssr: false });

// 单零件直接读取源文档，装配体按网格对应的实例名读取零部件。
export default function SwModelView({ url, format, source, name, referencePath, onReference, onStatusChange }) {
  const [components, setComponents] = useState(null);
  const [selected, setSelected] = useState("");
  const [params, setParams] = useState(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [retry, setRetry] = useState(0);
  const assembly = isAssembly(source);
  const partName = /\.sldprt$/i.test(source || "") ? name : "";
  const picking = Boolean(partName || (assembly && format === "glb"));

  useEffect(() => {
    if (!picking || !assembly) return;
    const abort = new AbortController();
    readSolidWorks(source, { op: "components" }, abort.signal)
      .then(result => { if (!abort.signal.aborted) setComponents(result.components ?? []); })
      .catch(() => { if (!abort.signal.aborted) setComponents([]); });
    return () => abort.abort();
  }, [source, assembly, picking]);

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

  return <section className="sw-model-view" aria-label="三维模型与零部件参数">
    <div className="sw-model-canvas">
      <ModelPreview url={url} format={format} components={components} partName={partName}
        selected={selected} onSelect={picking ? setSelected : undefined} onStatusChange={onStatusChange} />
    </div>
    {picking && <div className="sw-model-params">
      <header className="sw-params-head">
        <strong title={selected || undefined}>{(assembly ? selected : name) || "未选择零部件"}</strong>
        <div className="sw-params-actions">
          {selected && onReference && referencePath &&
            <Button size="sm" variant="primary" icon="clip"
              onClick={() => onReference(componentReference(referencePath, assembly ? selected : name))}>引用到对话</Button>}
          {selected && <Button size="sm" variant="ghost" icon="close"
            onClick={() => setSelected("")}>清除选择</Button>}
        </div>
      </header>
      <SwParameterTable data={params} loading={busy} error={error}
        onRetry={() => setRetry(value => value + 1)}
        empty={assembly ? "单击模型中的零件，读取它的质量、属性和尺寸。" : "单击模型读取该零件的质量、属性和尺寸。"} />
    </div>}
    {!picking && assembly && <p className="sw-note">当前显示 STL 网格。点选装配体中的零部件需要包含实例名的 GLB 预览。</p>}
    {!source && <p className="sw-note">此预览来自上传的文件，没有可回读的源文档，暂不支持点选取参数。请从工作区打开 {name}。</p>}
  </section>;
}
