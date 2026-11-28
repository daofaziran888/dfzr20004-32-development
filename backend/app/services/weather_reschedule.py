"""气象改期交班回执领域服务：把预警影响的航段和已承诺的发船时刻对应起来。

业务背景：气象预警只能发布通知，甲班提交的改期在换班刷新后无人接办。
本模块把每一次改期登记成可交接的回执：
- 每份回执只能涉及预警通知指定的航段；
- 同一个改期申请号重送幂等，航次不会被后移两次；
- 确认改期后把承诺发船时刻写入航次的实际发船时刻，码头可查；
- 气象岗可更正风险结束时刻，承诺发船时刻随之顺延；
- 接班人通过交班汇总查出仍待办的改动和上一笔已确认的时刻。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.services.base import BaseModuleService
from app.store import store

# 航段分隔符：预警通知的“影响航段”可登记多个相邻航段
SEGMENT_SEPARATORS = ("、", "，", ",", "；", ";", "/", " ")

# 支持的时刻格式：日期或 日期+时分
MOMENT_FORMATS = ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%Y-%m-%d")


def parse_moment(text: Any) -> datetime | None:
    """把「2026-11-02 13:00」或「2026-11-02」解析成时刻，无法识别返回 None。"""
    value = str(text or "").strip()
    if not value:
        return None
    for fmt in MOMENT_FORMATS:
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    return None


def alert_segments(alert: dict[str, Any]) -> list[str]:
    """把预警通知的影响航段拆成航段列表，支持「宜昌-荆州段、荆州-武汉段」。"""
    raw = str(alert.get("影响航段", "") or "")
    for sep in SEGMENT_SEPARATORS:
        raw = raw.replace(sep, "|")
    return [part.strip() for part in raw.split("|") if part.strip()]


class WeatherRescheduleService(BaseModuleService):
    MODULE = "weather_reschedule"
    ENTITY = "改期回执"
    OPERATION_TERM = "确认改期"
    LIST_FIELDS = ["影响航段", "改期申请号", "原发船时刻", "承诺发船时刻", "风险结束时刻",
                   "交班班次", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["影响航段", "改期申请号", "承诺发船时刻"]
    STATUS_ORDER = ["待办", "已确认", "已办结", "已撤回"]
    ACTION_RULES = {"确认改期": "已确认", "办结回执": "已办结", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    REF_FIELDS = ["alert_id", "voyage_id"]

    # ── 登记（提交改期申请） ─────────────────────────────────────────

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        errors = self.validate_submission(values)
        if errors:
            return None, errors
        # 幂等：同一个改期申请号重送，沿用已有回执，不重复登记、不二次后移航次
        existing = self.find_by_request_no(str(values.get("改期申请号", "")).strip())
        if existing is not None:
            return existing, []
        return super().create_entry(values)

    def validate_submission(self, values: dict[str, Any]) -> list[str]:
        """提交前校验：必填字段、预警存在、航段必须属于通知指定范围、航次存在。"""
        errors = [
            f"缺少必填字段：{field}"
            for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if errors:
            return errors

        alert = self._find_ref("weather_alert", values.get("alert_id"))
        if alert is None:
            errors.append("所用预警不存在，改期回执必须对应一份已登记的气象预警通知")
        else:
            segments = alert_segments(alert)
            segment = str(values.get("影响航段", "")).strip()
            if segment not in segments:
                errors.append(
                    f"影响航段「{segment}」不在预警通知{alert.get('登记编号', alert.get('id'))}"
                    f"指定的航段内（{'、'.join(segments) or '未登记航段'}），每份改期只能涉及通知指定的航段"
                )

        if self._find_ref("voyage", values.get("voyage_id")) is None:
            errors.append("关联航次不存在，改期回执必须对应一趟已登记的航次")
        return errors

    def describe_create_errors(self, errors: list[str]) -> str:
        return "；".join(errors)

    def find_by_request_no(self, request_no: str) -> dict[str, Any] | None:
        """按改期申请号查未撤回的回执，重送时幂等复用。"""
        if not request_no:
            return None
        for row in store.rows(self.MODULE):
            if row.get("改期申请号") == request_no and row.get("status") != "已撤回":
                return row
        return None

    # ── 动作（确认改期 / 办结 / 撤回） ───────────────────────────────

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        if action != "确认改期":
            return super().run_action(entry_id, action)
        receipt = store.find(self.MODULE, entry_id)
        if receipt is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if receipt.get("status") in ("已办结", "已撤回"):
            return None, f"{self.ENTITY} {entry_id} 已{receipt['status']}，不能再确认改期"
        entry, message = super().run_action(entry_id, action)
        if entry is not None:
            voyage = self._apply_to_voyage(entry)
            if voyage is not None:
                message += (
                    f"，航次{voyage.get('航次编号', voyage.get('id'))}"
                    f"实际发船时刻定为{entry.get('承诺发船时刻')}"
                )
        return entry, message

    def _apply_to_voyage(self, receipt: dict[str, Any]) -> dict[str, Any] | None:
        """把承诺发船时刻写入航次的实际发船时刻；绝对赋值，重复确认不会后移两次。"""
        voyage = self._find_ref("voyage", receipt.get("voyage_id"))
        if voyage is None:
            return None
        voyage["实际发船时刻"] = receipt.get("承诺发船时刻")
        return voyage

    # ── 气象岗更正风险结束时刻 ───────────────────────────────────────

    def correct_risk_end(
        self,
        receipt_id: int,
        risk_end: str,
        promised: str | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        """更正风险结束时刻（如大风结束 11:00 → 13:00），承诺发船时刻不得早于它。"""
        receipt = store.find(self.MODULE, receipt_id)
        if receipt is None:
            return None, f"{self.ENTITY} {receipt_id} 不存在或已归档"
        if receipt.get("status") in ("已办结", "已撤回"):
            return None, f"{self.ENTITY} {receipt_id} 已{receipt['status']}，不能再更正风险结束时刻"
        new_end = parse_moment(risk_end)
        if new_end is None:
            return None, f"风险结束时刻「{risk_end}」格式无法识别"

        old_end = str(receipt.get("风险结束时刻", "") or "未登记")
        receipt["风险结束时刻"] = str(risk_end).strip()

        if promised is not None and str(promised).strip():
            promised_dt = parse_moment(promised)
            if promised_dt is None:
                return None, f"承诺发船时刻「{promised}」格式无法识别"
            if promised_dt < new_end:
                return None, f"承诺发船时刻{promised}不能早于更正后的风险结束时刻{risk_end}"
            receipt["承诺发船时刻"] = str(promised).strip()
        else:
            current = parse_moment(receipt.get("承诺发船时刻"))
            if current is None or current < new_end:
                # 原承诺早于新的风险结束时刻，顺延到风险结束时刻
                receipt["承诺发船时刻"] = str(risk_end).strip()

        message = (
            f"风险结束时刻已由{old_end}更正为{receipt['风险结束时刻']}，"
            f"承诺发船时刻{receipt['承诺发船时刻']}"
        )
        if receipt.get("status") == "已确认":
            voyage = self._apply_to_voyage(receipt)
            if voyage is not None:
                message += f"，已同步航次{voyage.get('航次编号', voyage.get('id'))}实际发船时刻"
        return receipt, message

    # ── 交班汇总：接班人刷新页面后查待办与上一笔已确认 ────────────────

    def handover_summary(self, shift: str | None = None) -> dict[str, Any]:
        rows = [row for row in store.rows(self.MODULE) if row.get("status") != "已撤回"]
        pending = [row for row in rows if row.get("status") == "待办"]
        confirmed = sorted(
            (row for row in rows if row.get("status") in ("已确认", "已办结")),
            key=lambda row: int(row.get("id", 0)),
        )
        last = confirmed[-1] if confirmed else None
        return {
            "接班班次": shift or "未指定",
            "待办数量": len(pending),
            "待办回执": pending,
            "上一笔已确认": last,
            "上一笔承诺发船时刻": last.get("承诺发船时刻") if last else None,
            "上一笔所用预警": last.get("alert_id") if last else None,
        }

    # ── 内部工具 ─────────────────────────────────────────────────────

    @staticmethod
    def _find_ref(module: str, ref_id: Any) -> dict[str, Any] | None:
        if ref_id in (None, ""):
            return None
        try:
            return store.find(module, int(ref_id))
        except (TypeError, ValueError):
            return None
