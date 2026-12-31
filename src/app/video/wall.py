# -*- coding: UTF-8 -*-
"""绿幕播放窗口的页面（外壳用无边框子窗口加载 /wall）。

为什么是「后端直接吐 HTML」而不是再做一个 Vue 页面：
1. 这个窗口只要一块绿底 + 一个 <video>，不值得为它走一遍 Vite 构建；
2. 页面必须能独立刷新、独立重开（主播随时关掉再开），不该依赖主界面的路由和保活；
3. 播放状态全部来自后端（GET /api/video/wall/state + /ws 的 {"type": "video"} 事件），
   页面本身零状态，重开窗口立刻恢复到「正在放的那一段」。

页面源码在 wall_page/ 目录里（纯静态文件，仍然不走 Vite 构建）：

    wall_page/index.html   骨架：body 里的 video / canvas / 浮层节点，引用下面若干份
    wall_page/wall.css     样式（抠像、数字人、画布素材、礼物/关键词浮层、编辑框）
    wall_page/stage-model.js  画布 / 挂件 / 编辑器预览共用的显隐判定（ES module）
    wall_page/hud-model.js    悬浮工具栏的纯逻辑（第几场 / 上一场是谁 / 标签写什么）
    wall_page/hud-display.js  悬浮工具栏「显示比率」滑条的档位与窗口尺寸算法
    wall_page/wall.js      主脚本（抠像、数字人、画布素材、WS 状态同步、拖拽缩放编辑）
    wall_page/wall-hud.js          悬浮工具栏（从 wall.js 拆出，2026-12）
    wall_page/stream-overlay.js    实时消息流（从 wall.js 拆出，2026-12）
    wall_page/dh-audio.js          数字人 PCM 音频与全机出声权（从 wall.js 拆出，2026-12）
    wall_page/play-volume.js       中控台「播放音量」的纯计算（视频音量，Node 测试直接引）

本模块只做两件事：读 index.html、把 {{CSS_V}} / {{JS_V}} 换成文件的 mtime 版本号。
所以改样式/脚本不用动 Python，刷新页面就是新内容（/wall 与 /wall-static 都带 no-store）。
打包时 wall_page/ 由 build.py 的 --add-data 一起带进包（落点 src/app/video/wall_page，
包内 __file__ 指向 _internal/src/app/video/wall.py，相对路径照旧可用）。

窗口给主播的用法：直播伴侣里加「窗口捕获」选这个窗口，再开色度抠像吸绿底，人就叠到画面上。
"""
from __future__ import annotations

from pathlib import Path

WALL_DIR = Path(__file__).resolve().parent / "wall_page"
INDEX_FILE = WALL_DIR / "index.html"
CSS_FILE = WALL_DIR / "wall.css"
JS_FILE = WALL_DIR / "wall.js"
# 脚本自检探针（普通脚本，先于 wall.js 执行）：模块没跑起来 / 抛错时报进客户端日志，
# 见 wall-boot.js 顶部注释。和 wall.js 分开一份，是为了让 index.html 里没有内联 <script> 正文；
# 版本号跟着 wall.js 的 mtime 走（改这一份通常也会碰 wall.js，见 index.html）。
BOOT_FILE = WALL_DIR / "wall-boot.js"
# 画布 / 挂件 / 编辑器预览共用的显隐判定（wall.js 顶部 import）
MODEL_FILE = WALL_DIR / "stage-model.js"
# 悬浮工具栏的纯逻辑（当前第几场 / 上一场是谁 / 标签写什么；wall.js 顶部 import，Node 测试也直接引）
HUD_MODEL_FILE = WALL_DIR / "hud-model.js"
# 悬浮工具栏「显示比率」滑条的档位 / 窗口尺寸算法（wall.js 顶部 import，Node 测试也直接引）
HUD_DISPLAY_FILE = WALL_DIR / "hud-display.js"
# 从 wall.js 拆出的三块（2026-12）
HUD_UI_FILE = WALL_DIR / "wall-hud.js"
STREAM_FILE = WALL_DIR / "stream-overlay.js"
DH_AUDIO_FILE = WALL_DIR / "dh-audio.js"
# 中控台「播放音量」→ 视频音量的纯计算（wall.js 顶部 import，Node 测试也直接引）
PLAY_VOLUME_FILE = WALL_DIR / "play-volume.js"
# 本地 cue 时间线（播放计划 + 服务端时钟锚点）与槽位双缓冲 / WAAPI 转场（2026-12 直播窗口运行时改造）
CUE_TIMELINE_FILE = WALL_DIR / "cue-timeline.js"
SLOT_TRANSITIONS_FILE = WALL_DIR / "slot-transitions.js"

MISSING_HINT = (
    "绿幕页源码缺失：" + str(WALL_DIR)
    + "（应有 index.html / wall.css / wall.js / wall-hud.js / stream-overlay.js / dh-audio.js / play-volume.js / stage-model.js / hud-model.js / hud-display.js / cue-timeline.js / slot-transitions.js）。"
    "源码运行请确认 src/app/video/wall_page/ 完整；"
    "打包版请在 build.py 里带上 --add-data src/app/video/wall_page。"
)


def _stamp(path: Path) -> str:
    """资源版本号：文件 mtime_ns 的十六进制。改完文件刷新页面即生效，不会被浏览器缓存卡住。"""
    try:
        return format(path.stat().st_mtime_ns, "x")
    except OSError:
        return "0"


def _stamp_page() -> str:
    """整页脚本的版本号：wall_page 目录里最新的一次修改（任何一份模块改了都会换）。

    wall.js 自己带 ?v= 还不够 —— 它 import 的那几份模块 URL 写死在源码里。以前只按
    wall.js 的 mtime 换版本，改了 fx-model.js（加 maskStyleOf）而 wall.js 没跟着改时，
    浏览器继续用旧模块，module 链接直接失败：整页 JS 一行都不跑（2026-12-12 现场）。
    所以 index.html 里那份 importmap 统一用这个版本号：目录里谁改了，十份模块 URL 全换。
    """
    newest = 0
    try:
        for path in WALL_DIR.iterdir():
            if not path.is_file():
                continue
            try:
                newest = max(newest, path.stat().st_mtime_ns)
            except OSError:
                continue
    except OSError:
        return "0"
    return format(newest, "x") if newest else "0"


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def wall_page_html() -> str:
    """渲染 /wall 的页面：读盘（每次请求都读，方便改文件后刷新即生效）。"""
    page = _read(INDEX_FILE)
    if not page:
        raise RuntimeError(MISSING_HINT)
    return (page.replace("{{CSS_V}}", _stamp(CSS_FILE))
            .replace("{{JS_V}}", _stamp_page()))


def wall_page_source() -> str:
    """这几份源码拼起来的全文（只给测试 / 检索用；浏览器拿到的只有渲染后的 index.html）。"""
    return "\n".join(
        _read(path)
        for path in (INDEX_FILE, CSS_FILE, JS_FILE, BOOT_FILE, MODEL_FILE, HUD_MODEL_FILE, HUD_DISPLAY_FILE,
                     HUD_UI_FILE, STREAM_FILE, DH_AUDIO_FILE, PLAY_VOLUME_FILE,
                     CUE_TIMELINE_FILE, SLOT_TRANSITIONS_FILE)
    )


# 兼容层：历史上 WALL_HTML 就是整页（含 <style> / <script> 内联），测试直接在里面找字符串。
# 现在拆成三份文件，这里给出「三份拼起来」的全文，断言照旧可跑；真正返回给浏览器的是
# wall_page_html()（内联改成 <link> + <script src>）。
WALL_HTML = wall_page_source()