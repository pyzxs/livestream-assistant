# -*- coding: UTF-8 -*-
"""配置模型：应用配置（AI、音色、平台、数字人等）的字段与默认值。

配置按业务域拆开存（见 core/config_groups.py）：库是 livestream.db 的 config 表，
一个业务域一行；磁盘镜像是 data/config/<业务域>.json，一个域一个文件。
保存时逐段原子替换、只重写内容变了的段，不再整份重写。
配置的唯一来源是库 —— 前端只读 /api/config、只写 PUT /api/config。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

from loguru import logger
from pydantic import BaseModel, Field, field_validator, model_validator

from src.core.config_groups import merge_groups, split_groups

from .gift_catalog import DOUYIN_GIFTS
from .version import read_version as _read_version

from .dh_providers import *  # noqa: F401,F403  （重导出，旧导入路径不变）
from .dh_providers import _default_dh_services
from .endpoints import APP_NAME, APP_VERSION, DEFAULT_PORT, LEGACY_PORTS
from .models import *  # noqa: F401,F403
from .models import (
    _KSPDD_FIELDS,
    _as_int,
    _clean_examples,
    _clamp_jitter,
    _is_factory_sample_rules,
    _join_lines,
    _looks_like_pdd,
    _retired_models,
    _default_services,
)
from .providers import *  # noqa: F401,F403


APP_DATA_ROOT_NAME = "LivestreamAssistant"   # 数据根：%APPDATA%\LivestreamAssistant


def install_root() -> Path | None:
    """打包后的安装目录；源码运行返回 None。

    后端 exe 落在 <安装目录>/backend/livestream-server.exe（electron-builder 的 extraFiles），
    所以安装目录是 exe 所在目录的上一级。
    """
    if not getattr(sys, "frozen", False):
        return None
    return Path(sys.executable).resolve().parent.parent


def _writable_dir(path: Path) -> bool:
    """能不能往这个目录写（装到 Program Files 之类只读位置就只能换地方）。"""
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".livestream-write-test"
        probe.write_text("", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def _resolve_root() -> Path:
    r"""定位数据根目录：data 就在它下面（开发时是项目根，打包后是安装目录）。

    优先级：环境变量 LIVESTREAM_DATA_DIR > portable exe 所在目录（可写时）> 安装目录（可写时）
    > %APPDATA%/LivestreamAssistant > 源码树。
    打包后数据跟安装目录走：主播能直接在安装目录里看到 data（配置、话术、音色都在里面），
    拷走整个安装目录就换了台机器。装到 Program Files 这类只读位置时退回 APPDATA，
    不然一启动就写不进去。

    **portable 版必须单独处理**：electron-builder 的 portable 主程序每次解包到
    %TEMP%/$PLUGINSDIR 再运行，数据根要是跟着那个临时目录走，主播一退出配置就没了。
    portable 启动器会设 PORTABLE_EXECUTABLE_DIR（= 那个单文件 exe 所在目录），数据就落那儿；
    目录不可写（只读 U 盘 / Program Files）时再退回 %APPDATA%\LivestreamAssistant。
    """
    env = os.environ.get("LIVESTREAM_DATA_DIR")
    if env:
        return Path(env).expanduser().resolve()
    portable_dir = os.environ.get("PORTABLE_EXECUTABLE_DIR")
    if portable_dir:
        candidate = Path(portable_dir).expanduser()
        if _writable_dir(candidate / "data"):
            return candidate
        base = os.environ.get("APPDATA") or os.environ.get("LOCALAPPDATA") or str(Path.home())
        return Path(base) / APP_DATA_ROOT_NAME
    install = install_root()
    if install is not None:
        if _writable_dir(install / "data"):
            return install
        base = os.environ.get("APPDATA") or os.environ.get("LOCALAPPDATA") or str(Path.home())
        return Path(base) / APP_DATA_ROOT_NAME
    return Path(__file__).resolve().parents[2]  # 项目根（本文件在 src/config/ 下）


ROOT = _resolve_root()
DATA_DIR = ROOT / "data"
# 配置镜像：按业务域一段一个文件（data/config/general.json、ai.json、tts.json …）。
# 库（livestream.db 的 config 表）才是唯一真源，这些文件是给人看 / 给外部工具读的镜像，
# 也是库读不出来时的兜底。段名与 core/config_groups.py 里的 CONFIG_GROUPS 一一对应。
CONFIG_DIR = DATA_DIR / "config"
# 2026-12 之前的单文件镜像（data/config.json + .bak）：现在只剩「迁移来源」这一个
# 用途 —— 新代码不再写它，save_config() 刷完新镜像后会把它们删掉。
CONFIG_PATH = DATA_DIR / "config.json"
BACKUP_PATH = DATA_DIR / "config.json.bak"

# 素材目录（相对 data 目录）
BROADCAST_DIR = DATA_DIR / "播报回复"
SCRIPT_DIR = DATA_DIR / "直播话术"
KEYWORD_DIR = DATA_DIR / "关键词回复"
# 音色目录：用户 2026-12 要求默认叫 tts/<服务商英文名>（原先是 音色/<service>，
# 老安装目录由 migrate_voice_dir() 在启动时改名并把配置里的相对路径一起改写）。
VOICE_DIR = DATA_DIR / "tts"
LEGACY_VOICE_DIR_NAME = "音色"
VIDEO_DIR = DATA_DIR / "视频"
BACKUP_DIR = DATA_DIR / "备份"
# 统一缓存目录（2026-12 用户：缓存都放 data/cache，音频 / 数字人视频分两个子目录，
# 系统设置里原来的「音频缓存 / 数字人缓存」合成一个「缓存管理」）
CACHE_DIR = DATA_DIR / "cache"
AUDIO_CACHE_DIR = CACHE_DIR / "audio"
VIDEO_CACHE_DIR = CACHE_DIR / "video"
# 各平台的持久化浏览器配置（登录 Cookie 抓取用 data/browser_profile/<平台>；
# 小红书网页采集也复用同一份——换全新 profile 会被风控判成「浏览器运行环境异常」）。
BROWSER_PROFILE_DIR = DATA_DIR / "browser_profile"
LEGACY_TTS_CACHE_DIR = DATA_DIR / "tts_cache"
LEGACY_DH_CACHE_DIR = VIDEO_DIR / "数字人"

# TTS 的「存放目录」类配置项：库里一律存相对 data 的路径（如 tts/moss_tts），
# 运行时再用 asset_path() 补成绝对路径。这样换机器、换安装位置、换盘符都不用改配置。
ASSET_PATH_FIELDS = ("reference_audio_dir", "voice_directory", "model_directory")


def asset_path(value: Any, default: str = "") -> Path:
    """把 TTS 存放目录解析成绝对路径：相对路径按 data 目录展开，绝对路径原样用。"""
    text = str(value or "").strip() or str(default or "").strip()
    if not text:
        return DATA_DIR
    path = Path(text).expanduser()
    return path if path.is_absolute() else DATA_DIR / path


def relativize_asset(value: Any, default: str = "") -> str:
    """把存放目录收敛成「相对 data」的写法。

    - 空值 → 用默认值（同样是相对 data 的写法）；
    - data 目录里的绝对路径 → 改成相对路径（老配置里常见 data/... 这种本机绝对路径，
      换台机器就废了，界面上也不该显示开发机的目录）；
    - data 之外、但确实存在的绝对路径 → 保留（界面里「选择文件夹」挑到别处时就用这种）；
    - 其余失效的绝对路径 → 回默认值。
    """
    text = str(value or "").strip()
    if not text:
        return str(default or "").strip().replace("\\", "/")
    path = Path(text).expanduser()
    if not path.is_absolute():
        return text.replace("\\", "/")
    try:
        return path.resolve().relative_to(DATA_DIR.resolve()).as_posix()
    except (ValueError, OSError):
        pass
    if path.exists():
        return text
    return str(default or "").strip().replace("\\", "/")


def _norm_url(url: Any) -> str:
    """接口地址归一：去空白、去尾斜杠、小写，用来判断「这条地址是不是别家平台的」。"""
    return str(url or "").strip().rstrip("/").lower()


def _preset_url_owner() -> dict[str, str]:
    """出厂接口地址 → 平台 key。用来抓「地址串台」（例如百炼 / 月之暗面 / 智谱里写着硅基流动的地址）。"""
    owner: dict[str, str] = {}
    for key, preset in PROVIDERS.items():
        url = _norm_url(preset.get("base_url"))
        if url:
            owner.setdefault(url, key)
    return owner


def _migrate(raw: dict[str, Any]) -> dict[str, Any]:
    """把旧版本配置（volcengine/indextts/硅基流动等）搬到新字段上。"""
    if not isinstance(raw, dict):
        return {}
    raw = json.loads(json.dumps(raw, ensure_ascii=False))
    ai = raw.get("ai")
    if isinstance(ai, dict):
        name = str(ai.get("current_model") or "")
        if name in PROVIDER_ALIASES:
            ai["current_model"] = PROVIDER_ALIASES[name]
        models = ai.get("models")
        if isinstance(models, dict):
            for old, new in PROVIDER_ALIASES.items():
                if old not in models:
                    continue
                src = models.pop(old)
                if not isinstance(src, dict):
                    continue
                dst = models.get(new)
                if not isinstance(dst, dict):
                    models[new] = src
                    continue
                # 两边都在（老键 kimi / zai / qwen 与正式平台并存）：目标平台缺哪项就补哪项，
                # 只补空的字段，绝不覆盖用户在新平台里已经填好的地址 / 模型 / Key。
                for field in ("api_key", "base_url", "model"):
                    if not str(dst.get(field) or "").strip() and str(src.get(field) or "").strip():
                        dst[field] = src[field]
            # 老版本「新增模型」把模型 ID 当成服务商键塞进 models（api_key / base_url / model 全空），
            # 这种键永远发不出请求，还会在「模型设置」左栏冒充一个平台，这里清掉。
            # 判定只在「不认识的服务商 + 三项全空 + 没有通道条目在用」时才删：
            # 自建平台哪怕只填了地址、或者有条目还没填完地址，都必须留下。
            used = {
                str(e.get("provider") or "")
                for e in (((ai.get("pool") or {}).get("entries")) or [])
                if isinstance(e, dict)
            }
            for key in [k for k in models if k not in PROVIDERS]:
                item = models.get(key)
                if not isinstance(item, dict):
                    models.pop(key, None)
                    continue
                filled = any(str(item.get(f) or "").strip() for f in ("api_key", "base_url", "model"))
                if not filled and key not in used:
                    models.pop(key, None)
            for key, preset in PROVIDERS.items():
                item = models.get(key)
                if not isinstance(item, dict):
                    item = models[key] = {}
                item.setdefault("base_url", preset["base_url"])
                item.setdefault("model", preset["model"])
                # 平台默认模型指着已下线的 ID（老配置写死 deepseek-chat）时换回预设那条
                if str(item.get("model") or "").strip() in _retired_models(key):
                    item["model"] = preset["model"]
            # 地址串台修正：老版本把别家平台的接口地址写进了这个平台的配置（最典型的是
            # 「硅基流动」的 https://api.siliconflow.cn/v1 被复制到百炼 / 月之暗面 / 智谱），
            # 界面上就会显示成「智谱 AI」却挂着硅基流动的地址。只在**这个平台自己还没填 Key**
            # 时改回官方地址 —— 填了 Key 说明用户就是要这么走（自建代理 / 聚合网关），别动它。
            owners = _preset_url_owner()
            for key, item in models.items():
                if key not in PROVIDERS or not isinstance(item, dict):
                    continue
                owner = owners.get(_norm_url(item.get("base_url")))
                if owner and owner != key and not str(item.get("api_key") or "").strip():
                    logger.info("修正模型平台的接口地址：{} 用的是 {} 的地址，改回官方默认", key, owner)
                    item["base_url"] = PROVIDERS[key]["base_url"]
        # 已下线模型的通道条目直接删掉：留着既调不通，又会在「模型设置」里多出两行
        pool = ai.get("pool")
        if isinstance(pool, dict) and isinstance(pool.get("entries"), list):
            pool["entries"] = [
                entry
                for entry in pool["entries"]
                if not (isinstance(entry, dict)
                        and str(entry.get("model") or "").strip() in _retired_models(entry.get("provider")))
            ]
        # 通道条目里的地址也做同样的串台修正：清掉后走它自己平台的预设地址（resolved() 会补）
        if isinstance(pool, dict) and isinstance(pool.get("entries"), list):
            owners = _preset_url_owner()
            for entry in pool["entries"]:
                if not isinstance(entry, dict):
                    continue
                provider = str(entry.get("provider") or "")
                if provider not in PROVIDERS:
                    continue
                owner = owners.get(_norm_url(entry.get("base_url")))
                if owner and owner != provider and not str(entry.get("api_key") or "").strip():
                    logger.info("修正模型通道的接口地址：{} 用的是 {} 的地址，改回官方默认", provider, owner)
                    entry.pop("base_url", None)
        # 整条下线的服务商（「直播助手」）：模型配置、轮询通道、当前选中的模型一起清掉
        if isinstance(models, dict):
            for key in REMOVED_PROVIDERS:
                models.pop(key, None)
        if str(ai.get("current_model") or "") in REMOVED_PROVIDERS:
            ai["current_model"] = "deepseek"
        pool2 = ai.get("pool")
        if isinstance(pool2, dict) and isinstance(pool2.get("entries"), list):
            pool2["entries"] = [
                entry for entry in pool2["entries"]
                if not (isinstance(entry, dict) and str(entry.get("provider") or "") in REMOVED_PROVIDERS)
            ]
        ai.pop("plaza", None)
    tts = raw.get("tts")
    if isinstance(tts, dict):
        services = tts.get("services")
        if isinstance(services, dict):
            for old, new in (("volcengine", "chattts"), ("indextts", "index_tts"), ("edge", "edge_tts")):
                if old in services and new not in services:
                    services[new] = services.pop(old)
        name = str(tts.get("current_service") or "")
        tts["current_service"] = {"volcengine": "chattts", "indextts": "index_tts", "edge": "edge_tts"}.get(name, name)
        # 「直播助手 TTS」下线：服务配置、指向它的当前引擎 / 回复引擎 / 通道一起清掉
        if isinstance(services, dict):
            for key in REMOVED_PROVIDERS:
                services.pop(key, None)
        if str(tts.get("current_service") or "") in REMOVED_PROVIDERS:
            tts["current_service"] = "edge_tts"
        if str(tts.get("reply_service") or "") in REMOVED_PROVIDERS:
            tts["reply_service"] = ""
        if isinstance(tts.get("channels"), list):
            tts["channels"] = [
                ch for ch in tts["channels"]
                if not (isinstance(ch, dict) and str(ch.get("service") or "") in REMOVED_PROVIDERS)
            ]
        # 存放目录统一收敛成相对 data 的写法（老配置里存的是开发机的绝对路径）
        if isinstance(services, dict):
            defaults = _default_services()
            for key, item in services.items():
                if not isinstance(item, dict):
                    continue
                base = defaults.get(key)
                for field in ASSET_PATH_FIELDS:
                    if field not in item:
                        continue
                    fallback = getattr(base, field, "") if base is not None else ""
                    item[field] = relativize_asset(item.get(field), fallback)
    # 「叫弹幕」卡片 2026-11-27 按用户要求从界面删除；老配置里可能还开着，
    # 不关掉会继续悄悄给回复加「某某刚才说…」前缀，但页面上已经没地方改。
    air = raw.get("ai_reply")
    if isinstance(air, dict) and isinstance(air.get("calling"), dict):
        air["calling"]["enabled"] = False
    # 背景：2026-11 只保留「透明 / 图片」，2026-12 用户又加回「纯色」并新增「视频」，
    # 现在四种由 background_mode 决定。background 这个老字段继续按「有图=图片，否则透明」
    # 收口（status() 和老读取方还在用），所以老配置读进来不会被改写掉。
    vsync = raw.get("video_sync")
    if isinstance(vsync, dict):
        image = str(vsync.get("background_image") or "").strip()
        vsync["background"] = "图片" if image else "透明"
        mode = str(vsync.get("background_mode") or "").strip().lower()
        vsync["background_mode"] = mode if mode in ("transparent", "color", "image", "video") else ""
        # 数字人素材的绿幕抠图（2026-12 用户）：「高级视频设置 → 抠像」是后加的开关，之前保存的
        # avatar 图层一律是 keyEnabled=False，升级后预览 / 窗口会露出一整块绿底。这里一次性打开，
        # 并写 avatarKeyV1 标记：用户之后在设置里切「无」就真的关，不会被每次启动改回来。
        canvas = vsync.get("canvas_layout")
        if isinstance(canvas, dict) and canvas.get("avatarKeyV1") is not True:
            holders = [canvas] + [s for s in (canvas.get("scenes") or []) if isinstance(s, dict)]
            for holder in holders:
                for layer in (holder.get("layers") or []):
                    if (isinstance(layer, dict) and layer.get("type") == "avatar"
                            and layer.get("keyEnabled") is not True):
                        layer["keyEnabled"] = True
                        layer["keyMode"] = "chroma"
            canvas["avatarKeyV1"] = True
        # 幻灯片轮播：旧默认 60 秒/张（7 张要 7 分钟才轮一圈，2026-12-03 用户报「一直只有一张图」）。
        # 一次性把「所有行都还是 60」的幻灯片改成 5 秒；用户改过任何一行（不是全 60）就一张都不动。
        # 和前端 scenes.js 的 slideSecondsV1 用同一个标记，两边只会生效一次。
        if isinstance(canvas, dict) and canvas.get("slideSecondsV1") is not True:
            holders = [canvas] + [s for s in (canvas.get("scenes") or []) if isinstance(s, dict)]
            for holder in holders:
                for layer in (holder.get("layers") or []):
                    if not isinstance(layer, dict) or layer.get("type") != "slideshow":
                        continue
                    items = layer.get("slideItems")
                    items = items if isinstance(items, list) else []
                    if items:
                        intervals = []
                        for it in items:
                            try:
                                intervals.append(int(float((it or {}).get("interval"))))
                            except (TypeError, ValueError):
                                intervals.append(0)
                        if intervals and all(v == 60 for v in intervals):
                            for it in items:
                                it["interval"] = 5
                            layer["slideInterval"] = 5
                    else:
                        try:
                            legacy = int(float(layer.get("slideInterval")))
                        except (TypeError, ValueError):
                            legacy = 0
                        if legacy == 60:
                            layer["slideInterval"] = 5
            canvas["slideSecondsV1"] = True
    kw = raw.get("keyword_rules")
    if isinstance(kw, list):
        for item in kw:
            if isinstance(item, dict) and "mode" not in item:
                item["mode"] = "exact" if item.get("exact") else "contains"
            if isinstance(item, dict) and not item.get("replies") and item.get("reply"):
                item["replies"] = [line for line in str(item["reply"]).splitlines() if line.strip()]
    rs = raw.get("realtime_script")
    if isinstance(rs, dict):
        try:
            mode = int(rs.get("play_mode") or 0)
        except (TypeError, ValueError):
            mode = 0
        # 5 档收敛成 3 档：2「原话术循环」→0「普通播放」、3「原话术改写」→1「原话术改写」。
        # 新方案不再产生 2/3，所以这段可以反复跑，不会把合法的 0/1/4 改坏
        rs["play_mode"] = {2: 0, 3: 1}.get(mode, mode)
    sources = raw.get("sources")
    if isinstance(sources, dict):
        # 「抖音」「抖音（网页）」两个 tab 已合并成一个入口：老配置里的 douyin_web 折回 douyin，
        # 并把当时那条线路写进 listen_mode（douyin_web 以前就是线路1、douyin 是线路2），行为不变。
        current = str(sources.get("current") or "").strip()
        if current in ("douyin", "douyin_web"):
            douyin = sources.get("douyin")
            if not isinstance(douyin, dict):
                douyin = sources["douyin"] = {}
            mode = str(douyin.get("listen_mode") or "").strip()
            if current == "douyin_web":
                sources["current"] = "douyin"
                if not mode:
                    douyin["listen_mode"] = "hook"
            elif not mode:
                douyin["listen_mode"] = "wss"
        # 已下线平台（拼多多 / 虎牙 / 斗鱼）的配置节丢掉；老的合并节 kspdd 只把快手那份搬进 kuaishou
        split_legacy_kspdd(sources)
    # 下线的出厂模板文案：老配置里逐条剔掉（比原文，用户自己写的别动）。只删空掉的项不动，
    # 列表删到空就留空——模板空着等于这类事件不播报，比塞一句不合适的话好。
    templates = raw.get("templates")
    if isinstance(templates, dict):
        for key, lines in templates.items():
            if not isinstance(lines, list):
                continue
            kept = [line for line in lines if str(line or "").strip() not in RETIRED_TEMPLATE_LINES]
            if len(kept) != len(lines):
                logger.info("剔掉下线的出厂模板文案：templates.{}（{} 条）", key, len(lines) - len(kept))
                templates[key] = kept
    # 云端空闲挂断（digital_human.remote_idle_seconds）的旧默认值不在这里改：
    # 这里每读一次配置都会跑，按值改的话主播以后把这项设回 30 / 60 又会被悄悄改掉。
    # 改用带一次性标记的 migrate_idle_default()（启动阶段跑一次，见 main.py）。
    return raw


_state: AppConfig | None = None


def _db():
    """延迟导入，避免 config ←→ core.db 的循环依赖。"""
    from src.core import db as db_module

    return db_module


def _read_db_config() -> dict[str, Any] | None:
    """从本地数据库读配置（各业务域已合并）；库不存在或读失败都返回 None。"""
    try:
        store = _db()
        if not store.db_path().exists():
            return None
        return store.load_config_data()
    except Exception as exc:  # 库坏了不能影响启动
        logger.warning("从本地数据库读取配置失败，回退到 data/config 镜像：{}", exc)
        return None


def _group_path(section: str) -> Path:
    return CONFIG_DIR / f"{section}.json"


def _atomic_write(path: Path, text: str) -> None:
    """写同目录临时文件再 os.replace：中途断电也不会留下半个 JSON。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f"{path.stem}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _render_group(part: dict[str, Any]) -> str:
    return json.dumps(part, ensure_ascii=False, indent=2, default=str) + "\n"


def write_config_files(payload: dict[str, Any]) -> int:
    """把配置按业务域写成 data/config/<段名>.json，只重写内容变了的文件。

    返回真正落盘的文件数；IO 出问题就抛 OSError（调用方决定降级，不能假装写成功）。
    """
    groups = split_groups(payload)
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    written = 0
    for section, part in groups.items():
        path = _group_path(section)
        text = _render_group(part)
        try:
            current = path.read_text(encoding="utf-8")
        except OSError:
            current = None
        if current == text:
            continue
        _atomic_write(path, text)
        written += 1
    # 段被清空 / 段名改过：旧文件不删，下次启动就会被当成配置读回来
    alive = set(groups)
    for path in CONFIG_DIR.glob("*.json"):
        if path.stem in alive:
            continue
        try:
            path.unlink()
        except OSError as exc:
            logger.warning("删除过期的配置镜像 {} 失败：{}", path, exc)
    return written


def read_config_files() -> dict[str, Any] | None:
    """读 data/config/*.json 合并成一份配置；一个文件都没有返回 None。"""
    if not CONFIG_DIR.is_dir():
        return None
    sections: dict[str, dict[str, Any]] = {}
    for path in sorted(CONFIG_DIR.glob("*.json")):
        try:
            part = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.warning("读取配置镜像 {} 失败：{}", path, exc)
            continue
        if isinstance(part, dict):
            sections[path.stem] = part
    if not sections:
        return None
    return merge_groups(sections)


def _read_legacy_config() -> dict[str, Any] | None:
    """单文件时代（2026-12 之前）留下的 data/config.json；只作迁移来源。"""
    if not CONFIG_PATH.exists():
        return None
    try:
        raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning("读取旧的 data/config.json 失败：{}", exc)
        return None
    return raw if isinstance(raw, dict) else None


def _drop_legacy_config_files() -> None:
    """配置已经拆成 data/config/*.json 之后，删掉单文件时代的镜像与 .bak。"""
    removed: list[str] = []
    for path in (CONFIG_PATH, BACKUP_PATH):
        try:
            if path.exists():
                path.unlink()
                removed.append(path.name)
        except OSError as exc:
            logger.warning("删除旧配置镜像 {} 失败：{}", path, exc)
    if removed:
        logger.info("配置已拆分为 data/config/*.json，删掉旧镜像 {}", "、".join(removed))


def _apply_gift_rules_table(cfg: AppConfig) -> None:
    """礼物规则拆表：迁移后以 gift_rules 表为准；没迁移过就把当前 JSON 写进表。

    读失败 / 未迁移 → 保留 config JSON 里的规则，绝不让启动因为新表挂掉。
    """
    store = _db()
    try:
        rows = store.load_gift_rules()
    except Exception as exc:  # noqa: BLE001
        logger.warning("读取礼物规则表失败，先用配置 JSON：{}", exc)
        return
    if rows is None:
        try:
            store.save_gift_rules([rule.model_dump() for rule in cfg.gift_rules])
            logger.info("礼物规则已迁移到 gift_rules 表（{} 条）", len(cfg.gift_rules))
        except Exception as exc:  # noqa: BLE001
            logger.warning("礼物规则迁移失败，继续用配置 JSON：{}", exc)
        return
    try:
        cfg.gift_rules = [GiftRule.model_validate(row) for row in rows]
    except Exception as exc:  # noqa: BLE001
        logger.warning("礼物规则表数据不合法，回退配置 JSON：{}", exc)


def load_config() -> AppConfig:
    """读配置：本地数据库是唯一真源，data/config/*.json 只是镜像/兜底。"""
    global _state
    if _state is not None:
        return _state
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    raw = _read_db_config()
    if raw is None:
        raw = read_config_files()
    if raw is None:
        raw = _read_legacy_config()
    if raw is not None:
        try:
            _state = AppConfig.model_validate(_migrate(raw))
        except Exception:
            _state = AppConfig()
    else:
        # 首次运行：不在这里落盘，交给启动阶段 bootstrap 统一建库入库
        _state = AppConfig()
    _apply_gift_rules_table(_state)
    return _state


def save_config(cfg: AppConfig | None = None) -> AppConfig:
    """写配置：先写库（一个业务域一行），再把变了的段刷进 data/config/*.json。"""
    global _state
    if cfg is not None:
        _state = cfg
    if _state is None:
        _state = AppConfig()
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    payload = _state.model_dump(by_alias=True)
    # 礼物规则双写：gift_rules 表是管理页的读模型，配置里留一份做导出/兜底
    try:
        _db().save_gift_rules([rule.model_dump() for rule in _state.gift_rules])
    except Exception as exc:  # noqa: BLE001
        logger.warning("礼物规则写入 gift_rules 表失败（配置本身仍会保存）：{}", exc)
    try:
        if not _db().save_config_data(payload):
            logger.warning("配置未写入本地数据库，仅保留 data/config 镜像")
    except Exception as exc:  # 库坏了也要保证界面还能改配置
        logger.warning("配置写入本地数据库失败：{}", exc)
    try:
        write_config_files(payload)
    except OSError as exc:
        logger.warning("刷新配置镜像失败（库已保存，重启会按库重写）：{}", exc)
        return _state
    # 单文件时代的镜像已经没用了：留着反而会在库读不出来时把老配置「复活」
    _drop_legacy_config_files()
    return _state


def _legacy_config_is_newer() -> bool:
    """单文件镜像是否比库还新（升级时旧客户端还在跑，它每次保存只写 config.json）。"""
    try:
        mtime = CONFIG_PATH.stat().st_mtime
    except OSError:
        return False
    try:
        return mtime > _db().config_updated_at()
    except Exception:  # noqa: BLE001
        return False


def ensure_config_mirror() -> int:
    """启动时补镜像：缺文件就写、内容变了就刷，并把单文件时代的 config.json 删掉。

    只在库里有配置时动手（首次运行由后面的一次性迁移 / 第一次保存来落盘）。
    升级时如果旧客户端还开着，它写下的 config.json 会比库新——先按它并回库
    （只覆盖它带来的字段），否则「删旧镜像」会把用户刚改的设置一起删掉。
    """
    raw = _read_db_config()
    if raw is None:
        return 0
    legacy = _read_legacy_config()
    if legacy and _legacy_config_is_newer():
        try:
            _db().save_config_data({**raw, **legacy})
            raw = _read_db_config() or raw
            logger.info("data/config.json 比库新（升级时旧客户端还在写），已按它并回各业务域")
        except Exception as exc:  # noqa: BLE001
            logger.warning("按旧镜像并回配置失败，继续用库里的：{}", exc)
    try:
        cfg = AppConfig.model_validate(_migrate(raw))
    except Exception as exc:
        logger.warning("补齐配置镜像时配置不合法，跳过：{}", exc)
        return 0
    written = write_config_files(cfg.model_dump(by_alias=True))
    _drop_legacy_config_files()
    return written


def refresh_config_mirror() -> int:
    """按库里的现状重写 data/config/*.json（还原备份后用：包里可能只有库没有文件）。"""
    raw = _read_db_config()
    if raw is None:
        raw = read_config_files()
    if raw is None:
        return 0
    try:
        cfg = AppConfig.model_validate(_migrate(raw))
    except Exception as exc:
        logger.warning("重写配置镜像时配置不合法，跳过：{}", exc)
        return 0
    written = write_config_files(cfg.model_dump(by_alias=True))
    _drop_legacy_config_files()
    return written


# 历史数据迁移：实现放在 migrations.py，这里保留同名入口供启动阶段调用。
def migrate_gift_catalog() -> bool:
    from .migrations import migrate_gift_catalog as _migrate
    return _migrate()


def migrate_bilibili_gift_catalog() -> bool:
    from .migrations import migrate_bilibili_gift_catalog as _migrate
    return _migrate()


def migrate_bilibili_gift_catalog_v2() -> bool:
    from .migrations import migrate_bilibili_gift_catalog_v2 as _migrate
    return _migrate()


def migrate_kuaishou_gift_catalog() -> bool:
    from .migrations import migrate_kuaishou_gift_catalog as _migrate
    return _migrate()


def migrate_gift_catalog_v2() -> bool:
    from .migrations import migrate_gift_catalog_v2 as _migrate
    return _migrate()


def migrate_faster_defaults() -> bool:
    from .migrations import migrate_faster_defaults as _migrate
    return _migrate()


def migrate_keyword_priority() -> bool:
    from .migrations import migrate_keyword_priority as _migrate
    return _migrate()


def migrate_ai_priority() -> bool:
    from .migrations import migrate_ai_priority as _migrate
    return _migrate()


def migrate_reply_filter_defaults() -> bool:
    from .migrations import migrate_reply_filter_defaults as _migrate
    return _migrate()


def migrate_idle_default() -> bool:
    from .migrations import migrate_idle_default as _migrate
    return _migrate()


def migrate_voice_dir(cfg=None, save=True) -> bool:
    from .migrations import migrate_voice_dir as _migrate
    return _migrate(cfg, save)


def migrate_cache_dirs() -> bool:
    from .migrations import migrate_cache_dirs as _migrate
    return _migrate()


def migrate_legacy_port() -> bool:
    from .migrations import migrate_legacy_port as _migrate
    return _migrate()



def reload_config(target: AppConfig | None = None) -> AppConfig:
    """从本地数据库重读配置，并「就地」刷进 target（默认运行期那份）。

    就地而不是换对象：TTS/AI/调度/任务/话术都持有同一个 cfg 引用，
    换对象会让它们继续用旧配置。备份还原后必须走这里。
    """
    global _state
    conf = target if target is not None else _state
    if conf is None:
        _state = None
        return load_config()
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    raw = _read_db_config()
    if raw is None:
        raw = read_config_files()
    if raw is None:
        raw = _read_legacy_config()
    if raw is None:
        _state = conf
        return conf
    try:
        fresh = AppConfig.model_validate(_migrate(raw))
    except Exception as exc:
        logger.warning("重载配置失败，继续使用内存中的配置：{}", exc)
        _state = conf
        return conf
    _apply_gift_rules_table(fresh)
    for name in AppConfig.model_fields:
        try:
            setattr(conf, name, getattr(fresh, name))
        except Exception:  # pragma: no cover
            logger.warning("配置项 {} 重载失败，保留旧值", name)
    _state = conf
    logger.info("配置已从本地数据库重载")
    return conf


def get_config() -> AppConfig:
    return load_config()


def version_info() -> dict[str, Any]:
    return {"version": APP_VERSION, "name": APP_NAME}