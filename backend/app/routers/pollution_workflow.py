"""污染事件分段处置结案 + 流域调查联动的语义化接口。

这些端点是通用 ``/api/{module}/{id}/actions`` 之外的显式工作流入口，
与服务层 ``pollution_workflow.engine`` 一一对应；业务规则全部在服务层。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.services.pollution_workflow import WorkflowError, engine

router = APIRouter(prefix="/api", tags=["污染事件分段处置"])


class WorkflowBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    segment_key: str | None = None
    segment_id: int | None = None
    segment_name: str | None = None
    name: str | None = None
    kind: str | None = None
    scope: str | None = None
    scope_keys: list[str] | None = None
    operator: str | None = None
    actor: str | None = None
    actor_role: str | None = None
    signed_at: str | None = None
    note: str | None = None
    remark: str | None = None
    conclusion: str | None = None
    conclusion_text: str | None = None
    conclusion_key: str | None = None
    coverage_keys: list[str] | None = None
    covered_segments: list[str] | None = Field(default=None, alias="覆盖河段")
    actual_coverage: str | None = None
    investigator: str | None = None
    submitted_at: str | None = None
    handler: str | None = None
    reason: str | None = None
    reviewer: str | None = None
    passed: bool | None = None
    reset: bool = False


def _values(body: WorkflowBody) -> dict[str, Any]:
    data = body.model_dump(exclude_none=True, by_alias=True)
    # 同时接受中文键「覆盖河段」。
    if body.covered_segments is not None and "覆盖河段" not in data:
        data["覆盖河段"] = body.covered_segments
    return data


def _call(fn, *args, **kwargs) -> dict[str, Any]:
    try:
        result = fn(*args, **kwargs)
    except WorkflowError as exc:
        return {"ok": False, "message": str(exc)}
    return result if isinstance(result, dict) else {"ok": True, "data": result}


# ---- 场景引导 / 总览 ----

@router.post("/pollution-workflow/bootstrap")
def bootstrap_scenario(body: WorkflowBody | None = None) -> dict[str, Any]:
    reset = bool(body and body.reset)
    return engine.bootstrap_scenario(reset=reset)


@router.get("/pollution-workflow/scenario")
def scenario_snapshot() -> dict[str, Any]:
    event = engine.scenario_event()
    if event is None:
        raise HTTPException(status_code=404, detail="标准分段处置场景尚未初始化，可先 POST /api/pollution-workflow/bootstrap")
    return engine.snapshot(int(event["id"]))


# ---- 工作流聚合读取 ----

@router.get("/pollution_event/{event_id:int}/workflow")
def get_workflow(event_id: int) -> dict[str, Any]:
    try:
        return engine.snapshot(event_id)
    except WorkflowError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/pollution_event/{event_id:int}/segments")
def list_segments(event_id: int) -> dict[str, Any]:
    snap = engine.snapshot(event_id)
    return {"ok": True, "event_id": event_id, "items": snap["segments"], "case_gate": snap["case_gate"]}


@router.get("/pollution_event/{event_id:int}/receipts")
def list_receipts(event_id: int) -> dict[str, Any]:
    snap = engine.snapshot(event_id)
    return {"ok": True, "event_id": event_id, "items": snap["receipts"]}


@router.get("/pollution_event/{event_id:int}/receipts/{receipt_id:int}")
def get_receipt(event_id: int, receipt_id: int) -> dict[str, Any]:
    receipt = engine.get_receipt(event_id, receipt_id)
    if receipt is None:
        raise HTTPException(status_code=404, detail=f"消除凭证 {receipt_id} 不存在")
    return {"ok": True, "receipt": receipt}


@router.get("/pollution_event/{event_id:int}/follow-ups")
def list_follow_ups(event_id: int) -> dict[str, Any]:
    snap = engine.snapshot(event_id)
    return {"ok": True, "event_id": event_id, "items": snap["follow_ups"]}


@router.get("/pollution_event/{event_id:int}/logs")
def list_logs(event_id: int) -> dict[str, Any]:
    snap = engine.snapshot(event_id)
    return {"ok": True, "event_id": event_id, "items": list(reversed(snap["logs"]))}


# ---- 分段处置命令 ----

@router.post("/pollution_event/{event_id:int}/segments")
def add_segment(event_id: int, body: WorkflowBody) -> dict[str, Any]:
    return _call(engine.add_segment, event_id, _values(body))


@router.post("/pollution_event/{event_id:int}/segments/{segment_id:int}/eliminate")
def eliminate_segment(event_id: int, segment_id: int, body: WorkflowBody) -> dict[str, Any]:
    return _call(engine.eliminate_segment, event_id, _values(body), segment_id)


@router.post("/pollution_event/{event_id:int}/segments/{segment_id:int}/progress")
def progress_segment(event_id: int, segment_id: int, body: WorkflowBody) -> dict[str, Any]:
    return _call(engine.progress_segment, event_id, _values(body), segment_id)


@router.post("/pollution_event/{event_id:int}/case-close")
def close_case(event_id: int, body: WorkflowBody | None = None) -> dict[str, Any]:
    values = _values(body) if body is not None else {}
    event, message = engine.close_case(event_id, values)
    if event is None:
        return {"ok": False, "message": message}
    return {"ok": True, "message": message, "event": event}


# ---- 交界调查双入口 ----

@router.post("/pollution_event/{event_id:int}/junction/new-investigation")
def new_junction_investigation(event_id: int, body: WorkflowBody) -> dict[str, Any]:
    return _call(engine.open_junction_investigation, event_id, _values(body))


@router.post("/pollution_event/{event_id:int}/reconcile-junction")
def reconcile_junction(event_id: int, body: WorkflowBody | None = None) -> dict[str, Any]:
    values = _values(body) if body is not None else {}
    return _call(engine.reconcile_junction, event_id, values)


# ---- 流域调查单联动命令 ----

@router.post("/basin_survey/{survey_id:int}/submit-supplement")
def submit_supplement(survey_id: int, body: WorkflowBody) -> dict[str, Any]:
    return _call(engine.submit_survey_report, survey_id, _values(body))


@router.post("/basin_survey/{survey_id:int}/review")
def review_survey(survey_id: int, body: WorkflowBody) -> dict[str, Any]:
    values = _values(body)
    values.setdefault("passed", True)
    return _call(engine.review_survey, survey_id, values)
