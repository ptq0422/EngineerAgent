import {useEffect, useMemo, useRef, useState} from "react";
import type {Item} from "./standard-network";

const step=254, gap=100, w=172, h=68;
const pageSize=(item:Item)=>item.type==="零件"?10:item.links.length>6?5:6;
const colors:Record<string,string>={工程表:"#176c80",规范:"#344b76",章节:"#435d89",条款:"#435d89",规则:"#137566",零件:"#7c5398",要求分组:"#24638a",型式尺寸:"#0d736d",示意图:"#995c1c",材料:"#975227",工艺:"#147460",特征:"#35557a",检验方法:"#786119",
  参数:"#2a6f9f",条件:"#a26419",限值:"#a26419",强度:"#9a526d",引用:"#506a7b"};
type Point={item:Item;x:number;y:number};
function layout(nodes:Map<string,Item>,center:Item,hops:number,page:number){
  const placed:Point[]=[{item:center,x:0,y:0}];
  const seen=new Set([center.id]);
  const paths:{left:Point;right:Point;label:string;forward:boolean}[]=[];
  const n=pageSize(center);
  const slice=center.links.slice(page*n,(page+1)*n);
  slice.forEach(l=>seen.add(l.id));
  type Link=Item["links"][number];
  type Branch={link:Link; item:Item; children:Branch[]; rows:number};
  function branch(link:Link,depth:number):Branch {
    const item=nodes.get(link.id)!;
    const links:Link[]=[];
    if(depth<hops){
      for(const next of item.links){
        if(seen.has(next.id)) continue;
        links.push(next);
        seen.add(next.id);
        if(links.length>=(depth===1 && slice.length<=2?2:1)) break;
      }
    }
    const children=links.map(next=>branch(next,depth+1));
    return {link,item,children,rows:Math.max(1,children.reduce((sum,c)=>sum+c.rows,0))};
  }
  function place(parent:Point,branches:Branch[],side:number,row:number){
    for(const {link,item,children,rows} of branches){
      const point={item,x:parent.x+side*step,y:(row+(rows-1)/2)*gap};
      placed.push(point);
      paths.push({left:parent,right:point,label:link.relation.length>5?"要求":link.relation,forward:link.out});
      place(point,children,side,row);
      row+=rows;
    }
  }
  for(const side of [-1,1]){
    const branches=slice.filter((l,i)=>center.type==="零件"?i%2===(side===1?0:1):l.out===(side===1)).map(link=>branch(link,1));
    place(placed[0],branches,side,(1-branches.reduce((n,b)=>n+b.rows,0))/2);
  }
  const xs=placed.map(p=>p.x),ys=placed.map(p=>p.y);
  return {placed,paths,cx:(Math.max(...xs)+Math.min(...xs))/2,cy:(Math.max(...ys)+Math.min(...ys))/2,
    width:Math.max(...xs)-Math.min(...xs)+w+42,height:Math.max(...ys)-Math.min(...ys)+h+52};
}

export function Canvas({nodes,center,choose}:{nodes:Map<string,Item>;center:Item;choose:(id:string)=>void}){
  const [hops,setHops]=useState(2),[page,setPage]=useState(0);
  const [size,setSize]=useState({w:760,h:440});
  const [pan,setPan]=useState({x:0,y:0}),[zoom,setZoom]=useState(1);
  const box=useRef<HTMLDivElement>(null), drag=useRef<{x:number;y:number}|null>(null);
  const graph=useMemo(()=>layout(nodes,center,hops,page),[nodes,center,hops,page]);
  useEffect(()=>{
    const observer=new ResizeObserver(([entry])=>setSize({w:entry.contentRect.width,h:entry.contentRect.height}));
    observer.observe(box.current!);
    return ()=>observer.disconnect();
  },[]);
  const fit=Math.min(1.16,size.w/graph.width,Math.max(80,size.h-120)/graph.height);
  const scale=fit*zoom;
  function reset(){setZoom(1);setPan({x:0,y:0});}
  return <div className="kg-map" ref={box}
    onPointerDown={e=>{if((e.target as Element).closest("button"))return;
      e.currentTarget.setPointerCapture(e.pointerId);drag.current={x:e.clientX-pan.x,y:e.clientY-pan.y};}}
    onPointerMove={e=>{if(drag.current)setPan({x:e.clientX-drag.current.x,y:e.clientY-drag.current.y});}}
    onLostPointerCapture={()=>{drag.current=null;}} onPointerUp={()=>{drag.current=null;}}>
    <div className="kg-plane" style={{transform:"translate("+pan.x+"px,"+pan.y+"px) scale("+scale+") translate("+(-graph.cx)+"px,"+(-graph.cy)+"px)"}}>
      <svg width="1" height="1" style={{overflow:"visible",position:"absolute"}} aria-hidden="true">
        <defs><marker id="kg-tip" markerWidth="7" markerHeight="7" refX="6" refY="3.5" orient="auto"><path d="M0,0 L7,3.5 L0,7Z" fill="#789596"/></marker></defs>
        {graph.paths.map(({left:a,right:b,label,forward},i)=>{
          const [p,q]=forward?[a,b]:[b,a];
          const dir=Math.sign(q.x-p.x);
          const x=p.x+dir*w/2, end=q.x-dir*w/2, mid=(x+end)/2;
          const y=a.y*.12+b.y*.88;
          const tx=mid+(b.x>a.x?9:-9);
          return <g key={i}><path d={`M${x},${p.y} C${mid},${p.y} ${mid},${q.y} ${end-dir*2},${q.y}`} fill="none" stroke="#8ca8aa" strokeWidth="1.5" markerEnd="url(#kg-tip)"/>
            <text x={tx} y={y-5} fontSize="12" textAnchor="middle" stroke="var(--surface-panel)" strokeWidth="4" paintOrder="stroke" fill="var(--text-secondary)">{label}</text></g>;
        })}
      </svg>
      {graph.placed.map(({item,x,y})=><button className="kg-node" data-depth={Math.abs(x/step)} key={item.id} title={item.label} aria-pressed={item===center}
        style={{left:x-w/2,top:y-h/2,width:w,height:h,borderColor:colors[item.type],background:item===center?colors[item.type]:undefined}}
        onClick={()=>choose(item.id)}>
        <span style={{color:item===center?"white":colors[item.type]}}>{item.rule?.condition||item.type+" · "+item.links.length}</span>
        {item.figure?.image?<img className="kg-preview" src={item.figure.image} alt={item.figure.caption}/>:<b>{item.rule?.target?item.rule.relation+" · "+item.rule.target:item.label}</b>}</button>)}
    </div>
    <div className="kg-controls">
      {[2,3,4].map(n=><button key={n} aria-pressed={hops===n} onClick={()=>{setHops(n);reset();}}>{n} 跳</button>)}
      <button aria-label="缩小" onClick={()=>setZoom(Math.max(.4,zoom/1.25))}>−</button>
      <button aria-label="放大" onClick={()=>setZoom(Math.min(5,zoom*1.25))}>＋</button>
      <button onClick={reset}>适配</button>
      {center.links.length>pageSize(center) && <><button disabled={!page} onClick={()=>{setPage(page-1);reset();}}>‹</button>
        {page+1}/{Math.ceil(center.links.length/pageSize(center))}
        <button disabled={(page+1)*pageSize(center)>=center.links.length} onClick={()=>{setPage(page+1);reset();}}>›</button></>}
    </div>
  </div>;
}
