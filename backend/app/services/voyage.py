"""航次计划领域服务：关联船舶、航线，是跨模块数据流的核心枢纽。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.weather_reschedule import parse_moment
from app.store import store


class VoyageService(BaseModuleService):
    MODULE = "voyage"
    ENTITY = "航次"
    OPERATION_TERM = "排定航次"
    LIST_FIELDS = ["航次编号", "计划开航", "预计到达", "承运货类", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["航次编号", "计划开航", "预计到达"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"排定航次": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = []

    REF_FIELDS = ["vessel_id", "route_id"]

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        if action == "排定航次":
            # 受理排定航次前，先校验当前的气象改期交班回执
            problem = self.check_reschedule_receipts(entry_id)
            if problem is not None:
                return None, problem
        return super().run_action(entry_id, action)

    def check_reschedule_receipts(self, voyage_id: int) -> str | None:
        """校验当前改期回执：有待办回执须先接班确认；计划开航不得早于已确认的承诺发船时刻。"""
        receipts = [
            row for row in store.rows("weather_reschedule")
            if row.get("voyage_id") == voyage_id and row.get("status") not in ("已撤回", "已办结")
        ]
        pending = [row for row in receipts if row.get("status") == "待办"]
        if pending:
            ids = "、".join(f"#{row.get('id')}" for row in pending)
            return f"航次存在待办气象改期回执（{ids}），须接班调度确认改期后再排定航次"
        voyage = store.find(self.MODULE, voyage_id)
        plan = parse_moment((voyage or {}).get("计划开航"))
        for row in receipts:
            if row.get("status") != "已确认":
                continue
            promised_text = str(row.get("承诺发船时刻", ""))
            promised = parse_moment(promised_text)
            if plan is not None and promised is not None and plan < promised:
                return (
                    f"计划开航{voyage.get('计划开航')}早于改期回执#{row.get('id')}"
                    f"承诺发船时刻{promised_text}，请调整计划开航后再排定航次"
                )
        return None


    def get_lock_bookings(self, voyage_id: int) -> list[dict[str, Any]]:
        """获取该航次的过闸排班。"""
        return [r for r in store.rows("lock_booking") if r.get("voyage_id") == voyage_id]

    def get_cargo_manifests(self, voyage_id: int) -> list[dict[str, Any]]:
        """获取该航次的货物运单。"""
        return [r for r in store.rows("cargo_manifest") if r.get("voyage_id") == voyage_id]

    def get_load_plans(self, voyage_id: int) -> list[dict[str, Any]]:
        """获取该航次的配载方案。"""
        return [r for r in store.rows("load_plan") if r.get("voyage_id") == voyage_id]

    def get_fuel_supplies(self, voyage_id: int) -> list[dict[str, Any]]:
        """获取该航次的燃油补给。"""
        return [r for r in store.rows("fuel_supply") if r.get("voyage_id") == voyage_id]

    def get_port_berths(self, voyage_id: int) -> list[dict[str, Any]]:
        """获取该航次的港口泊位。"""
        return [r for r in store.rows("port_berth") if r.get("voyage_id") == voyage_id]

    def get_discharges(self, voyage_id: int) -> list[dict[str, Any]]:
        """获取该航次的卸货记录。"""
        return [r for r in store.rows("discharge") if r.get("voyage_id") == voyage_id]

    def get_incident_logs(self, voyage_id: int) -> list[dict[str, Any]]:
        """获取该航次的航行事件。"""
        return [r for r in store.rows("incident_log") if r.get("voyage_id") == voyage_id]

    def get_ais_tracks(self, voyage_id: int) -> list[dict[str, Any]]:
        """获取该航次的航迹。"""
        return [r for r in store.rows("ais_track") if r.get("voyage_id") == voyage_id]

    def get_toll_fees(self, voyage_id: int) -> list[dict[str, Any]]:
        """获取该航次的规费。"""
        return [r for r in store.rows("toll_fee") if r.get("voyage_id") == voyage_id]

    def get_cargo_damages(self, voyage_id: int) -> list[dict[str, Any]]:
        """获取该航次的货损记录。"""
        return [r for r in store.rows("cargo_damage") if r.get("voyage_id") == voyage_id]