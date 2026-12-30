# -*- coding: UTF-8 -*-
"""内容寻址缓存共享（第四步：data/cache/audio、data/cache/video 可共享/可复制）。

缓存文件名本身就是内容的 SHA-1（TTS 音频 40 位 hex.wav、数字人预合成片 40 位 hex.mp4，
预合成片的同名 .json 是它的说明）。因此共享方式很朴素：拉一份 manifest，按文件名取/传，
落盘前重新算 SHA-1 核对——同名不同内容直接拒绝，不会悄悄覆盖成坏缓存。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from src.config import AUDIO_CACHE_DIR, VIDEO_CACHE_DIR

CACHE_KINDS = ("audio", "video")
ALLOWED_SUFFIXES = (".wav", ".mp4", ".json")
CONTENT_SUFFIXES = (".wav", ".mp4")   # 文件名 = 内容的 sha1
META_SUFFIX = ".json"                  # 与所属内容同名，不能拿文件名核对它自己的 sha1
MAX_INSTALL_BYTES = 512 * 1024 * 1024
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")
_HASH_NAME_RE = re.compile(r"^[0-9a-f]{40}\.(wav|mp4|json)$")


class CacheShareError(ValueError):
    """缓存共享入参/校验失败（视图层转成 400 即可）。"""


def sha1_bytes(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()


class CacheStore:
    def __init__(self, dirs: dict[str, Path] | None = None) -> None:
        self._dirs: dict[str, Path] = dict(dirs) if dirs else {
            "audio": Path(AUDIO_CACHE_DIR),
            "video": Path(VIDEO_CACHE_DIR),
        }
        self._lock = threading.RLock()

    # ── 校验 ──
    def _kind(self, kind: Any) -> str:
        key = str(kind or "").strip().lower()
        if key not in self._dirs:
            raise CacheShareError("未知的缓存类型：%s（支持 %s）" % (key or "（空）", "、".join(self._dirs)))
        return key

    @staticmethod
    def _check_name(name: Any) -> str:
        text = str(name or "").strip()
        if not text:
            raise CacheShareError("缓存文件名不能为空")
        if not _SAFE_NAME_RE.match(text) or "/" in text or "\\" in text or ".." in text:
            raise CacheShareError("缓存文件名不合法：只允许裸文件名（字母数字 . _ -）")
        if not text.lower().endswith(ALLOWED_SUFFIXES):
            raise CacheShareError("缓存文件类型不支持：只允许 " + " / ".join(ALLOWED_SUFFIXES))
        if text.lower().endswith(".part"):
            raise CacheShareError("缓存文件名不合法：.part 是临时文件")
        return text

    def _dir(self, kind: Any) -> tuple[str, Path]:
        key = self._kind(kind)
        path = Path(self._dirs[key])
        return key, path

    def _path(self, kind: Any, name: Any) -> tuple[str, str, Path]:
        key, base = self._dir(kind)
        clean = self._check_name(name)
        path = base / clean
        # 双保险：即使规则以后放宽，也绝不允许解析结果跑出缓存目录
        try:
            if path.resolve().parent != base.resolve():
                raise CacheShareError("缓存文件名不合法：不允许目录穿越")
        except OSError:
            raise CacheShareError("缓存路径解析失败")
        return key, clean, path

    # ── 读 ──
    def get_path(self, kind: Any, name: Any) -> Path:
        key, clean, path = self._path(kind, name)
        if not path.is_file():
            raise CacheShareError("缓存文件不存在：%s/%s" % (key, clean))
        return path

    def manifest(self, kind: Any = "") -> dict[str, Any]:
        key = self._kind(kind) if str(kind or "").strip() else ""
        wanted = [key] if key else list(self._dirs.keys())
        items: list[dict[str, Any]] = []
        with self._lock:
            for name in wanted:
                base = Path(self._dirs[name])
                if not base.is_dir():
                    continue
                for path in sorted(base.iterdir()):
                    if not path.is_file():
                        continue
                    clean = path.name
                    if not _SAFE_NAME_RE.match(clean) or not clean.lower().endswith(ALLOWED_SUFFIXES):
                        continue
                    try:
                        st = path.stat()
                    except OSError:
                        continue
                    stem = path.stem
                    suffix = path.suffix.lower()
                    items.append({
                        "kind": name,
                        "name": clean,
                        "stem": stem,
                        "suffix": suffix,
                        "contentAddressed": bool(re.fullmatch(r"[0-9a-f]{40}", stem)
                                                 and suffix in CONTENT_SUFFIXES),
                        "size": int(st.st_size),
                        "mtime": round(float(st.st_mtime), 3),
                    })
        total = sum(int(item["size"]) for item in items)
        return {
            "ok": True,
            "kind": key,
            "count": len(items),
            "bytes": total,
            "items": items,
            "generatedAt": round(time.time(), 3),
        }

    def stats(self) -> dict[str, Any]:
        with self._lock:
            per_kind: dict[str, dict[str, int]] = {}
            total_count = 0
            total_bytes = 0
            for name, base in self._dirs.items():
                count = 0
                size = 0
                if Path(base).is_dir():
                    for path in Path(base).iterdir():
                        if not path.is_file():
                            continue
                        if not _SAFE_NAME_RE.match(path.name) or not path.name.lower().endswith(ALLOWED_SUFFIXES):
                            continue
                        try:
                            size += int(path.stat().st_size)
                        except OSError:
                            continue
                        count += 1
                per_kind[name] = {"count": count, "bytes": size}
                total_count += count
                total_bytes += size
        return {"count": total_count, "bytes": total_bytes, "byKind": per_kind}

    # ── 写 ──
    def install(self, kind: Any, name: Any, data: bytes) -> dict[str, Any]:
        """校验后原子落盘。

        .wav / .mp4 必须「文件名 stem == sha1(内容)」；.json 是内容寻址资源的同名说明，
        只要求同样 40 位 hex 的 stem 并且是合法 JSON（它自己的 sha1 不可能等于文件名）。
        """
        key, clean, path = self._path(kind, name)
        if not isinstance(data, (bytes, bytearray)):
            raise CacheShareError("缓存内容必须是二进制数据")
        raw = bytes(data)
        if len(raw) > MAX_INSTALL_BYTES:
            raise CacheShareError("缓存文件太大（上限 %d MB）" % (MAX_INSTALL_BYTES // (1024 * 1024)))
        suffix = path.suffix.lower()
        if suffix in CONTENT_SUFFIXES:
            if not re.fullmatch(r"[0-9a-f]{40}", path.stem):
                raise CacheShareError("共享缓存的文件名必须是 40 位 sha1：" + clean)
            digest = sha1_bytes(raw)
            if digest != path.stem:
                raise CacheShareError(
                    "内容校验失败：文件名是 %s，实际 sha1 是 %s" % (path.stem, digest))
        else:
            if not re.fullmatch(r"[0-9a-f]{40}", path.stem):
                raise CacheShareError("共享缓存说明文件必须与 40 位 sha1 资源同名：" + clean)
            try:
                json.loads(raw.decode("utf-8"))
            except Exception as exc:  # noqa: BLE001
                raise CacheShareError("缓存说明文件不是合法 JSON：%s" % exc)
        base = path.parent
        base.mkdir(parents=True, exist_ok=True)
        tmp = base / ("." + clean + "." + uuid.uuid4().hex[:8] + ".part")
        try:
            tmp.write_bytes(raw)
            os.replace(tmp, path)
        finally:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
        return {
            "ok": True,
            "kind": key,
            "name": clean,
            "size": len(raw),
            "sha1": sha1_bytes(raw),
            "contentAddressed": bool(suffix in CONTENT_SUFFIXES),
        }
