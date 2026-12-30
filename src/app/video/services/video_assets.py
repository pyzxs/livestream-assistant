# -*- coding: UTF-8 -*-
"""视频素材的纯文件/值工具（从 video_sync.py 拆出）。

只做路径校验、上传/删除、背景与图片枚举、以及配置值归一化，不持有运行状态；
video_sync.py 继续重导出这里的全部名字，旧导入路径保持不变。
"""
from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

from loguru import logger

from src.config import VIDEO_CACHE_DIR, VIDEO_DIR

VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".flv"}
# 背景图格式（上传到 data/视频/背景，和视频分开校验）
BACKGROUND_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
MAX_BACKGROUND_BYTES = 20 * 1024 * 1024

# 非循环视频的兜底收尾（见 play() 里的 _watch_once）：窗口里 <video> 放完会触发 ended →
# POST /api/video/stop，但窗口没开 / 被藏起来 / 那一拍没收到时，状态会一直挂在「正在放」，
# 下次点「显示窗口」又把它放出来（2026-12 用户：「显示窗口，直接变成跳舞的视频了，
# 不是场景上设置的任何素材」）。窗口在时按长视频给，窗口不在就快点收。
ONCE_WAIT_TIMEOUT = 180.0
ONCE_NO_WALL_TIMEOUT = 15.0

# 绿幕窗口的三档预设底色；「自定义」走 custom_background 里的十六进制
BACKGROUND_PRESETS = {"绿色": "#00FF00", "红色": "#FF0000", "蓝色": "#0000FF"}
# 2026-12 用户：「这个直播背景，纯色、图片、视频多种选择」——背景类型四选一。
# 配置里的 background_mode 存下面这四个字符串；空 = 老配置，按老字段推导。
BACKGROUND_MODES = ("transparent", "color", "image", "video")
BACKGROUND_MODE_LABEL = {"transparent": "透明", "color": "纯色", "image": "图片", "video": "视频"}
HEX_COLOR = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")

# 「画面比率」的四档口径（和 gui/src/lib/canvas.js 的 RATIOS 一致）：
# 尺寸 → 画布比例只能落在这些 key 上，canvas_layout.ratio 是界面画布 / 预览认的那个键。
CANVAS_RATIOS = (("16:9", 16.0 / 9.0), ("9:16", 9.0 / 16.0), ("4:3", 4.0 / 3.0), ("1:1", 1.0))


def ratio_key_for(width: Any, height: Any) -> str:
    """按像素宽高比挑最近的一档画布比例（主界面 ratioKeyFor 用的也是这四档）。"""
    try:
        w = float(width)
        h = float(height)
    except (TypeError, ValueError):
        return "16:9"
    if w <= 0 or h <= 0:
        return "16:9"
    want = w / h
    best, best_diff = "16:9", None
    for key, ratio in CANVAS_RATIOS:
        diff = abs(ratio - want)
        if best_diff is None or diff < best_diff:
            best, best_diff = key, diff
    return best

# 绿幕窗口取流用的接口（和 views.py 里的路由一致，改一处要改两处）
WALL_MEDIA_PATH = "/api/video/wall/media"
WALL_BACKGROUND_PATH = "/api/video/wall/background"

# 「场景」动作的引用前缀（2026-12 用户：「在关键词回复或礼物动作中除了文本，音频、视频外增加上场景类型」）：
# 场景不是素材，库里没有对应文件，所以复用「一个自由字符串」的老约定 —— 存 'scene:<场景id>'。
# 这个前缀在 task_engine（关键词 / 礼物动作）和前端（BcKeywords / BcGiftRules 的摘要）都各有一份，
# 改这里要一起改（后端执行 / 前端展示是两套代码，只有字符串约定相同）。
SCENE_PREFIX = "scene:"

# 2026-12-03 用户（截图圈住「黑场 / 静音 / 场景转场」）：「上面圈起来的去掉，后端功能也去掉」——
# 直播窗口的命令通道（原来的 _WALL_COMMANDS：暂停 / 重播 / 刷新窗口，后来的黑场 / 静音）整条下线，
# 现在窗口只认 wall_state 里的播放 / 画布 / 背景字段，没有任何命令入口。


def background_color(background: str = "", custom: str = "") -> str:
    """算出窗口底色：新默认透明；图片走背景图；旧绿幕预设仅作兼容保留。

    2026-11 用户要求去掉绿/红/蓝/自定义下拉，没图就是透明；这里认不出来也回透明，
    不再偷偷刷成绿幕（那会让数字人/视频周围多出一块绿色）。
    """
    name = str(background or "").strip()
    if name in ("", "透明", "图片", "图片…"):
        return "transparent"
    if name in BACKGROUND_PRESETS:
        return BACKGROUND_PRESETS[name]
    value = str(custom or "").strip()
    return value.upper() if HEX_COLOR.match(value) else "transparent"


def background_mode(mode: str = "", image: str = "", video: str = "") -> str:
    """算出窗口背景类型（transparent / color / image / video）。

    老配置里只存过 background='透明'/'图片' + background_image，没存过 background_mode，
    所以空值必须能从老字段推出来，并且保持升级前的观感：上传过背景图就是图片，
    没图就是透明——老用户什么都不用点，升级后窗口也不会忽然变成别的颜色。
    """
    value = str(mode or "").strip().lower()
    if value in BACKGROUND_MODES:
        return value
    if str(image or "").strip():
        return "image"
    return "transparent"


# 幻灯片转场白名单：与 gui/src/lib/canvas.js 的 SLIDE_TRANS 一一对应
# （TRANS_PRESETS 的 18 条 + 老配置用过的 slide / zoom / none；改表时三处一起改）
SLIDE_TRANS_KEYS = (
    "none", "fade", "zoomin", "zoomout", "left", "right", "up", "down", "corner",
    "spin", "spinin", "flipx", "flipy", "bounce", "drop", "swing", "blur", "gray",
    "flash", "slide", "zoom",
)


def _safe_int(value: Any, default: int = 0) -> int:
    """配置里的整数：手改可能写成 "2.5" / "abc" / 空串，转不动就用默认值（别让整份状态 500）。"""
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _slide_int(value: Any, default: int) -> int:
    """幻灯片表格里的数字：手改配置可能写成 "2.5" / 空串，转不动就用默认值。"""
    return _safe_int(value, default)


def _capture_rect(raw: Any) -> dict[str, float] | None:
    """实时区域捕捉的选区（0~1 相对坐标，2026-12 用户：「不是截图，是截住这块屏幕」）。

    和前端 canvas.js 的 normalizeCaptureFields 同一份口径：四个数都夹进 0~1、
    宽高至少 0.5%；写坏了返回 None，窗口就按「整块屏」开流（不至于整层黑掉）。
    """
    if not isinstance(raw, dict):
        return None

    def num(key: str, lo: float, hi: float) -> float:
        try:
            value = float(raw.get(key))
        except (TypeError, ValueError):
            return 0.0
        if value != value:  # NaN
            return 0.0
        return max(lo, min(hi, value))

    x = num("x", 0.0, 1.0)
    y = num("y", 0.0, 1.0)
    w = num("w", 0.0, max(0.0, 1.0 - x))
    h = num("h", 0.0, max(0.0, 1.0 - y))
    # 宽高必须是正的；0 / 缺字段 = 没选区，退回「整块屏」，别留一条 0.5% 的细缝
    if w <= 0 or h <= 0:
        return None
    return {"x": round(x, 5), "y": round(y, 5), "w": round(max(0.005, w), 5), "h": round(max(0.005, h), 5)}


def _video_frame_mode(value: Any) -> str:
    """视频素材层的摆法：full（铺满裁切）/ contain（铺满但完整显示、留边）/ avatar（数字人框）。

    脏值一律回 full：配置里写错一个词不该让礼物视频缩成一块小窗。前端 wall.js 认这三档。
    """
    text = str(value or "").strip().lower()
    return text if text in ("full", "contain", "avatar") else "full"


def normalize_rotation(value: Any) -> int:
    """画布的旋转角度只留 0 / 90 / 180 / 270（和前端 lib/canvas.js 的 normalizeRotation 同口径）。"""
    try:
        num = float(value or 0)
    except (TypeError, ValueError):
        return 0
    return int(round(num / 90.0) * 90) % 360


def video_rel_in_video_dir(rel: str) -> str:
    """配置里存「视频/背景/bg.mp4」（相对 data），取流接口要的是「背景/bg.mp4」。"""
    raw = str(rel or "").replace("\\", "/").strip()
    return raw.split("视频/")[-1] if "视频/" in raw else raw


def list_videos(folder: str, recursive: bool = True) -> list[Path]:
    """文件夹下的视频；默认递归，允许「礼物/小星星/xxx.mp4」这种按值分子目录的排法。"""
    if not folder:
        return []
    base = Path(folder)
    if not base.is_absolute():
        base = VIDEO_DIR / base
    if not base.exists():
        return []
    walker = base.rglob("*") if recursive else base.iterdir()
    return sorted(p for p in walker if p.suffix.lower() in VIDEO_EXTS and p.is_file())


def list_folders() -> list[str]:
    """视频目录下一级文件夹名，给界面做下拉。"""
    VIDEO_DIR.mkdir(parents=True, exist_ok=True)
    return sorted(p.name for p in VIDEO_DIR.iterdir() if p.is_dir())


def create_folder(name: str) -> str:
    """在 data/视频 下新建一个文件夹（界面「新建视频文件夹」用），返回文件夹名。

    只允许一级目录名：带路径分隔符/上跳的名字一律拒绝，避免把视频写到数据目录外面。
    """
    raw = str(name or "").strip().strip(".")
    bad = any(ch in raw for ch in '\\/:*?"<>|') or "." in raw
    if not raw or bad or len(raw) > 40:
        raise ValueError("文件夹名不合法（不能为空、不能带 \\ / : * ? \" < > | 和点号）")
    target = VIDEO_DIR / raw
    target.mkdir(parents=True, exist_ok=True)
    return raw


# 「按弹幕里的人和礼物挑片」的两个特殊变量名：值是弹幕事件带的，不是话术里的占位符
NAMED_VARIABLES = ("用户名", "礼物名")


def named_value(variable: str, context: dict[str, Any]) -> str:
    """规则变量名是 用户名 / 礼物名 时取出弹幕事件里的值；其余变量没有「值」可匹配。"""
    name = str(variable or "").strip()
    if name not in NAMED_VARIABLES:
        return ""
    return str(context.get(name, "") or "").strip()


def mentions(variable: str, body: str) -> bool:
    """弹幕正文里点了变量名（「视频」「给我放视频」都算，写 {视频} 也认）。

    两条不参与：单字变量（观众随口一个「1」「好」就把画面切走太野了）、
    用户名 / 礼物名（它们只按弹幕事件带的值挑片，正文里出现这两个词不算点名）。
    """
    name = str(variable or "").strip()
    if len(name) < 2 or name in NAMED_VARIABLES:
        return False
    return name in body or ("{" + name + "}") in body


# 单个视频上限：够放一段几十分钟的直播素材，又不至于让人误传一整个文件夹把磁盘塞满
MAX_VIDEO_BYTES = 512 * 1024 * 1024


def folder_dir(folder: str, create: bool = False) -> Path:
    """把「礼物」「礼物/小星星」这类相对目录锁进 data/视频，返回绝对路径。

    界面传来的文件夹名一律当相对路径处理，带 .. 或绝对路径的直接拒绝，
    免得上传 / 删除把文件写到数据目录外面去。
    """
    raw = str(folder or "").replace("\\", "/").strip().strip("/")
    if not raw:
        raise ValueError("请先选择视频文件夹")
    parts = raw.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError("文件夹路径不合法：%s" % raw)
    root = VIDEO_DIR.resolve()
    target = (root / raw).resolve()
    if target != root and root not in target.parents:
        raise ValueError("文件夹路径不合法：%s" % raw)
    if create:
        target.mkdir(parents=True, exist_ok=True)
    return target


def list_video_files(folder: str) -> list[dict[str, Any]]:
    """界面列表用：相对文件名 + 体积 + 修改时间（递归，和 list_videos 口径一致）。"""
    base = folder_dir(folder)
    if not base.is_dir():
        return []
    items: list[dict[str, Any]] = []
    for path in sorted(base.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in VIDEO_EXTS:
            continue
        stat = path.stat()
        items.append({
            "name": path.relative_to(base).as_posix(),
            "size": stat.st_size,
            "updated": time.strftime("%Y-%m-%d %H:%M", time.localtime(stat.st_mtime)),
        })
    return items


def resolve_video(folder: str, name: str) -> Path:
    """把「文件夹 + 相对文件名」解析成真实路径，越界/不存在/不是视频都抛 ValueError。"""
    base = folder_dir(folder)
    rel = str(name or "").replace("\\", "/").strip().strip("/")
    if not rel:
        raise ValueError("文件名不能为空")
    target = (base / rel).resolve()
    if target == base or base not in target.parents:
        raise ValueError("非法的文件路径：%s" % rel)
    if target.suffix.lower() not in VIDEO_EXTS:
        raise ValueError("不是视频文件：%s" % rel)
    if not target.is_file():
        raise ValueError("视频不存在：%s" % rel)
    return target


def save_video(folder: str, name: str, data: bytes) -> dict[str, Any]:
    """上传视频（界面「上传视频」）：原始字节直传，同名直接覆盖。"""
    base = folder_dir(folder, create=True)
    safe = Path(str(name or "").replace("\\", "/")).name
    if not safe:
        raise ValueError("文件名不能为空")
    suffix = Path(safe).suffix.lower()
    if suffix not in VIDEO_EXTS:
        raise ValueError("不支持的视频格式：{}（支持 {}）".format(
            suffix or "无扩展名", "、".join(sorted(VIDEO_EXTS))))
    if not data:
        raise ValueError("文件内容为空")
    if len(data) > MAX_VIDEO_BYTES:
        raise ValueError("文件太大：{:.1f} MB，上限 {} MB".format(
            len(data) / 1024 / 1024, MAX_VIDEO_BYTES // 1024 // 1024))
    target = base / safe
    target.write_bytes(data)
    logger.info("音画同步上传视频 {} -> {}（{:.1f} MB）", safe, folder, len(data) / 1024 / 1024)
    return {"name": safe, "size": len(data), "folder": str(folder)}


def delete_video(folder: str, name: str) -> str:
    """删掉文件夹里的一个视频，返回它的相对文件名。"""
    base = folder_dir(folder)
    target = resolve_video(folder, name)
    target.unlink()
    logger.info("音画同步删除视频 {}", target.name)
    return target.relative_to(base).as_posix()


def media_file(rel: str) -> Path:
    """把「相对 data/视频 的路径」解析成真实文件，绿幕窗口取流前必须过这一关。

    越界（../）、不存在、不是视频都抛 ValueError，免得窗口把数据目录里的别的东西拉出来。
    """
    raw = str(rel or "").replace("\\", "/").strip().strip("/")
    if not raw:
        raise ValueError("缺少视频文件名")
    # cache/ 前缀 = 数字人预合成片（data/cache/video）；其余按老口径走 data/视频
    if raw.startswith("cache/"):
        root = VIDEO_CACHE_DIR.resolve()
        raw = raw[len("cache/"):]
    else:
        root = VIDEO_DIR.resolve()
    target = (root / raw).resolve()
    if target == root or root not in target.parents:
        raise ValueError("非法的视频路径：%s" % raw)
    if target.suffix.lower() not in VIDEO_EXTS:
        raise ValueError("不是视频文件：%s" % raw)
    if not target.is_file():
        raise ValueError("视频不存在（可能已被删除）：%s" % raw)
    return target


def save_background(name: str, data: bytes) -> dict[str, Any]:
    """保存绿幕窗口背景图：原始字节直传，落到 data/视频/背景/，同名覆盖。"""
    safe = Path(str(name or "").replace("\\", "/")).name
    if not safe:
        raise ValueError("文件名不能为空")
    suffix = Path(safe).suffix.lower()
    if suffix not in BACKGROUND_EXTS:
        raise ValueError("不支持的图片格式：{}（支持 {}）".format(
            suffix or "无扩展名", "、".join(sorted(BACKGROUND_EXTS))))
    if not data:
        raise ValueError("图片内容为空")
    if len(data) > MAX_BACKGROUND_BYTES:
        raise ValueError("图片太大：{:.1f} MB，上限 {} MB".format(
            len(data) / 1024 / 1024, MAX_BACKGROUND_BYTES // 1024 // 1024))
    base = VIDEO_DIR / "背景"
    base.mkdir(parents=True, exist_ok=True)
    target = base / safe
    target.write_bytes(data)
    rel = "背景/" + safe
    logger.info("绿幕背景图已上传：{}（{:.1f} MB）", rel, len(data) / 1024 / 1024)
    return {"name": safe, "rel": rel, "size": len(data)}


def background_file(rel: str) -> Path:
    """解析背景图路径（必须在 data/视频 下、必须是图片且存在）。"""
    raw = str(rel or "").replace("\\", "/").strip().strip("/")
    if not raw:
        raise ValueError("缺少背景图片路径")
    root = VIDEO_DIR.resolve()
    target = (root / raw).resolve()
    if target == root or root not in target.parents:
        raise ValueError("非法的背景图片路径：%s" % raw)
    if target.suffix.lower() not in BACKGROUND_EXTS:
        raise ValueError("不是图片文件：%s" % raw)
    if not target.is_file():
        raise ValueError("背景图片不存在（可能已被删除）：%s" % raw)
    return target


def list_image_files() -> list[dict[str, Any]]:
    """素材库「图片」页：data/视频 下所有图片（背景图 / 商品图 / 贴片都在这棵树下）。

    返回的 wall 是「相对 data/视频」的 posix 路径 —— 画布 / 绿幕窗口取图走
    GET /api/video/wall/background?name=<wall>，和背景图完全同一套解析。
    """
    root = VIDEO_DIR.resolve()
    if not root.is_dir():
        return []
    items: list[dict[str, Any]] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in BACKGROUND_EXTS:
            continue
        try:
            stat = path.stat()
            wall = path.relative_to(root).as_posix()
        except (ValueError, OSError):
            continue
        items.append({
            "name": path.name,
            "wall": wall,
            "folder": wall.rsplit("/", 1)[0] if "/" in wall else "",
            "size": stat.st_size,
            "updated": time.strftime("%Y-%m-%d %H:%M", time.localtime(stat.st_mtime)),
        })
    return items

