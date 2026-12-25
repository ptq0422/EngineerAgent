"""Compatibility adapter for the standalone SolidWorks acceptance endpoint."""
from pathlib import Path
from uuid import UUID

from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException

from solidworks_model_check import check_request, run_model_check


class AcceptanceModelOverride(BaseModel):
    url: str = Field(max_length=2048)
    name: str = Field(max_length=250)
    key: str = Field(max_length=4096, repr=False)


class AcceptanceMessage(BaseModel):
    role: str = Field(max_length=20)
    content: str = Field(max_length=20_000)


class AcceptanceDocument(BaseModel):
    """A workspace file the user imported as an external reference."""
    path: str = Field(max_length=1500)
    content: str = Field(max_length=40_000)


class AcceptanceWorkflowRequest(BaseModel):
    user_id: UUID
    thread_id: str = Field(default="initial", min_length=1, max_length=100)
    path: str = Field(max_length=1500)
    model_profile: str | None = Field(default=None, max_length=100)
    model_config_override: AcceptanceModelOverride | None = None
    messages: list[AcceptanceMessage] = Field(default_factory=list, max_length=40)
    references: list[dict] = Field(default_factory=list, max_length=40)
    reference_documents: list[AcceptanceDocument] = Field(default_factory=list, max_length=12)
    project_description: str = Field(default="", max_length=4000)


async def run_acceptance(body: AcceptanceWorkflowRequest, service, tool):
    path = Path(body.path)
    if not path.is_absolute() or path.suffix.casefold() not in {".sldprt", ".sldasm"}:
        raise HTTPException(422, "请选择工作区中的 SolidWorks 零件或装配体。")
    if not path.is_file():
        raise HTTPException(404, "找不到该 SolidWorks 文件，请刷新文件列表。")

    history = [item.model_dump() for item in body.messages]
    request = next((m["content"] for m in reversed(history) if m["role"] == "user"), path.name)
    refs = [(d.path, d.content) for d in body.reference_documents]
    refs.extend((str(r.get("path") or "引用"), r.get("content")) for r in body.references)
    refs.append(("项目说明", body.project_description))
    report = await run_model_check(check_request(history, refs, request), [path], service, tool)
    verdicts = {"passed": "pass", "failed": "fail", "missing": "unreadable", "unsupported": "unclear"}
    rows = []
    for row in report["rows"]:
        for item in row.get("checks") or [row]:
            rows.append({"component": row["target"], "parameter": item["parameter"], "expected": item["specification"],
                         "unit": "", "actual": item.get("actual"), "actual_unit": item.get("unit", ""),
                         "source": row["source"], "verdict": verdicts[item["status"]]})
    return {"path": str(path), "model": path.name, "assembly": path.suffix.lower() == ".sldasm", "rows": rows,
            "counts": {v: sum(r["verdict"] == v for r in rows) for v in verdicts.values()}, "modelCheck": report}
