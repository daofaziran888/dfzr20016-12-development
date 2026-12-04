"""待复核咨询视图：集中办理意图预测转出的低置信接续单。

与通用资源路由分离，队列状态流转只调用 HumanReviewService 的显式方法，
路由层不做业务判断。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.schemas import ActionResult, PageResult
from app.services.human_review import (
    HumanReviewService,
    VIEW_DONE,
    VIEW_PENDING,
)

router = APIRouter(prefix="/api/review-queue", tags=["待复核咨询"])


class AgentPayload(BaseModel):
    agent: str = Field(default="", description="当前办理坐席姓名")


class DraftPayload(BaseModel):
    agent: str
    judgment: str = ""
    reason: str = ""


class SubmitPayload(BaseModel):
    agent: str
    judgment: str = ""
    reason: str = ""


def _service() -> HumanReviewService:
    return HumanReviewService()


@router.get("", response_model=PageResult[dict])
def queue_list(
    view: str = Query(default=VIEW_PENDING, pattern=f"^({VIEW_PENDING}|{VIEW_DONE})$"),
    topic: str | None = Query(default=None),
    inquiry: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=200),
) -> PageResult[dict]:
    """待领取/已办结两栏；按首选主题、入队时间排序后服务端分页。"""
    items, total = _service().queue_list(
        view, topic=topic, inquiry_no=inquiry, page=page, size=size)
    return PageResult(items=items, total=total, page=page, size=size)


@router.get("/trace/{inquiry_id}")
def trace_sample(inquiry_id: int) -> dict[str, Any]:
    """追溯某咨询最终受理并生效的人工判定与训练样本。"""
    result = _service().trace_sample(inquiry_id)
    result.setdefault("关联咨询ID", inquiry_id)
    return result


@router.get("/{entry_id}")
def queue_detail(entry_id: int, agent: str = Query(default="")) -> dict[str, Any]:
    detail = _service().queue_detail(entry_id, agent)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"复核记录 {entry_id} 不在待复核咨询队列")
    return detail


@router.post("/{entry_id}/claim", response_model=ActionResult)
def claim(entry_id: int, payload: AgentPayload) -> ActionResult:
    entry, message = _service().claim(entry_id, payload.agent)
    return ActionResult(ok=entry is not None, message=message, entry=entry)


@router.post("/{entry_id}/draft", response_model=ActionResult)
def save_draft(entry_id: int, payload: DraftPayload) -> ActionResult:
    entry, message = _service().save_draft(entry_id, payload.agent, payload.judgment, payload.reason)
    return ActionResult(ok=entry is not None, message=message, entry=entry)


@router.post("/{entry_id}/submit", response_model=ActionResult)
def submit(entry_id: int, payload: SubmitPayload) -> ActionResult:
    entry, message = _service().submit(entry_id, payload.agent, payload.judgment, payload.reason)
    return ActionResult(ok=entry is not None, message=message, entry=entry)


@router.post("/{entry_id}/return", response_model=ActionResult)
def return_ticket(entry_id: int, payload: AgentPayload) -> ActionResult:
    entry, message = _service().return_ticket(entry_id, payload.agent)
    return ActionResult(ok=entry is not None, message=message, entry=entry)


@router.post("/{entry_id}/handover", response_model=ActionResult)
def handover(entry_id: int, payload: AgentPayload) -> ActionResult:
    entry, message = _service().handover(entry_id, payload.agent)
    return ActionResult(ok=entry is not None, message=message, entry=entry)
