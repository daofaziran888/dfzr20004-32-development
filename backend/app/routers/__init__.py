"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。"""
from __future__ import annotations

from app.routers import resource, pipeline_routes, weather_reschedule_routes

# 专用路由（含固定路径 /api/weather-reschedule/...）必须排在通用
# 资源路由 /api/{module} 之前，否则固定路径会被动态模块路径抢先匹配。
ROUTERS = [weather_reschedule_routes, resource, pipeline_routes]
