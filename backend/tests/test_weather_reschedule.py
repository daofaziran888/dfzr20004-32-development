"""气象改期交班回执验收测试。

场景：甲班已提交强风改期，乙班接班；气象岗把大风结束时间从 11:00 更正到 13:00，
码头在等这一趟的实际发船时刻。开两个工作台（两个 TestClient）：
一边提交改期、断开重进、重送原申请；一边更正风险结束时刻、接班确认。
核对相邻航段、历史承诺以及实际安排的发船时间。
"""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app

# 两个工作台：A 是提交改期的调度班（甲班），B 是气象岗 / 接班调度（乙班）
workbench_a = TestClient(app)
workbench_b = TestClient(app)


def _create(client: TestClient, module: str, fields: dict) -> int:
    resp = client.post(f"/api/{module}", json={"values": fields})
    assert resp.status_code == 200, f"创建 {module} 失败: {resp.text}"
    data = resp.json()
    assert data["ok"], f"创建 {module}: {data.get('message')}"
    return data["entry"]["id"]


def _submit(client: TestClient, fields: dict) -> dict:
    resp = client.post("/api/weather_reschedule", json={"values": fields})
    assert resp.status_code == 200
    return resp.json()


def _get(client: TestClient, module: str, entry_id: int) -> dict:
    resp = client.get(f"/api/{module}/{entry_id}")
    assert resp.status_code == 200, f"获取 {module}/{entry_id} 失败: {resp.text}"
    return resp.json()


def _action(client: TestClient, module: str, entry_id: int, action: str) -> dict:
    resp = client.post(f"/api/{module}/{entry_id}/actions", json={"action": action})
    assert resp.status_code == 200
    return resp.json()


def _list(client: TestClient, module: str, **params: str) -> dict:
    resp = client.get(f"/api/{module}", params=params)
    assert resp.status_code == 200
    return resp.json()


def _setup_voyage_and_alert(
    client: TestClient,
    *,
    voyage_no: str,
    plan_start: str,
    segments: str = "宜昌-荆州段、荆州-武汉段",
) -> tuple[int, int]:
    """造船舶+航线+航次+已发布的相邻航段大风预警，返回 (voyage_id, alert_id)。"""
    vessel_id = _create(client, "vessel", {
        "船名": f"交班测试船-{voyage_no}", "船舶类型": "散货船", "载重吨位": "5000吨",
    })
    route_id = _create(client, "route", {
        "起点港": "宜昌港", "终点港": "武汉港", "航程公里": "620公里",
    })
    voyage_id = _create(client, "voyage", {
        "航次编号": voyage_no, "计划开航": plan_start, "预计到达": "2026-11-04 18:00",
        "vessel_id": vessel_id, "route_id": route_id,
    })
    alert_id = _create(client, "weather_alert", {
        "预警类型": "大风", "影响航段": segments, "预警等级": "黄色",
        "有效时段": "2026-11-02至2026-11-03", "route_id": route_id,
    })
    result = _action(client, "weather_alert", alert_id, "发布预警")
    assert result["ok"], f"发布预警失败: {result.get('message')}"
    return voyage_id, alert_id


def _reschedule_fields(request_no: str, voyage_id: int, alert_id: int, **overrides) -> dict:
    fields = {
        "影响航段": "宜昌-荆州段",
        "改期申请号": request_no,
        "原发船时刻": "2026-11-02 08:00",
        "承诺发船时刻": "2026-11-02 11:30",
        "风险结束时刻": "2026-11-02 11:00",
        "交班班次": "甲班→乙班",
        "alert_id": alert_id,
        "voyage_id": voyage_id,
    }
    fields.update(overrides)
    return fields


# ── 每份改期只能涉及通知指定的航段 ────────────────────────────────────

def test_reschedule_only_covers_alert_segments():
    voyage_id, alert_id = _setup_voyage_and_alert(workbench_a, voyage_no="SEG-VOY-001", plan_start="2026-11-02 08:00")

    # 通知指定的航段：受理
    ok = _submit(workbench_a, _reschedule_fields("RS-SEG-001", voyage_id, alert_id))
    assert ok["ok"], ok.get("message")
    assert ok["entry"]["status"] == "待办"

    # 相邻航段也在通知内：受理
    adjacent = _submit(workbench_a, _reschedule_fields(
        "RS-SEG-002", voyage_id, alert_id, 影响航段="荆州-武汉段"))
    assert adjacent["ok"], adjacent.get("message")

    # 通知之外的航段：拒绝
    foreign = _submit(workbench_a, _reschedule_fields(
        "RS-SEG-003", voyage_id, alert_id, 影响航段="南京-上海段"))
    assert not foreign["ok"]
    assert "航段" in foreign["message"]

    # 预警不存在 / 航次不存在 / 缺必填：拒绝
    no_alert = _submit(workbench_a, _reschedule_fields("RS-SEG-004", voyage_id, 99999))
    assert not no_alert["ok"]
    no_voyage = _submit(workbench_a, _reschedule_fields("RS-SEG-005", 99999, alert_id))
    assert not no_voyage["ok"]
    missing = _submit(workbench_a, {"影响航段": "宜昌-荆州段", "改期申请号": "RS-SEG-006",
                                    "alert_id": alert_id, "voyage_id": voyage_id})
    assert not missing["ok"]
    assert "承诺发船时刻" in missing["message"]


# ── 同一个改期申请重送不能使航次后移两次 ───────────────────────────────

def test_resend_same_request_is_idempotent():
    voyage_id, alert_id = _setup_voyage_and_alert(workbench_a, voyage_no="IDEM-VOY-001", plan_start="2026-11-02 08:00")
    fields = _reschedule_fields("RS-IDEM-001", voyage_id, alert_id)

    first = _submit(workbench_a, fields)
    assert first["ok"]
    receipt_id = first["entry"]["id"]

    # 确认改期 → 航次实际发船时刻定为承诺时刻
    confirmed = _action(workbench_b, "weather_reschedule", receipt_id, "确认改期")
    assert confirmed["ok"], confirmed.get("message")
    assert _get(workbench_a, "voyage", voyage_id)["实际发船时刻"] == "2026-11-02 11:30"

    # 重送原申请：沿用原回执，不重复登记
    resend = _submit(workbench_a, fields)
    assert resend["ok"]
    assert resend["entry"]["id"] == receipt_id
    rows = _list(workbench_a, "weather_reschedule", 改期申请号="RS-IDEM-001")
    assert rows["total"] == 1

    # 航次没有被后移两次：时刻仍是第一次承诺的绝对时刻
    assert _get(workbench_a, "voyage", voyage_id)["实际发船时刻"] == "2026-11-02 11:30"

    # 重复确认同样是幂等的
    again = _action(workbench_b, "weather_reschedule", receipt_id, "确认改期")
    assert again["ok"]
    assert _get(workbench_a, "voyage", voyage_id)["实际发船时刻"] == "2026-11-02 11:30"


# ── 接班人刷新页面后查待办与上一笔已确认 ───────────────────────────────

def test_handover_summary_after_reenter():
    voyage_id, alert_id = _setup_voyage_and_alert(workbench_a, voyage_no="HAND-VOY-001", plan_start="2026-11-02 08:00")
    submitted = _submit(workbench_a, _reschedule_fields("RS-HAND-001", voyage_id, alert_id))
    receipt_id = submitted["entry"]["id"]

    # 接班人换一台工作台进入，交班汇总里能看到仍待办的改动
    before = workbench_b.get("/api/weather-reschedule/handover", params={"shift": "乙班"}).json()
    assert before["接班班次"] == "乙班"
    assert any(row["id"] == receipt_id for row in before["待办回执"])

    # 乙班确认改期
    _action(workbench_b, "weather_reschedule", receipt_id, "确认改期")

    # 再次进入：待办清零，上一笔已确认的时刻和所用预警可查
    after = workbench_b.get("/api/weather-reschedule/handover", params={"shift": "乙班"}).json()
    assert all(row["id"] != receipt_id for row in after["待办回执"])
    assert after["上一笔已确认"]["id"] == receipt_id
    assert after["上一笔承诺发船时刻"] == "2026-11-02 11:30"
    assert after["上一笔所用预警"] == alert_id

    # 重新进入后单条回执也能查到已确认的时刻和所用预警
    receipt = _get(workbench_b, "weather_reschedule", receipt_id)
    assert receipt["status"] == "已确认"
    assert receipt["承诺发船时刻"] == "2026-11-02 11:30"
    assert receipt["alert_id"] == alert_id


# ── 气象岗更正风险结束时刻 ────────────────────────────────────────────

def test_correct_risk_end_pushes_promised_time():
    voyage_id, alert_id = _setup_voyage_and_alert(workbench_a, voyage_no="RISK-VOY-001", plan_start="2026-11-02 08:00")
    submitted = _submit(workbench_a, _reschedule_fields("RS-RISK-001", voyage_id, alert_id))
    receipt_id = submitted["entry"]["id"]

    # 大风结束时间 11:00 → 13:00：承诺发船时刻随之顺延
    corrected = workbench_b.post(
        f"/api/weather-reschedule/{receipt_id}/correct-risk-end",
        json={"风险结束时刻": "2026-11-02 13:00"},
    ).json()
    assert corrected["ok"], corrected.get("message")
    assert corrected["entry"]["风险结束时刻"] == "2026-11-02 13:00"
    assert corrected["entry"]["承诺发船时刻"] == "2026-11-02 13:00"

    # 承诺发船时刻不允许早于更正后的风险结束时刻
    too_early = workbench_b.post(
        f"/api/weather-reschedule/{receipt_id}/correct-risk-end",
        json={"风险结束时刻": "2026-11-02 13:00", "承诺发船时刻": "2026-11-02 12:00"},
    ).json()
    assert not too_early["ok"]

    # 显式给出更晚的承诺时刻：受理
    later = workbench_b.post(
        f"/api/weather-reschedule/{receipt_id}/correct-risk-end",
        json={"风险结束时刻": "2026-11-02 13:00", "承诺发船时刻": "2026-11-02 14:00"},
    ).json()
    assert later["ok"]
    assert later["entry"]["承诺发船时刻"] == "2026-11-02 14:00"

    # 已确认的回执再更正，航次实际发船时刻同步更新
    _action(workbench_b, "weather_reschedule", receipt_id, "确认改期")
    assert _get(workbench_a, "voyage", voyage_id)["实际发船时刻"] == "2026-11-02 14:00"
    synced = workbench_b.post(
        f"/api/weather-reschedule/{receipt_id}/correct-risk-end",
        json={"风险结束时刻": "2026-11-02 15:00"},
    ).json()
    assert synced["ok"]
    assert _get(workbench_a, "voyage", voyage_id)["实际发船时刻"] == "2026-11-02 15:00"

    # 已撤回 / 不存在的回执不能更正
    _action(workbench_b, "weather_reschedule", receipt_id, "撤回记录")
    withdrawn = workbench_b.post(
        f"/api/weather-reschedule/{receipt_id}/correct-risk-end",
        json={"风险结束时刻": "2026-11-02 16:00"},
    ).json()
    assert not withdrawn["ok"]
    ghost = workbench_b.post(
        "/api/weather-reschedule/99999/correct-risk-end",
        json={"风险结束时刻": "2026-11-02 16:00"},
    ).json()
    assert not ghost["ok"]


# ── 航次计划受理排定航次时校验当前改期回执 ─────────────────────────────

def test_voyage_schedule_validates_current_receipts():
    voyage_id, alert_id = _setup_voyage_and_alert(workbench_a, voyage_no="PLAN-VOY-001", plan_start="2026-11-02 08:00")
    submitted = _submit(workbench_a, _reschedule_fields("RS-PLAN-001", voyage_id, alert_id))
    receipt_id = submitted["entry"]["id"]

    # 有待办回执：不能排定航次
    blocked = _action(workbench_a, "voyage", voyage_id, "排定航次")
    assert not blocked["ok"]
    assert "待办" in blocked["message"]

    # 确认后计划开航仍早于承诺发船时刻：不能排定航次
    _action(workbench_b, "weather_reschedule", receipt_id, "确认改期")
    early = _action(workbench_a, "voyage", voyage_id, "排定航次")
    assert not early["ok"]
    assert "承诺发船时刻" in early["message"]

    # 相邻航段的另一趟航次没有改期回执：正常排定，计划开航不受影响
    other_voyage_id, _ = _setup_voyage_and_alert(workbench_a, voyage_no="PLAN-VOY-002", plan_start="2026-11-02 08:00")
    free = _action(workbench_a, "voyage", other_voyage_id, "排定航次")
    assert free["ok"], free.get("message")
    assert _get(workbench_a, "voyage", other_voyage_id)["计划开航"] == "2026-11-02 08:00"


# ── 端到端：两个工作台完成一次交班改期 ─────────────────────────────────

def test_two_workbench_shift_handover_end_to_end():
    # 甲班工作台：造航次与相邻航段大风预警（宜昌-荆州段、荆州-武汉段相邻）
    voyage_id, alert_id = _setup_voyage_and_alert(workbench_a, voyage_no="E2E-VOY-001", plan_start="2026-11-02 08:00")

    # 甲班提交强风改期：大风 11:00 结束，承诺 11:30 发船
    fields = _reschedule_fields("RS-E2E-001", voyage_id, alert_id)
    submitted = _submit(workbench_a, fields)
    assert submitted["ok"], submitted.get("message")
    receipt_id = submitted["entry"]["id"]
    assert submitted["entry"]["status"] == "待办"

    # 甲班断开重进（换新工作台）：刷新页面后仍能接办已提交的改期
    reconnect_a = TestClient(app)
    rows = _list(reconnect_a, "weather_reschedule", 改期申请号="RS-E2E-001")
    assert rows["total"] == 1
    assert rows["items"][0]["status"] == "待办"

    # 气象岗在另一个工作台把大风结束时间从 11:00 更正到 13:00
    corrected = workbench_b.post(
        f"/api/weather-reschedule/{receipt_id}/correct-risk-end",
        json={"风险结束时刻": "2026-11-02 13:00"},
    ).json()
    assert corrected["ok"], corrected.get("message")
    assert corrected["entry"]["承诺发船时刻"] == "2026-11-02 13:00"

    # 甲班重送原申请（还是 11:30 的旧承诺）：幂等，不覆盖更正结果，不二次后移
    resend = _submit(reconnect_a, fields)
    assert resend["ok"]
    assert resend["entry"]["id"] == receipt_id
    receipt = _get(reconnect_a, "weather_reschedule", receipt_id)
    assert receipt["承诺发船时刻"] == "2026-11-02 13:00"
    assert receipt["风险结束时刻"] == "2026-11-02 13:00"

    # 乙班接班：交班汇总查出仍待办的改动，然后确认改期
    handover = workbench_b.get("/api/weather-reschedule/handover", params={"shift": "乙班"}).json()
    assert any(row["id"] == receipt_id for row in handover["待办回执"])
    confirmed = _action(workbench_b, "weather_reschedule", receipt_id, "确认改期")
    assert confirmed["ok"], confirmed.get("message")

    # 码头查到这一趟实际安排的发船时间
    voyage = _get(workbench_a, "voyage", voyage_id)
    assert voyage["实际发船时刻"] == "2026-11-02 13:00"

    # 接班人再次进入：待办已清，上一笔已确认的时刻和所用预警可查（历史承诺）
    after = workbench_b.get("/api/weather-reschedule/handover", params={"shift": "乙班"}).json()
    assert all(row["id"] != receipt_id for row in after["待办回执"])
    assert after["上一笔承诺发船时刻"] == "2026-11-02 13:00"
    assert after["上一笔所用预警"] == alert_id

    # 计划开航 08:00 早于承诺 13:00：排定航次被拒；相邻航段的航次不受影响
    blocked = _action(workbench_a, "voyage", voyage_id, "排定航次")
    assert not blocked["ok"]
    assert "承诺发船时刻" in blocked["message"]
    adjacent_voyage_id, _ = _setup_voyage_and_alert(
        workbench_b, voyage_no="E2E-VOY-002", plan_start="2026-11-02 09:00", segments="荆州-武汉段")
    free = _action(workbench_b, "voyage", adjacent_voyage_id, "排定航次")
    assert free["ok"], free.get("message")
