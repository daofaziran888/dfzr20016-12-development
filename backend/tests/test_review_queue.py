"""待复核咨询队列端到端规则：低置信接续、领取/草稿/退回/交班、冲突与溯源。"""
from __future__ import annotations


def _make_classifier_ready():
    """准备一个启用类别 + 高阈值，使任意预测都落入低置信接续。"""
    from app.store import store

    def seed(module, **fields):
        with store.edit(module):
            rows = store.rows(module)
            nid = max((int(r.get("id", 0)) for r in rows), default=0) + 1
            entry = {"id": nid, "pending": False, "abnormal": False}
            entry.update(fields)
            rows.append(entry)

    seed("category", 类别名称="账户登录", 关键词集="登录,验证码,账号,密码",
         启用状态="已启用", 优先级="1", status="已确认", 登记编号="CATE-01",
         负责人="t", 生效版本="v1", 备注说明="")
    seed("category", 类别名称="播放体验", 关键词集="播放,视频,卡顿,缓冲",
         启用状态="已启用", 优先级="2", status="已确认", 登记编号="CATE-02",
         负责人="t", 生效版本="v1", 备注说明="")
    seed("threshold", 参数名称="min_confidence", 当前阈值="0.95", status="已确认",
         生效时间="2026-12-01", 调整原因="test", 登记编号="TH-01",
         负责人="t", 生效版本="v1", 备注说明="")
    seed("threshold", 参数名称="confidence_margin", 当前阈值="0.50", status="已确认",
         生效时间="2026-12-01", 调整原因="test", 登记编号="TH-02",
         负责人="t", 生效版本="v1", 备注说明="")


def _open_inquiry(content: str, user: str = "USR-1"):
    from app.services.inquiry import InquiryService
    entry, missing = InquiryService().create_entry({
        "用户编号": user, "咨询内容": content, "咨询渠道": "在线客服", "负责人": "值班长",
    })
    assert not missing
    return entry


def _only_ticket() -> dict:
    from app.services.human_review import HumanReviewService
    items, total = HumanReviewService().queue_list("pending", page=1, size=50)
    assert total == 1
    return items[0]


class TestQueueLifecycle:

    def test_low_confidence_inquiry_opens_waiting_ticket(self):
        _make_classifier_ready()
        from app.services.human_review import HumanReviewService
        from app.store import store
        inquiry = _open_inquiry("登录一直收不到验证码怎么办")
        svc = HumanReviewService()
        items, total = svc.queue_list("pending")
        assert total == 1
        ticket = items[0]
        assert ticket["队列状态"] == "待领取"
        assert ticket["咨询编号"] == f"INQU-{inquiry['id']:04d}"
        assert ticket["首选主题"] == "账户登录"
        assert ticket["接续轮次"] == 1
        assert ticket["入队时间"]
        # 预测记录与复核单都挂接到同一咨询
        pred = store.rows("intent_predict")[-1]
        assert pred["关联咨询ID"] == inquiry["id"]
        review = store.find("human_review", ticket["id"])
        assert review["来源"] == "低置信接续"
        assert "低置信度" in review["原预测分类"]

    def test_claim_is_exclusive_and_detail_shows_holder(self):
        _make_classifier_ready()
        _open_inquiry("登录一直收不到验证码怎么办")
        from app.services.human_review import HumanReviewService
        ticket = _only_ticket()
        svc = HumanReviewService()
        entry, msg = svc.claim(ticket["id"], "甲")
        assert entry["队列状态"] == "处理中"
        # 乙重复领取被拒
        again, msg = svc.claim(ticket["id"], "乙")
        assert again is None and "甲" in msg
        # 乙打开详情：明确单据在哪里、自己不能提交
        detail_yi = svc.queue_detail(ticket["id"], "乙")
        assert detail_yi["可提交"] is False
        assert "甲" in detail_yi["占用提示"]
        # 甲自己打开：可以提交
        detail_jia = svc.queue_detail(ticket["id"], "甲")
        assert detail_jia["可提交"] is True

    def test_draft_conflict_other_agent_cannot_overwrite(self):
        _make_classifier_ready()
        _open_inquiry("登录一直收不到验证码怎么办")
        from app.services.human_review import HumanReviewService
        ticket = _only_ticket()
        svc = HumanReviewService()
        svc.claim(ticket["id"], "甲")
        ok, _ = svc.save_draft(ticket["id"], "甲", "账户登录", "用户明确是登录问题")
        assert ok is not None
        # 乙未领取直接存草稿被拒，甲的草稿不被覆盖
        blocked, msg = svc.save_draft(ticket["id"], "乙", "支付退款")
        assert blocked is None and "甲" in msg
        from app.store import store
        assert store.find("human_review", ticket["id"])["人工判定"] == "账户登录"

    def test_submit_closes_ticket_and_creates_effective_training_sample(self):
        _make_classifier_ready()
        from app.services.human_review import HumanReviewService
        from app.services.intent_predict import IntentPredictService
        from app.store import store
        inquiry = _open_inquiry("登录一直收不到验证码怎么办")
        ticket = _only_ticket()
        svc = HumanReviewService()
        svc.claim(ticket["id"], "甲")
        entry, msg = svc.submit(ticket["id"], "甲", "账户登录", "人工确认为登录类")
        assert entry["队列状态"] == "已办结"
        label_no = entry["训练样本编号"]
        assert label_no and entry["训练样本生效"] == "已生效"
        # 待领取栏清空、已办结栏可见
        assert svc.queue_list("pending")[1] == 0
        done, done_total = svc.queue_list("done")
        assert done_total == 1 and done[0]["训练样本编号"] == label_no
        # 训练样本已是「已确认」，带完整溯源链，文本是咨询原文
        label = next(r for r in store.rows("label_tool") if r["登记编号"] == label_no)
        assert label["status"] == "已确认"
        assert label["来源复核单"] == entry["登记编号"]
        assert label["咨询编号"] == f"INQU-{inquiry['id']:04d}"
        assert label["原始文本"] == "登录一直收不到验证码怎么办"
        # 同文再次预测时真实采用样本可追溯到受理并生效的判定
        result = IntentPredictService().predict_intent("登录一直收不到验证码怎么办")
        sources = {s["样本来源"] for s in result["采用样本"]}
        assert any(label_no in src for src in sources)
        trace = svc.trace_sample(inquiry["id"])
        assert trace["已办结"] is True
        assert trace["训练样本"] == label_no
        assert trace["最终人工判定"] == "账户登录"
        assert trace["样本状态"] == "已确认"

    def test_closed_ticket_rejects_rejudgement_same_round(self):
        _make_classifier_ready()
        _open_inquiry("登录一直收不到验证码怎么办")
        from app.services.human_review import HumanReviewService
        ticket = _only_ticket()
        svc = HumanReviewService()
        svc.claim(ticket["id"], "甲")
        svc.submit(ticket["id"], "甲", "账户登录")
        # 同一轮再领、再存草稿、再提交、退回、交班全部拒绝
        assert svc.claim(ticket["id"], "乙")[0] is None
        assert svc.save_draft(ticket["id"], "乙", "支付退款")[0] is None
        blocked, msg = svc.submit(ticket["id"], "乙", "支付退款")
        assert blocked is None and "不再接受改判" in msg
        assert svc.return_ticket(ticket["id"], "甲")[0] is None
        assert svc.handover(ticket["id"], "甲")[0] is None

    def test_generic_action_blocked_on_queue_ticket(self):
        _make_classifier_ready()
        _open_inquiry("登录一直收不到验证码怎么办")
        from app.services.human_review import HumanReviewService
        ticket = _only_ticket()
        svc = HumanReviewService()
        # 旧的通用动作不能绕过队列守卫直接办结
        blocked, msg = svc.run_action(ticket["id"], "提交复核")
        assert blocked is None and "待复核咨询队列" in msg
        from app.store import store
        assert store.find("human_review", ticket["id"])["队列状态"] == "待领取"


class TestReturnAndHandover:

    def test_return_once_then_reclaimable(self):
        _make_classifier_ready()
        _open_inquiry("登录一直收不到验证码怎么办")
        from app.services.human_review import HumanReviewService
        ticket = _only_ticket()
        svc = HumanReviewService()
        svc.claim(ticket["id"], "甲")
        ok, _ = svc.return_ticket(ticket["id"], "甲")
        assert ok["队列状态"] == "待领取" and ok["退回次数"] == 1
        # 每轮限退一次：已在队列时无需退回；乙重新领取后再退被拒
        svc.claim(ticket["id"], "乙")
        blocked, msg = svc.return_ticket(ticket["id"], "乙")
        assert blocked is None and "退回过一次" in msg
        # 退回后乙可以正常办结
        entry, _ = svc.submit(ticket["id"], "乙", "账户登录")
        assert entry["队列状态"] == "已办结"

    def test_handover_keeps_draft_and_second_agent_continues(self):
        _make_classifier_ready()
        _open_inquiry("登录一直收不到验证码怎么办")
        from app.services.human_review import HumanReviewService
        ticket = _only_ticket()
        svc = HumanReviewService()
        svc.claim(ticket["id"], "甲")
        svc.save_draft(ticket["id"], "甲", "账户登录")
        handed, msg = svc.handover(ticket["id"], "甲")
        assert handed["队列状态"] == "已交接"
        # 乙重开草稿详情：知道还不能提交，需先领取
        detail = svc.queue_detail(ticket["id"], "乙")
        assert detail["可提交"] is False and "交接" in detail["占用提示"]
        # 乙领取后原判定（草稿）仍在，可继续办理
        svc.claim(ticket["id"], "乙")
        detail2 = svc.queue_detail(ticket["id"], "乙")
        assert detail2["可提交"] is True
        assert detail2["人工判定"] == "账户登录"
        entry, msg = svc.submit(ticket["id"], "乙")
        assert entry["队列状态"] == "已办结"
        assert entry["人工判定"] == "账户登录"
        assert entry["训练样本编号"]

    def test_handover_then_second_agent_can_replace_judgment(self):
        _make_classifier_ready()
        _open_inquiry("登录一直收不到验证码怎么办")
        from app.services.human_review import HumanReviewService
        ticket = _only_ticket()
        svc = HumanReviewService()
        svc.claim(ticket["id"], "甲")
        svc.save_draft(ticket["id"], "甲", "账户登录")
        svc.handover(ticket["id"], "甲")
        svc.claim(ticket["id"], "乙")
        entry, _ = svc.submit(ticket["id"], "乙", "账户安全", "乙复核后改判")
        assert entry["人工判定"] == "账户安全"
        assert entry["abnormal"] is True


class TestSeparateInquiriesAndOrdering:

    def test_same_text_under_different_inquiries_handled_separately(self):
        _make_classifier_ready()
        from app.services.human_review import HumanReviewService
        svc = HumanReviewService()
        q7 = _open_inquiry("账号登录异常", "USR-7")
        q8 = _open_inquiry("账号登录异常", "USR-8")
        items, total = svc.queue_list("pending", size=50)
        assert total == 2
        nos = {row["咨询编号"] for row in items}
        assert nos == {f"INQU-{q7['id']:04d}", f"INQU-{q8['id']:04d}"}
        # 每条接续单各自第 1 轮、独立 id
        assert {row["接续轮次"] for row in items} == {1}
        ticket7 = next(r for r in items if r["咨询编号"] == f"INQU-{q7['id']:04d}")
        svc.claim(ticket7["id"], "甲")
        svc.submit(ticket7["id"], "甲", "账户登录")
        # Q8 仍按自己的咨询在待领取队列排队
        pending, p_total = svc.queue_list("pending")
        assert p_total == 1 and pending[0]["咨询编号"] == f"INQU-{q8['id']:04d}"
        done, _ = svc.queue_list("done")
        assert done[0]["咨询编号"] == f"INQU-{q7['id']:04d}"

    def test_same_minute_pagination_stable_no_gap_or_dup(self):
        _make_classifier_ready()
        from app.services.human_review import HumanReviewService
        from app.store import store
        # 造 5 条同主题、同分钟（秒可不同）接续单
        for i in range(5):
            _open_inquiry(f"登录问题{i}", f"USR-{i}")
        # 强制全部入队时间落在同一分钟，验证 id 兜底的稳定排序
        with store.edit("human_review"):
            for row in store.rows("human_review"):
                if row.get("来源") == "低置信接续":
                    row["入队时间"] = "2026-12-04 09:30:00"
        svc = HumanReviewService()
        seen: list[int] = []
        for page in (1, 2, 3):
            items, total = svc.queue_list("pending", page=page, size=2)
            seen.extend(row["id"] for row in items)
        assert total == 5
        assert len(seen) == 5 and len(set(seen)) == 5
        assert seen == sorted(seen)

    def test_ordering_by_topic_then_enqueue_time(self):
        _make_classifier_ready()
        from app.services.human_review import HumanReviewService
        _open_inquiry("播放视频卡顿", "USR-A")   # 首选主题 播放体验
        _open_inquiry("登录收不到验证码", "USR-B")  # 首选主题 账户登录
        _open_inquiry("账号被锁定", "USR-C")     # 首选主题 账户登录
        items, _ = HumanReviewService().queue_list("pending", size=50)
        topics = [row["首选主题"] for row in items]
        assert topics == sorted(topics)
        account = [row for row in items if row["首选主题"] == "账户登录"]
        times = [row["入队时间"] for row in account]
        assert times == sorted(times)


class TestContinuationAgainstAcceptedJudgment:

    def test_second_round_prefills_accepted_judgment_and_locates_handover(self):
        _make_classifier_ready()
        from app.services.human_review import HumanReviewService
        from app.store import store
        inquiry = _open_inquiry("登录收不到验证码", "USR-7")
        svc = HumanReviewService()
        first = _only_ticket()
        svc.claim(first["id"], "甲")
        svc.submit(first["id"], "甲", "账户登录", "首轮判定")
        first_no = first["复核编号"]

        # 同一咨询再次低置信接续（第二轮）
        with store.edit("intent_predict"):
            pass  # 确保模块已存在
        from app.services.inquiry import InquiryService
        InquiryService()._open_review_ticket(
            store.find("inquiry", inquiry["id"]),
            "登录收不到验证码",
            "账户登录(低置信度)",
            "2026-12-04 10:00:01",
        )
        items, total = svc.queue_list("pending", size=50)
        assert total == 1
        second = items[0]
        assert second["接续轮次"] == 2
        assert second["已受理判定来源"] == first_no
        detail = svc.queue_detail(second["id"], "乙")
        # 能继续办理已受理的原判定：预填 + 明确它在哪里待交接
        assert detail["人工判定"] == "账户登录"
        assert first_no in detail["备注说明"]
        assert detail["可提交"] is False  # 乙未领取前不可提交

    def test_second_round_can_reuse_or_override_and_traces_final_effective(self):
        _make_classifier_ready()
        from app.services.human_review import HumanReviewService
        from app.services.inquiry import InquiryService
        from app.store import store
        inquiry = _open_inquiry("登录收不到验证码", "USR-7")
        svc = HumanReviewService()
        first = _only_ticket()
        svc.claim(first["id"], "甲")
        svc.submit(first["id"], "甲", "账户登录")
        first_label = store.find("human_review", first["id"])["训练样本编号"]

        InquiryService()._open_review_ticket(
            store.find("inquiry", inquiry["id"]),
            "登录收不到验证码",
            "账户登录(低置信度)",
            "2026-12-04 10:05:00",
        )
        items, _ = svc.queue_list("pending", size=50)
        second = items[0]
        svc.claim(second["id"], "乙")
        # 乙改判为账户安全并提交：新一轮结论生效，溯源指向第二轮样本
        entry, msg = svc.submit(second["id"], "乙", "账户安全", "二轮改判")
        assert entry["队列状态"] == "已办结"
        second_label = entry["训练样本编号"]
        assert second_label != first_label
        trace = svc.trace_sample(inquiry["id"])
        assert trace["生效复核单"] == second["复核编号"]
        assert trace["最终人工判定"] == "账户安全"
        assert trace["训练样本"] == second_label
        # 第一轮的已办结单依旧拒绝改判
        assert svc.submit(first["id"], "甲", "支付退款")[0] is None

    def test_topic_filter_and_inquiry_filter(self):
        _make_classifier_ready()
        from app.services.human_review import HumanReviewService
        _open_inquiry("播放卡顿严重", "USR-1")
        q2 = _open_inquiry("登录密码错误", "USR-2")
        svc = HumanReviewService()
        items, total = svc.queue_list("pending", topic="播放")
        assert total == 1 and items[0]["首选主题"] == "播放体验"
        items, total = svc.queue_list("pending", inquiry_no=f"INQU-{q2['id']:04d}")
        assert total == 1 and items[0]["关联咨询ID"] == q2["id"]
