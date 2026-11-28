"""气象改期交班回执专用接口：交班汇总与风险结束时刻更正。

通用资源路由已覆盖回执的查询/登记/动作，这里只放带业务参数、
通用动作接口承载不了的专用操作。状态流转仍在领域服务里完成。
"""
from __future__ import annotations

from fastapi import APIRouter, Query
from pydantic import BaseModel

from app.schemas import ActionResult
from app.services import service_for
from app.services.weather_reschedule import WeatherRescheduleService

router = APIRouter(prefix="/api/weather-reschedule", tags=["气象改期交班回执"])


class RiskEndCorrection(BaseModel):
    """气象岗更正风险结束时刻；承诺发船时刻缺省时按规则顺延。"""

    风险结束时刻: str
    承诺发船时刻: str | None = None


def _service() -> WeatherRescheduleService:
    service = service_for("weather_reschedule")
    assert isinstance(service, WeatherRescheduleService)
    return service


@router.get("/handover")
def handover_summary(shift: str | None = Query(default=None)):
    """交班汇总：接班人刷新页面后查出仍待办的改动和上一笔已确认的时刻。"""
    return _service().handover_summary(shift)


@router.post("/{receipt_id}/correct-risk-end", response_model=ActionResult)
def correct_risk_end(receipt_id: int, payload: RiskEndCorrection) -> ActionResult:
    """更正风险结束时刻（如大风结束 11:00 → 13:00），承诺发船时刻不得早于它。"""
    entry, message = _service().correct_risk_end(
        receipt_id, payload.风险结束时刻, payload.承诺发船时刻)
    return ActionResult(ok=entry is not None, message=message, entry=entry)
