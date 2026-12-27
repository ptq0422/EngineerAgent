import { useEffect, useRef, useState } from "react";
import { engineering } from "../lib/engineering-client";
import "./reader.css";
import { KnowledgeTree } from "./knowledge-tree";
import { StandardGraph } from "./standard-graph";

type Block = {id:number; parent:number|null; depth:number; kind:string; source:string; text:string; cells:string[]|null};
type Info = {
  engine?:string;fallback?:string;chapters?:number;rules?:number; status:"queued"|"running"|"ready"|"failed"; count:number; counts:Record<string,number>;
  digest:string; finished:string; error?:string; items:Block[]; pageSize:number; total:number;
};
const tabs = {all:"正文", heading:"章节", table:"表格行", formula:"公式", caption:"图表题注", bom:"装配结构", warning:"解析提示"};
type View = keyof typeof tabs;
const waiting = (d:Info) => d.status === "queued" || d.status === "running";
function status(d:Info) {
  if (d.status === "ready") return "已解析 · " + d.count + " 个内容块" + (d.rules!==undefined?" · "+d.rules+" 条候选规则":"") + (d.counts.warning ? " · 有解析提示" : "");
  if (d.status === "running") return "正在解析 · " + d.count + " 个内容块";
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

export function DocumentReader({name,kind,url,onExit,block,onSource,chapter}:{chapter?:boolean;onSource:(name:string,block:number)=>void;block?:number;name:string;kind:string;url:string;onExit:()=>void}) {
  const [mode,setMode] = useState<"graph"|"outline"|"objects"|"raw">(chapter?"outline":block?"raw":kind==="standards"?"graph":"outline");
  const [subject,setSubject]=useState("");
  const graph=mode==="graph";
  function go(to:typeof mode,id:number,part=""){
    if(to==="raw"){jump(id);return;}
    setFocus(id);setSubject(part);setMode(to);
  }
  const ref = useRef<HTMLDialogElement>(null);
  const [view,setView] = useState<View>("all");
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
        const data:Info=await engineering("",{action:"document-ir",kind,name,view,offset,retry:force});
        if (!active) return;
        const target=initialBlock.current;
        if (data.status==="ready" && target) {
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
  },[name,kind,view,offset,tick]);
  useEffect(()=>{
    if (info?.status==="ready") {
      const list=ref.current?.querySelector(".ir-list");
      if (list) list.scrollTop=0;
      ref.current?.querySelector("[data-selected=true]")?.scrollIntoView({block:"center"});
    }
  },[info,focus,mode]);
  function jump(id:number) {
    setMode("raw"); setFocus(id); setView("all"); setOffset(Math.floor((id-1)/info!.pageSize)*info!.pageSize);
  }
  return <dialog ref={ref} className={mode!=="raw"?"ir-reader kg-dialog":"ir-reader"} aria-label={name} onCancel={onExit}>
    <header><div><small>{kind==="design"?"设计知识库":"规范库"} / 文档详情</small><h2>{name}</h2></div>
      <a href={url}>下载原文</a><button onClick={onExit}>关闭</button></header>
    {error && <p role="alert">{error} <button onClick={()=>setTick(t=>t+1)}>重试连接</button></p>}
    {!error && !info && <p role="status">读取文档…</p>}
    {info && <>
      <div className="ir-meta" role="status">{status(info)} {info.engine&&<span> · {info.engine} · {info.chapters??0} 个章节单元</span>}
        {info.finished && <> · {new Date(info.finished).toLocaleString()}</>}
        {info.digest && <span title={info.digest}> · 版本 {info.digest.slice(0,10)}</span>}
        {!waiting(info) && <button onClick={()=>{retry.current=true;setFocus(0);setOffset(0);setView("all");setTick(t=>t+1);}}>重新解析</button>}
      </div>
      {info.fallback&&<p role="status">{info.fallback}</p>}
      {info.error && <p role="alert">{info.error}</p>}
      {info.status==="ready" && <>
        <nav aria-label="文档视图">
          <button aria-pressed={mode==="outline"} onClick={()=>go("outline",focus)}>文档结构树</button>
          <button aria-pressed={mode==="objects"} onClick={()=>go("objects",focus)}>工程对象知识树</button>
          {kind==="standards" && <button aria-pressed={graph} onClick={()=>go("graph",focus)}>知识关系图谱</button>}{(Object.keys(tabs) as View[]).map(key=>
          (key==="all" || info.counts[key]>0) && <button key={key} aria-pressed={mode==="raw"&&view===key}
            onClick={()=>{setFocus(0);setOffset(0);setMode("raw");setView(key);}}>{tabs[key]} {key==="all"?info.count:info.counts[key]}</button>)}</nav>
        {mode==="outline"||mode==="objects"?<KnowledgeTree key={mode+focus+subject} kind={kind} name={name} objects={mode==="objects"} block={focus} subject={subject} go={go}/>:graph?<StandardGraph name={name} anchor={focus} toTree={(id,s)=>go(s===undefined?"outline":"objects",id,s)} source={(file,id)=>file===name?jump(id):onSource(file,id)}/>:<>
        <div className="ir-list">
          {info.items.map(b=><section key={b.id} data-selected={b.id===focus} className={"ir-"+b.kind}>
            <div><small>#{b.id} · {b.source}</small>
              {b.parent && <button onClick={()=>jump(b.parent!)}>上级章节 #{b.parent}</button>}
              {view!=="all" && <button onClick={()=>jump(b.id)}>定位正文</button>}</div>
            {b.kind==="heading"?<h3 style={{paddingLeft:Math.min(6,b.depth-1)*15}}>{b.text}</h3>:
              b.cells?<div className="ir-cells">{b.cells.map((c,i)=><span key={i}>{c}</span>)}</div>:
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
