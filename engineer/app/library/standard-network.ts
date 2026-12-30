export type Bound=[string,string,string,string];
export type Fields={target?:string;relation?:string;subject:string; parameter:string; condition:string; expression:string; strength:string};
export type Review=Fields & {key:string; revision:number; status:string};
type Selector={name:string;value:string|number;unit:string;op:"gt"|"gte"|"lt"|"lte"|"eq"};
export type Grid={records:{row:number;selectors:Selector[]}[];columns:[string,string,string,string,string][]; rows:(string|number|null)[][]};
export type EngineeringTable=Grid & {uid:string;id:string;title:string;orientation:string;category:string;conditions:Record<string,unknown>;issues:string[];notes:string[];related:string[];secondary?:Grid;axes?:{x?:string;y?:string;xValues?:string[];yValues?:string[]}};
type Scope={subject:string;attributes:Record<string,unknown>};
export type Rule=Review & {tableId?:string;category?:string;group?:string;issues:string[]; bound?:Bound; when?:Bound; factor?:[string,string,string]; input:string};
type Clause={evidence?:{source:string;block:number;text:string}[];original:string;block:number; end:number; source:string; text:string; section:string; parent:number|null; refs:string[]; rules:Rule[]; title:boolean};
type Figure={id:string;caption:string;image?:string;page:number;section:string;tables:string[];bbox?:number[]};
type Doc={tables?:EngineeringTable[];figures?:Figure[];scope?:Scope;missingTables?:string[];model?:string;inputBlocks?:number;sourceBlocks?:number;rejected?:number;replaces:string[];superseded:string[];name:string; code:string; digest:string; clauses:Clause[]; history:(Review & {created:string})[]; versions:string[]; ocr:number; warnings:number; previous?:boolean};
export type Snapshot={documents:Doc[]; catalog:Pick<Doc,"name"|"code"|"digest">[]; pending:string[]};
export type Item={table?:EngineeringTable;figure?:Figure;id:string; label:string; type:string; doc:Doc; clause?:Clause; rule?:Rule; links:{id:string; relation:string; out:boolean}[]};
export const limit=(b:Bound)=>b[0]==="区间"?b[1]+" – "+b[2]+" "+b[3]:b[0]+" "+b[1]+" "+b[3];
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
    const sections=new Set<string>();
    const subjects=new Set(d.clauses.flatMap(c=>c.rules.map(r=>r.subject).filter(Boolean)));
    const drawings=d.figures??[];
    function form(part:string){
      const id=part+"#form@"+file;
      if(!nodes.has(id)){
        node(id,"型式尺寸","型式、尺寸与公差",d);
        edge(part,id,"型式尺寸");
        for(const fig of drawings){
          const image=node(id+"#"+fig.id,"示意图",fig.caption,d);
          nodes.get(image)!.figure=fig;
          edge(id,image,"结构图");
        }
      }
      return id;
    }
    const tableNodes=new Map<string,string>();
    for(const c of d.clauses){
      const prefix=file+"#"+(c.evidence?c.rules[0].key:c.block);
      const title=(c.section && c.section!==c.text&&c.section.length<36?c.section+" · ":"")+c.text;
      const clause=node(prefix,c.title?"章节":"条款",title,d,c);
      clauses.set(c.block,clause);
      edge(clauses.get(c.parent??0)??file,clause,"包含");
      for(const ref of c.refs){
        const match=data.documents.find(doc=>doc.code===ref);
        edge(clause,match?root(match):node("ref:"+ref,"引用",ref,d,c),d.replaces.includes(ref)?"代替":"引用");
      }
      for(const r of c.rules){
        const table=r.tableId?d.tables?.find(t=>t.uid===r.tableId):undefined;
        const key=node(file+"@"+r.key,table?"工程表":"规则",r.expression,d,c,r);
        if(table && r.status!=="已驳回"){
          nodes.get(key)!.table=table;
          tableNodes.set(table.id,key);
        }
        if(r.status!=="已驳回"){
          if(r.subject){
            const scope=d.scope?.subject===r.subject?d.scope:undefined;
            const part=node("零件:"+r.subject+(scope?"@"+file:""),"零件",r.subject,d);
            const hasForm=scope||subjects.size===1;
            if(hasForm&&drawings.length)form(part);
            function group(owner:string,label:string){
              const id=node(owner+"#"+label,"要求分组",label,d);
              if(!sections.has(id)){edge(owner,id,"具有要求");sections.add(id);}
              return id;
            }
            let owner=part;
            if(r.category)owner=hasForm&&r.category==="型式、尺寸与公差"?form(part):group(part,r.category);
            if(r.group&&r.group!==r.category)owner=group(owner,r.group);
            edge(owner,key,table?"查表":r.parameter);
            if(table&&hasForm)for(const fig of drawings){
              if(fig.tables.some(t=>t.replace(/\s/g,"").match(/^表\d+/)?.[0]===table.id.replace(/\s/g,"")))edge(form(part)+"#"+fig.id,key,"对应");
            }
          }
          if(r.target&&r.relation){
            const types:Record<string,string>={"采用材料":"材料","采用工艺":"工艺","具有特征":"特征","检验方法":"检验方法"};
            const type=types[r.relation]??"零件";
            const targets=c.original.replace(/\s/g,"").includes(r.target.replace(/\s/g,""))?[r.target]:r.target.split(/[、，,；;/]/);
            for(const target of targets)edge(key,node(type+":"+target,type,target,d),r.relation);
          }
        }
        if(!table&&r.status!=="已驳回") for(const [type,label,rel] of [["参数",r.parameter,"约束"],
          ["条件",r.condition,"条件"],["强度",r.strength,"性质"],["限值",r.bound?limit(r.bound):r.factor?r.factor[0]+" "+r.factor[1]+" × "+r.factor[2]:"","取值"]]){
          if(label) edge(key,node(type+":"+label,type,label,d,c),rel);
        }
        edge(key,clause,"来源");
      }
    }
    for(const [id,key] of tableNodes){
      for(const ref of nodes.get(key)!.table!.related){
        const target=tableNodes.get(ref);
        if(target&&ref!==id)edge(key,target,"关联表");
      }
    }
    for(const other of d.versions){
      if(other>d.name) edge(file,"doc:"+other,"同编号");
    }

  }
  return nodes;
}

export function exportGraph(nodes:Map<string,Item>){
  const items=Array.from(nodes.values());
  return {
    nodes:items.map(({id,type,label,rule,clause,doc,figure,table})=>({
      id,type,label,figure,table,rule:rule&&{subject:rule.subject,parameter:rule.parameter,condition:rule.condition,expression:rule.expression,strength:rule.strength,group:rule.group,category:rule.category,relation:rule.relation,target:rule.target,bound:rule.bound},
      ...(type==="零件"&&id.endsWith("@doc:"+doc.name)?{scope:doc.scope,document:doc.name,code:doc.code}:{}),
      ...(clause?{document:doc.name,evidence:clause.evidence??[clause.original]}:{})
    })),
    edges:items.flatMap(n=>n.links.filter(l=>l.out).map(l=>({source:n.id,relation:l.relation,target:l.id})))
  };
}
