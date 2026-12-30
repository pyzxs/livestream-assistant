# -*- coding: UTF-8 -*-
"""配置模型分片：音画同步（由 models 包统一导出）。"""
from __future__ import annotations

import os
from typing import Any

from loguru import logger
from pydantic import BaseModel, Field, field_validator, model_validator

from ..dh_providers import (
    DEFAULT_DIGITAL_HUMAN_PROVIDER,
    DH_STREAM_MODES,
    DIGITAL_HUMAN_PROVIDERS,
    DigitalHumanCustomProvider,
    _default_dh_services,
    dh_provider_meta,
)
from ..endpoints import DEFAULT_PORT, LEGACY_PORTS
from ..gift_catalog import DOUYIN_GIFTS
from ..providers import KEYWORD_MODES, PROVIDERS, PROVIDER_LABELS


# ── 音画同步 ──
class VideoRule(BaseModel):
    variable: str = ""
    folder: str = ""
    mode: str = "random"     # random | sequential


class VideoSyncConfig(BaseModel):
    enabled: bool = False
    # 老的「播放器音量」（0~100）：界面已无这一项，绿幕窗口也不再读它。队列视频 / 画布视频素材
    # 统一跟中控台「播放音量」（audio.effects.volume，wall_state.playVolume）走；
    # 字段留着只为老配置 / 旧状态消费方兼容，别再把视频音量接到这个值上。
    volume: int = 80
    # 2026-11 用户要求：背景不再给绿/红/蓝/自定义，默认透明；上传图片才显示图片。
    background: str = "透明"
    custom_background: str = "#00FF00"
    # 背景图片（相对 data/视频 的路径，如「背景/直播间.png」）；background_mode = "image" 时生效
    background_image: str = ""
    # 2026-12 用户：「这个直播背景，纯色、图片、视频多种选择」——背景类型四选一。
    # 存 transparent / color / image / video；留空 = 老配置，由
    # video_sync.background_mode() 按「有背景图就图片，否则透明」推出来（老用户不用迁移）。
    background_mode: str = ""
    # 背景视频（相对 data 的路径，如「视频/背景/bg.mp4」）；background_mode = "video" 时生效，
    # 窗口里静音循环、铺满画面。纯色背景复用上面的 custom_background 存十六进制。
    background_video: str = ""
    rules: list[VideoRule] = Field(default_factory=list)
    # 循环播放：True 时同一条视频一直循环（-loop 0），False 时播一遍就退出（-autoexit）
    loop_video: bool = True
    # 话术念完就停视频：这条播报的音频放完立刻停播放器，避免画面比语音多留一段；
    # 关掉就保持「一直播到下一段视频触发或手动停止」。
    stop_with_speech: bool = True
    # 绿幕窗口的尺寸（像素）：「数字人 › 播放器 › 画面宽高」改这里。
    # 竖屏直播常用 720×1280，横屏 1280×720——窗口比例不对时，直播伴侣里抠完的
    # 人物会被拉伸 / 留一大条绿边，所以交给主播自己填。窗口位置仍记在外壳 prefs 里。
    window_width: int = 720
    window_height: int = 480
    # 2026-11-28 用户：背景后加一个「初始视频」——不接数字人时循环播放它，等队列里有内容才换掉，
    # 这样云端数字人不必一直挂着（省其费用）。存 data/视频 下的相对路径。
    idle_video: str = ""
    idle_loop: bool = True
    # 2026-12 用户：「参考直播伴侣的画布页，直播间要加上场景、素材、预览画面」——
    # 直播间画布的编排结果（场景表 + 素材图层 + 当前场景）全塞在这个 dict 里：
    # {"name":"场景一","ratio":"16:9","layers":[{id,type,name,src,text,x,y,w,h,opacity,z,fit,…}],
    #  "activeId":"sc…","scenes":[{id,name,ratio,layers:[…]}]}，x/y/w/h 一律是画布百分比（0~100）。
    # 必须是声明过的字段：model_config 是 extra="ignore"，没声明的键保存时会被悄悄丢掉
    # （前端 lib/scenes.js 正是靠这一点把多场景表塞进这里，不新开 video_sync.* 字段）。
    canvas_layout: dict = Field(default_factory=dict)
    # 人物周边模糊（2026-12 用户：「人物周边模糊一个复选，边缘虚化模糊，和背景自然融合」）：
    # 抠像后把 alpha 做羽化，毛边会和背景过渡得更自然；关着就是硬边。
    person_blur: bool = False
    # 视频画面在绿幕窗口里怎么放（2026-12 用户要求）：
    # contain=完整显示（比例不对就留边）/ cover=占满裁切（不变形，裁掉边缘）/ fill=拉伸填满（会变形）
    fit: str = "contain"
    # 关键词 / 礼物触发的视频素材是**覆盖层**（2026-12-04 用户定案「铺满 + 盖住 + 静音底层」；
    # 2026-12-25 用户追加：来了关键词 / 礼物视频就把直播间正在放的视频停掉，播完再恢复）：
    #   full    = 铺满整个窗口、按 cover 裁切（不变形）、压在当前场景的素材之上；播完揭掉，
    #             底下的画面一眼没停过（底层视频在插播期间暂停，播完接着放）；
    #   contain = 也铺满整个窗口（同样压在画布素材之上），但**完整显示**：源视频比例和窗口不一致
    #             时居中留边、不裁不拉伸。2026-12-05 用户：「关键词和礼品播放视频时候直播窗口
    #             自动变了宽高」——素材视频比例（1080×2232 这类）和 9:16 窗口对不上，cover 会把
    #             人裁掉；要「一点不裁」就选这一档（界面上「视频素材」下拉的「完整显示（留边）」）。
    #   avatar  = 老行为：落在数字人素材那个框里（窗口里拖「视频位置」的那 4 个手柄）。
    # 这是「视频素材层」摆在哪 / 怎么放，和上面 fit（视频元素自己的 contain/cover/fill）是两个东西。
    video_frame: str = "full"
    # 直播窗口的悬浮工具栏（2026-12 用户：「这个直播窗口是否可以有一个悬浮工具栏，控制这个直播
    # 窗口的，并且在直播间控制这个工具栏的隐藏显示呢？」）：
    #   开启 → 窗口里**鼠标贴到顶部一条**才浮现（切场景 / 静音 / 全屏 / 刷新 / 关闭），2.5 秒不动
    #          自己收回去，平时一个像素都不画——直播伴侣是「窗口捕获」抓这扇窗，画上去的东西会
    #          一起拍进直播间，所以默认不能常驻；
    #   关闭 → 窗口里连监听都不挂（主播发现工具栏被拍进画面时，直播中也能在这里当场关掉）。
    wall_toolbar: bool = True
    # 直播窗口「消息流」（2026-12 用户截图：在「直播窗口工具栏」右边圈出一个空位，写「启动消息流 /
    # 如果启动在直播窗口显示实时流和回复内容」）：
    #   开启 → 绿幕窗口左下角浮出一块半透明面板，把直播平台收到的实时消息和 AI / 关键词回复
    #          一条条贴出来（消息走 /ws 的 event，回复走同一条连接上的 reply）；
    #   关闭 → 窗口里清空并隐藏这块面板（默认关：上播画面干不干净由主播自己决定）。
    # 和 wall_toolbar 一样**直播中也能改**：发现消息面板被窗口捕获拍进画面、挡住画布时当场关掉。
    message_stream: bool = False

    @field_validator("rules", mode="before")
    @classmethod
    def _rules(cls, value: Any) -> Any:
        return value or []

    # 画面显示方式：大小写/脏值都收敛回三档之一（老配置读进来不能把窗口搞坏）
    @field_validator("fit", mode="before")
    @classmethod
    def _fit(cls, value: Any) -> str:
        text = str(value or "").strip().lower()
        return text if text in ("contain", "cover", "fill") else "contain"

    # 视频素材层只有三档：full（铺满裁切，2026-12-04 起默认）/ contain（铺满但完整显示、留边）/
    # avatar（老行为，塞进数字人框）。脏值一律回 full——写错一个字不该让礼物视频缩成一块小窗。
    @field_validator("video_frame", mode="before")
    @classmethod
    def _video_frame(cls, value: Any) -> str:
        text = str(value or "").strip().lower()
        return text if text in ("full", "contain", "avatar") else "full"

