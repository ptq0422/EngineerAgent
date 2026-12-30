import { useEffect, useRef, useState } from "react";
import { engineering } from "../lib/engineering-client";
import "./reader.css";

import { StandardGraph } from "./standard-graph";

type Block = {id:number; parent:number|null; depth:number; kind:string; source:string; text:string; cells:string[]|null};
type Info = {
  engine?:string;fallback?:string;chapters?:number;rules?:number; status:"queued"|"running"|"ready"|"failed"; count:number; counts:Record<string,number>;
  digest:string; finished:string; error?:string; items:Block[]; pageSize:number; total:number;
};
const waiting = (d:Info) => d.status === "queued" || d.status === "running";
function status(d:Info) {
  if (d.status === "ready") return "已解析" + (d.counts.warning ? " · 有解析提示" : "");
  if (d.status === "running") return "正在解析";
  return d.status === "queued" ? "等待解析" : "解析失败 · 点击查看";
}

export function useDocuments(kind:string, files:string[]|null) {
  const [states,setStates] = useState<Record<string,string>>({});
  const [notice,setNotice] = useState("");
  const [tick,setTick] = useState(0);
  useEffect(() => {
    if (!files?.length) return;
    let active = true, timer:number;
    async function update() {
      try {
        const {documents}:{documents:Record<string,Info>} = await engineering("", {action:"document-ir",kind});
        if (!active) return;
        setNotice("");
        setStates(Object.fromEntries(Object.entries(documents).map(([k,v]) => [k,status(v)])));
        if (Object.values(documents).some(waiting)) timer = window.setTimeout(update,1500);
      } catch {
        if (active) setNotice("暂时无法读取解析状态，仍可下载原文。点击文件名可重试连接。");
      }
    }
    void update();
    return () => {active=false; clearTimeout(timer);};
  },[files,kind,tick]);
  return {states,notice,refresh:()=>setTick(t=>t+1)};
}

function AssemblyRow({text}:{text:string}) {
  const obj = JSON.parse(text);
  return <div><strong>{obj.name}</strong> · {obj.id}
    {obj.definition ? <p>实例 · 定义 {obj.definition} · {obj.parent ? "上级 " + obj.parent : "根装配"}</p> :
      obj.relation ? <p>{obj.a.occurrence}.{obj.a.feature} ↔ {obj.b.occurrence}.{obj.b.feature} · {obj.relation}</p> :
      <p>{obj.kind==="assembly"?"装配定义":"零件定义"} · {obj.revision} · {Object.values(obj.features).join(" / ")}</p>}</div>;
}

export function DocumentReader({name,kind,url,onExit,block}:{block?:number;name:string;kind:string;url:string;onExit:()=>void}) {
  const graph=kind==="standards";
  const ref = useRef<HTMLDialogElement>(null);
  const [offset,setOffset] = useState(0);
  const [focus,setFocus] = useState(block ?? 0);
  const initialBlock = useRef(block);
  const [tick,setTick] = useState(0);
  const retry = useRef(false);
  const [info,setInfo] = useState<Info|null>(null);
  const [error,setError] = useState("");
  useEffect(()=>{const dialog=ref.current!; dialog.showModal(); return ()=>dialog.close();},[]);
  useEffect(()=>{
    let active=true, timer:number;
    setError(""); setInfo(null);
    async function read() {
      try {
        const force=retry.current;
        retry.current=false;
        const data:Info=await engineering("",{action:"document-ir",kind,name,summary:graph,offset,retry:force});
        if (!active) return;
        const target=initialBlock.current;
        if (!graph && data.status==="ready" && target) {
          initialBlock.current=undefined;
          if (target>data.pageSize && target<=data.total) {
            setOffset(Math.floor((target-1)/data.pageSize)*data.pageSize);
            return;
          }
        }
        setInfo(data);
        if (waiting(data)) timer=window.setTimeout(read,1000);
      } catch(e) {if(active) setError((e as Error).message);}
    }
    void read();
    return ()=>{active=false; clearTimeout(timer);};
  },[name,kind,graph,offset,tick]);
  useEffect(()=>{
    if (info?.status==="ready") {
      const list=ref.current?.querySelector(".ir-list");
      if (list) list.scrollTop=0;
      ref.current?.querySelector("[data-selected=true]")?.scrollIntoView({block:"center"});
    }
  },[info,focus,graph]);
  function reparse(){retry.current=true;setFocus(0);setOffset(0);setTick(t=>t+1);}
  return <dialog ref={ref} className={graph?"ir-reader kg-dialog":"ir-reader"} aria-label={name} onCancel={onExit}>
    <header><div><small>{graph?"规范库 / 零件知识图谱":"设计知识库 / 文档详情"}</small><h2>{name}</h2></div>
      <a href={url}>下载原文</a>{graph&&<button disabled={!info||waiting(info)} onClick={reparse}>重新解析</button>}<button onClick={onExit}>关闭</button></header>
    {error && <p role="alert">{error} <button onClick={()=>setTick(t=>t+1)}>重试连接</button></p>}
    {!error && !info && <p role="status">读取文档…</p>}
    {info && <>
      {graph&&waiting(info)&&<p role="status">{status(info)}</p>}
      {!graph&&<div className="ir-meta" role="status">{status(info)} {info.engine&&<span> · {info.engine}</span>}
        {info.finished && <> · {new Date(info.finished).toLocaleString()}</>}
        {info.digest && <span title={info.digest}> · 版本 {info.digest.slice(0,10)}</span>}
        {!waiting(info) && <button onClick={reparse}>重新解析</button>}
      </div>}
      {!graph&&info.fallback&&<p role="status">{info.fallback}</p>}
      {info.error && <p role="alert">{info.error}</p>}
      {info.status==="ready" && <>
        {graph?<StandardGraph name={name} anchor={focus}/>:<>
        <div className="ir-list">
          {info.items.map(b=><section key={b.id} data-selected={b.id===focus} className={"ir-"+b.kind}>
            <div><small>#{b.id} · {b.source}</small>
            </div>
            {b.cells?<div className="ir-cells">{b.cells.map((c,i)=><span key={i}>{c}</span>)}</div>:
              b.kind==="bom"?<AssemblyRow text={b.text}/>:<p>{b.text}</p>}
          </section>)}
        </div>
        <footer><button disabled={!offset} onClick={()=>{setFocus(0);setOffset(offset-info.pageSize);}}>上一页</button>
          {offset+1} – {offset+info.items.length} / {info.total}
          <button disabled={offset+info.pageSize>=info.total} onClick={()=>{setFocus(0);setOffset(offset+info.pageSize);}}>下一页</button></footer></>}
      </>}
    </>}
  </dialog>;
}
