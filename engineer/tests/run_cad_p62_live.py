"""Opt-in isolated model evaluation. Never execute candidate drawings or expose historical tasks."""
import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile

from run_cad_request_audit import app
from agent_models import REQUEST_MODEL
from agent_react import ability, run_react
from cad_request_contract import capture_request, planning_brief

MODEL = "gpt-6.2-sol"
CASES = Path(__file__).with_name("p62_live.json")
INSTRUCTIONS = (
    "你是 CAD 新建图纸规划助手。候选已选定，本轮只提交任务草稿。调用一次 create_drawing，"
    "按给定选择字段提交 token 与理由，并依据 cad_request_contract 为所有支持且明确的条目填写 "
    "semantic_proposals。使用条目原始 ID，subject 摘录原文对象名。不要猜测或填写其他几何。"
    "没有符合条件的条目时提交空数组。提交后简短回复。"
)


async def collect(key, text):
    calls = []
    field = dict(A="layout_choice", B="plate_choice", C="equipment_choice")[key[0]]
    token = "0123456789abcdef"

    async def create_drawing(**kwargs):
        # Intercept the first attempt before any planner or CAD side effects.
        choice = kwargs.get(field) or {}
        calls.append(dict(selected=isinstance(choice,dict) and choice.get("token")==token,
                          proposals=kwargs.get("semantic_proposals")))
        return {"status":"planned"}

    query = dict(request=text, cad_request_contract=planning_brief(capture_request([text])),
                 choice_field=field, token=token)
    error = None
    try:
        await run_react(json.dumps(query, ensure_ascii=False), INSTRUCTIONS,
                        ability(create_drawing, "规划新建 CAD 任务单。", app.Geometry), max_iterations=3,
                        completed=lambda: bool(calls and calls[0]["selected"]))
    except Exception as exc:
        error = dict(kind=type(exc).__name__, status=getattr(exc,"status_code",None))
    return dict(key=key, calls=calls, error=error)


def evaluate(text, original, facts, proposals, only=None):
    from cad_request_contract import attach_contract
    from cad_request_dimensions import KIND, bind_dimensions
    from cad_request_decisions import bind_decisions
    from cad_request_semantics import bind_proposals
    from cad_request_trace import attach_trace
    from cad_request_evidence import assess_request
    from cad_relations import evaluate_relation

    # Preserve every original offset. Only the layout solver needs the fixed area.
    if original.get("layoutComparison"):
        text += "。外轮廓面积120平方米。"
    plan = dict(original, requirements=[r for r in original["requirements"] if r["kind"]!=KIND])
    plan.pop("semanticReview",None)
    contract = capture_request([text])
    if only:
        for row in contract["clauses"]:
            if row["id"] != only:
                row["needsReview"] = True
    attach_contract(plan,contract)
    try:
        plan["requirements"].extend(bind_dimensions(plan))
        plan["requirements"].extend(bind_decisions(plan))
        bind_proposals(plan, proposals, complete=True)
    except ValueError as exc:
        if not str(exc).startswith(("选案不满足原文", "原始需求「")):
            raise
        return "拦截", str(exc), {}
    attach_trace(plan,text)
    result = dict(verified=True, requirements=[])
    for r in plan["requirements"]:
        if r["kind"]==KIND:
            ok,detail = evaluate_relation(r,facts)
            result["requirements"].append(dict(kind=KIND,id=r["id"],passed=ok,actual=detail))
    rows = {r["id"].split("/",1)[1]:r for r in assess_request(plan,result)["rows"]}
    notes = {r["clause"]:r.get("reason","") for r in plan.get("semanticReview",[])}
    for candidate in plan.get("semanticReview",[]):
        if candidate.get("origin")=="原文独立识别":
            rows[candidate["clause"]]["inferred"] = True
    return "已评估",notes,rows


def grade(case, attempt, plan, facts):
    from cad_request_semantics import Proposal
    from pydantic import ValidationError
    key,text,targets = case
    assert key==attempt["key"]
    clauses = capture_request([text])["clauses"]
    expected = {clauses[i]["id"]:(s,a,w) for i,s,a,w in targets}
    first = next(iter(attempt["calls"]),{})
    raw = first.get("proposals")
    proposals,invalid = [],0
    if raw is not None and not isinstance(raw,list):
        invalid += 1
    for item in raw if isinstance(raw,list) else []:
        try:
            proposals.append(Proposal.model_validate(item).model_dump())
        except ValidationError:
            invalid += 1
    ids = {c["id"] for c in clauses}
    invalid += sum(p["clause"] not in ids for p in proposals)
    status,detail,rows = evaluate(text,plan,facts,raw)
    output = []
    for c in clauses:
        cid = c["id"]
        subject,attr,want = expected.get(cid,("","","保留"))
        matches = [p for p in proposals if p["clause"]==cid]
        extraction = ("未收到提交" if not attempt["calls"] else
                      "重复" if len(matches)>1 else
                      ("漏提" if attr else "正确留空") if not matches else
                      "多提" if not attr else
                      "属性不符" if matches[0]["attribute"]!=attr else
                      "对象文字不同" if matches[0]["subject"]!=subject else "一致")
        # For a blocked submission evaluate each proposal separately in its full
        # sentence context. This does not count as a completed drawing.
        state,note,checks = (status,detail,rows) if status!="拦截" else evaluate(text,plan,facts,matches,only=cid)
        if state=="拦截":
            if "「"+c["text"]+"」" not in note:
                raise AssertionError("Another native rule blocked this diagnostic: "+note)
            actual,reason = state,note
        else:
            check = checks[cid]
            actual = check["status"] if check["rules"] else "保留"
            if actual == "已核实":
                actual = "核实"
            reason = note.get(cid) or " / ".join(check.get("readings",[]))
            if check.get("inferred"):
                reason = "原文独立识别 · " + reason
        if not attempt["calls"]:
            actual,reason = "未评估","没有收到工具提交"
        output.append(dict(text=c["text"],clause=cid,expected=want,subject=subject,attribute=attr,
                           submitted=matches,extraction=extraction,actual=actual,detail=reason))
    if not attempt["calls"]:
        status = "未评估"
    return dict(key=key,text=text,status=status,selected=first.get("selected",False),
                invalid=invalid,calls=len(attempt["calls"]),error=attempt["error"],rows=output)


async def score(cases, attempts, drawings, root):
    from cad_coverage import read_saved_geometry
    from cad_plan_audit import verify_dwg

    dbpath=(drawings/"engineering/tasks.sqlite3").resolve()
    with sqlite3.connect(dbpath.as_uri()+"?mode=ro",uri=True) as db:
        tasks={k:json.loads(t) for k,t in db.execute("select thread,document from tasks")}
    snapshots = {}
    for key in "ABC":
        task=tasks[key]
        state,detail = await verify_dwg(task)
        assert state=="passed",detail
        result=task["result"]
        handles=dict(result["geometryHandles"])
        values=await read_saved_geometry(Path(result["savedPath"]),set(handles.values()))
        snapshots[key]=(task["plan"],{k:values.get(h,{}) for k,h in handles.items()})
        print("M DWG",key,detail)
    report = [grade(case,attempt,*snapshots[case[0][0]])
              for case,attempt in zip(cases,attempts,strict=True)]
    with tempfile.NamedTemporaryFile("w",encoding="utf8",dir=root,suffix=".json",delete=False) as f:
        json.dump(report,f,ensure_ascii=False,indent=2)
        print("M report",f.name)
    for r in report:
        print("M result",r["key"],r["status"],r["invalid"],
              [(x["extraction"],x["actual"]) for x in r["rows"]])

    passed = sum(r["selected"] and not r["error"] and r["calls"]==1 and not r["invalid"]
                 and all(x["extraction"] in ("一致","正确留空") and x["actual"]==x["expected"]
                         for x in r["rows"]) for r in report)
    print("M passed",passed,len(report))
    return passed == len(report)


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--live",action="store_true")
    parser.add_argument("--suite",choices=["p62","p63"],default="p62")
    parser.add_argument("--replay",type=Path)
    parser.add_argument("--drawings",type=Path)
    parser.add_argument("--strict",action="store_true")
    args = parser.parse_args()
    if args.strict and not args.drawings:
        parser.error("--strict needs --drawings")
    manifest = CASES.with_name(args.suite+"_live.json").read_bytes()
    cases = json.loads(manifest)
    digest = hashlib.sha256(manifest).hexdigest()
    if args.live and not args.replay:
        root = Path(tempfile.mkdtemp(prefix="EA-live62-"))
        print("M root",root,flush=True)
        data = dict(model=MODEL, manifest=digest, attempts=[])
        model = REQUEST_MODEL.set(MODEL)
        try:
            for key,text,_ in cases:
                result = await collect(key,text)
                data["attempts"].append(result)
                (root/"raw.json").write_text(json.dumps(data,ensure_ascii=False,indent=2),"utf8")
                print("M attempt",result,flush=True)
                if len(data["attempts"])>=2 and all(r["error"] and not r["calls"] for r in data["attempts"][-2:]):
                    raise RuntimeError("Model channel failed twice")
        finally:
            REQUEST_MODEL.reset(model)
    elif args.replay and not args.live:
        root = args.replay
        data = json.loads((root/"raw.json").read_bytes())
    else:
        parser.error("Choose --live or --replay")
    assert data["manifest"]==digest
    if args.drawings:
        passed = await score(cases, data["attempts"], args.drawings, root)
        if args.strict and not passed:
            raise SystemExit(1)


if __name__=="__main__":
    asyncio.run(main())
