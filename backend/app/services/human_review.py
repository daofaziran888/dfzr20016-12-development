"""人工复核领域服务：低置信度预测转人工判定，修正结果回流到分类反馈训练。

待复核咨询队列（human_review 中 ``来源 == "低置信接续"`` 的接续单）状态机：

    待领取 ──领取──▶ 处理中 ──提交复核──▶ 已确认（已办结，并生成训练样本）
      ▲                │
      │              退回（每轮至多一次）
      └────────────────┘
      ▲
      │ 交班（处理中 → 已交接 → 他人领取）
    已交接

同咨询编号下每轮接续单独立编号、独立办理；同轮已有结论的单据不再接受改判。
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any

from app.services.base import BaseModuleService
from app.services.inquiry import now_stamp, preferred_topic
from app.store import store

# 队列视图中的两个分栏
VIEW_PENDING = "pending"   # 仍待领取
VIEW_DONE = "done"         # 已办结
# 队列状态
QS_WAITING = "待领取"
QS_WORKING = "处理中"
QS_HANDED = "已交接"
QS_DONE = "已办结"
OPEN_QUEUE_STATUSES = (QS_WAITING, QS_WORKING, QS_HANDED)


class HumanReviewService(BaseModuleService):
    MODULE = "human_review"
    ENTITY = "复核记录"
    OPERATION_TERM = "提交复核"
    ACTION_HOLD = None
    LIST_FIELDS = ["原预测分类", "人工判定", "修正原因", "复核人", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["原预测分类", "人工判定", "修正原因"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"提交复核": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    # ------------------------------------------------------------------ 通用动作
    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        """统一动作入口：队列接续单只能走专用队列方法，历史单据保留原通用流转。"""
        with store.edit(self.MODULE):
            entry = store.find(self.MODULE, entry_id)
            if entry is None:
                return None, f"{self.ENTITY} {entry_id} 不存在"
            if entry.get("来源") == "低置信接续":
                # 队列接续单必须经领取/草稿/提交/退回/交班等专用方法，
                # 否则会绕过冲突守卫且不生成训练样本。
                return None, (
                    "该单属于待复核咨询队列，请在待复核咨询视图中领取后办理，"
                    "不能使用通用复核动作"
                )
            entry, msg = self._run_action_core(entry_id, action)
        if entry and action == "提交复核":
            if entry.get("人工判定") != entry.get("原预测分类"):
                self._feedback_to_label_training(entry)
        return entry, msg

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        return self._run_action_core(entry_id, action)

    def _run_action_core(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不在可执行范围内"

        if action == "提交复核":
            if entry.get("人工判定") != entry.get("原预测分类"):
                entry["abnormal"] = True
            else:
                entry["abnormal"] = False
            entry["复核人"] = entry.get("复核人") or entry.get("负责人", "系统")
            entry["status"] = "已确认"
            entry["pending"] = False
            return entry, f"{self.ENTITY}已{action}"

        entry["status"] = target
        entry["pending"] = target not in ("已确认", self.STATUS_ORDER[-1])
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        return entry, f"{self.ENTITY}已{action}"

    def _feedback_to_label_training(self, review: dict[str, Any]) -> None:
        """复核修正结果回流到标注工具（兼容历史路径，在 edit 上下文外）。"""
        with store.edit("label_tool"):
            label_rows = store.rows("label_tool")
            label_id = max((int(row.get("id", 0)) for row in label_rows), default=0) + 1
            now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
            label_rows.append({
                "id": label_id,
                "原始文本": review.get("修正原因", ""),
                "标注类别": review.get("人工判定", ""),
                "标注人员": review.get("复核人", "系统反馈"),
                "标注日期": now,
                "登记编号": f"LABE-{label_id:04d}",
                "负责人": review.get("负责人", ""),
                "生效版本": review.get("生效版本", "v1.0"),
                "备注说明": f"来源：复核修正 HUMA-{review['id']:04d}",
                "status": "草稿",
                "pending": True,
                "abnormal": False,
            })

    # ------------------------------------------------------------ 待复核咨询队列
    def _tickets(self) -> list[dict[str, Any]]:
        return [
            row for row in store.rows(self.MODULE)
            if row.get("来源") == "低置信接续" and row.get("关联咨询ID") is not None
        ]

    def queue_list(
        self,
        view: str = VIEW_PENDING,
        *,
        topic: str | None = None,
        inquiry_no: str | None = None,
        page: int = 1,
        size: int = 20,
    ) -> tuple[list[dict[str, Any]], int]:
        """待复核咨询视图：待领取/已办结分栏，按首选主题、入队时间稳定排序后服务端分页。"""
        rows = self._tickets()
        if view == VIEW_DONE:
            rows = [r for r in rows if r.get("队列状态") == QS_DONE]
        else:
            rows = [r for r in rows if r.get("队列状态") in OPEN_QUEUE_STATUSES]
        if topic:
            rows = [r for r in rows if topic.casefold() in str(r.get("首选主题", "")).casefold()]
        if inquiry_no:
            rows = [r for r in rows if inquiry_no.casefold() in str(r.get("咨询编号", "")).casefold()]
        # (首选主题, 入队时间, id) 全序排序：同分钟记录翻页不遗漏、不重复。
        rows = sorted(
            rows,
            key=lambda r: (str(r.get("首选主题", "")), str(r.get("入队时间", "")), int(r.get("id", 0))),
        )
        total = len(rows)
        start = (page - 1) * size
        return [self._queue_view_row(r) for r in rows[start:start + size]], total

    @staticmethod
    def _queue_view_row(row: dict[str, Any]) -> dict[str, Any]:
        """列表行只暴露队列所需字段，仍带复核单 id 供点选办理。"""
        return {
            "id": row["id"],
            "复核编号": row.get("登记编号", ""),
            "咨询编号": row.get("咨询编号", ""),
            "关联咨询ID": row.get("关联咨询ID"),
            "咨询内容": row.get("咨询内容", ""),
            "首选主题": row.get("首选主题", ""),
            "接续轮次": row.get("接续轮次", 1),
            "入队时间": row.get("入队时间", ""),
            "队列状态": row.get("队列状态", QS_WAITING),
            "领取人": row.get("领取人", ""),
            "人工判定": row.get("人工判定", ""),
            "已受理判定来源": row.get("已受理判定来源", ""),
            "训练样本编号": row.get("训练样本编号", ""),
        }

    def queue_detail(self, entry_id: int, agent: str = "") -> dict[str, Any] | None:
        """点选咨询后返回办理详情，含能否提交、被谁占用、原判定交接位置等提示。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None or entry.get("来源") != "低置信接续":
            return None
        detail = dict(entry)
        detail.update(self._submission_state(entry, agent))
        return detail

    @staticmethod
    def _submission_state(entry: dict[str, Any], agent: str) -> dict[str, Any]:
        """给出当前坐席视角的可提交性与冲突/交接提示。"""
        qs = entry.get("队列状态", QS_WAITING)
        holder = entry.get("领取人", "")
        if qs == QS_DONE:
            # 已经有人工结论：同一轮不再接受改判。
            return {
                "可提交": False,
                "占用提示": f"该接续单已由 {holder or '坐席'} 办结（{entry.get('登记编号')}），同一轮不再接受改判",
                "办理位置": f"已办结 · 训练样本 {entry.get('训练样本编号') or '未生成'}",
            }
        if qs in (QS_WORKING, QS_HANDED):
            if agent and holder == agent:
                return {
                    "可提交": True,
                    "占用提示": "该接续单在你名下，可继续办理并提交",
                    "办理位置": f"{qs} · 处理人 {holder}",
                }
            if qs == QS_HANDED:
                return {
                    "可提交": False,
                    "占用提示": f"接续单等待交接领取，原处理人 {holder or '未知'}",
                    "办理位置": f"已交接 · 来源 {entry.get('交接来源') or '—'}",
                }
            return {
                "可提交": False,
                "占用提示": f"接续单已被 {holder or '其他坐席'} 领取，草稿与其提交会冲突，请等待退回或交班",
                "办理位置": f"处理中 · 处理人 {holder}",
            }
        # 待领取：任何人都需先领取才能办理，因此当前还不能提交。
        return {
            "可提交": False,
            "占用提示": "接续单仍在待领取队列，领取后即可办理",
            "办理位置": "待领取队列",
        }

    # ------------------------------------------------------------- 队列动作实现
    def claim(self, entry_id: int, agent: str) -> tuple[dict[str, Any] | None, str]:
        agent = (agent or "").strip()
        if not agent:
            return None, "领取时必须提供坐席姓名"
        with store.edit(self.MODULE):
            entry = store.find(self.MODULE, entry_id)
            if entry is None or entry.get("来源") != "低置信接续":
                return None, f"{self.ENTITY} {entry_id} 不存在或不属于待复核队列"
            qs = entry.get("队列状态", QS_WAITING)
            if qs == QS_DONE:
                return None, "该接续单已有人工结论，同一轮不再接受改判或重复领取"
            holder = entry.get("领取人", "")
            if qs == QS_WORKING and holder and holder != agent:
                return None, f"接续单已被 {holder} 领取，无法重复领取"
            if qs == QS_HANDED and holder and holder != agent:
                # 交班后由新坐席接手：原处理人记入交接来源，领取人切换为当前坐席。
                entry["交接来源"] = entry.get("交接来源") or holder
                entry["领取人"] = agent
            else:
                entry["领取人"] = holder or agent
            entry["队列状态"] = QS_WORKING
            entry["领取时间"] = entry.get("领取时间") or now_stamp()
            entry["复核人"] = entry["领取人"]
            return entry, f"已领取接续单 {entry['登记编号']}"

    def save_draft(
        self,
        entry_id: int,
        agent: str,
        judgment: str,
        reason: str = "",
    ) -> tuple[dict[str, Any] | None, str]:
        agent = (agent or "").strip()
        judgment = (judgment or "").strip()
        with store.edit(self.MODULE):
            entry = store.find(self.MODULE, entry_id)
            if entry is None or entry.get("来源") != "低置信接续":
                return None, f"{self.ENTITY} {entry_id} 不存在或不属于待复核队列"
            qs = entry.get("队列状态", QS_WAITING)
            if qs == QS_DONE:
                return None, "该接续单已办结，同一轮不再接受改判，草稿无法保存"
            if qs == QS_WAITING:
                return None, "请先领取该接续单再保存复核草稿"
            holder = entry.get("领取人", "")
            if holder != agent:
                return None, (
                    f"接续单在 {holder or '其他坐席'} 名下（{entry.get('队列状态')}），"
                    "你的草稿不能覆盖，需等待退回或交班"
                )
            if not judgment:
                return None, "人工判定不能为空"
            entry["人工判定"] = judgment
            if reason.strip():
                entry["修正原因"] = reason.strip()
            entry["队列状态"] = QS_WORKING
            entry["草稿更新时间"] = now_stamp()
            return entry, f"草稿已保存（{entry['登记编号']}），尚未提交、未进入训练样本"

    def submit(
        self,
        entry_id: int,
        agent: str,
        judgment: str = "",
        reason: str = "",
    ) -> tuple[dict[str, Any] | None, str]:
        """提交人工复核：办结接续单并生成带完整溯源链的已确认训练样本。"""
        agent = (agent or "").strip()
        judgment = (judgment or "").strip()
        reason = (reason or "").strip()
        with store.edit(self.MODULE):
            entry = store.find(self.MODULE, entry_id)
            if entry is None or entry.get("来源") != "低置信接续":
                return None, f"{self.ENTITY} {entry_id} 不存在或不属于待复核队列"
            qs = entry.get("队列状态", QS_WAITING)
            if qs == QS_DONE:
                return None, (
                    f"该接续单已有{entry.get('领取人') or '人工'}结论，同一轮不再接受改判；"
                    f"训练样本 {entry.get('训练样本编号') or '—'}"
                )
            if qs == QS_WAITING:
                return None, "请先领取该接续单再提交人工判定"
            holder = entry.get("领取人", "")
            if holder != agent:
                if qs == QS_HANDED:
                    return None, f"接续单处于交接状态（原处理人 {holder or '未知'}），请先领取再提交"
                return None, f"接续单在 {holder or '其他坐席'} 名下，你的草稿不能替代其提交"
            final_judgment = judgment or str(entry.get("人工判定", ""))
            if not final_judgment:
                return None, "人工判定不能为空，无法提交"
            if reason:
                entry["修正原因"] = reason
            entry["人工判定"] = final_judgment
            entry["首选主题"] = preferred_topic(str(entry.get("原预测分类", "")))
            entry["复核人"] = agent
            entry["队列状态"] = QS_DONE
            entry["status"] = "已确认"
            entry["pending"] = False
            entry["abnormal"] = final_judgment != preferred_topic(str(entry.get("原预测分类", "")))
            entry["办结时间"] = now_stamp()
            # 同轮改判已被状态守卫拦截；若沿用的是上一轮已受理判定，记录其交接位置。
            if entry.get("已受理判定来源") and final_judgment == self._accepted_judgment(entry):
                entry["备注说明"] = (
                    entry.get("备注说明", "") + f"；沿用已受理判定 {entry['已受理判定来源']}"
                )
        # edit 上下文外生成训练样本（跨模块写），并把样本编号回写复核单形成溯源链。
        label_no = self._create_training_sample(entry)
        with store.edit(self.MODULE):
            entry = store.find(self.MODULE, entry_id)
            entry["训练样本编号"] = label_no
            entry["训练样本生效"] = "已生效"
        return entry, f"复核已受理，训练样本 {label_no} 已生效"

    def return_ticket(self, entry_id: int, agent: str) -> tuple[dict[str, Any] | None, str]:
        """接续请求中断后退回原单：每轮至多一次，退回后他人可重新领取。"""
        agent = (agent or "").strip()
        with store.edit(self.MODULE):
            entry = store.find(self.MODULE, entry_id)
            if entry is None or entry.get("来源") != "低置信接续":
                return None, f"{self.ENTITY} {entry_id} 不存在或不属于待复核队列"
            qs = entry.get("队列状态", QS_WAITING)
            if qs == QS_DONE:
                return None, "该接续单已办结，不能退回"
            if qs == QS_WAITING:
                return None, "接续单本就在待领取队列，无需退回"
            if entry.get("领取人", "") != agent:
                return None, f"只有领取人 {entry.get('领取人') or ''} 可以退回该接续单"
            if int(entry.get("退回次数", 0)) >= 1:
                return None, "本轮接续已退回过一次，不能再次退回"
            entry["队列状态"] = QS_WAITING
            entry["退回次数"] = int(entry.get("退回次数", 0)) + 1
            entry["退回时间"] = now_stamp()
            entry["领取人"] = ""
            entry["复核人"] = ""
            return entry, f"接续单 {entry['登记编号']} 已退回待领取队列"

    def handover(self, entry_id: int, agent: str) -> tuple[dict[str, Any] | None, str]:
        """交班：处理中的接续单带草稿转入交接，他人可领取续办；原提交不被覆盖。"""
        agent = (agent or "").strip()
        with store.edit(self.MODULE):
            entry = store.find(self.MODULE, entry_id)
            if entry is None or entry.get("来源") != "低置信接续":
                return None, f"{self.ENTITY} {entry_id} 不存在或不属于待复核队列"
            qs = entry.get("队列状态", QS_WAITING)
            if qs == QS_DONE:
                return None, "该接续单已办结，无需交班"
            if qs == QS_HANDED:
                return None, "接续单已在交接中，等待他人领取"
            if qs == QS_WAITING:
                return None, "接续单尚未被领取，不能交班"
            if entry.get("领取人", "") != agent:
                return None, f"只有领取人 {entry.get('领取人') or ''} 可以交班"
            entry["队列状态"] = QS_HANDED
            entry["交接时间"] = now_stamp()
            return entry, (
                f"接续单 {entry['登记编号']} 已交班；草稿判定保留，"
                f"其他坐席领取后可继续办理（已有草稿：{entry.get('人工判定') or '未填写'}）"
            )

    def _accepted_judgment(self, entry: dict[str, Any]) -> str:
        source_no = entry.get("已受理判定来源")
        if not source_no:
            return ""
        accepted = next(
            (r for r in store.rows(self.MODULE) if r.get("登记编号") == source_no),
            None,
        )
        return accepted.get("人工判定", "") if accepted else ""

    def _create_training_sample(self, review: dict[str, Any]) -> str:
        """复核受理后生成「已确认」训练样本，编号回写复核单，保证样本可追溯。"""
        with store.edit("label_tool"):
            label_rows = store.rows("label_tool")
            label_id = max((int(row.get("id", 0)) for row in label_rows), default=0) + 1
            label_no = f"LABE-{label_id:04d}"
            label_rows.append({
                "id": label_id,
                # 训练样本以咨询原文为文本，而非修正原因，保证再次同文预测能真正命中。
                "原始文本": review.get("咨询内容", "") or review.get("修正原因", ""),
                "标注类别": review.get("人工判定", ""),
                "标注人员": review.get("复核人", "系统反馈"),
                "标注日期": date.today().strftime("%Y-%m-%d"),
                "登记编号": label_no,
                "负责人": review.get("负责人", ""),
                "生效版本": review.get("生效版本", "v1.0"),
                "备注说明": (
                    f"来源：人工复核 {review.get('登记编号')} · "
                    f"咨询 {review.get('咨询编号')} · 第 {review.get('接续轮次', 1)} 轮接续"
                ),
                "status": "已确认",
                "pending": False,
                "abnormal": False,
                # 溯源链：训练样本 → 复核单 → 咨询编号
                "来源复核单": review.get("登记编号", ""),
                "咨询编号": review.get("咨询编号", ""),
                "关联咨询ID": review.get("关联咨询ID"),
                "接续轮次": review.get("接续轮次", 1),
            })
        return label_no

    # ------------------------------------------------------------- 溯源查询
    def trace_sample(self, inquiry_id: int) -> dict[str, Any]:
        """同文再次预测时，追溯该咨询最终生效的人工判定与训练样本。"""
        tickets = sorted(
            (r for r in self._tickets() if r.get("关联咨询ID") == inquiry_id),
            key=lambda r: (int(r.get("接续轮次", 0)), int(r.get("id", 0))),
        )
        accepted = next(
            (r for r in reversed(tickets) if r.get("队列状态") == QS_DONE),
            None,
        )
        if accepted is None:
            return {"关联咨询ID": inquiry_id, "已办结": False, "训练样本": None}
        label = next(
            (
                row for row in store.rows("label_tool")
                if row.get("登记编号") == accepted.get("训练样本编号")
            ),
            None,
        )
        return {
            "关联咨询ID": inquiry_id,
            "咨询编号": accepted.get("咨询编号"),
            "已办结": True,
            "生效复核单": accepted.get("登记编号"),
            "最终人工判定": accepted.get("人工判定"),
            "训练样本": accepted.get("训练样本编号"),
            "训练样本生效": accepted.get("训练样本生效"),
            "样本状态": label.get("status") if label else "未找到",
            "样本标注类别": label.get("标注类别") if label else None,
            "接续轮次": accepted.get("接续轮次"),
        }
