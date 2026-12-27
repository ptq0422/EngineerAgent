import {useEffect,useMemo,useState} from "react";
import {engineering} from "../lib/engineering-client";
import "./knowledge-tree.css";

type Evidence={block:number;category:string;explicit:string[];excerpt:string};
type Chapter={requirements:Evidence[];start:number; stop:number; parent:number|null; title:string; path:string; source:string; subjects:string[]; inherited:string[]};
type Row={id:number; kind:string; source:string; text:string; cells:string[]|null};
type Mode="outline"|"objects"|"graph"|"raw";
type Props={kind:string;name:string;objects:boolean;block:number;subject:string;
  go:(mode:Mode,block:number,subject?:string)=>void};

function rich(text:string){
  return text.split(/(\*\*[^*]+\*\*)/g).map((s,i)=>i%2?<strong key={i}>{s.slice(2,-2)}</strong>:s);
}

function rowsOf(items:Row[]){
  const groups:Row[][]=[];
  for(const item of items){
    const last=groups.at(-1);
    const table=(s:string)=>s.replace(/ · (表格行|行) \d+$/,"");
    if(item.cells&&last?.[0].cells&&table(item.source)===table(last[0].source)){
      last.push(item);
    }else groups.push([item]);
  }
  return groups;
}

function ChapterBody({chapter,subject,kind,name,go}:Pick<Props,"kind"|"name"|"go"|"subject">&{chapter:Chapter}){
  const [rows,setRows]=useState<Row[]>([]);
  const [error,setError]=useState("");
  useEffect(()=>{
    let active=true;
    engineering("",{action:"document-ir",kind,name,chapter:chapter.start}).then(data=>{
      if(active&&data.items)setRows(data.items);
      else if(active)setError("解析状态已改变，请重新打开。");
    }).catch(e=>{if(active)setError(e.message);});
    return ()=>{active=false;};
  },[kind,name,chapter.start]);
  return <article className="kt-chapter">
    <div className="kt-trace">{chapter.path} · {chapter.source}</div>
    <h3>{chapter.title}</h3>
    {chapter.inherited.includes(subject)&&<small>依据封面对象关联，请核对本节适用范围。</small>}
    <div className="kt-actions">
      <button onClick={()=>go("raw",chapter.start)}>定位原文</button>
      {subject&&<button onClick={()=>go("outline",chapter.start)}>文档结构树</button>}
      {kind==="standards"&&<button onClick={()=>go("graph",chapter.start)}>查看图谱</button>}
      {chapter.subjects.map(s=><button key={s} aria-pressed={s===subject} onClick={()=>go("objects",chapter.start,s)}>{s}</button>)}
    </div>
    {error&&<p role="alert">{error}</p>}
    {!rows.length&&!error&&<p>读取章节…</p>}
    {rowsOf(rows).map(group=>{
      const r=group[0];
      if(r.kind==="heading")return null;
      return <div className={"kt-body kt-"+r.kind} key={r.id}>
        <button className="kt-locate" title="定位此段原文" onClick={()=>go("raw",r.id)}>{r.source}</button>
        {r.cells?<div className="kt-scroll"><table><tbody>{group.map(t=><tr key={t.id} title={t.source}>{t.cells!.map((cell,i)=><td key={i}>{rich(cell)}</td>)}</tr>)}</tbody></table></div>:
          <p>{r.text.split(subject||"\u0000").map((part,i)=><span key={i}>{i>0&&<mark>{subject}</mark>}{rich(part)}</span>)}</p>}
        {kind==="standards"&&r.kind!=="warning"&&<button className="kt-locate" onClick={()=>go("graph",r.id)}>查看关联 →</button>}
      </div>;
    })}
    {rows.length===1&&rows[0].kind==="heading"&&<p>本节正文分布在下级章节中。</p>}
  </article>;
}

export function KnowledgeTree(props:Props){
  const {kind,name,objects,subject,block,go}=props;
  const [sections,setSections]=useState<Chapter[]>([]);
  const [query,setQuery]=useState("");
  const [custom,setCustom]=useState("");
  const [error,setError]=useState("");
  const [collapsed,setCollapsed]=useState<Set<number>>(new Set());
  const [selected,setSelected]=useState(0);
  const [part,setPart]=useState("");
  const [limit,setLimit]=useState(5);
  useEffect(()=>{
    let active=true;
    setError("");
    engineering("",{action:"document-ir",name,kind,tree:true,term:custom||subject}).then(data=>{
      if(active&&data.sections)setSections(data.sections);
      else if(active)setError("资料尚未就绪，请稍后再试。");
    }).catch(e=>{if(active)setError(e.message);});
    return ()=>{active=false;};
  },[name,kind,custom,subject]);
  const groups=useMemo(()=>{
    const map=new Map<string,Chapter[]>();
    for(const section of sections)for(const key of section.subjects){
      if(!map.has(key))map.set(key,[]);
      map.get(key)!.push(section);
    }
    return map;
  },[sections]);
  const childrenOf=useMemo(()=>{
    const tree=new Map<number,Chapter[]>();
    for(const c of sections) {
      const parent=c.parent??0;
      if(!tree.has(parent))tree.set(parent,[]);
      tree.get(parent)!.push(c);
    }
    return tree;
  },[sections]);
  const current=sections.find(c=>c.start<=(selected||block)&&(selected||block)<c.stop)??sections[0];
  const object=part||custom||subject||current?.subjects[0]||groups.keys().next().value||"";
  const related=groups.get(object)??[];
  const evidence=new Map<string,Evidence[]>();
  for(const c of related)for(const r of c.requirements){
    const direct=r.explicit.includes(object);
    if(!direct && r.explicit.length && !c.path.includes(object))continue;
    const key=r.category+(direct?"":" · 上下文关联");
    if(!evidence.has(key))evidence.set(key,[]);
    evidence.get(key)!.push(r);
  }
  const picked=related.find(c=>c.start===selected);
  const content=objects?(picked?[picked]:related.slice(0,limit)):current?[current]:[];
  const matches=(value:string)=>value.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase());
  function branch(chapter:Chapter):React.ReactNode {
    const children=childrenOf.get(chapter.start)??[];
    const open=!collapsed.has(chapter.start);
    return <li key={chapter.start}>
      <div>{children.length>0&&<button aria-label={open?"折叠":"展开"} onClick={()=>{
        const next=new Set(collapsed);if(open)next.add(chapter.start);else next.delete(chapter.start);setCollapsed(next);
      }}>{open?"▾":"▸"}</button>}
      <button className="kt-title" aria-pressed={current===chapter} onClick={()=>setSelected(chapter.start)}>{chapter.title}</button></div>
      {open&&children.length>0&&<ul>{children.map(branch)}</ul>}
    </li>;
  }
  if(error)return <p role="alert">{error}</p>;
  if(!sections.length)return <p>正在整理章节…</p>;
  return <div className="kt-layout">
    <aside>
      <form onSubmit={e=>{e.preventDefault();if(objects&&query.trim()){setCustom(query.trim());setPart("");setSelected(0);setLimit(5);}}}>
        <input aria-label={objects?"查找工程对象":"查找章节"} maxLength={100} placeholder={objects?"输入零件名，回车全文查找":"按章节名称筛选"} value={query} onChange={e=>setQuery(e.target.value)}/>
        {objects&&<button>查找</button>}
      </form>
      {!objects?<><small>{sections.length} 个章节单元</small>
        <ul>{sections.filter(c=>query?matches(c.path):!c.parent).map(c=>query?<li key={c.start}><button onClick={()=>setSelected(c.start)}>{c.path}</button></li>:branch(c))}</ul></>:
        <><small>{groups.size} 个对象 · 按关联章节数排列</small>
        <ul>{[...groups].filter(([s])=>matches(s)).sort((a,b)=>b[1].length-a[1].length).map(([s,chapters])=>
          <li key={s}><button className="kt-title" aria-pressed={object===s} onClick={()=>{setSelected(0);setPart(s);setLimit(5);}}>{s} · {chapters.length}</button>
            {s===object&&<ul>{chapters.map(c=><li key={c.start}><button aria-pressed={picked===c} onClick={()=>setSelected(c.start)}>{c.title}</button></li>)}</ul>}
          </li>)}</ul></>}
    </aside>
    <div className="kt-content" key={object+":"+selected+":"+block}>
      {objects&&<div className="kt-info"><strong>{object||"暂无对象"} · {related.length} 个关联章节</strong>
        {picked&&<button onClick={()=>setSelected(0)}>汇总查看</button>}
        <p>按标题、正文和词表关联，含上下文。可输入其他零件名查找遗漏。</p>
        {!picked&&[...evidence].map(([key,rows])=><details key={key}>
          <summary>{key} · {rows.length} 条原文线索</summary>
          {rows.map(r=><button key={r.block} onClick={()=>go("raw",r.block)}>#{r.block}　{r.excerpt}</button>)}
        </details>)}</div>}
      {content.map(c=><ChapterBody key={c.start} chapter={c} subject={objects?object:""} kind={kind} name={name} go={go}/>)}
      {objects&&!picked&&limit<related.length&&<button onClick={()=>setLimit(limit+5)}>继续查看剩余 {related.length-limit} 章</button>}
    </div>
  </div>;
}
