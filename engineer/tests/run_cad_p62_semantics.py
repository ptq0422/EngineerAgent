"""Controlled proposals, real publication and saved-geometry readback."""
import argparse
import asyncio
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import tempfile

from run_cad_p61_generalization import CASES, challenge, publish, read_saved_geometry, verify_dwg
from cad_request_contract import capture_request

PARAPHRASES = {
    "A": [("窗宽 1.8 米","外窗","width"), ("入户先到接待厅","接待厅","entry")],
    "B": [("420 × 240 × 14 mm 的光学台转接板","板子","thickness"), ("孔阵列2列2排","安装孔","grid")],
    "C": [("优先缩短入口到投影柜检修区中心的路线","投影柜","route"), ("比较两种不同布置","摆法","compare")],
}


def fixtures():
    cases = deepcopy(CASES)
    for key, case in cases.items():
        proposals = []
        for (original,subject,attribute), (_,text,expected) in zip(
                PARAPHRASES[key], [t for t in case["tests"] if t[0]=="换说法"], strict=True):
            if key == "B" and attribute == "thickness":
                text = "光学台转接板，板宽420mm，板高240mm，" + text
            assert original in case["prompt"]
            case["prompt"] = case["prompt"].replace(original,text)
            proposals.append(dict(source=text.split("，")[-1], subject=subject, attribute=attribute))
            if attribute == "route":
                case["compare_args"] = dict(route_quote=text)
        rows = capture_request([case["prompt"]])["clauses"]
        for p in proposals:
            source = p.pop("source")
            row, = [r for r in rows if r["text"] == source]
            p["clause"] = row["id"]
        case["tool_args"] = dict(semantic_proposals=proposals)
    return cases


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--replay",type=Path)
    args = parser.parse_args()
    root = args.replay or Path(tempfile.mkdtemp(prefix="EA-semantic-"))
    print("M root",root,flush=True)
    cases = fixtures()
    if not args.replay:
        await publish(root,cases)
    tests = json.loads(Path(__file__).with_name("p62_semantics.json").read_text("utf8"))
    with sqlite3.connect((root/"engineering/tasks.sqlite3").as_uri()+"?mode=ro",uri=True) as db:
        tasks = {k:json.loads(doc) for k,doc in db.execute("select thread,document from tasks")}
    report = []
    for key, case in cases.items():
        plan, result = tasks[key]["plan"], tasks[key]["result"]
        assert plan["requestContract"]["requests"][0]["turns"] == [case["prompt"]]
        status, detail = await verify_dwg(tasks[key])
        print("M audit",key,status,detail,plan.get("semanticReview"))
        assert status=="passed" and next(r for r in result["requirements"] if r["kind"]=="annotation_check")["passed"]
        verified = {row["id"] for row in result["requestEvidence"]["rows"]
                    if row["status"]=="已核实" and row.get("readings")}
        assert len(plan["semanticReview"])==2 and all(
            r["status"]=="已绑定" and "1/"+r["clause"] in verified for r in plan["semanticReview"])
        mapping = dict(result["geometryHandles"])
        read = await read_saved_geometry(Path(result["savedPath"]),set(mapping.values()))
        facts = {k:read.get(v,{}) for k,v in mapping.items()}
        for domain,text,subject,attribute,expected in tests:
            if key!=domain:
                continue
            suggestion = dict(subject=subject,attribute=attribute)
            baseline,_ = challenge(key,text,plan,facts)
            actual,why = challenge(key,text,plan,facts,suggestion)
            report.append(dict(domain=key,text=text,**suggestion,expected=expected,
                               baseline=baseline,actual=actual,detail=why))
            if actual!=expected:
                print("M mismatch",report[-1])
    with tempfile.NamedTemporaryFile("w",encoding="utf8",dir=root,suffix=".json",delete=False) as f:
        json.dump(report,f,ensure_ascii=False,indent=2)
        print("M report",f.name)
    print("M matches",*[sum(r[k]==r["expected"] for r in report) for k in ("baseline","actual")])
    assert len(report)==len(tests) and all(r["actual"]==r["expected"] for r in report)


if __name__=="__main__":
    asyncio.run(main())
