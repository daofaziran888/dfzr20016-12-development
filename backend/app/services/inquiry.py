"""咨询登记领域服务：受理客服咨询，自动触发意图预测，启动全链路处理。"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.services.base import BaseModuleService
from app.store import store

LOW_CONFIDENCE_SUFFIX = "(低置信度)"


def now_stamp() -> str:
    """队列计时统一到秒，保证同分钟记录仍可用时间与 id 做稳定排序。"""
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def preferred_topic(predicted: str) -> str:
    """首选主题：去掉预测分类上的低置信度标记。"""
    return predicted[: -len(LOW_CONFIDENCE_SUFFIX)] if predicted.endswith(LOW_CONFIDENCE_SUFFIX) else predicted


class InquiryService(BaseModuleService):
    MODULE = "inquiry"
    ENTITY = "咨询记录"
    OPERATION_TERM = "登记咨询"
    ACTION_HOLD = None
    LIST_FIELDS = ["用户编号", "咨询内容", "咨询渠道", "登记时间", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["用户编号", "咨询内容", "咨询渠道"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"登记咨询": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        """重写 create_entry，将登记动作放在 edit 上下文内，将跨模块预测放在上下文外。"""
        with store.edit(self.MODULE):
            entry, missing = self._create_entry_core(values)
        if entry and not missing:
            self._auto_predict(entry)
        return entry, missing

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        return self._create_entry_core(values)

    def _create_entry_core(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [f for f in self.REQUIRED_FIELDS if not str(values.get(f) or "").strip()]
        if missing:
            return None, missing
        rows = store.rows(self.MODULE)
        entry = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
        entry.update({field: values.get(field) for field in self.LIST_FIELDS})
        entry["登记时间"] = entry.get("登记时间") or now_stamp()
        entry["登记编号"] = entry.get("登记编号") or f"INQU-{entry['id']:04d}"
        entry["status"] = self.STATUS_ORDER[0]
        entry["pending"] = True
        entry["abnormal"] = False
        rows.append(entry)
        return entry, []

    def _auto_predict(self, inquiry: dict[str, Any]) -> None:
        """登记咨询后自动进行意图预测。在 edit 上下文外调用，可以安全修改其他模块。"""
        from app.services.intent_predict import IntentPredictService
        text = inquiry.get("咨询内容", "")
        if not text:
            return
        predictor = IntentPredictService()
        result = predictor.predict_intent(text)
        pred_text = result.get("预测分类", "未分类") or "未分类"
        pred_score = result.get("置信度分数", 0)
        needs_review = result.get("需人工复核", False)
        inquiry_id = int(inquiry["id"])
        inquiry_no = f"INQU-{inquiry_id:04d}"
        stamped = now_stamp()

        # 创建意图预测记录
        with store.edit("intent_predict"):
            pred_rows = store.rows("intent_predict")
            pred_id = max((int(row.get("id", 0)) for row in pred_rows), default=0) + 1
            pred_rows.append({
                "id": pred_id,
                "原始咨询": text,
                "预测分类": str(pred_text),
                "置信度分数": str(pred_score),
                "预测时间": stamped,
                "登记编号": f"INTE-{pred_id:04d}",
                "负责人": inquiry.get("负责人", ""),
                "生效版本": "v1.0",
                "备注说明": f"自动触发预测 咨询{inquiry_no}"
                + (" | 需人工复核" if needs_review else ""),
                "status": "草稿",
                "pending": True,
                "abnormal": needs_review,
                "关联咨询ID": inquiry_id,
                "咨询编号": inquiry_no,
                "采用样本": result.get("采用样本", []),
            })

        # 低置信度自动创建人工复核（待复核咨询队列的接续单）
        if needs_review:
            self._open_review_ticket(inquiry, text, str(pred_text), stamped)

    def _open_review_ticket(
        self,
        inquiry: dict[str, Any],
        text: str,
        pred_text: str,
        stamped: str,
    ) -> None:
        """为一次低置信接续请求开立复核单，接续同咨询历史轮次并挂接已受理判定。"""
        inquiry_id = int(inquiry["id"])
        inquiry_no = f"INQU-{inquiry_id:04d}"
        with store.edit("human_review"):
            review_rows = store.rows("human_review")
            rev_id = max((int(row.get("id", 0)) for row in review_rows), default=0) + 1
            # 同一咨询编号下每次低置信接续递增轮次，不同咨询各自从第 1 轮排队。
            round_no = sum(
                1 for row in review_rows if row.get("关联咨询ID") == inquiry_id
            ) + 1
            # 找到该咨询最近一轮已经受理（人工结论）的复核单。
            accepted = next(
                (
                    row for row in sorted(
                        (r for r in review_rows if r.get("关联咨询ID") == inquiry_id),
                        key=lambda r: (r.get("接续轮次", 0), int(r.get("id", 0))),
                        reverse=True,
                    )
                    if row.get("status") == "已确认"
                ),
                None,
            )
            topic = preferred_topic(pred_text)
            handover_from = accepted.get("登记编号", "") if accepted else ""
            prior_judgment = accepted.get("人工判定", "") if accepted else ""
            note = f"咨询{inquiry_no}预测置信度不足，需人工复核"
            if accepted:
                note += (
                    f"；接续已受理判定 {handover_from}（{prior_judgment or '原判定'}），"
                    "可沿用原判定或提交新一轮判定"
                )
            review_rows.append({
                "id": rev_id,
                "原预测分类": pred_text,
                "人工判定": prior_judgment,
                "修正原因": "低置信度自动转复核",
                "复核人": "",
                "登记编号": f"HUMA-{rev_id:04d}",
                "负责人": inquiry.get("负责人", ""),
                "生效版本": "v1.0",
                "备注说明": note,
                "status": "草稿",
                "pending": True,
                "abnormal": False,
                # —— 待复核咨询队列字段 ——
                "来源": "低置信接续",
                "关联咨询ID": inquiry_id,
                "咨询编号": inquiry_no,
                "咨询内容": text,
                "首选主题": topic,
                "接续轮次": round_no,
                "入队时间": stamped,
                "队列状态": "待领取",
                "领取人": "",
                "领取时间": "",
                "草稿更新时间": "",
                "交接来源": handover_from,
                "交接时间": "",
                "退回次数": 0,
                "退回时间": "",
                "已受理判定来源": handover_from,
                "训练样本编号": "",
                "训练样本生效": "",
            })
