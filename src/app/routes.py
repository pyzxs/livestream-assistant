# -*- coding: UTF-8 -*-
"""API 路由总表：把 18 个业务域的 FastAPI router 统一挂到 /api 前缀下。

应用入口只调用 ``register_api_routes(app)``，不再逐个 import 并维护 DOMAIN_ROUTERS；
新增业务域时在这里登记即可（顺序与原先保持一致：open_router 在前、业务 router 在后）。
"""
from __future__ import annotations

from fastapi import FastAPI

from src.app.ai import views as ai_views
from src.app.analytics import views as analytics_views
from src.app.audio import views as audio_views
from src.app.backup import views as backup_views
from src.app.broadcast import views as broadcast_views
from src.app.digital_human import views as digital_human_views
from src.app.gift import views as gift_views
from src.app.library import views as library_views
from src.app.phone import views as phone_views
from src.app.products import views as products_views
from src.app.scheduler import views as scheduler_views
from src.app.script import views as script_views
from src.app.sessions import views as sessions_views
from src.app.settings import views as settings_views
from src.app.sources import views as sources_views
from src.app.system import views as system_views
from src.app.tts import views as tts_views
from src.app.video import views as video_views

API_PREFIX = "/api"

DOMAIN_ROUTERS = (
    system_views,
    settings_views,
    broadcast_views,
    script_views,
    sessions_views,
    sources_views,
    tts_views,
    audio_views,
    library_views,
    products_views,
    ai_views,
    analytics_views,
    backup_views,
    video_views,
    digital_human_views,
    phone_views,
    gift_views,
    scheduler_views,
)


def register_api_routes(app: FastAPI, prefix: str = API_PREFIX) -> None:
    """按固定顺序注册全部业务域路由（每个域的 open_router 在前、业务 router 在后）。"""
    for module in DOMAIN_ROUTERS:
        for router in module.routers:
            app.include_router(router, prefix=prefix)


async def close_api_clients() -> None:
    """应用退出时释放 API 层持有的长连接（目前是外链视频代理的 httpx 客户端）。"""
    await video_views.aclose_proxy_client()
