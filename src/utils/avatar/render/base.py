# -*- coding: UTF-8 -*-
"""本地「离线渲染」型数字人服务商的公共约定。

和实时型（LiveTalking / Vidu）不一样：这一类引擎都是「整段 wav 进去 → 整段 mp4 出来」，
没有流式接口，单次几秒到几分钟。所以统一成一个渲染器接口：

    renderer = renderer_for(cfg, service, key)
    await renderer.probe()                 # 服务在不在（界面「检测」）
    mp4 = await renderer.render(wav, "a.wav")   # 出片，返回 mp4 字节

上层（DigitalHuman）负责：把结果按 wav 的 md5 存进预合成缓存、直播时只播缓存片；
不负责知道 Duix 是 /easy/submit 还是 Gradio 的 /gradio_api/call。

为什么回字节而不是路径：各家的产物落点五花八门（Duix 落在容器挂载目录、gradio 落在临时
目录、外壳落在我给的输出路径），统一收成字节最省事，缓存目录也只有一处。
"""
from __future__ import annotations

from typing import Any

from src.utils.avatar.base import AvatarError


class RenderError(AvatarError):
    """渲染失败：message 是给主播看的中文（含怎么处理）。"""


class BaseRenderer:
    """一个服务商一份渲染器（读 self.service 的字段）。"""

    #: 服务商 key（live_talking / duix_avatar / …），子类复写
    key = ""

    def __init__(self, cfg: Any, service: Any) -> None:
        self.cfg = cfg
        # service 可以是模型 / dict，也可以是 **lambda**：运行期渲染器是缓存的（连接、串行锁
        # 都在里面），配置却是整份换新对象的（runtime.apply_config）。传 lambda 时每次读
        # 都取当前配置，改参考图 / 地址 / 数据目录不用重启客户端。
        self._service = service

    @property
    def service(self) -> Any:
        """当前这条服务商配置（调用方传的是 lambda 就现取一次）。"""
        value = self._service
        if callable(value):
            try:
                return value()
            except Exception:  # noqa: BLE001 - 配置读到一半也不能让渲染链路炸
                return {}
        return value

    # ── 子类实现 ──
    async def probe(self) -> dict[str, Any]:
        """服务在不在线：{"online": bool, "error": "中文原因"}。"""
        raise NotImplementedError

    async def render(self, wav: bytes, filename: str = "voice.wav") -> bytes:
        """把一段 wav 渲染成 mp4，返回 mp4 字节；失败抛 RenderError。"""
        raise NotImplementedError

    async def close(self) -> None:
        """释放连接（默认什么都不用做）。"""

    # ── 公共小工具 ──
    @property
    def base(self) -> str:
        return str(getattr(self.service, "server_url", "") or "").strip().rstrip("/")

    def _field(self, name: str, default: str = "") -> str:
        value = getattr(self.service, name, default)
        return str(value or "").strip()


def renderer_for(cfg: Any, service: Any, key: str = "") -> BaseRenderer:
    """按服务商 key 造渲染器（延迟导入：没装/没用到的引擎不加载）。"""
    name = str(key or getattr(service, "provider", "") or "").strip()
    if name in ("duix_avatar",):
        from src.utils.avatar.render.duix import DuixRenderer
        return DuixRenderer(cfg, service)
    if name in ("latentsync", "sonic", "echomimic_v2"):
        from src.utils.avatar.render.gradio import gradio_renderer
        return gradio_renderer(cfg, service, name)
    if name in ("hallo3", "aniportrait"):
        from src.utils.avatar.render.bridge import BridgeRenderer
        return BridgeRenderer(cfg, service, name)
    raise RenderError("「%s」不是离线渲染型服务商" % (name or "未知"))


__all__ = ["BaseRenderer", "RenderError", "renderer_for"]
