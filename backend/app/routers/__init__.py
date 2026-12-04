"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。"""
from __future__ import annotations

from app.routers import resource, review_queue

# review_queue 的固定路径必须在 resource 的 /api/{module} 动态路径之前注册，
# 否则 /api/review-queue 会被当成模块名匹配。
ROUTERS = [review_queue, resource]
