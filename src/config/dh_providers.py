# -*- coding: UTF-8 -*-
'''数字人服务商注册表（「怎么连」的元数据与默认值；从 settings.py 拆出；2026-12）。

加一家新引擎只改这里；settings.py 原样重导出，旧导入路径不变。'''
from __future__ import annotations

from typing import Any

from pydantic import BaseModel

# ── 数字人服务商（2026-12：从「一个 LiveTalking」扩成「多家可切换」） ──
# 这里只放「怎么连」的元数据（左栏列表每一项就是一家）；行为开关（预合成 / 缓存 / 窗口尺寸）
# 是所有服务商共用的，留在 DigitalHumanConfig 上，界面上放在「公共设置」那两块里。
#
# transport 是后端拿什么协议跟它对：
#   live     = LiveTalking 的 WebRTC offer + /humanaudio（实时投音频）
#   vidu     = 云端 WS 推 PCM
#   duix     = Duix.Avatar 的 /easy/submit + /easy/query（本机 docker，离线出片）
#   gradio   = 引擎自己的 Gradio 页面（/gradio_api/call/<fn>，离线出片）
#   bridge   = 兼容的统一渲染外壳 HTTP 服务（离线出片，POST /v1/jobs）
#
# caps 决定界面显示与后端链路：preset=能预合成 mp4 缓存，record=能按会话录制，
# render=要调本地渲染服务按需出片（离线，几十秒到几分钟），live=能实时投音频。
#
# stream 是画面通道（传输类型）的**出厂默认**，和 transport 是两件事：
#   webrtc —— 一个页面一条 PeerConnection（LiveTalking 的默认启动方式）；
#   mjpeg  —— 引擎自己渲染一条会话、编码成 JPEG，客户端 /stream.mjpg 分发给所有页面
#             （引擎要带 --output mjpeg 启动）。
# 同一个引擎两种启动方式都能接，所以界面「传输类型」下拉框会把选择落到
# services.<key>.stream（见 DigitalHumanServiceConfig.stream）：填了以它为准，留空跟随这里。
DH_STREAM_MODES: tuple[str, ...] = ("mjpeg", "webrtc")
DIGITAL_HUMAN_PROVIDERS: dict[str, dict[str, Any]] = {
    # ── 直播数字人：接入改造版 LiveTalking（与 live_talking 同一引擎、不同取流方式）；
    #    字典的插入顺序就是界面左栏顺序，所以这条必须排在 live_talking 前面。
    # 同一个引擎、两套取画面的方式：
    #   transport=live  —— 和 live_talking 一样（/humanaudio 投音频、形象生成 API 也能用）
    #   stream=mjpeg    —— 画面不走 WebRTC：引擎用 --output mjpeg 启动，客户端调它的
    #                      /stream/open 拿一条会话、/stream.mjpg 拉 JPEG、/stream.pcm 拉音频。
    # 这样引擎只渲染一次、多个页面（预览 / 取景框 / 上播窗口）共享同一份字节流，
    # 没有会话竞争、也没有浏览器自动播放限制。
    "livestream_avatar": {
        "label": "直播数字人",
        "initial": "直",
        "color": "#0a7d6b",
        "kind": "local",
        "kindLabel": "本地",
        "transport": "live",
        "stream": "mjpeg",
        "fields": ("server_url", "avatar_id"),
        # 默认 8011：和老的 live_talking（8010）分开跑，两套引擎可以同时开着对比
        "defaults": {"server_url": "http://127.0.0.1:8011", "avatar_id": "musetalk_avatar1"},
        "caps": {"preset": True, "record": False, "render": False, "live": True},
        "avatar_api": True,
        "hint": "改造版 LiveTalking（本项目仓库版，启动带 --output mjpeg）。画面不再走 WebRTC："
                "引擎只渲染一次、编码成 JPEG，客户端用 /stream.mjpg 分发给所有页面，"
                "音频走 /stream.pcm（16k/16bit 单声道）。多开预览/取景框/上播窗口不会再互杀；"
                "默认 8011，和原版 live_talking（8010）可以同时跑。avatar_id 仍要和服务端 --avatar_id 匹配。",
    },
    "live_talking": {
        "label": "LiveTalking",
        "initial": "L",
        "color": "#e0483c",
        # local = 跑在本机 / 局域网；cloud = 云服务（要多填密钥），界面左栏靠它出「本地 / 云端」徽标
        "kind": "local",
        "kindLabel": "本地",
        "transport": "live",
        "fields": ("server_url", "avatar_id"),
        "defaults": {"server_url": "http://127.0.0.1:8010", "avatar_id": "wav2lip256_avatar1"},
        # 2026-12：LiveTalking 去掉了服务端 /record；预合成改由客户端本地录制完成。
        "caps": {"preset": True, "record": False, "render": False, "live": True},
        # 2026-12 用户：「LiveTalking 中增加数字人克隆功能」——带 Avatar 生成 API 的版本
        # （2026-05 之后）可以把一段正脸底片视频克隆成新形象，界面据此亮「数字人克隆」入口。
        "avatar_api": True,
        "hint": "本机跑的 LiveTalking（自带 GPU 模型，默认 8010 端口）。画面由绿幕窗口用 WebRTC 拉回来；"
                "avatar_id 必须和启动模型匹配（wav2lip ↔ wav2lip256_avatar1，musetalk ↔ musetalk_avatar1）；"
                "固定话术由客户端本地录制预合成成 mp4（绿幕窗口 MediaRecorder + ffmpeg），直播时直接放片、不占 GPU。",
        # 画面通道：webrtc = 一个页面一条 PeerConnection（老路径，保持原样，不改）
        "stream": "webrtc",
    },
    # ── 2026-11-29 用户给的「开源直播数字人」清单（SoulX-LiveAct / Hallo-Live /
    # JoyStreamer-Flash / AURA / Omni-LiveAvatar）──
    # 这几家都是 AR/流式扩散的实时模型，但各自只有推理脚本、没有统一流式服务接口。
    # 客户端按 LiveTalking 协议接：先在它们外面包一层 WebRTC + /humanaudio（或等人家的
    # server 落地），再把地址填进来；caps.live=True 让它们在「只看直播」里出现。
    "soulx_liveact": {
        "label": "SoulX-LiveAct", "initial": "S", "color": "#7c3aed",
        "kind": "local", "kindLabel": "本地", "transport": "live",
        "fields": ("server_url", "avatar_id"),
        "defaults": {"server_url": "http://127.0.0.1:8021", "avatar_id": ""},
        "caps": {"preset": True, "record": True, "render": False, "live": True},
        "hint": "Soul AI Lab 的实时长时数字人（AR-Diffusion + ConvKV Memory，双卡 H100/H200）。"
                "需要自建实时服务：按 LiveTalking 协议包一层 WebRTC + /humanaudio，默认留 8021。",
    },
    "hallo_live": {
        "label": "Hallo-Live", "initial": "H", "color": "#a855f7",
        "kind": "local", "kindLabel": "本地", "transport": "live",
        "fields": ("server_url", "avatar_id"),
        "defaults": {"server_url": "http://127.0.0.1:8022", "avatar_id": ""},
        "caps": {"preset": True, "record": True, "render": False, "live": True},
        "hint": "复旦 Hallo 系列的实时流版本（异步双流扩散 + HP-DMD，2×H200 ≈20fps）。"
                "同样需要按 LiveTalking 协议自建实时服务，默认留 8022。",
    },
    "joystreamer_flash": {
        "label": "JoyStreamer-Flash", "initial": "J", "color": "#f59e0b",
        "kind": "local", "kindLabel": "本地", "transport": "live",
        "fields": ("server_url", "avatar_id"),
        "defaults": {"server_url": "http://127.0.0.1:8023", "avatar_id": ""},
        "caps": {"preset": True, "record": True, "render": False, "live": True},
        "hint": "JoyAvatar 的 1.3B 轻量流式模型（4 步去噪，单卡可跑）。"
                "需要按 LiveTalking 协议自建实时服务，默认留 8023；画质/手部偏弱，适合原型验证。",
    },
    "aura": {
        "label": "AURA（Kyutai）", "initial": "A", "color": "#0ea5e9",
        "kind": "local", "kindLabel": "本地", "transport": "live",
        "fields": ("server_url", "avatar_id"),
        "defaults": {"server_url": "http://127.0.0.1:8024", "avatar_id": ""},
        "caps": {"preset": True, "record": True, "render": False, "live": True},
        "hint": "Kyutai AURA：滚动 KV 因果流式扩散，不依赖未来音频、可打断。"
                "以头像半身为主，适合对话数字人；需按 LiveTalking 协议自建实时服务，默认 8024。",
    },
    "omni_liveavatar": {
        "label": "Omni-LiveAvatar", "initial": "O", "color": "#14b8a6",
        "kind": "local", "kindLabel": "本地", "transport": "live",
        "fields": ("server_url", "avatar_id"),
        "defaults": {"server_url": "http://127.0.0.1:8025", "avatar_id": ""},
        "caps": {"preset": True, "record": True, "render": False, "live": True},
        "hint": "Omni-LiveAvatar（LTX2 蒸馏的因果流模型，分钟级稳定、支持提示词滚动切换）。"
                "工程还在早期，需按 LiveTalking 协议自建实时服务，默认 8025。",
    },
    # ── 下面这些是本机「离线渲染」型引擎：给一段音频（+参考形象）出一段口播 mp4。
    # 都不支持实时投音频，定位是「预生成缓存 / 直播时播缓存片」，见 caps.render。
    "duix_avatar": {
        "label": "Duix.Avatar",
        "initial": "D",
        "color": "#f59e0b",
        "kind": "local",
        "kindLabel": "本地",
        "transport": "duix",
        "fields": ("server_url", "data_dir", "ref_video"),
        "defaults": {"server_url": "http://127.0.0.1:8383",
                     "data_dir": r"D:\duix_avatar_data\face2face",
                     "ref_video": ""},
        "caps": {"preset": True, "record": False, "render": True, "live": False},
        "hint": "Duix.Avatar（本机 docker，compose 在 Duix-Avatar-main/deploy）。只起 gen-video 也够（lite）："
                "8383 端口的 /easy/submit + /easy/query。"
                "数据目录是 compose 挂载的 face2face 目录（默认 D:\\duix_avatar_data\\face2face），"
                "模特视频要放进它的 temp 子目录、并在这里填文件名。",
    },
    "latentsync": {
        "label": "LatentSync",
        "initial": "S",
        "color": "#8b5cf6",
        "kind": "local",
        "kindLabel": "本地",
        "transport": "gradio",
        "fields": ("server_url", "ref_video"),
        "defaults": {"server_url": "http://127.0.0.1:7860", "ref_video": ""},
        "caps": {"preset": True, "record": False, "render": True, "live": False},
        "hint": "LatentSync（口型同步，跑在 LatentSync-main 自己的环境里）：给它一段「口播底片」视频 + 我们的音频，"
                "它只改嘴型、保留原画面。启动：python gradio_app.py（默认 7860，记得把 share 关掉）。"
                "底片要能检出人脸，会被强制重采样到 25fps。",
    },
    "sonic": {
        "label": "Sonic",
        "initial": "S",
        "color": "#0ea5e9",
        "kind": "local",
        "kindLabel": "本地",
        "transport": "gradio",
        "fields": ("server_url", "ref_image"),
        "defaults": {"server_url": "http://127.0.0.1:7861", "ref_image": ""},
        "caps": {"preset": True, "record": False, "render": True, "live": False},
        "hint": "Sonic（音频驱动单张人像）：给一张正脸图 + 我们的音频，出一段口播视频。"
                "启动：python gradio_app.py --server_port 7861（和别的 Gradio 引擎错开端口）。",
    },
    "echomimic_v2": {
        "label": "EchoMimic V2",
        "initial": "E",
        "color": "#14b8a6",
        "kind": "local",
        "kindLabel": "本地",
        "transport": "gradio",
        "fields": ("server_url", "ref_image", "ref_video"),
        "defaults": {"server_url": "http://127.0.0.1:7862", "ref_image": "", "ref_video": ""},
        "caps": {"preset": True, "record": False, "render": True, "live": False},
        "hint": "EchoMimic V2（半身动画）：参考图或参考视频 + 音频出片。启动：python app.py（或 app_acc.py，加速版）。"
                "参考图/视频填本地绝对路径；两样都填时优先用视频。",
    },
    "hallo3": {
        "label": "Hallo3",
        "initial": "H",
        "color": "#a855f7",
        "kind": "local",
        "kindLabel": "本地",
        "transport": "bridge",
        "fields": ("server_url", "ref_image", "prompt"),
        "defaults": {"server_url": "http://127.0.0.1:8188", "ref_image": "",
                     "prompt": "a person speaking to the camera"},
        "caps": {"preset": True, "record": False, "render": True, "live": False},
        "hint": "Hallo3 只有命令行 / Gradio，没有 HTTP 服务：需要自备兼容的渲染外壳（模型常驻）"
                "启动后填它的地址，默认 8188。"
                "官方只吃英文音频、参考图要 1:1 或 3:2、显存 ≥48GB，基本只能跑在 Linux 服务器上。",
    },
    "aniportrait": {
        "label": "AniPortrait",
        "initial": "A",
        "color": "#ec4899",
        "kind": "local",
        "kindLabel": "本地",
        "transport": "bridge",
        "fields": ("server_url", "ref_image"),
        "defaults": {"server_url": "http://127.0.0.1:8189", "ref_image": ""},
        "caps": {"preset": True, "record": False, "render": True, "live": False},
        "hint": "AniPortrait 同样只有命令行 / Gradio：需要自备兼容的渲染外壳，起服务后填地址，默认 8189。"
                "参考图裁成方形大头照最稳；10~12GB 显存就能跑，Windows 可行（要自备 ffmpeg）。",
    },
    "vidu": {
        "label": "Vidu",
        "initial": "V",
        "color": "#3b82f6",
        "kind": "cloud",
        "kindLabel": "云端",
        "transport": "vidu",
        # avatar_name：给这个形象起个名（「设置」弹窗里填 / 选形象时跟着变），试一句默认用它
        "fields": ("server_url", "avatar_id", "avatar_name", "api_key", "model"),
        "defaults": {"server_url": "https://api.vidu.cn", "avatar_id": "", "avatar_name": "", "api_key": "",
                     "model": "vidu-s2"},
        "caps": {"preset": False, "record": False, "render": False, "live": True},
        "hint": "云端 Vidu（S2 组件版）：本机只推 24kHz PCM 音频，画面由 Vidu 渲染后经阿里云 RTC 推到绿幕窗口。"
                "音色不在 Vidu 里选：用「系统设置 › 音色 / 克隆管理」里的 TTS 音色，Vidu 只按这段音频对口型，本身不合成声音；"
                "先在 Vidu 建好形象资产，把 avatar_id 和 API Key 填进来；云端不做本地预合成。",
    },
}

# 各服务商的「说明」弹窗文案（数字人管理 › 标题栏「说明」按钮）：
# what=功能定位，require=最低配置 / 前置条件，pros=优势，cons=劣势。
# 这些是给主播看的「要不要用、能不能跑」，别写成安装教程——启动细节放在 providers 的 hint 里。
DIGITAL_HUMAN_PROVIDERS_ABOUT: dict[str, dict[str, str]] = {
    "livestream_avatar": {
        "what": "改造版 LiveTalking：引擎只渲染一次，画面编码成 JPEG 由客户端分发给所有页面"
                "（数字人管理预览、画布取景框、上播绿幕窗口共用同一份），音频走一条 PCM 流。",
        "require": "跑本项目仓库里的 LiveTalking（启动带 --output mjpeg），默认 8011；"
                   "avatar_id 要和服务端 --avatar_id 一致；和老版 live_talking 可以同时开。",
        "pros": "多开窗口不再互相抢会话：画面只有一条字节流，谁看都不影响别人；"
                "没有 WebRTC 握手和浏览器自动播放限制，窗口一打开就出人；长开比 WebRTC 稳。",
        "cons": "MJPEG 比 H.264 费带宽（本机/局域网无所谓，公网要留意）；"
                "帧率取决于引擎推理速度（约 21~25fps）；画面靠 JPEG 逐帧编码，发丝边缘比 H.264 略糙。",
    },
    "live_talking": {
        "what": "本机实时数字人。播报音频通过 WebRTC 会话实时投给它对口型，绿幕窗口把画面拉回来；"
                "支持录制会话，所以能把固定话术预合成成 mp4。",
        "require": "Windows / Linux + 英伟达显卡（跑它自带的 musetalk / wav2lip 模型）；"
                   "Python 环境和模型要自己装（本项目不代管、也不替它启动）；默认监听 8010；"
                   "界面里的形象 id 要和服务端 --avatar_id 一致。",
        "pros": "唯一支持「边说边出画面」的实时引擎，延迟低、能直播互动；还支持预合成缓存和按会话录制；"
                "2026-05 之后带 Avatar 生成 API 的版本还能在界面上传一段底片视频直接克隆新形象。",
        "cons": "要自己装环境/模型，开播时一直占显卡；直播画面依赖它的窗口常驻，服务挂了画面就停。",
    },
    "duix_avatar": {
        "what": "本机 Docker 跑的开源数字人：把文本/音频提交过去，离线渲染出一段口播 mp4。",
        "require": "Docker（只起 gen-video 的 lite 模式也够）+ 英伟达容器运行时；默认 8383；"
                   "数据目录是 compose 挂载的 face2face，模特视频要放进它的 temp 子目录并在这里填文件名。",
        "pros": "出片稳定、质量不错，适合开播前批量预生成缓存片。",
        "cons": "单句几十秒起步，不能实时；要会 Docker，镜像和模型都比较占盘。",
    },
    "latentsync": {
        "what": "口型同步：给一段「口播底片」视频 + 我们的音频，只改嘴型、保留原视频画面。",
        "require": "它自己的 Python 环境 + 显卡（LatentSync 仓库）；Gradio 默认 7860（记得关 share）；"
                   "底片必须能检出人脸，会被强制重采样到 25fps。",
        "pros": "用的是真人画面，口型自然、不像「数字人」；适合主播本人出镜但不想每条都重录。",
        "cons": "离线渲染偏慢；底片换衣服/换背景就得重拍；对光线和正脸角度挑剔。",
    },
    "sonic": {
        "what": "音频驱动单张人像：给一张正脸图 + 音频，生成一段口播视频。",
        "require": "显卡 + 它自己的 Gradio 环境；默认 7861；一张清晰正脸图即可。",
        "pros": "准备成本最低（一张照片就能动），出片风格干净。",
        "cons": "只有头部和小幅上半身动作；离线渲染，不能实时。",
    },
    "echomimic_v2": {
        "what": "半身数字人动画：参考图或参考视频 + 音频，生成带半身动作的口播视频。",
        "require": "显卡（显存要求较高）+ 它自己的 Gradio 环境；默认 7862；"
                   "参考图/视频要填本机绝对路径，两样都填时优先用视频。",
        "pros": "半身动作和手势比只有头的方案自然，表现力强。",
        "cons": "显存和时间成本都高；离线渲染，直播前要提前把缓存跑出来。",
    },
    "hallo3": {
        "what": "高质量人像动画：用兼容的渲染外壳包一层 HTTP，再按音频出片。",
        "require": "显存 ≥ 48GB、基本只能跑在 Linux 服务器上；官方只吃英文音频；参考图要 1:1 或 3:2；默认 8188。",
        "pros": "画面质量高、动作自然，是目前效果最好的一档。",
        "cons": "门槛最高：显存、系统、语言都受限，普通主播的机器基本跑不动。",
    },
    "aniportrait": {
        "what": "人像动画：命令行 / Gradio 引擎，用兼容的渲染外壳起服务后按音频出片。",
        "require": "10~12GB 显存即可，Windows 也能跑；要自备 ffmpeg；参考图裁成方形大头照最稳；默认 8189。",
        "pros": "在「离线数字人」里门槛相对低，Windows 单卡就能跑。",
        "cons": "只适合大头照，动作简单；同样是离线渲染，不能实时互动。",
    },
    "vidu": {
        "what": "云端数字人：把音频/文本提交给 Vidu 的 API，由云端生成视频（或用它的实时通道）。",
        "require": "能上网 + Vidu 的 API Key（填在服务端字段里）+ 可用的模型/形象 id；按平台计费。",
        "pros": "完全不吃本机显卡，免部署，换机器也能用。",
        "cons": "按次付费、依赖网络；形象受平台限制，自己的素材能不能用得看平台规则。",
    },
}

DEFAULT_DIGITAL_HUMAN_PROVIDER = "live_talking"


def _default_dh_services() -> dict[str, dict[str, Any]]:
    """出厂数字人服务商：每家一份「怎么连」的默认值（界面左栏就按这个顺序列）。"""
    out: dict[str, dict[str, Any]] = {}
    for key, meta in DIGITAL_HUMAN_PROVIDERS.items():
        item: dict[str, Any] = {
            name: "" for name in
            ("server_url", "avatar_id", "api_key", "model", "ref_image", "ref_video",
             "data_dir", "prompt")
        }
        item.update(meta.get("defaults") or {})
        # 2026-12 用户：「首次进入数字人设置，应该所有的服务上都是未启用状态的」。
        # 出厂一律关着——以前把 live_talking 默认打开，界面上来就顶着「当前使用」+ 开关 ON，
        # 主播以为已经在用、播报却没声音。老配置里存过 enabled=true 的照旧保留
        # （_migrate_providers 里 stored 覆盖 defaults，只有没存过这个键的才吃出厂值）。
        item["enabled"] = False
        out[key] = item
    return out


class DigitalHumanCustomProvider(BaseModel):
    """用户自己加的数字人服务商（2026-12 用户要求）：远端 / 本地各一条，按 LiveTalking 协议接。"""
    key: str = ""
    name: str = ""
    kind: str = "local"          # local / remote
    server_url: str = ""
    avatar_id: str = ""


def dh_provider_meta(conf: Any, key: Any) -> dict[str, Any]:
    """服务商元数据：出厂表 + 用户自定义；自定义按 LiveTalking 实时协议。"""
    name = str(key or "").strip()
    if name in DIGITAL_HUMAN_PROVIDERS:
        return DIGITAL_HUMAN_PROVIDERS[name]
    for item in getattr(conf, "custom_providers", None) or []:
        item_key = item.get("key") if isinstance(item, dict) else getattr(item, "key", "")
        if str(item_key or "").strip() != name:
            continue
        item_name = item.get("name") if isinstance(item, dict) else getattr(item, "name", "")
        item_kind = item.get("kind") if isinstance(item, dict) else getattr(item, "kind", "")
        item_url = item.get("server_url") if isinstance(item, dict) else getattr(item, "server_url", "")
        item_avatar = item.get("avatar_id") if isinstance(item, dict) else getattr(item, "avatar_id", "")
        label = str(item_name or "").strip() or name
        kind = str(item_kind or "local").strip()
        return {
            "label": label,
            "initial": (label[:1] or "D").upper(),
            "color": "#0ea5e9",
            "kind": "cloud" if kind == "remote" else "local",
            "kindLabel": "远端" if kind == "remote" else "本地",
            "transport": "live",
            "fields": ("server_url", "avatar_id"),
            "defaults": {"server_url": str(item_url or ""),
                         "avatar_id": str(item_avatar or "musetalk_avatar1")},
            "caps": {"preset": False, "record": False, "render": False, "live": True},
            # 自定义服务商同样按 LiveTalking 协议接：有形象生成 API 的版本也能克隆。
            "avatar_api": True,
            "hint": "自定义数字人服务：按 LiveTalking 协议连，填它的地址和形象 id。",
        }
    return {}
