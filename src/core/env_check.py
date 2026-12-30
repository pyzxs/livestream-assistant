# -*- coding: UTF-8 -*-
"""运行环境自检：受限令牌 / 沙箱、子进程管道、麦克风、自带运行时。

客户端有三类能力其实依赖「正常的用户桌面」：

1. 网页采集（抖音 / 视频号 / 淘宝 / 美团 / 快手 / 小红书 / 京东）要 Playwright 起 `node.exe` 子进程，
   并且要给这个子进程接 stdout/stderr 管道；
2. 音频回避要能打开麦克风；
3. 音频转码 / 音画同步 / 网页采集还各需要一个随包发出去的二进制
   （`vendor\ffmpeg\ffmpeg.exe`、`vendor\ffmpeg\ffplay.exe`、内置 Chromium），
   安装包漏了它们，主播机上就会「能启动但播不出声」「音画同步打不开」。

在沙箱 / 容器 / 受限用户令牌里，这两件事会以很晦涩的方式失败，例如
`[WinError 5] 拒绝访问`、`[WinError 50] 不支持该请求`、`Error querying device -1`，
主播和客服都看不出下一步该做什么。所以启动时先探测一次，把结论落到
日志（界面「运行日志」页可见）与 `GET /api/env`，采集报错时也能据此
区分「环境不允许」和「配置写错了」。

自检只做只读探测：读一次自己的进程令牌、起一个 `cmd /c exit`、枚举一次音频设备、
看一眼三个自带二进制在不在（外加读一次 `ffmpeg -version`）；
结果缓存 60 秒，`force=True` 可强制重测。
"""
from __future__ import annotations

import asyncio
import io
import os
import sys
import time
from typing import Any

from loguru import logger

from src.core.proc import hidden_kwargs

# 完整性级别的 RID（令牌里的 S-1-16-<rid>）：4096 低、8192 中、12288 高、16384 系统
INTEGRITY_NAMES: dict[int, str] = {
    0x0000: "untrusted",
    0x1000: "low",
    0x2000: "medium",
    0x3000: "high",
    0x4000: "system",
}
# 低于 medium 说明进程被降权了：正常双击启动是 medium，沙箱/容器/受限令牌才会是 low。
MIN_NORMAL_RID = 0x2000

PROBE_TTL = 60.0  # 自检结果缓存时长（秒）
CHILD_PROBE_TIMEOUT = 8.0  # 起子进程探测的超时（秒）

_CACHE: dict[str, Any] = {"report": None, "at": 0.0}


# ── 1. 进程令牌：是不是被降权进了沙箱 ──
def integrity_info() -> dict[str, Any]:
    """读当前进程令牌的完整性级别；非 Windows / 读不到时返回 unknown（不算异常）。"""
    unknown: dict[str, Any] = {"level": "unknown", "rid": None, "restricted": False}
    if os.name != "nt":
        return unknown
    try:
        import ctypes
        from ctypes import wintypes

        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        # 显式声明原型：不写 argtypes 时 ctypes 按 32 位 int 传参，
        # GetCurrentProcess() 的伪句柄 -1 会被截断，OpenProcessToken 直接报 ERROR_INVALID_HANDLE。
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        advapi32.OpenProcessToken.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)
        ]
        advapi32.OpenProcessToken.restype = wintypes.BOOL
        advapi32.GetTokenInformation.argtypes = [
            wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        advapi32.GetTokenInformation.restype = wintypes.BOOL
        advapi32.GetSidSubAuthorityCount.argtypes = [ctypes.c_void_p]
        advapi32.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
        advapi32.GetSidSubAuthority.argtypes = [ctypes.c_void_p, wintypes.DWORD]
        advapi32.GetSidSubAuthority.restype = ctypes.POINTER(wintypes.DWORD)

        token = wintypes.HANDLE()
        if not advapi32.OpenProcessToken(
            kernel32.GetCurrentProcess(), 0x0008, ctypes.byref(token)  # TOKEN_QUERY
        ):
            return unknown
        try:
            size = wintypes.DWORD(0)
            advapi32.GetTokenInformation(token, 0x19, None, 0, ctypes.byref(size))  # TokenIntegrityLevel
            if not size.value:
                return unknown
            buf = ctypes.create_string_buffer(size.value)
            if not advapi32.GetTokenInformation(token, 0x19, buf, size, ctypes.byref(size)):
                return unknown
            # SID_AND_ATTRIBUTES { PSID Sid; DWORD Attributes; }
            sid = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0]
            if not sid:
                return unknown
            count = advapi32.GetSidSubAuthorityCount(sid)[0]
            rid = int(advapi32.GetSidSubAuthority(sid, count - 1)[0])
        finally:
            kernel32.CloseHandle(token)
        return {
            "level": INTEGRITY_NAMES.get(rid & 0xF000, "custom"),
            "rid": rid,
            "restricted": rid < MIN_NORMAL_RID,
        }
    except Exception as exc:  # noqa: BLE001 - 自检自身不许影响启动
        logger.debug(f"读取进程完整性级别失败（忽略）：{exc}")
        return unknown


# ── 2. 子进程管道：Playwright 起 node.exe 的必经之路 ──
def _probe_executable() -> str | None:
    """挑一个一定能用的系统程序做探测，绝不拿本进程自己当目标（打包后那会再起一个客户端）。"""
    if os.name == "nt":
        root = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"
        exe = os.path.join(root, "System32", "cmd.exe")
    else:
        exe = "/bin/sh"
    return exe if os.path.exists(exe) else None


def playwright_stderr() -> int | None:
    """Playwright 起 node.exe 时交给子进程的 ``stderr`` 参数（与它内部逻辑一致）。

    source: ``playwright/_impl/transport.py::_get_stderr_fileno`` ——
    先用 ``hasattr(sys.stderr, "closed")`` 判断「这是不是个真文件」，
    再取 ``sys.stderr.fileno()``；都拿不到才退回 ``None``（= 复制继承来的
    ``STD_ERROR_HANDLE``，受限环境里就是那个 ``[WinError 50]``）。

    自检必须按这个真实取值去探测，不能写死 ``stderr=None``：
    打包版换上 ``TeeWriter`` 之后走的是 ``fileno()`` 分支，写死 None 会让自检
    再次和真实采集分叉（一边报错一边「通过」，或者反过来）。
    """
    stream = getattr(sys, "stderr", None)
    try:
        if stream is None or not hasattr(stream, "closed") or stream.closed:
            return None
        return int(stream.fileno())
    except (NotImplementedError, AttributeError, io.UnsupportedOperation, OSError, ValueError):
        fallback = getattr(sys, "__stderr__", None)
        try:
            return int(fallback.fileno()) if fallback else None
        except (NotImplementedError, AttributeError, io.UnsupportedOperation, OSError, ValueError):
            return None


async def check_child_process(timeout: float = CHILD_PROBE_TIMEOUT) -> dict[str, Any]:
    """按 Playwright 起 node.exe 的方式起一个带管道的子进程：起得来才可能跑网页采集。

    **stdio 必须和 Playwright 一致**，否则自检会撒谎（线上真踩过）：
    `playwright/_impl/transport.py` 传的是 ``stdin/out=PIPE`` + ``stderr=_get_stderr_fileno()``
    （拿到 ``fileno()`` 就交真实句柄，没有才退回继承 STD_ERROR_HANDLE）。以前这里显式传
    ``stderr=PIPE``，等于自己新建一个管道，永远成功；真实采集却死在「复制继承来的
    STD_ERROR_HANDLE」上（``[WinError 50] 不支持该请求``），自检报「通过」，采集无限重试。
    现在统一走 ``playwright_stderr()``，两条路取值完全一致。
    """
    exe = _probe_executable()
    if not exe:
        return {"ok": False, "error": "找不到可用于探测的系统程序", "exit_code": None}
    args = [exe, "/c", "exit", "0"] if os.name == "nt" else [exe, "-c", "exit 0"]
    # 2026-12-16 用户日志：asyncio.create_subprocess_exec 在 Windows 上同步走 CreateProcess，
    # 留在事件循环里会卡 1 秒。这里只是一次性探测，放到 worker 线程自己的事件循环里跑：
    # 仍然用 asyncio 子进程（命名管道 + Playwright 同款 stdio），探测结果才和真实采集一致，
    # 但 CreateProcess 不再堵主事件循环。
    return await asyncio.to_thread(_run_child_probe, args, timeout)


def _run_child_probe(args: list[str], timeout: float) -> dict[str, Any]:
    """在 worker 线程里跑一次 asyncio 子进程探测；返回值结构和 check_child_process 一致。"""
    return asyncio.run(_probe_child_process(args, timeout))


async def _probe_child_process(args: list[str], timeout: float) -> dict[str, Any]:
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            # 和 Playwright 完全一致：有 fileno 就交真实句柄，没有才是 None（见 docstring）
            stderr=playwright_stderr(),
            # 探测本身也会起 cmd.exe：不加这个，打包版每次启动/自检都黑闪一下
            **hidden_kwargs(),
        )
        await asyncio.wait_for(proc.communicate(), timeout)
        return {"ok": proc.returncode == 0, "error": "" if proc.returncode == 0 else f"退出码 {proc.returncode}",
                "exit_code": proc.returncode}
    except asyncio.TimeoutError:
        if proc is not None:
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass
        return {"ok": False, "error": f"子进程 {timeout:.0f} 秒内没有退出", "exit_code": None}
    except Exception as exc:  # noqa: BLE001 - WinError 5 / 50 都在这里
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "exit_code": None}


# ── 3. 麦克风：有没有能打开的输入设备 ──
def _input_devices(raw: list[Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for idx, dev in enumerate(raw):
        try:
            channels = int(dev.get("max_input_channels") or 0)
        except Exception:  # noqa: BLE001
            channels = 0
        if channels > 0:
            out.append({"index": idx, "name": str(dev.get("name", "")), "channels": channels})
    return out


def check_audio_input() -> dict[str, Any]:
    """枚举输入设备。默认设备是 -1（没有默认）不算失败——采集时会自动挑一个可用的。"""
    empty: dict[str, Any] = {"ok": False, "error": "sounddevice 不可用", "inputs": [],
                             "default_input": None, "note": ""}
    try:
        import sounddevice as sd
    except Exception as exc:  # noqa: BLE001 - 缺依赖时客户端仍要能跑
        return {**empty, "error": f"导入 sounddevice 失败：{exc}"}
    try:
        raw = list(sd.query_devices())
        default = tuple(sd.default.device or ())
    except Exception as exc:  # noqa: BLE001
        return {**empty, "error": f"枚举音频设备失败：{type(exc).__name__}: {exc}"}

    inputs = _input_devices(raw)
    default_in = int(default[0]) if default else -1
    default_ok = 0 <= default_in < len(raw) and int(raw[default_in].get("max_input_channels") or 0) > 0
    note = ""
    if inputs and not default_ok:
        note = f"系统没有默认输入设备，采集时自动选用 #{inputs[0]['index']} {inputs[0]['name']}".strip()
    return {
        "ok": bool(inputs),
        "error": "" if inputs else "系统里没有可用的输入设备（麦克风）",
        "inputs": inputs,
        "default_input": default_in if default_ok else None,
        "note": note,
    }


# ── 4. 自带运行时：ffmpeg / ffplay / 内置 Chromium ──
def check_runtime(with_version: bool = True) -> dict[str, Any]:
    """看一眼三个「装完即用」的二进制：转码 ffmpeg、播放 ffplay、采集 Chromium。

    只读路径 + 可选读一次 `ffmpeg -version`（受限环境里子进程起不来时它会安静地
    返回空串，不算失败）。任何一项缺失都不影响客户端启动，只是对应功能不可用，
    所以这里只报事实，怎么解释交给 `collect_issues()`。
    """
    out: dict[str, Any] = {
        "ffmpeg": "", "ffplay": "",
        "ffmpegBundled": False, "ffplayBundled": False, "ffmpegVersion": "",
        "browser": "", "browserBundled": False,
        "ok": False,
    }
    try:
        from src.core import ffmpeg as ff

        info = ff.describe() if with_version else {
            "ffmpeg": ff.find_ffmpeg() or "", "ffplay": ff.find_ffplay() or "",
            "ffmpegBundled": ff.is_bundled(ff.find_ffmpeg()),
            "ffplayBundled": ff.is_bundled(ff.find_ffplay()),
            "ffmpegVersion": "",
        }
        for key in ("ffmpeg", "ffplay", "ffmpegBundled", "ffplayBundled", "ffmpegVersion"):
            out[key] = info.get(key, out[key])
    except Exception as exc:  # noqa: BLE001 - 自检自身不许影响启动
        logger.debug(f"检测 ffmpeg/ffplay 失败（忽略）：{exc}")
    try:
        from src.utils.sources import cdp

        # find_browser 的第一优先级就是内置内核，所以内置在不在 = 包里带没带
        bundled = cdp.bundled_browser()
        out["browserBundled"] = bundled is not None
        out["browser"] = str(bundled or cdp.find_browser(headless=True) or "")
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"检测浏览器内核失败（忽略）：{exc}")
    out["ok"] = bool(out["ffmpeg"] and out["ffplay"] and out["browser"])
    return out


# ── 5. 汇总 ──
def collect_issues(report: dict[str, Any]) -> list[dict[str, str]]:
    """把自检结果翻成「一句结论 + 一句怎么办」，日志和接口都用它。"""
    issues: list[dict[str, str]] = []
    integrity = report.get("integrity") or {}
    restricted = bool(integrity.get("restricted"))
    if restricted:
        issues.append({
            "key": "sandbox",
            "message": f"客户端跑在受限令牌里（完整性级别 {integrity.get('level')}，正常双击是 medium）",
            "hint": ("这种环境不放行 Playwright 起 node.exe 的带管道子进程，Chromium 连自己的"
                     "进程间通道都建不起来（platform_channel 拒绝访问 0x5），所以网页采集与"
                     "协议直连都会直接报错停下、不再重试，麦克风也可能拿不到；"
                     "请完全退出客户端（含托盘）后从桌面用普通用户启动，"
                     "容器/沙箱里请改用「外部推送」推进弹幕。"),
        })
    child = report.get("child_process") or {}
    if not child.get("ok"):
        detail = str(child.get("error") or "原因未知")
        issues.append({
            "key": "child_process",
            "message": f"浏览器内核起不来：无法创建带管道的子进程（{detail}）",
            "hint": ("受限环境里加白名单、改权限都没用：请换普通用户（桌面）启动；"
                     "网页采集会自动退到 CDP 直连，再不行改用「外部推送」推进弹幕。"
                     if restricted else
                     "Playwright 靠它启动 node.exe；网页采集会自动改走 CDP 直连（系统 Chrome/Edge）。"
                     "请先完全退出客户端（托盘也要退）再从桌面重新启动；"
                     "仍不行再查安全软件拦截与客户端目录的执行权限。"),
        })
    audio = report.get("audio") or {}
    if not audio.get("ok"):
        detail = str(audio.get("error") or "没有可用的输入设备")
        issues.append({
            "key": "audio",
            "message": f"麦克风不可用（{detail}）",
            "hint": ("音频回避（说话时压低播报音量）会自动停用，播报本身不受影响；"
                     "插好麦克风后在控制台「音频」里选输入设备，或检查系统隐私设置是否允许麦克风。"),
        })
    runtime = report.get("runtime") or {}
    if runtime:
        if not runtime.get("ffmpeg"):
            issues.append({
                "key": "ffmpeg",
                "message": "自带 ffmpeg 缺失：转码与音频兜底不可用",
                "hint": ("安装包应当带着 vendor\\ffmpeg\\ffmpeg.exe；请重新安装客户端。"
                         "源码运行请确认 vendor\\ffmpeg\\ffmpeg.exe 存在，"
                         "或设置环境变量 FFMPEG_BINARY 指向一个 ffmpeg.exe。"),
            })
        if not runtime.get("ffplay"):
            issues.append({
                "key": "ffplay",
                "message": "自带 ffplay 缺失：音画同步打不开播放窗口",
                "hint": ("安装包应当带着 vendor\\ffmpeg\\ffplay.exe；请重新安装客户端。"
                         "源码运行请确认 vendor\\ffmpeg\\ffplay.exe 存在，"
                         "或在直播中控台「音画同步」里手动指定一个播放器路径。"),
            })
        if not runtime.get("browser"):
            issues.append({
                "key": "browser",
                "message": "找不到浏览器内核：网页采集不可用",
                "hint": ("安装包不再内置 Chromium：装一个 Edge 或 Chrome 即可"
                         "（Win10/11 自带 Edge）。也可用环境变量 LIVESTREAM_BROWSER_PATH 指定浏览器路径，"
                         "或改用「外部推送」推进弹幕。"),
            })
    return issues


def runtime_lines(report: dict[str, Any]) -> list[str]:
    """「装完即用」的验收行：三项运行时都在就说，并且说清是包里带的还是本机另装的。

    与 issues 互不影响——有麦克风问题也照样要打出这一行，否则打包验收看不见
    （install.py 的 --smoke 就是靠它判断成品用的是不是包内二进制）。
    """
    runtime = report.get("runtime") or {}
    if not runtime.get("ok"):
        return []
    tag = lambda key: "自带" if runtime.get(f"{key}Bundled") else "外部"  # noqa: E731
    lines = [
        f"[环境自检] 自带运行时：ffmpeg {tag('ffmpeg')}（{runtime.get('ffmpeg') or '缺失'}）、"
        f"ffplay {tag('ffplay')}、浏览器内核 {tag('browser')}"
    ]
    if runtime.get("ffmpegVersion"):
        lines.append(f"[环境自检] ffmpeg 版本：{runtime['ffmpegVersion']}")
    return lines


def log_lines(report: dict[str, Any]) -> list[str]:
    """给日志用的自检结论：有问题就逐条列，没问题给一行通过信息。"""
    issues = report.get("issues") or []
    if not issues:
        audio = report.get("audio") or {}
        default = audio.get("default_input")
        where = f"默认 #{default}" if default is not None else (audio.get("note") or "无默认设备")
        lines = [f"[环境自检] 通过：子进程可用，输入设备 {len(audio.get('inputs') or [])} 个（{where}）"]
        return lines + runtime_lines(report)
    return [f"[环境自检] {item['message']}。{item['hint']}" for item in issues] + runtime_lines(report)


def _blocking_probes() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """三件**同步**探测：读令牌、枚举音频设备、起一次 ffmpeg -version。

    这些都是会堵住调用线程的同步调用（sounddevice 打开 PortAudio / 枚举 WASAPI
    设备能到 1 秒以上，ffmpeg 起进程再读输出也要几百毫秒）。以前它们直接在
    probe_environment 这个协程里跑，启动那一下整个事件循环被冻住——
    2026-12-09 日志里那条「事件循环卡住 1.3 秒」就是自检自己造成的。
    现在集中在这里，由 probe_environment 用 asyncio.to_thread 丢到线程池。
    """
    return integrity_info(), check_audio_input(), check_runtime()


async def probe_environment(force: bool = False) -> dict[str, Any]:
    """跑一次完整自检（带 60 秒缓存）。这是唯一入口，接口/启动都调它。"""
    now = time.monotonic()
    cached = _CACHE.get("report")
    if cached and not force and now - float(_CACHE.get("at") or 0.0) < PROBE_TTL:
        return cached  # type: ignore[return-value]
    # 子进程探测本身是异步的；另外三件同步探测丢进线程，别把事件循环冻住。
    child, (integrity, audio, runtime) = await asyncio.gather(
        check_child_process(),
        asyncio.to_thread(_blocking_probes),
    )
    report: dict[str, Any] = {
        "ok": True,
        "checked_at": time.time(),
        "integrity": integrity,
        "child_process": child,
        "audio": audio,
        "runtime": runtime,
    }
    report["issues"] = collect_issues(report)
    report["ok"] = not report["issues"]
    _CACHE["report"] = report
    _CACHE["at"] = now
    return report


def cached_report() -> dict[str, Any] | None:
    """取上一次自检结果（同步、不阻塞）；没跑过返回 None。"""
    return _CACHE.get("report")  # type: ignore[return-value]