"""待复核咨询视图 HTTP 端到端：复刻 Q7 领取/受理、乙冲突、Q8 独立排队、同文追溯。"""
from __future__ import annotations

from fastapi.testclient import TestClient


def _seed_low_confidence_setup():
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
    seed("category", 类别名称="播放体验", 关键词集="播放,视频,卡顿",
         启用状态="已启用", 优先级="2", status="已确认", 登记编号="CATE-02",
         负责人="t", 生效版本="v1", 备注说明="")
    for name, val in (("min_confidence", "0.95"), ("confidence_margin", "0.50")):
        seed("threshold", 参数名称=name, 当前阈值=val, status="已确认",
             生效时间="2026-12-01", 调整原因="e2e", 登记编号=f"TH-{name}",
             负责人="t", 生效版本="v1", 备注说明="")


def _client() -> TestClient:
    from app.main import app
    return TestClient(app)


def _open_inquiry(client: TestClient, content: str, user: str) -> dict:
    resp = client.post("/api/feature/inquiry-with-predict", json={
        "用户编号": user, "咨询内容": content, "咨询渠道": "在线客服", "负责人": "值班长",
    })
    assert resp.status_code == 200, resp.text
    return resp.json()["inquiry"]


class TestReviewQueueHttp:

    def test_q7_q8_handover_conflict_and_trace(self):
        _seed_low_confidence_setup()
        client = _client()

        # Q7、Q8 同文不同咨询编号，各自产生低置信接续单
        q7 = _open_inquiry(client, "账号登录收不到验证码", "USR-Q7")
        q8 = _open_inquiry(client, "账号登录收不到验证码", "USR-Q8")

        pending = client.get("/api/review-queue", params={"view": "pending", "size": 50}).json()
        assert pending["total"] == 2
        ids = {item["咨询编号"] for item in pending["items"]}
        assert ids == {f"INQU-{q7['id']:04d}", f"INQU-{q8['id']:04d}"}
        ticket7 = next(i for i in pending["items"] if i["咨询编号"] == f"INQU-{q7['id']:04d}")
        ticket8 = next(i for i in pending["items"] if i["咨询编号"] == f"INQU-{q8['id']:04d}")
        # 排序：同首选主题下按入队时间、id 稳定排列
        assert [i["id"] for i in pending["items"]] == sorted(i["id"] for i in pending["items"])

        # 甲领取并提交 Q7 的账户登录判定 → 已受理
        assert client.post(f"/api/review-queue/{ticket7['id']}/claim", json={"agent": "甲"}).json()["ok"]
        submitted = client.post(f"/api/review-queue/{ticket7['id']}/submit",
                                json={"agent": "甲", "judgment": "账户登录", "reason": "人工确认"})
        body = submitted.json()
        assert body["ok"] and body["entry"]["队列状态"] == "已办结"
        label_no = body["entry"]["训练样本编号"]

        # 乙再尝试领取/提交同一轮 Q7：被拒并明确原因与位置
        claim_yi = client.post(f"/api/review-queue/{ticket7['id']}/claim", json={"agent": "乙"}).json()
        assert claim_yi["ok"] is False and "不再接受改判" in claim_yi["message"]
        submit_yi = client.post(f"/api/review-queue/{ticket7['id']}/submit",
                                json={"agent": "乙", "judgment": "支付退款"}).json()
        assert submit_yi["ok"] is False
        detail = client.get(f"/api/review-queue/{ticket7['id']}", params={"agent": "乙"}).json()
        assert detail["可提交"] is False and "甲" in detail["占用提示"]

        # 双栏：Q7 进已办结，Q8 仍待领取、按自己的咨询排队
        done = client.get("/api/review-queue", params={"view": "done"}).json()
        assert done["total"] == 1 and done["items"][0]["咨询编号"] == f"INQU-{q7['id']:04d}"
        still = client.get("/api/review-queue", params={"view": "pending"}).json()
        assert still["total"] == 1 and still["items"][0]["id"] == ticket8["id"]

        # 同文再预测：真实采用样本可追溯到受理并生效的判定
        trace = client.get(f"/api/review-queue/trace/{q7['id']}").json()
        assert trace["已办结"] is True
        assert trace["训练样本"] == label_no
        assert trace["最终人工判定"] == "账户登录"
        assert trace["样本状态"] == "已确认"
        pred = client.post("/api/triage/predict", json={"text": "账号登录收不到验证码"})
        # triage 为独立分类库，这里验证主分类器的采用样本溯源字段
        from app.services.intent_predict import IntentPredictService
        result = IntentPredictService().predict_intent("账号登录收不到验证码")
        assert any(label_no in s["样本来源"] for s in result["采用样本"])
        assert pred.status_code == 200

    def test_handover_then_second_agent_continues_over_http(self):
        _seed_low_confidence_setup()
        client = _client()
        _open_inquiry(client, "登录提示验证码过期", "USR-H")
        pending = client.get("/api/review-queue").json()
        ticket = pending["items"][0]

        client.post(f"/api/review-queue/{ticket['id']}/claim", json={"agent": "甲"})
        client.post(f"/api/review-queue/{ticket['id']}/draft",
                    json={"agent": "甲", "judgment": "账户登录", "reason": "草稿"})
        handed = client.post(f"/api/review-queue/{ticket['id']}/handover", json={"agent": "甲"}).json()
        assert handed["ok"] and handed["entry"]["队列状态"] == "已交接"

        # 乙未领取前不可提交
        blocked = client.post(f"/api/review-queue/{ticket['id']}/submit",
                              json={"agent": "乙", "judgment": "账户登录"}).json()
        assert blocked["ok"] is False
        # 乙领取后可沿用草稿提交
        assert client.post(f"/api/review-queue/{ticket['id']}/claim", json={"agent": "乙"}).json()["ok"]
        done = client.post(f"/api/review-queue/{ticket['id']}/submit",
                           json={"agent": "乙", "judgment": "账户登录", "reason": "沿用甲草稿"}).json()
        assert done["ok"] and done["entry"]["队列状态"] == "已办结"
        assert done["entry"]["人工判定"] == "账户登录"
        assert done["entry"]["训练样本编号"]

    def test_pagination_same_minute_no_gap_or_duplicate(self):
        _seed_low_confidence_setup()
        from app.store import store
        client = _client()
        for i in range(5):
            _open_inquiry(client, f"登录异常{i}", f"USR-P{i}")
        # 压平到同一分钟
        with store.edit("human_review"):
            for row in store.rows("human_review"):
                if row.get("来源") == "低置信接续":
                    row["入队时间"] = "2026-12-04 09:30:00"
        seen: list[int] = []
        for page_no in (1, 2, 3):
            data = client.get("/api/review-queue",
                              params={"view": "pending", "page": page_no, "size": 2}).json()
            seen.extend(item["id"] for item in data["items"])
        assert data["total"] == 5
        assert len(seen) == 5 and len(set(seen)) == 5
