export type Bound=[string,string,string,string];
export type Fields={subject:string; parameter:string; condition:string; expression:string; strength:string};
export type Review=Fields & {key:string; revision:number; status:string};
export type Rule=Review & {issues:string[]; bound?:Bound; when?:Bound; factor?:[string,string,string]; input:string};
type Clause={original:string;block:number; end:number; source:string; text:string; section:string; parent:number|null; refs:string[]; rules:Rule[]; title:boolean};
type Doc={replaces:string[];superseded:string[];name:string; code:string; digest:string; clauses:Clause[]; history:(Review & {created:string})[]; versions:string[]; ocr:number; warnings:number; previous?:boolean};
export type Snapshot={documents:Doc[]; catalog:Pick<Doc,"name"|"code"|"digest">[]; pending:string[]};
export type Item={id:string; label:string; type:string; doc:Doc; clause?:Clause; rule?:Rule; links:{id:string; relation:string; out:boolean}[]};
export const limit=(b:Bound)=>b[0]==="区间"?b[1]+" – "+b[2]+" "+b[3]:b[0]+" "+b[1]+" "+b[3];
export const draftOf=(r:Rule):Review=>({key:r.key,revision:r.revision,status:r.status,subject:r.subject,parameter:r.parameter,
  condition:r.condition,expression:r.expression,strength:r.strength});

export function network(data:Snapshot) {
  const nodes=new Map<string,Item>();
  function node(id:string,type:string,label:string,doc:Doc,clause?:Clause,rule?:Rule){
    if (!nodes.has(id)) nodes.set(id,{id,type,label,doc,clause,rule,links:[]});
    return id;
  }
  function edge(a:string,b:string,relation:string) {
    if(a===b || !nodes.has(a) || !nodes.has(b)) return;
    nodes.get(a)!.links.push({id:b,relation,out:true});
    nodes.get(b)!.links.push({id:a,relation,out:false});
  }
  const root=(d:Doc)=>node("doc:"+d.name,"规范",d.code||d.name,d);
  for(const d of data.documents) root(d);
  for(const d of data.documents){
    const file=root(d);
    const clauses=new Map<number,string>();
    for(const c of d.clauses){
      const prefix=file+"#"+c.block;
      const title=(c.section && c.section!==c.text&&c.section.length<36?c.section+" · ":"")+c.text;
      const clause=node(prefix,c.title?"章节":"条款",title,d,c);
      clauses.set(c.block,clause);
      edge(clauses.get(c.parent??0)??file,clause,"包含");
      for(const ref of c.refs){
        const match=data.documents.find(doc=>doc.code===ref);
        edge(clause,match?root(match):node("ref:"+ref,"引用",ref,d,c),d.replaces.includes(ref)?"代替":"引用");
      }
      for(const r of c.rules){
        const key=node(file+"@"+r.key,"规则",r.expression,d,c,r);
        edge(clause,key,"规定");
        for(const [type,label,rel] of [["对象",r.subject,"适用于"],["参数",r.parameter,"约束"],
          ["条件",r.condition,"条件"],["强度",r.strength,"性质"],["限值",r.bound?limit(r.bound):r.factor?r.factor[0]+" "+r.factor[1]+" × "+r.factor[2]:"","取值"]]){
          if(label) edge(key,node(type+":"+label,type,label,d,c),rel);
        }
      }
    }
    for(const other of d.versions){
      if(other>d.name) edge(file,"doc:"+other,"同编号");
    }

  }
  return nodes;
}

export function applicable(rule:Rule,raw:string) {
  if(!rule.condition) return "原句未识别到条件，请核对范围及例外。";
  if(!rule.when || !rule.input || !raw.trim() || !Number.isFinite(Number(raw))) return "适用性待确认";
  const [op,a,b]=rule.when, x=Number(raw), l=Number(a), h=Number(b);
  const yes=/^[≥>][≤<]$/.test(op)?(op[0]==="≥"?x>=l:x>l)&&(op[1]==="≤"?x<=h:x<h):op==="区间"?x>=l&&x<=h:op==="≥"?x>=l:op==="≤"?x<=l:op===">"?x>l:op==="<"?x<l:x===l;
  return yes?"符合此数值条件":"不符合此数值条件";
}
