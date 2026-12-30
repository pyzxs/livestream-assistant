# -*- coding: UTF-8 -*-
"""素材库：播报回复 / 直播话术 / 关键词回复。

本地数据库（data/livestream.db）是唯一真源：库里的 library 表存播报回复与直播话术，
keywords 表存关键词回复（文件名 = 关键词 + 模式后缀的老约定在库内被拆成两列）。
data 下的三个 txt 目录继续存在，但只作为导出/导入/人肉查看的镜像 ——
每次写库顺手把 txt 刷新一遍，读的时候一律以库为准。
"""
from __future__ import annotations

import re
import shutil
import time
from pathlib import Path
from typing import Any

from loguru import logger

from src.app.video.services.video_sync import VIDEO_EXTS
from src.config import BROADCAST_DIR, BROADCAST_TYPES, DATA_DIR, KEYWORD_DIR, KEYWORD_MODES, KEYWORD_SUFFIX, SCRIPT_DIR, KeywordRule
from src.core import db

LIBRARIES: dict[str, Path] = {
    "broadcast": BROADCAST_DIR,
    "script": SCRIPT_DIR,
    "keyword": KEYWORD_DIR,
}

BAD_NAME = re.compile(r'[\\/:*?"<>|\r\n\t]')


def script_audio_dir(stem: str) -> Path:
    """话术文件的音频素材目录：data/直播话术/<文件名>/（和 <文件名>.txt 并列）。

    删/改名话术文件时，这个目录跟着一起动，素材不会变成没有入口的孤儿目录。
    """
    return SCRIPT_DIR / stem

DEFAULT_BROADCAST_TEXT: dict[str, str] = {
    "timer": "家人们，现在是{当前时间}，整点福利到了。",
}

# 2026-11-29 用户：这五类不再预置固定播报（都走 AI 回复）。升级时只删「内容还是出厂原文」
# 的旧条目，主播自己改过的保留；对应的镜像 .txt 一起清掉。
RETIRED_BROADCAST_DEFAULTS: dict[str, tuple[str, str]] = {
    "welcome": ("欢迎新人", "{用户名}来了，欢迎欢迎。"),
    "follow": ("感谢关注", "感谢{用户名}的关注，咱家今天新店开业，价格是真划算，你先看看1号链接。"),
    "like": ("感谢点赞", "谢谢{用户名}的点赞。"),
    "gift": ("感谢礼物", "感谢{用户名}送的{礼物名}，太有心了。"),
    "fansclub": ("感谢粉丝团", "感谢{用户名}点亮粉丝团。"),
}


def migrate_retired_broadcasts() -> bool:
    """删掉旧的五类固定播报（只删没被改过的出厂条目）。返回是否有删除。"""
    removed = 0
    for label, default_text in RETIRED_BROADCAST_DEFAULTS.values():
        row = db.library_get("broadcast", label)
        if row is None:
            continue
        content = str(row.get("content") or "").strip()
        if content != default_text.strip():
            continue  # 主播改过，保留
        if db.library_delete("broadcast", label):
            _mirror_delete("broadcast", label)
            removed += 1
    if removed:
        logger.info("已清理 {} 条旧的固定播报（改为 AI 回复）", removed)
    return removed > 0

# 2026-11-29 用户：「默认话术也没有用了，清理掉」——不再预置话术文件；
# 升级时把内容仍是出厂原文的「默认话术」删掉（改过的主播内容保留）。
RETIRED_SCRIPT_DEFAULT = (
    "默认话术",
    "家人们欢迎来到直播间n"
    "咱家今天新店开业价格是真划算你先看看一号链接",
)


def migrate_retired_script() -> bool:
    """删掉没被改过的出厂「默认话术」（DB + 镜像 txt；素材目录不动）。"""
    name, default_text = RETIRED_SCRIPT_DEFAULT
    row = db.library_get("script", name)
    if row is None:
        return False
    if str(row.get("content") or "").strip() != default_text.strip():
        return False  # 主播改过，保留
    if not db.library_delete("script", name):
        return False
    _mirror_delete("script", name)
    logger.info("已清理出厂「默认话术」")
    return True


def safe_name(name: str) -> str:
    """去掉文件名里不允许的字符，避免越权写到目录外。"""
    cleaned = BAD_NAME.sub("", str(name or "")).strip().strip(".")
    if not cleaned:
        raise ValueError("名称不能为空")
    if cleaned.startswith("."):
        raise ValueError("名称不能以点开头")
    return cleaned


def _ensure_dir(kind: str) -> Path:
    base = LIBRARIES.get(kind)
    if base is None:
        raise ValueError(f"未知素材库：{kind}")
    base.mkdir(parents=True, exist_ok=True)
    return base


def _strip_txt(name: str) -> str:
    r"""只去掉 .txt 后缀，不做字符清洗。

    关键词 / 正则里本来就允许出现「|」「*」「\d」这类字符，一旦按文件名规则
    清洗，匹配式就被改坏了（如 价格|优惠 → 价格优惠）；所以清洗只在落成 txt
    镜像路径时做（见 _resolve），库里的名字保持原样。
    """
    text = str(name or "").strip()
    for suffix in (".txt", ".TXT", ".Txt"):
        if text.endswith(suffix):
            return text[: -len(suffix)].strip()
    return text


def _file_stem(name: str) -> str:
    """名称统一不带扩展名：界面里手输「xxx.txt」也能落成 xxx，不会变成 xxx.txt.txt。"""
    cleaned = safe_name(_strip_txt(name))
    if not cleaned:
        raise ValueError("名称不能为空")
    return cleaned


def _existing_name(kind: str, name: str) -> str | None:
    """把请求里的名字对回库里真实存在的条目名（先精确、再去 .txt 后缀）。

    删除/改名/读取只认库里真实存在的名字，不再用「清洗后的名字」兜底 ——
    否则 DELETE /library/script/a:a 会把「aa」当成目标，误删别的素材。
    """
    raw = str(name or "").strip()
    for candidate in (raw, _strip_txt(raw)):
        if candidate and db.library_get(kind, candidate) is not None:
            return candidate
    return None


def _resolve(kind: str, name: str) -> Path:
    base = _ensure_dir(kind)
    path = (base / f"{_file_stem(name)}.txt").resolve()
    if base.resolve() not in path.parents:
        raise ValueError("非法的文件路径")
    return path


def split_lines(text: str) -> list[str]:
    return [line.strip() for line in str(text or "").splitlines() if line.strip()]


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return ""
    except OSError as exc:
        logger.warning("读取素材失败 {}: {}", path, exc)
        return ""


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # newline="" 关掉 Windows 的换行翻译，镜像才能和库里的文本逐字节一致
    path.write_text(str(text or ""), encoding="utf-8", newline="")


# ── 内部：库 + txt 镜像双写 ──
def _item(name: str, text: str, updated: float) -> dict[str, Any]:
    lines = split_lines(text)
    stamp = float(updated or 0) or time.time()
    return {
        "name": name,
        "text": text,
        "lines": lines,
        "count": len(lines),
        "size": len(str(text or "").encode("utf-8")),
        "mtime": stamp,
        "updated": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stamp)),
    }


def _mirror_write(kind: str, name: str, text: str) -> None:
    """刷新 txt 镜像；镜像只是导出载体，写失败不打断业务。"""
    try:
        write_text(_resolve(kind, name), text)
    except (OSError, ValueError) as exc:
        logger.warning("素材镜像写入失败 {}/{}：{}", kind, name, exc)


def _mirror_delete(kind: str, name: str) -> None:
    try:
        path = _resolve(kind, name)
    except ValueError:
        return
    if path.exists():
        try:
            path.unlink()
        except OSError as exc:  # pragma: no cover
            logger.warning("素材镜像删除失败 {}：{}", path, exc)


def _keyword_name(keyword: str, mode: str) -> str:
    return f"{keyword}{KEYWORD_SUFFIX.get(mode, '')}"


# 关键词回复可选「直接播素材」：只收 data 下的音频**或视频**文件，存相对路径，换机器/备份还原都不失效。
# 视频是 2026-12 跟着前端「类型：文本 / 语音 / 视频」一起放开的：库里还是同一个 audio 列，
# 播的时候由 task_engine._keyword_reply() 按后缀分流（视频交给绿幕窗口，见 video_sync.VIDEO_EXTS）。
_AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".flac", ".ogg"}
_MEDIA_EXTS = _AUDIO_EXTS | set(VIDEO_EXTS)


def _clean_audio(audio: str) -> str:
    """校验素材路径并转成相对 data 的 POSIX 路径；空串表示不用素材。

    音频、视频都收 —— 前端「类型」单选里选视频时，传进来的就是 mp4 这类文件。
    """
    raw = str(audio or "").strip().replace("\\", "/")
    if not raw:
        return ""
    target = (DATA_DIR / raw).resolve()
    root = DATA_DIR.resolve()
    if target != root and root not in target.parents:
        raise ValueError("非法的素材路径")
    if target.suffix.lower() not in _MEDIA_EXTS:
        raise ValueError("回复素材只支持音频 mp3 / wav / m4a / flac / ogg，或视频 mp4 / mov / mkv / avi / webm / flv")
    if not target.is_file():
        raise ValueError("回复素材不存在：%s" % raw)
    return target.relative_to(root).as_posix()


# 「场景」动作 2026-12 已从关键词回复下线（用户：「回复中把场景切换去掉」；礼物动作仍保留）：
# 老库里 audio 可能还存着 'scene:<场景 id>'。读出来一律当「没配素材」，命中就回到文本回复，
# 界面上也不会再出现「音频 · scene:S2」这种假素材；下次保存（audio=''）会把库里那条一起清干净。
_LEGACY_SCENE_PREFIX = "scene:"


def _keyword_audio(audio: Any) -> str:
    raw = str(audio or "")
    return "" if raw.strip().lower().startswith(_LEGACY_SCENE_PREFIX) else raw


# 关键词规则的进程内缓存：每条弹幕都要查一次关键词，而规则只在主播改设置时才变。
# 所有写入口（`_keyword_write` / `delete_keyword` / `rename_keyword` / `import_keywords`）
# 都会调 `keyword_cache_clear()` 立刻失效；另加 2 秒 TTL 兜住「别处直接调 db.keyword_put」的写入。
_KEYWORD_CACHE: dict[str, Any] = {"at": 0.0, "rules": []}
_KEYWORD_TTL = 2.0


def keyword_cache_clear() -> None:
    """关键词规则变了：清掉进程内缓存（下一次 `keyword_rules()` 重新读库）。"""
    _KEYWORD_CACHE["at"] = 0.0
    _KEYWORD_CACHE["rules"] = []


def _keyword_write(keyword: str, mode: str, text: str, audio: str = "") -> None:
    mode = mode if mode in KEYWORD_MODES else "contains"
    db.keyword_put(keyword, mode, text, audio=_clean_audio(audio))
    _mirror_write("keyword", _keyword_name(keyword, mode), text)
    keyword_cache_clear()


# ── 对外 ──
def list_files(kind: str) -> list[dict[str, Any]]:
    _ensure_dir(kind)
    if kind == "keyword":
        items = []
        for row in db.keyword_rows():
            item = _item(_keyword_name(row["keyword"], row["mode"]), row["reply"], row["updated_at"])
            item["audio"] = _keyword_audio(row.get("audio"))
            items.append(item)
        return items
    return [_item(row["name"], row["content"], row["updated_at"]) for row in db.library_rows(kind)]


def get_file(kind: str, name: str) -> dict[str, Any]:
    _ensure_dir(kind)
    if kind == "keyword":
        keyword, mode = parse_keyword_name(_strip_txt(name))
        row = db.keyword_get(keyword, mode)
        text = row["reply"] if row else ""
        return {"name": _keyword_name(keyword, mode), "text": text,
                "lines": split_lines(text), "audio": _keyword_audio(row.get("audio")) if row else "",
                "exists": row is not None}
    stem = _existing_name(kind, name) or _file_stem(name)
    row = db.library_get(kind, stem)
    text = row["content"] if row else ""
    return {"name": stem, "text": text, "lines": split_lines(text), "exists": row is not None}


def save_file(kind: str, name: str, text: str, audio: str = "") -> dict[str, Any]:
    _ensure_dir(kind)
    if kind == "keyword":
        keyword, mode = parse_keyword_name(_strip_txt(name))
        if not keyword.strip():
            raise ValueError("名称不能为空")
        _keyword_write(keyword, mode, text, audio)
        logger.info("已保存关键词 {}（{} 行）", _keyword_name(keyword, mode), len(split_lines(text)))
        return get_file(kind, _keyword_name(keyword, mode))
    stem = _file_stem(name)
    db.library_put(kind, stem, text)
    _mirror_write(kind, stem, text)
    logger.info("已保存素材 {}/{}（{} 行）", kind, stem, len(split_lines(text)))
    return get_file(kind, stem)


def delete_file(kind: str, name: str) -> bool:
    _ensure_dir(kind)
    if kind == "keyword":
        keyword, mode = parse_keyword_name(_strip_txt(name))
        ok = db.keyword_delete(keyword, mode)
        keyword_cache_clear()
        _mirror_delete("keyword", _keyword_name(keyword, mode))
        if ok:
            logger.info("已删除关键词 {}", _keyword_name(keyword, mode))
        return ok
    stem = _existing_name(kind, name)
    if stem is None:
        logger.info("跳过删除：素材 {}/{} 不存在", kind, name)
        return False
    ok = db.library_delete(kind, stem)
    _mirror_delete(kind, stem)
    if ok:
        if kind == "script":
            # 话术文件没了，合成记录也没意义，一起清掉，免得界面留幽灵行
            db.script_record_delete(stem)
            # 这个话术的音频素材是它的附属物，一起删；直接 rmtree 不报错（可能压根没有）
            shutil.rmtree(script_audio_dir(stem), ignore_errors=True)
        logger.info("已删除素材 {}/{}", kind, stem)
    return ok


def rename_keyword(keyword: str, mode: str, new_keyword: str, new_mode: str) -> bool:
    """编辑关键词时改了「关键词 / 匹配模式」：把库里那条原地改名（created_at 不丢），再把 txt 镜像跟着挪。

    存在的理由：`PUT /keywords` 是按 (keyword, mode) upsert，改名就等于另插一条，旧的那条还留着
    —— 用户编辑完看到「多了一条记录」。目标 (new_keyword, new_mode) 已存在时抛 FileExistsError。
    """
    mode = mode if mode in KEYWORD_MODES else "contains"
    new_mode = new_mode if new_mode in KEYWORD_MODES else "contains"
    name = str(keyword or "").strip()
    new_name = str(new_keyword or "").strip()
    if not new_name:
        raise ValueError("名称不能为空")
    if name == new_name and mode == new_mode:
        return True
    if not name:
        return False
    if db.keyword_get(name, mode) is None:
        raise FileNotFoundError(f"关键词不存在：{name}")
    db.keyword_rename(name, mode, new_name, new_mode)   # 目标已存在时抛 FileExistsError
    keyword_cache_clear()
    _mirror_delete("keyword", _keyword_name(name, mode))
    row = db.keyword_get(new_name, new_mode)
    _mirror_write("keyword", _keyword_name(new_name, new_mode), row["reply"] if row else "")
    return True


def rename_file(kind: str, name: str, new_name: str) -> dict[str, Any]:
    _ensure_dir(kind)
    if kind == "keyword":
        keyword, mode = parse_keyword_name(_strip_txt(name))
        new_keyword, new_mode = parse_keyword_name(_strip_txt(new_name))
        if not new_keyword.strip():
            raise ValueError("名称不能为空")
        if db.keyword_get(keyword, mode) is None:
            raise FileNotFoundError(f"文件不存在：{name}")
        db.keyword_rename(keyword, mode, new_keyword, new_mode)
        _mirror_delete("keyword", _keyword_name(keyword, mode))
        row = db.keyword_get(new_keyword, new_mode)
        _mirror_write("keyword", _keyword_name(new_keyword, new_mode), row["reply"] if row else "")
        return get_file(kind, _keyword_name(new_keyword, new_mode))
    stem = _existing_name(kind, name)
    if stem is None:
        raise FileNotFoundError(f"文件不存在：{name}")
    new_stem = _file_stem(new_name)
    db.library_rename(kind, stem, new_stem)   # 目标已存在时抛 FileExistsError
    if kind == "script":
        # 改名后合成记录跟着走（音色/状态不丢），否则界面会把新文件当成「未合成」
        db.script_record_rename(stem, new_stem)
        src, dst = script_audio_dir(stem), script_audio_dir(new_stem)
        try:
            if src.is_dir() and not dst.exists():
                src.rename(dst)
            elif src.is_dir():
                logger.warning("话术素材目录 {} 已存在，未随改名迁移", dst.name)
        except OSError as exc:  # 文件被占用 / 跨盘：素材留在旧目录，别让改名整体失败
            logger.warning("话术素材目录改名失败 {}→{}：{}", src.name, dst.name, exc)
    row = db.library_get(kind, new_stem)
    _mirror_delete(kind, stem)
    _mirror_write(kind, new_stem, row["content"] if row else "")
    return get_file(kind, new_stem)


def all_lines(kind: str) -> list[str]:
    """汇总某个库里所有条目的非空行 —— 话术循环 / 播报候选取材用。"""
    lines: list[str] = []
    for item in list_files(kind):
        lines.extend(item["lines"])
    return lines


# ── 播报回复：固定五类，条目名固定 ──
def ensure_defaults() -> None:
    """首次运行铺一份默认素材（写库 + 镜像），避免界面上一片空白。"""
    for kind in LIBRARIES:
        _ensure_dir(kind)
    for key in BROADCAST_TYPES:
        label = BROADCAST_TYPES[key]
        if db.library_get("broadcast", label) is None:
            db.library_put("broadcast", label, DEFAULT_BROADCAST_TEXT.get(key, "") + "\n")
            _mirror_write("broadcast", label, DEFAULT_BROADCAST_TEXT.get(key, "") + "\n")



# ── 关键词回复：文件名 = 关键词，后缀 = 匹配模式（老约定，导入/导出时用） ──
def parse_keyword_name(stem: str) -> tuple[str, str]:
    for mode, suffix in KEYWORD_SUFFIX.items():
        if suffix and stem.endswith(suffix):
            return stem[: -len(suffix)], mode
    return stem, "contains"


def keyword_rules() -> list[KeywordRule]:
    """当前生效的关键词规则（带进程内缓存，热路径上别每条弹幕都读一遍库）。"""
    now = time.time()
    cached = _KEYWORD_CACHE["rules"]
    if cached and (now - float(_KEYWORD_CACHE["at"] or 0.0)) < _KEYWORD_TTL:
        return list(cached)
    rules: list[KeywordRule] = []
    for row in db.keyword_rows():
        keyword = str(row["keyword"] or "").strip()
        if not keyword:
            continue
        lines = split_lines(row["reply"])
        rules.append(KeywordRule(
            keyword=keyword,
            mode=row["mode"] if row["mode"] in KEYWORD_MODES else "contains",
            reply="\n".join(lines),
            replies=lines,
            audio=_keyword_audio(row.get("audio")),
            enabled=bool(row["enabled"]),
            priority=int(row["weight"] or 3),
            play_voice=True,
        ))
    _KEYWORD_CACHE["at"] = now
    _KEYWORD_CACHE["rules"] = rules
    return list(rules)


def save_keyword(keyword: str, text: str, mode: str = "contains", audio: str = "") -> dict[str, Any]:
    r"""存关键词：匹配式原样入库（正则里的 | * \d 都要保留），只在 txt 镜像名上清洗。
    audio 非空时命中直接播这个音频文件（相对 data 的路径），不做文本转语音。"""
    mode = mode if mode in KEYWORD_MODES else "contains"
    name = str(keyword or "").strip()
    if not name:
        raise ValueError("名称不能为空")
    return save_file("keyword", _keyword_name(name, mode), text, audio)


def delete_keyword(keyword: str, mode: str = "contains") -> bool:
    mode = mode if mode in KEYWORD_MODES else "contains"
    name = str(keyword or "").strip()
    if not name:
        return False
    return delete_file("keyword", _keyword_name(name, mode))

# ── 关键词规则包：导出 / 导入（换机、分享规则包用） ──
KEYWORD_PACK_KIND = "livestream-keyword-rules"


def export_keywords() -> dict[str, Any]:
    """把库里的关键词规则导成可读 JSON 包（回复内容、模式、启用状态、优先级）。

    冷却时间只存在配置里（cfg.keyword_rules），由接口层补，service 不反向依赖 runtime。
    """
    rules: list[dict[str, Any]] = []
    for row in db.keyword_rows():
        keyword = str(row["keyword"] or "").strip()
        if not keyword:
            continue
        rules.append({
            "keyword": keyword,
            "mode": row["mode"] if row["mode"] in KEYWORD_MODES else "contains",
            "replies": split_lines(row["reply"]),
            "audio": _keyword_audio(row.get("audio")),
            "enabled": bool(row["enabled"]),
            "priority": int(row["weight"] or 3),
        })
    return {
        "app": "livestream",
        "kind": KEYWORD_PACK_KIND,
        "version": 1,
        "exported": time.strftime("%Y-%m-%d %H:%M:%S"),
        "count": len(rules),
        "rules": rules,
    }


def _pack_text(raw: dict[str, Any]) -> str:
    """规则包里的回复内容：replies / lines 数组优先，其次 text 字符串。"""
    for key in ("replies", "lines"):
        items = raw.get(key)
        if isinstance(items, (list, tuple)):
            rows = [str(row).strip() for row in items if str(row).strip()]
            if rows:
                return "\n".join(rows)
    text = raw.get("text")
    return text if isinstance(text, str) else ""


def import_keywords(items: Any, *, overwrite: bool = True) -> dict[str, Any]:
    """导入关键词规则包：按 (关键词, 模式) 合并，返回 新增/覆盖/跳过 统计。

    只合并、不清空重建——主播手工调过的规则不该被一个旧包抹掉。
    """
    if isinstance(items, dict):
        items = items.get("rules") or []
    if not isinstance(items, (list, tuple)):
        raise ValueError("规则包格式不对：需要 rules 数组")
    added = updated = skipped = 0
    for raw in items:
        if not isinstance(raw, dict):
            skipped += 1
            continue
        keyword = str(raw.get("keyword") or "").strip()
        text = _pack_text(raw).strip()
        audio = _keyword_audio(raw.get("audio")).strip()
        # AI 即兴动作允许文本 / 音频都为空（纯靠 AI 现写），导入时不能当成空规则跳过
        action = str(raw.get("action_type") or "").strip().lower()
        if not keyword or (not text and not audio and action != "ai"):
            skipped += 1
            continue
        mode = str(raw.get("mode") or "contains")
        mode = mode if mode in KEYWORD_MODES else "contains"
        exists = db.keyword_get(keyword, mode) is not None
        if exists and not overwrite:
            skipped += 1
            continue
        ok = db.keyword_put(
            keyword,
            mode,
            text,
            enabled=bool(raw.get("enabled", True)),
            weight=int(raw.get("priority") or 3),
            overwrite=True,
            audio=audio,
        )
        if not ok:
            skipped += 1
            continue
        # txt 镜像跟着刷新，保证「打开关键词文件夹」看到同一份内容
        _mirror_write("keyword", _keyword_name(keyword, mode), text)
        keyword_cache_clear()
        if exists:
            updated += 1
        else:
            added += 1
    logger.info("关键词规则导入完成：新增 {}，覆盖 {}，跳过 {}", added, updated, skipped)
    return {"added": added, "updated": updated, "skipped": skipped, "total": added + updated}


# ── 知识 / 话术检索（AI 回复增强） ──
_KNOWLEDGE_KINDS = ("broadcast", "script")


def _bigrams(text: str) -> set[str]:
    """中文按 2-gram 切（不依赖分词库），英文/数字按连续片段。"""
    raw = re.sub(r"\s+", "", str(text or "").lower())
    out: set[str] = set()
    if not raw:
        return out
    if len(raw) < 2:
        return {raw}
    for i in range(len(raw) - 1):
        out.add(raw[i:i + 2])
    return out


def knowledge_search(query: str, top: int = 3, *,
                     kinds: tuple[str, ...] = _KNOWLEDGE_KINDS) -> list[dict[str, Any]]:
    """在播报回复 / 直播话术里检索和观众提问最相关的条目。

    纯本地检索（字符 2-gram 重合度）：读不到库 / 没命中都返回 []，AI 链路照常走。
    """
    q = _bigrams(query)
    if not q:
        return []
    scored: list[dict[str, Any]] = []
    for kind in kinds:
        for row in db.library_rows(kind):
            name = str(row.get("name") or "")
            content = str(row.get("content") or "").strip()
            if not content and not name:
                continue
            blob = _bigrams(name + "\n" + content)
            overlap = len(q & blob)
            if overlap <= 0:
                continue
            # 名称命中权重更高（主播常按商品/话题命名话术），再按重合占比排序
            name_hit = len(_bigrams(name) & q)
            score = overlap + name_hit * 2
            lines = split_lines(content)
            best = ""
            best_score = -1
            for line in lines:
                line_score = len(_bigrams(line) & q)
                if line_score > best_score:
                    best_score = line_score
                    best = line
            scored.append({
                "kind": kind,
                "name": name,
                "text": (best or (lines[0] if lines else content))[:400],
                "score": score,
            })
    scored.sort(key=lambda it: (-int(it["score"]), it["name"]))
    return scored[:max(1, int(top or 3))]


def retrieve_knowledge(query: str, top: int = 3, max_chars: int = 800) -> str:
    """拼成给 AI 的系统提示词片段；没有可用知识时返回空串（不污染提示词）。"""
    items = knowledge_search(query, top=top)
    if not items:
        return ""
    budget = max(120, int(max_chars or 800))
    lines: list[str] = []
    used = 0
    for item in items:
        label = "话术" if item["kind"] == "script" else "知识"
        line = f"- [{label}] {item['name']}：{item['text']}"
        if used + len(line) > budget:
            if not lines:
                lines.append(line[:budget])
            break
        lines.append(line)
        used += len(line)
    if not lines:
        return ""
    return "\n【直播间知识/话术参考】\n" + "\n".join(lines) + "\n回答时优先按上面的资料，资料里没有的不要编造。"

