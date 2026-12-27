import {useState,useEffect,useMemo} from "react";
import {engineering} from "../lib/engineering-client";
import {Canvas} from "./network-canvas";
import {applicable, draftOf, limit, network, type Item, type Rule, type Review, type Snapshot} from "./standard-network";
import "./standard-graph.css";

type Props={name:string; anchor:number; toTree:(block:number,subject?:string)=>void; source:(name:string,id:number)=>void};
export function StandardGraph({name,source,anchor,toTree}:Props) {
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
  const [message,setMessage]=useState("");
  useEffect(()=>{
    let active=true;
    setBusy(true);setError("");
    engineering("",{action:"standard-graph",name,library}).then(result=>{if(active)setData(result);})
      .catch(e=>{if(active)setError(e.message);}).finally(()=>{if(active)setBusy(false);});
    return ()=>{active=false;};
  },[name,library,tick]);
  const nodes=useMemo(()=>data?network(data):new Map<string,Item>(),[data]);
  const list=useMemo(()=>Array.from(nodes.values()),[nodes]);
  const rules=useMemo(()=>list.filter(t=>t.rule),[list]);
  const home=useMemo(()=>{
    const local=rules.filter(t=>t.doc.name===name);
    return local.find(t=>t.rule?.bound)??local.find(t=>t.rule?.parameter)??local[0]??
      list.find(t=>t.doc.name===name && t.type==="章节")??nodes.get("doc:"+name);
  },[rules,name,nodes,list]);
  const atSource=(t:Item)=>t.doc.name===name&&t.clause&&t.clause.block<=anchor&&t.clause.end>=anchor;
  const linked=anchor?(rules.find(atSource)??list.find(atSource)):undefined;
  const item=nodes.get(selected)??linked??home;
  const conflict=(n:Item)=>n.rule?.issues.some(i=>i.startsWith("潜在冲突"));
  const results=useMemo(()=>list.filter(t=>(!filter||t.type===filter||t.rule?.status===filter||
    (filter==="冲突"&&conflict(t)))&&(!query||[t.label,t.doc.name,t.clause?.section,t.rule?.parameter,t.rule?.subject,t.rule?.condition].join(" ").toLowerCase().includes(query.trim().toLowerCase()))),[list,filter,query]);
  function choose(id:string){
    if(item && item.id!==id)setBack(b=>[...b.slice(-30),item.id]);
    setSelected(id);setShow(false);setMessage("");setError("");
  }
  function browse(value:string){
    setFilter(value);setQuery("");setCount(30);setShow(true);
  }
  async function review(edit:Review){
    if(!item||busy)return;
    setBusy(true);setError("");setMessage("");
    try{
      const snapshot:Snapshot=await engineering("",{action:"standard-graph",name:item.doc.name,library,
        review:{...edit,digest:item.doc.digest}});
      setData(snapshot);setMessage(edit.status==="待审核"?"已保存，待审核":edit.status);
    }catch(e){setError((e as Error).message);}
    finally{setBusy(false);}
  }
  const doc=item?.doc, c=item?.clause;
  return <div className="kg-root">
    <div className="kg-bar">
      <select aria-label="图谱范围" value={library?"all":"local"} disabled={busy} onChange={e=>{
        setLibrary(e.target.value==="all");setBack([]);setData(undefined);setShow(false);setSelected("");}}>
        <option value="local">当前文档</option><option value="all">全规范库</option></select>
      <button disabled={busy||!back.length} onClick={()=>{setSelected(back.at(-1)!);setBack(back.slice(0,-1));setMessage("");}}>返回上个节点</button>
      <select aria-label="节点类型" value={filter} onChange={e=>browse(e.target.value)}>
        <option value="">全部类型</option>
        {[...new Set(list.map(t=>t.type)),"待审核","已发布","已驳回","冲突"].map(k=><option key={k}>{k}</option>)}
      </select>
      <input aria-label="搜索节点" placeholder="搜索条款、对象、参数…" value={query}
        onFocus={()=>setShow(true)} onChange={e=>{setQuery(e.target.value);setShow(true);setCount(30);}}/>
      <button onClick={()=>setShow(!show)}>{show?"收起列表":"节点列表"} · {results.length}</button>
      <button disabled={busy} onClick={()=>refresh(tick+1)}>刷新</button>
    </div>
    {error && <p role="alert">{error}</p>}
    {!item && <p role="status">{busy?"正在整理知识关系…":"图谱尚未就绪，请稍后刷新。"}</p>}
    {item&&doc&&data&&<>
      <div className="kg-summary">
        <span>{data.documents.length} 份资料 · {nodes.size} 个节点 · {list.reduce((n,t)=>n+t.links.length,0)/2} 条关系</span>
        <button onClick={()=>browse("规则")}>规则 {rules.length}</button>
        <button onClick={()=>browse("待审核")}>待审核 {rules.filter(n=>n.rule!.status==="待审核").length}</button>
        <button onClick={()=>browse("冲突")}>潜在冲突 {rules.filter(conflict).length}</button>
        {data.pending.length>0&&<span title={data.pending.join("、")}>另有 {data.pending.length} 份未就绪</span>}
      </div>
      <div className="kg-main">
        <div className="kg-work">
          <Canvas nodes={nodes} center={item} key={item.id+"-"+tick} choose={choose}/>
          {show&&<div className="kg-results">
            <strong>匹配 {results.length} 个节点</strong>
            {results.slice(0,count).map(t=><button key={t.id} onClick={()=>choose(t.id)}>
              <small>{t.type} · {t.rule?.status} {t.doc.name} {t.clause?.source}</small><b>{t.label}</b></button>)}
            {results.length>count&&<button onClick={()=>setCount(count+40)}>加载更多</button>}
          </div>}
        </div>
        <aside key={item.id} className="kg-inspector">
          <small>{item.type} / {doc.code||doc.name}</small>
          <h3>{item.label}</h3>
          <button className="kg-file" onClick={()=>choose("doc:"+doc.name)}>{doc.name}</button>
          {c&&<>
            <small>{c.section&&c.section.length<40?c.section+" · ":""}{c.source} · #{c.block}{c.end!==c.block?" – "+c.end:""}</small>
            {item.label!==c.original&&<blockquote>{c.original}</blockquote>}
            <button onClick={()=>source(doc.name,c.block)}>定位原文</button>
            {doc.name===name&&<><button onClick={()=>toTree(c.block)}>所属章节</button>
              <button onClick={()=>toTree(c.block,item.rule?.subject||(item.type==="对象"?item.label:""))}>工程对象</button></>}
          </>}
          {doc.ocr>0&&<p>含 OCR 识别内容，请对照原件核实数字与符号。</p>}
          {doc.warnings>0&&<p>{doc.warnings} 个内容块未解析，请查看解析提示。</p>}
          {doc.previous&&<p>文件已更新，旧版本审核结果未沿用。</p>}
          {doc.superseded.length>0&&<p>发现代替本版本的声明，请复核已发布规则 · {doc.superseded.join("、")}</p>}
          {doc.replaces.length>0&&<p>文中声明代替 · {doc.replaces.join("、")}</p>}
          {doc.versions.length>0&&<p>同编号文件需核对版本及适用性 · {doc.versions.join("、")}</p>}
          {item.type==="引用"&&<p>{data.catalog.filter(d=>d.code===item.label).map(d=>d.name).join("、")||"库中未匹配到该版本"} · 可切换全规范库查阅关联</p>}
          {message&&<p role="status">{message}</p>}
          {item.rule&&<RulePanel key={item.id+":"+item.rule.revision} rule={item.rule} save={review} busy={busy}/>}
          <details open={!item.rule}><summary>直接关系 · {item.links.length}</summary>
            {item.links.length>100&&<p>下列为前 100 条，画布可翻页浏览全部关系。</p>}
            {item.links.slice(0,100).map((l,i)=><button className="kg-link" key={i} onClick={()=>choose(l.id)}>
              <small>{l.out?"→":"←"} {l.relation}</small> {nodes.get(l.id)?.label}</button>)}
          </details>
          <details><summary>近期审核记录</summary>
            {doc.history.length===0&&<p>尚无审核记录</p>}
            {doc.history.map(h=><button key={h.key+"-"+h.revision} className="kg-link" onClick={()=>choose("doc:"+doc.name+"@"+h.key)}>
              {h.status} · {new Date(h.created).toLocaleString()} · {h.expression}</button>)}
          </details>
        </aside>
      </div>
    </>}
  </div>;
}

function RulePanel({rule,save,busy}:{rule:Rule; save:(r:Review)=>void;busy:boolean}){
  const [draft,setDraft]=useState(()=>draftOf(rule));
  const [input,setInput]=useState("");
  const [dimension,setDimension]=useState("");
  const changed=JSON.stringify(draft)!==JSON.stringify(draftOf(rule));
  const warn=rule.issues.some(i=>i.startsWith("潜在冲突"));
  return <section className="kg-editor">
    <h4>{rule.status} · {rule.strength} {rule.bound&&limit(rule.bound)}</h4>
    {rule.issues.map(i=><p key={i}>{i}</p>)}
    {rule.when&&rule.input&&<label>试算 {rule.input} ({rule.when[3]})<input type="number" value={input} onChange={e=>setInput(e.target.value)}/></label>}
    <p>{applicable(rule,input)}</p>
    {rule.factor&&<label>代入 {rule.factor[2]}（mm）
      <input type="number" min="0" value={dimension} onChange={e=>setDimension(e.target.value)}/>
      {dimension&&Number(dimension)>=0&&<strong>{rule.parameter} {rule.factor[0]} {Number(dimension)*Number(rule.factor[1])} mm</strong>}
    </label>}
    <fieldset disabled={busy}>
      {([["subject","适用对象"],["parameter","工程参数"],["condition","适用条件"]] as const).map(([k,title])=>
        <label key={k}>{title}<input value={draft[k]} onChange={e=>setDraft({...draft,[k]:e.target.value})}/></label>)}
      <label>要求强度<select value={draft.strength} onChange={e=>setDraft({...draft,strength:e.target.value})}>
        {["要求","禁止","推荐","许可"].map(s=><option key={s}>{s}</option>)}</select></label>
      <label>约束内容<textarea rows={3} value={draft.expression} onChange={e=>setDraft({...draft,expression:e.target.value})}/></label>
      <button disabled={!changed&&rule.status==="待审核"} onClick={()=>save({...draft,status:"待审核"})}>{changed?"保存修订":"转待审核"}</button>
      <button disabled={changed||rule.status!=="待审核"} onClick={()=>{if(window.confirm((warn?"存在潜在冲突。":"")+"确认已核对原文并在本地发布该规则？"))save({...draft,status:"已发布"});}}>审核发布</button>
      <button disabled={changed||rule.status==="已驳回"} onClick={()=>save({...draft,status:"已驳回"})}>驳回</button>
    </fieldset>
    <small>仅记录本地审核状态，不自动用于设计验收。</small>
  </section>;
}
