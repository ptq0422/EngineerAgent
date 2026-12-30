import {useRef,useState,useEffect,useMemo} from "react";
import {engineering} from "../lib/engineering-client";
import {Canvas} from "./network-canvas";
import {network, exportGraph, type Item, type Snapshot, type Grid, type EngineeringTable} from "./standard-network";
import "./standard-graph.css";

type Props={name:string; anchor:number};
export function StandardGraph({name,anchor}:Props) {
  const [library,setLibrary]=useState(false);
  const [data,setData]=useState<Snapshot>();
  const [error,setError]=useState("");
  const [busy,setBusy]=useState(false);
  const [selected,setSelected]=useState("");
  const [query,setQuery]=useState("");
  const [filter,setFilter]=useState("");
  const [show,setShow]=useState(false);
  const [tick,refresh]=useState(0);
  const [back,setBack]=useState<string[]>([]);
  const [count,setCount]=useState(30);
  const [details,setDetails]=useState(false);
  const retry=useRef(false);
  useEffect(()=>{
    let active=true;
    setBusy(true);setError("");
    let timer:number;
    async function load(){
      const force=retry.current;
      retry.current=false;
      const result:Snapshot=await engineering("",{action:"standard-graph",name,library,retry:force});
      if(!active)return;
      if(result.pending.includes(name)){
        timer=window.setTimeout(run,1800);
        return;
      }
      setData(result);
      setBusy(false);
    }
    function run(){void load()
      .catch(e=>{if(active){setError(e.message);setBusy(false);}});}
    run();
    return ()=>{active=false;clearTimeout(timer);};
  },[name,library,tick]);
  const nodes=useMemo(()=>data?network(data):new Map<string,Item>(),[data]);
  const list=useMemo(()=>Array.from(nodes.values()),[nodes]);
  const rules=useMemo(()=>list.filter(t=>t.rule),[list]);
  const parts=useMemo(()=>list.filter(n=>n.type==="零件").sort((a,b)=>b.links.length-a.links.length),[list]);
  const home=useMemo(()=>{
    const local=rules.filter(t=>t.doc.name===name);
    return parts.find(n=>n.links.some(l=>l.out&&nodes.get(l.id)?.doc.name===name))??local.find(t=>t.rule?.bound)??local.find(t=>t.rule?.parameter)??local[0]??
      list.find(t=>t.doc.name===name && t.type==="章节")??nodes.get("doc:"+name);
  },[rules,name,nodes,list,parts]);
  const atSource=(t:Item)=>t.doc.name===name&&t.clause&&(t.clause.evidence?.some(e=>e.block===anchor)||(t.clause.block<=anchor&&t.clause.end>=anchor));
  const linked=anchor?(rules.find(atSource)??list.find(atSource)):undefined;
  const item=nodes.get(selected)??linked??home;
  const results=useMemo(()=>list.filter(t=>(!filter||t.type===filter)&&
    (!query||[t.label,t.doc.name,t.clause?.section,t.rule?.parameter,t.rule?.subject,t.rule?.condition,t.table?.columns.flat(),t.table?.rows.flat()].join(" ").toLowerCase().includes(query.trim().toLowerCase()))),[list,filter,query]);
  useEffect(()=>{
    if(!show&&!details)return;
    function key(event:KeyboardEvent){
      if(event.key==="Escape"){event.preventDefault();setShow(false);setDetails(false);}
    }
    window.addEventListener("keydown",key);
    return ()=>window.removeEventListener("keydown",key);
  },[show,details]);
  function download(){
    const link=document.createElement("a");
    link.href=URL.createObjectURL(new Blob([JSON.stringify(exportGraph(nodes),null,2)],{type:"application/json"}));
    link.download=(library?"规范库":name)+".parts.json";
    link.click();
    setTimeout(()=>URL.revokeObjectURL(link.href),1000);
  }
  function choose(id:string){
    if(item && item.id!==id)setBack(b=>[...b.slice(-30),item.id]);
    setSelected(id);setShow(false);setDetails(true);
  }
  function reset(){
    setBack([]);setSelected(home?.id??"");setShow(false);setDetails(false);
  }
  const doc=item?.doc, c=item?.clause;
  return <div className="kg-root">
    {error&&<p role="alert">{error} <button onClick={()=>{retry.current=true;refresh(tick+1);}}>重试</button></p>}
    {!item&&!error&&<p role="status">{busy?"正在提取零件规范…":"图谱尚未就绪"}</p>}
    {item&&doc&&data&&<div className="kg-main">
      <div className="kg-work">
        <Canvas nodes={nodes} center={item} key={item.id+"-"+tick} choose={choose}/>
        <div className="kg-bar">
          {back.length>0&&<button onClick={()=>{setSelected(back.at(-1)!);setBack(back.slice(0,-1));setDetails(false);}}>← 返回</button>}
          {item!==home&&<button onClick={reset}>中心零件</button>}
          <button aria-expanded={show} onClick={()=>{setShow(!show);setDetails(false);}}>{show?"收起搜索":"搜索节点"}</button>
          <button aria-expanded={details} onClick={()=>{setDetails(!details);setShow(false);}}>{details?"收起详情":item.type==="零件"?"零件规范":"节点详情"}</button>
        </div>
        {show&&<div className="kg-results">
          <div className="kg-row">
            <select aria-label="图谱范围" value={library?"all":"local"} disabled={busy} onChange={e=>{
              setLibrary(e.target.value==="all");setBack([]);setData(undefined);setSelected("");setFilter("");}}>
              <option value="local">当前文档</option><option value="all">全库已生成图谱</option>
            </select>
            <select aria-label="节点类型" value={filter} onChange={e=>{setFilter(e.target.value);setCount(30);}}>
              <option value="">全部类型</option>
              {[...new Set(list.map(t=>t.type))].map(k=><option key={k}>{k}</option>)}
            </select>
          </div>
          <input autoFocus aria-label="搜索节点" placeholder="输入零件、要求或参数" value={query} onChange={e=>{setQuery(e.target.value);setCount(30);}}/>
          <small>{results.length} 个匹配节点</small>
          {results.slice(0,count).map(t=><button key={t.id} onClick={()=>choose(t.id)}>
            <small>{t.type} · {t.doc.name} {t.clause?.source}</small><b>{t.label}</b></button>)}
          {results.length>count&&<button onClick={()=>setCount(count+40)}>加载更多</button>}
        </div>}
      </div>
      {details&&<aside key={item.id} className={item.table?"kg-inspector kg-wide":"kg-inspector"}>
          <button className="kg-close" aria-label="关闭详情" onClick={()=>setDetails(false)}>×</button>
          <small>{item.type} / {doc.code||doc.name}</small>
          <h3>{item.label}</h3>
          {item.table&&<TableDetail table={item.table}/> }
          {item.figure&&<Drawing item={item}/>}
          {item.type==="型式尺寸"&&item.links.map(l=>nodes.get(l.id)).map(n=>n?.figure?<Drawing key={n.id} item={n}/>:null)}
          {(item.type==="零件"||item.type==="型式尺寸")&&<PartRequirements item={item} nodes={nodes} choose={choose}/>}
          {!rules.length&&<p>未提取到零件要求。</p>}
          {item.rule&&<p>{[item.rule.subject,item.rule.parameter,item.rule.condition].filter(Boolean).join(" · ")}</p>}
          <button className="kg-file" onClick={()=>choose("doc:"+doc.name)}>{doc.name}</button>
          {c&&<>
            <small>{c.section&&c.section.length<40?c.section+" · ":""}{c.source} · #{c.block}{c.end!==c.block?" – "+c.end:""}</small>
            {c.evidence?.length ? <details open={!item.table}><summary>要求依据</summary>
              {c.evidence.map(e=><blockquote key={e.block}><small>{e.source}</small>{"\n"}{e.text}</blockquote>)}
            </details> : item.label!==c.original&&<blockquote>{c.original}</blockquote>}
          </>}
          {item.type!=="零件"&&<details open={!item.rule}><summary>直接关系 · {item.links.length}</summary>
            {item.links.length>100&&<p>下列为前 100 条，画布可翻页浏览全部关系。</p>}
            {item.links.slice(0,100).map((l,i)=><button className="kg-link" key={i} onClick={()=>choose(l.id)}>
              <small>{l.out?"→":"←"} {l.relation}</small> {nodes.get(l.id)?.label}
              {nodes.get(l.id)?.rule?.condition&&<small> · {nodes.get(l.id)?.rule?.condition}</small>}</button>)}
          </details>}
          <div className="kg-row kg-actions">
            <button onClick={download}>导出 JSON</button>
            <button disabled={busy} onClick={()=>refresh(tick+1)}>刷新</button>
          </div>
        </aside>}
    </div>}
  </div>;
}

function Drawing({item}:{item:Item}){
  const fig=item.figure!;
  return <figure className="kg-drawing">
    {fig.image&&<a href={fig.image} download={item.doc.name+"-"+fig.id+".webp"} title="下载示意图">
      <img src={fig.image} alt={fig.caption}/>
    </a>}
    <figcaption>{fig.caption} · 第 {fig.page} 页 · {fig.section}</figcaption>
    {fig.tables.length>0&&<small>{fig.tables.join(" / ")}</small>}
  </figure>;
}

function PartRequirements({item,nodes,choose}:{item:Item;nodes:Map<string,Item>;choose:(id:string)=>void}){
  const scope=item.doc.scope;
  const root=item.type==="零件";
  const rows=Array.from(nodes.values()).filter(n=>n.doc===item.doc&&n.rule&&n.rule.status!=="已驳回"&&
    n.rule.subject===(root?item.label:scope?.subject)&&(root||n.rule.category==="型式、尺寸与公差"));
  const form=item.links.find(l=>nodes.get(l.id)?.type==="型式尺寸");
  return <section className="kg-spec">
    {root&&scope?.subject===item.label&&<section className="kg-scope">
      {Object.entries(scope.attributes).map(([k,v])=><p key={k}><b>{k}</b>　{String(v)}</p>)}
    </section>}
    {root&&form&&<button className="kg-form-link" onClick={()=>choose(form.id)}>查看型式与尺寸 →</button>}
    {item.doc.missingTables?.length?<p role="alert">未能恢复 {item.doc.missingTables.join("、")}</p>:null}
    {[...new Set(rows.map(n=>n.rule?.category))].map(category=><section key={category??"general"}>
      <h4>{category||"要求"}</h4>
      {rows.filter(n=>n.rule?.category===category).map(n=><article key={n.id}>
        <button className="kg-requirement" onClick={()=>choose(n.id)}>
          <small>{n.table?n.table.rows.length+" 行 · 查看表格 →":[n.rule?.group,n.rule?.parameter,n.rule?.condition].filter(Boolean).join(" · ")}</small>
          {n.label}
        </button>
      </article>)}
    </section>)}
  </section>;
}
function TableDetail({table:t}:{table:EngineeringTable}){
  return <section className="kg-spec">
    <small>{t.category} · {t.orientation==="columns"?"横排转置":t.orientation==="matrix"?"双轴矩阵":"按行排列"}</small>
    {Object.entries(t.conditions).map(([k,v])=><p key={k}>{k}　{String(v)}</p>)}
    {t.issues.map((v,i)=><p role="alert" key={i}>{v}</p>)}
    {t.axes?.x&&<p>{t.axes.x} × {t.axes.y}</p>}
    <DataGrid grid={t}/>
    {t.secondary&&<><h4>另一轴参数</h4><DataGrid grid={t.secondary}/></>}
    {t.notes.map((v,i)=><p key={i}>{v}</p>)}
  </section>;
}
function DataGrid({grid}:{grid:Grid}){
  const [query,setQuery]=useState("");
  const [value,setValue]=useState("");
  const keys=grid.records.flatMap(r=>r.selectors);
  const range=keys.length&&keys.every(k=>k.op!=="eq"&&k.name===keys[0].name&&k.unit===keys[0].unit)?keys[0]:undefined;
  const matched=new Set(grid.records.filter(r=>r.selectors.length&&r.selectors.every(k=>{
    const v=Number(value),bound=Number(String(k.value).replaceAll(" ",""));
    return {gt:v>bound,gte:v>=bound,lt:v<bound,lte:v<=bound,eq:v===bound}[k.op];
  })).map(r=>r.row));
  const paths=grid.columns.map(([path,,,,unit])=>{
    const labels=path.replaceAll("r/min","r∕min").split("/");
    if(unit&&!path.split("/").includes(unit)&&!path.endsWith("/"+unit))labels[labels.length-1]+=" ("+unit+")";
    return labels;
  });
  const levels=Math.max(...paths.map(p=>p.length));
  const rows=grid.rows.filter((row,i)=>(!range||!value||matched.has(i+1))&&row.join(" ").toLowerCase().includes(query.trim().toLowerCase()));
  return <>
    {range&&<div><label htmlFor="kg-value">按 {range.name} 查档 {range.unit}</label>
      <input id="kg-value" type="number" step="any" placeholder="输入数值匹配区间" value={value} onChange={e=>setValue(e.target.value)}/></div>}
    <div><input aria-label="筛选表格" placeholder="筛选型号、数值或文字" value={query} onChange={e=>setQuery(e.target.value)}/><small>{rows.length} / {grid.rows.length} 行</small></div>
    <section className="kg-grid"><table><thead>
      {Array.from({length:levels},(_,level)=><tr key={level}>{paths.map((p,i)=>{
        if(level>=p.length)return null;
        const leaf=level===p.length-1;
        const matches=(j:number)=>!leaf&&paths[j]?.length>level+1&&p.slice(0,level+1).every((v,k)=>paths[j][k]===v);
        if(matches(i-1))return null;
        let span=1;
        while(matches(i+span))span++;
        return <th key={i} colSpan={span} rowSpan={leaf?levels-level:1}>{p[level]}</th>;
      })}</tr>)}
    </thead><tbody>{rows.map((row,i)=><tr key={i}>{row.map((v,j)=><td key={j} data-role={grid.columns[j][1]}>{v??""}</td>)}</tr>)}</tbody></table></section>
  </>;
}
