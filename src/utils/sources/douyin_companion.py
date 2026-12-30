# -*- coding: UTF-8 -*-
"""抖音直播伴侣采集：线路3（调试端口 + WSS 帧）与线路4（调试端口 + 页面 Hook）。

## 为什么不是 mitmproxy / patch 方案

参考实现（LiveAll-In-One 的 listener3 / listener4）是这么绕的：

- listener3：在本机跑 mitmproxy，用管理员权限改系统代理（或做本地重定向），把直播伴侣的
  流量劫持出来，再给它装一张根证书解 TLS，才能看到 webcast 事件；
- listener4：直接改伴侣安装目录里的 index.js，再配一个 Go 写的 proxy_shell.exe 当中间人。

两条路的代价都很实在：要管理员权限、要动系统代理和证书、要改别人的安装文件，伴侣一升级
就全废；而且一旦用户机器上有别的程序也在用代理，出问题很难排查。

直播伴侣是 Chromium / Electron 套壳应用，它自带的远程调试端口（--remote-debugging-port）
本来就是给开发者调试用的。连上这个端口以后，我们能拿到和网页版**完全一样**的两类事件：

- Network.webSocketFrameReceived —— 直播间真正的 webcast 帧，用 douyin_proto.DouyinDecoder
  解（和线路2 同一套解析）；
- Runtime.consoleAPICalled —— 页面里的 console 输出，注入 douyin_web.HOOK_SCRIPT 后
  就能拿到 "DY_MSG:" 前缀的 JSON（和线路1 同一套解析）。

所以线路3 / 线路4 用自己写的 CDP 代码去连伴侣：不需要管理员权限、不改系统代理、不装证书、
也不碰伴侣的安装文件，只多开一个本机回环端口。

## 两条线路的分工

- 线路3 DouyinCompanionSource：我们自己带 --remote-debugging-port=<随机端口> 启动
  直播伴侣.exe，等 /json/version 起来后连上，抓直播 WSS 帧解 protobuf。
  代价是伴侣必须由我们启动（已在运行的伴侣不会接受新的调试参数）。
- 线路4 DouyinCompanionHookSource：伴侣已经在跑（用户自己用调试端口常驻启动），
  我们只连端口、把 HOOK_SCRIPT 注入页面、抓 console 的 DY_MSG。

## 能力边界（都要落成界面能看懂的报错，绝不假装"已连接"）

- 本机没装伴侣：只做能力探测 + 报错（find_install_dir / companion_exe 返回 None）；
- 端口连不上、CDP 连上但里面没有页面、页面接管失败：RuntimeError + status()["error"]；
- 伴侣已经在运行时再启动一个实例，新实例通常只会把旧窗口激活、不会监听调试端口，
  这时要提示用户先完全退出伴侣（线路3）或改用线路4。
- **13.4.2 起伴侣自己会删掉调试开关**：主进程里 f||(()=>{g.forEach(e=>commandLine.removeSwitch(e))})()
  这段守卫在非「本地测试」时把 --remote-debugging-port 抹掉，端口根本不会开，两条线路都会连不上。
  debug_port_guard() 静态探测这段守卫，命中就直接给结论和出路（线路1/线路2，或跑
  scripts/companion-cdp-patch.bat 解锁），不再让用户对着 25 秒超时猜原因。
"""
from __future__ import annotations

import asyncio
import base64
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

import httpx
from loguru import logger

from src.core.events import LiveEvent
from src.core.proc import hidden_kwargs
from src.utils.sources import cdp
from src.utils.sources.base import LiveSource
from src.utils.sources.douyin_proto import DouyinDecoder
from src.utils.sources.douyin_web import CONSOLE_PREFIX, HOOK_SCRIPT, parse_console_payload

try:  # 注册表只有 Windows 有；非 Windows 上模块照样能导入，探测一律返回 None
    import winreg
except ImportError:  # pragma: no cover - 非 Windows
    winreg = None  # type: ignore[assignment]

# ── 线路 / 端口 ──
MODE_COMPANION = "companion"            # 线路3
MODE_HOOK = "companion_hook"            # 线路4
DEFAULT_PORT = 19222                    # 与 settings.DouyinConfig.companion_port 的默认值一致
HTTP_TIMEOUT = 2.0                      # GET /json/version 的超时（秒）
PORT_WAIT_TIMEOUT = 25.0                # 线路3：等伴侣把调试端口起起来的最长时间
STOP_GRACE = 3.0                        # 停止时 terminate 后等多久再 kill
LIVE_HOST = "live.douyin.com"           # 优先接管直播间那个页面

# ── 伴侣安装位置 ──
COMPANION_TITLE = "直播伴侣"
COMPANION_EXE = "直播伴侣.exe"
# 安装目录名可能带版本号或英文名，扫一层目录时按这些关键字认
_DIR_HINTS = ("直播伴侣", "companion", "douyinlive", "douyin-live")
# 环境变量覆盖（与 cdp.find_browser 认 LIVESTREAM_BROWSER_PATH 一个道理，方便测试/绿色版）
COMPANION_ENV = "LIVESTREAM_COMPANION_PATH"
# 安装包根目录里还有这些 exe，名字里也带「直播伴侣」但根本不是伴侣本体：
# launcher 是引导器（不吃 --remote-debugging-port，参数会被丢掉），其余几个更不能启动
_LAUNCHER_HINTS = ("launcher",)
_NEVER_HINTS = ("uninstall", "update", "elevate")

# ── 伴侣对调试端口的封锁（13.4.2 起）──
# 伴侣主进程（<版本目录>/resources/app/index.js）里有一段守卫：
#   const{isLocalTest:f}=r(45826);
#   g=new Set(["remote-debugging-port","remote-debugging-address","remote-debugging-pipe"]),
#   v=e=>g.has(...);
#   f||(()=>{g.forEach((e=>{l.commandLine.removeSwitch(e)})); ...把 appendSwitch/appendArgument 也包一层...})();
# 只要不是「本地测试」，它启动时就把调试开关全删掉，后面 appendSwitch 也加不回来 —— 端口永远不开。
# 这里只做静态探测（代码里有没有这段守卫），不猜版本号：每次升级版本号都会变，守卫的意图不会。
UNLOCK_MARKER = "LIVESTREAM_DEBUG_UNLOCKED"   # scripts/companion-cdp-patch.bat 解锁后会留这个标记
INTEGRITY_MARKER = "LIVESTREAM_INTEGRITY_OFF" # 同一脚本把完整性校验短路后留的标记
_GUARD_STEMS = (b"remote-debugging-pipe", b"removeSwitch")
MAIN_SCRIPT = ("resources", "app", "index.js")
BLOCKED_WAIT_TIMEOUT = 8.0               # 已确认被封锁时别干等 25 秒：直接给结论
FALLBACK_HINT = (
    "请改用「线路1 · 页面 JS Hook」或「线路2 · 网页 WSS 拦截」：这两条线路在抖音网页版上工作，"
    "只需要登录 Cookie，不依赖调试端口。"
)


# ── 安装位置探测 ──
def _uninstall_roots() -> list[tuple[Any, str]]:
    """注册表里「已安装程序」的几个根：HKCU + HKLM（含 32 位视图）。"""
    if winreg is None:
        return []
    return [
        (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]


def _registry_install_dirs() -> list[Path]:
    """从卸载项里找 DisplayName 含「直播伴侣」的 InstallLocation。

    每读一个值都可能因为权限 / 键不存在 / 值类型不对抛错，所以每一层都单独 try：
    探测失败只该返回空列表，绝不能把异常抛到采集启动流程里。
    """
    found: list[Path] = []
    for root, key_path in _uninstall_roots():
        try:
            key = winreg.OpenKey(root, key_path)
        except OSError:
            continue
        except Exception:  # noqa: BLE001 - 注册表 API 也可能抛别的
            continue
        try:
            index = 0
            while True:
                try:
                    name = winreg.EnumKey(key, index)
                except OSError:
                    break
                except Exception:  # noqa: BLE001
                    break
                index += 1
                try:
                    sub = winreg.OpenKey(key, name)
                except Exception:  # noqa: BLE001
                    continue
                try:
                    try:
                        display = str(winreg.QueryValueEx(sub, "DisplayName")[0] or "")
                    except Exception:  # noqa: BLE001
                        display = ""
                    if COMPANION_TITLE not in display:
                        continue
                    for value_name in ("InstallLocation", "DisplayIcon", "UninstallString"):
                        try:
                            raw = str(winreg.QueryValueEx(sub, value_name)[0] or "").strip()
                        except Exception:  # noqa: BLE001
                            continue
                        if not raw:
                            continue
                        candidate = Path(raw.strip('"'))
                        if value_name != "InstallLocation":
                            # DisplayIcon / UninstallString 指向的是 exe 本身，取它所在目录
                            candidate = candidate.parent
                        found.append(candidate)
                finally:
                    try:
                        winreg.CloseKey(sub)
                    except Exception:  # noqa: BLE001
                        pass
        finally:
            try:
                winreg.CloseKey(key)
            except Exception:  # noqa: BLE001
                pass
    return found


def _common_install_dirs() -> list[Path]:
    """注册表没有时的兜底：常见安装根下按目录名找一遍。"""
    roots: list[Path] = []
    for env_name in ("LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432", "APPDATA"):
        raw = os.environ.get(env_name, "").strip()
        if raw:
            roots.append(Path(raw))
    found: list[Path] = []
    for root in roots:
        for base in (root, root / "Programs"):
            found.append(base / COMPANION_TITLE)
            try:
                for child in base.iterdir():
                    try:
                        if not child.is_dir():
                            continue
                    except OSError:
                        continue
                    lowered = child.name.lower()
                    if any(hint in child.name or hint in lowered for hint in _DIR_HINTS):
                        found.append(child)
            except OSError:
                continue
    return found


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _launcher_rank(name: str) -> int:
    """0 = 伴侣本体，1 = 引导器，2 = 卸载/升级/提权（不要）。"""
    lowered = name.lower()
    if any(hint in lowered for hint in _NEVER_HINTS):
        return 2
    if any(hint in lowered for hint in _LAUNCHER_HINTS):
        return 1
    return 0


def _exe_in(directory: Path) -> Path | None:
    """目录里的伴侣可执行文件；找不到返回 None。

    安装器（本机 13.4.2 就是）把根目录只放 直播伴侣 Launcher.exe，真正的 exe 在
    <版本号>/直播伴侣.exe 下。引导器不吃 --remote-debugging-port（参数会被丢掉），
    所以顺序是：根目录的 直播伴侣.exe → 版本子目录里的 直播伴侣.exe（取最新的）→
    名字带「直播伴侣」的 exe（排除 Launcher/Uninstaller/Update/Elevate）。
    """
    try:
        if not directory.is_dir():
            return None
    except OSError:
        return None
    try:
        exact = directory / COMPANION_EXE
        if exact.is_file():
            return exact
    except OSError:
        return None
    try:
        children = list(directory.iterdir())
    except OSError:
        return None
    versioned: list[Path] = []
    for child in children:
        try:
            if not child.is_dir():
                continue
            candidate = child / COMPANION_EXE
            if candidate.is_file():
                versioned.append(candidate)
        except OSError:
            continue
    if versioned:
        return max(versioned, key=_mtime)
    fallback: list[tuple[int, Path]] = []
    for child in children:
        try:
            if not child.is_file() or child.suffix.lower() != ".exe":
                continue
        except OSError:
            continue
        if COMPANION_TITLE not in child.name:
            continue
        rank = _launcher_rank(child.name)
        if rank < 2:
            fallback.append((rank, child))
    if fallback:
        fallback.sort(key=lambda pair: pair[0])   # 伴侣本体排在引导器前面
        return fallback[0][1]
    return None


def find_install_dir() -> Path | None:
    """直播伴侣的安装目录；没装（或探测失败）返回 None。

    先认环境变量 LIVESTREAM_COMPANION_PATH（绿色版 / 测试用），再查注册表卸载项，最后扫常见安装根。
    """
    override = os.environ.get(COMPANION_ENV, "").strip()
    if override:
        path = Path(override)
        try:
            if path.is_file():
                return path.parent
            if path.is_dir():
                return path
        except OSError:
            pass
    try:
        candidates = _registry_install_dirs() + _common_install_dirs()
    except Exception as exc:  # noqa: BLE001 - 探测失败一律当成"没找到"
        logger.debug(f"探测直播伴侣安装目录失败：{exc}")
        return None
    for directory in candidates:
        if _exe_in(directory) is not None:
            return directory
    return None


def companion_exe() -> Path | None:
    """直播伴侣的可执行文件；没装返回 None。"""
    directory = find_install_dir()
    if directory is None:
        return None
    return _exe_in(directory)


def _real_exe_beside(path: Path) -> Path | None:
    """安装器布局下，从引导器所在根目录里找出真正的 直播伴侣.exe（取最新的版本子目录）。"""
    try:
        parent = Path(path).parent
        found = [
            child / COMPANION_EXE
            for child in parent.iterdir()
            if child.is_dir() and (child / COMPANION_EXE).is_file()
        ]
    except OSError:
        return None
    return max(found, key=_mtime) if found else None


def resolve_exe(configured: str = "") -> tuple[Path | None, str]:
    """先认用户指定的路径（界面里「选择」出来的），没有/无效再走自动探测。

    返回 (exe, 来源)：来源是 "config" / "auto" / "none"，界面靠它说明「这个路径是我自己选的还是探测到的」。
    用户可能填的是安装根目录（本机那种根目录只有 Launcher 的布局），这里照样交给 _exe_in 往下钻一层。
    """
    raw = str(configured or "").strip().strip('"')
    if raw:
        path = Path(raw)
        try:
            if path.is_file():
                rank = _launcher_rank(path.name)
                if rank == 0:
                    return path, "config"
                if rank == 1:
                    # 选到「直播伴侣 Launcher.exe」时换成同目录版本子目录里的本体：
                    # 引导器不吃 --remote-debugging-port，参数会被丢掉
                    real = _real_exe_beside(path)
                    return (real or path), "config"
            elif path.is_dir():
                exe = _exe_in(path)
                if exe is not None:
                    return exe, "config"
        except OSError:
            pass
    exe = companion_exe()
    if exe is None:
        return None, "none"
    return exe, "auto"


# ── 伴侣是否禁用了调试端口 ──
def main_script(exe: Path | None = None) -> Path | None:
    """伴侣主进程脚本 <版本目录>/resources/app/index.js；探测不到（asar 打包等）返回 None。"""
    if exe is None:
        exe = companion_exe()
    if exe is None:
        return None
    try:
        script = Path(exe).parent.joinpath(*MAIN_SCRIPT)
        return script if script.is_file() else None
    except OSError:
        return None


def _script_bytes(exe: Path | None = None) -> bytes:
    script = main_script(exe)
    if script is None:
        return b""
    try:
        return script.read_bytes()
    except OSError:
        return b""


def debug_port_guard(exe: Path | None = None) -> tuple[bool, bool]:
    """一次读完 index.js 给出 (会不会删掉调试开关, 是否已被解锁补丁改过)。

    只看代码里有没有那段守卫，不猜版本号；打了补丁（含 UNLOCK_MARKER）就是 (False, True)。
    探测不到（没装、没有 index.js、读不了）一律 (False, False) —— 宁可不提示，也不能拦掉能用的环境。
    """
    data = _script_bytes(exe)
    if not data:
        return False, False
    marker = UNLOCK_MARKER.encode("utf-8")
    if marker in data:
        return False, True
    return all(stem in data for stem in _GUARD_STEMS), False


def debug_port_patched(exe: Path | None = None) -> bool:
    """index.js 是否已经被 scripts/companion-cdp-patch.bat 解锁过。"""
    return debug_port_guard(exe)[1]


def debug_port_blocked(exe: Path | None = None) -> bool:
    """这版伴侣会不会在启动时删掉调试开关。"""
    return debug_port_guard(exe)[0]


def _version_hint(exe: Path | None) -> str:
    """从版本目录名（13.4.2.575318218）里取一句人看的版本号；取不到就返回空串。"""
    if exe is None:
        return ""
    try:
        name = Path(exe).parent.name
    except OSError:
        return ""
    parts = name.split(".")
    if len(parts) >= 3 and parts[0].isdigit() and parts[1].isdigit():
        return f"（{parts[0]}.{parts[1]}.{parts[2]}）"
    return ""


def blocked_message(exe: Path | None, port: int, mode: str = MODE_COMPANION) -> str:
    """伴侣封锁调试端口时给用户的完整原因 + 出路（线路3/线路4 共用）。"""
    if mode == MODE_COMPANION:
        what = f"直播伴侣{_version_hint(exe)}会主动删掉调试端口开关，线路3 拉起来的进程不会监听 {port}。"
    else:
        what = (
            f"连不上直播伴侣的调试端口 {port}：这版伴侣{_version_hint(exe)}启动时会把 "
            "--remote-debugging-port 从命令行里删掉，所以怎么启动端口都不会开。"
        )
    return (
        f"{what}这是伴侣自己的限制（非本地测试一律封锁），不是端口被占用、也不是防火墙。"
        f"{FALLBACK_HINT}"
        "想继续用线路3/线路4：直接点本页的「解锁调试端口」按钮（会请求管理员权限，"
        "自动解锁并带端口启动伴侣）；也可以手动双击 scripts/companion-cdp-patch.bat"
        "（只查看状态可在命令行跑 companion-cdp-patch.bat status）。它会改伴侣安装目录里的 "
        "resources/app/index.js，自动留 .livestream.bak 备份，可一键还原；伴侣升级后要重打。"
    )


# ── 调试端口 ──
async def _fetch_version(port: int, timeout: float = HTTP_TIMEOUT) -> dict[str, Any]:
    """GET http://127.0.0.1:<port>/json/version，失败抛带中文原因的 RuntimeError。"""
    url = f"http://127.0.0.1:{int(port)}/json/version"
    try:
        # trust_env=False：websockets / httpx 默认会读系统代理，本机回环不能被代理绕走
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            response = await client.get(url)
            response.raise_for_status()
            data = response.json()
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(
            f"连不上直播伴侣的调试端口 {port}（{type(exc).__name__}: {exc}）"
        ) from exc
    if not isinstance(data, dict):
        raise RuntimeError(f"直播伴侣调试端口 {port} 返回的不是 CDP 版本信息：{str(data)[:120]}")
    return data


async def debug_port_ready(port: int, timeout: float = HTTP_TIMEOUT) -> bool:
    """调试端口是否已经起来。探测失败就是 False，不抛异常。"""
    try:
        await _fetch_version(port, timeout=timeout)
        return True
    except Exception:  # noqa: BLE001
        return False


async def debug_ws_url(port: int, timeout: float = HTTP_TIMEOUT) -> str:
    """从 /json/version 里取浏览器级 websocket 地址。"""
    data = await _fetch_version(port, timeout=timeout)
    ws_url = str(data.get("webSocketDebuggerUrl") or "").strip()
    if not ws_url:
        raise RuntimeError(
            f"直播伴侣的调试端口 {port} 没有给出 webSocketDebuggerUrl，无法建立 CDP 连接"
        )
    return ws_url


async def wait_debug_port(port: int, process: Any = None, timeout: float = PORT_WAIT_TIMEOUT) -> bool:
    """等调试端口可用；进程提前退出就立刻返回 False（别干等到超时）。"""
    deadline = time.monotonic() + max(1.0, timeout)
    while time.monotonic() < deadline:
        if await debug_port_ready(port, timeout=1.0):
            return True
        if process is not None:
            try:
                if process.poll() is not None:
                    return False
            except Exception:  # noqa: BLE001 - 假进程对象没有 poll 也不该炸
                pass
        await asyncio.sleep(0.5)
    return False


def pick_free_port() -> int:
    """挑一个当前空闲的本机端口（线路3 每次启动都用新端口，避开被占用的固定端口）。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
    finally:
        sock.close()


# ── 进程 ──
class _ElevatedProcess:
    """用 UAC 提权起来的伴侣：CreateProcess 没经过我们，所以拿不到句柄。

    poll() 一律返回 None（不知道就别乱判「已退出」，否则会误报单实例），
    terminate/kill 只能记一条日志——结束提权进程需要客户端自己也是管理员。
    """

    elevated = True

    def __init__(self, exe: Path) -> None:
        self.exe = exe
        self.pid = 0

    def poll(self) -> None:
        return None

    def terminate(self) -> None:
        logger.warning(
            f"直播伴侣是以管理员权限启动的，客户端没有权限结束它："
            f"需要的话请从任务栏/托盘图标退出（{self.exe}）"
        )

    def kill(self) -> None:
        self.terminate()


def _shell_runas(exe: Path, params: str, cwd: str) -> int:
    """ShellExecuteW(runas)：返回值 <= 32 表示失败（5 常见于用户在 UAC 上点了「否」）。"""
    import ctypes

    return int(ctypes.windll.shell32.ShellExecuteW(None, "runas", str(exe), params, cwd, 1))


def _launch_elevated(exe: Path, args: list[str], cause: OSError) -> _ElevatedProcess:
    """伴侣的 exe 清单要求管理员权限（普通 CreateProcess 直接 WinError 740），改用 UAC 提权启动。"""
    params = subprocess.list2cmdline(list(args))
    cwd = str(Path(exe).parent)
    logger.info(f"直播伴侣需要管理员权限（{cause}），改用提权启动：{exe} {params}")
    try:
        code = _shell_runas(exe, params, cwd)
    except Exception as exc:  # noqa: BLE001 - ctypes/系统调用什么都可能抛
        raise RuntimeError(f"启动直播伴侣失败（{exe}）：提权启动出错 {exc}") from exc
    if code > 32:
        return _ElevatedProcess(exe)
    if code in (5, 1223):
        raise RuntimeError(
            "直播伴侣要求管理员权限，但提权被取消了（UAC 弹窗点了「否」或当前账户不是管理员）。"
            "请在弹窗里点「是」；或者右键本客户端「以管理员身份运行」后再点「启动直播伴侣」。"
        ) from cause
    raise RuntimeError(
        f"直播伴侣要求管理员权限，提权启动失败（ShellExecuteW 返回 {code}）：{exe}。"
        "可以右键本客户端「以管理员身份运行」后再试。"
    ) from cause


def launch_companion(exe: Path, port: int) -> Any:
    """带调试端口启动直播伴侣（隐藏窗口）；需要管理员权限时自动走 UAC 提权。"""
    args = [
        str(exe),
        f"--remote-debugging-port={int(port)}",
        # 新版 Chromium 会拒绝带 Origin 的 DevTools 连接；放开本机回环的调试来源
        "--remote-allow-origins=*",
    ]
    logger.info(f"启动直播伴侣（调试端口 {int(port)}）：{exe}")
    try:
        process = subprocess.Popen(args, cwd=str(Path(exe).parent), **hidden_kwargs())
    except OSError as exc:
        # 740 = ERROR_ELEVATION_REQUIRED；5 = 拒绝访问（有些安装器只用 ACL 拦普通 CreateProcess）
        if getattr(exc, "winerror", None) in (5, 740):
            return _launch_elevated(exe, args, exc)
        raise RuntimeError(f"启动直播伴侣失败（{exe}）：{exc}") from exc
    process.elevated = False  # type: ignore[attr-defined]
    return process


async def stop_companion(process: Any, grace: float = STOP_GRACE) -> None:
    """terminate → 最多等 grace 秒 → kill。进程已经没了就直接返回。"""
    if process is None:
        return
    try:
        if process.poll() is not None:
            return
    except Exception:  # noqa: BLE001
        return
    try:
        process.terminate()
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"结束直播伴侣进程失败（继续尝试 kill）：{exc}")
    deadline = time.monotonic() + max(0.2, grace)
    while time.monotonic() < deadline:
        try:
            if process.poll() is not None:
                return
        except Exception:  # noqa: BLE001
            return
        await asyncio.sleep(0.2)
    try:
        process.kill()
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"强杀直播伴侣进程失败：{exc}")


# ── CDP ──
def _page_targets_from(response: Any) -> list[dict[str, Any]]:
    infos = (response or {}).get("targetInfos") if isinstance(response, dict) else None
    return [item for item in (infos or []) if isinstance(item, dict) and item.get("type") == "page"]


def pick_target(pages: list[dict[str, Any]]) -> dict[str, Any] | None:
    """优先直播间那个页面；没有就用第一个页面。"""
    for item in pages:
        if LIVE_HOST in str(item.get("url") or ""):
            return item
    return pages[0] if pages else None


async def attach(
    port: int,
    mode: str = MODE_COMPANION,
    on_frame: Callable[[dict, str], None] | None = None,
    on_console: Callable[[dict, str], None] | None = None,
) -> tuple[Any, str, dict[str, Any]]:
    """连上伴侣的调试端口，挑出页面并接管，按线路挂上事件处理。

    返回 (CDP 客户端, session_id, 页面 target)。任何一步失败都关掉连接并抛 RuntimeError，
    由调用方转成 status()["error"] —— 绝不留下"看起来已连接"的半截状态。
    """
    ws_url = await debug_ws_url(port)
    try:
        client = await cdp.open_cdp(ws_url)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(
            f"连不上直播伴侣的 CDP 调试接口 {ws_url}（{type(exc).__name__}: {exc}）"
        ) from exc
    try:
        target = pick_target(_page_targets_from(await client.send("Target.getTargets")))
        if target is None:
            raise RuntimeError(
                "直播伴侣的调试端口能连上，但里面没有可用的页面（Target.getTargets 为空）。"
                "请确认伴侣已经打开直播间窗口后再试。"
            )
        target_id = str(target.get("targetId") or "")
        try:
            attached = await client.send("Target.attachToTarget", {"targetId": target_id, "flatten": True})
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"接管直播伴侣页面失败（Target.attachToTarget：{exc}）") from exc
        session_id = str((attached or {}).get("sessionId") or "")
        if not session_id:
            raise RuntimeError("接管直播伴侣页面失败：CDP 没有返回 sessionId")
        if mode == MODE_HOOK:
            # 页面 Hook：要 Page（注入脚本）与 Runtime（console 事件）两个域
            await client.send("Page.enable", session_id=session_id)
            await client.send("Runtime.enable", session_id=session_id)
            if on_console is not None:
                client.on("Runtime.consoleAPICalled", on_console)
        else:
            # WSS 拦截：只要 Network 域
            await client.send("Network.enable", session_id=session_id)
            if on_frame is not None:
                client.on("Network.webSocketFrameReceived", on_frame)
    except Exception:
        try:
            await client.close()
        except Exception:  # noqa: BLE001
            pass
        raise
    logger.info(
        "已接管直播伴侣页面：{}（线路{}）",
        target.get("url") or target_id,
        "4" if mode == MODE_HOOK else "3",
    )
    return client, session_id, target


async def inject_hook(client: Any, session_id: str) -> None:
    """把线路1 的 HOOK_SCRIPT 注入伴侣页面。

    addScriptToEvaluateOnNewDocument 只对**下一次**加载生效，所以紧接着再 Runtime.evaluate
    一次，把当前页面里已经被抖音缓存的 Array.prototype.push 立刻包上；不刷新页面，
    直播流和播放状态都不受影响。
    """
    try:
        await client.send(
            "Page.addScriptToEvaluateOnNewDocument",
            {"source": HOOK_SCRIPT},
            session_id=session_id,
        )
    except Exception as exc:  # noqa: BLE001 - 直接注入成功也能用，这里只告警
        logger.warning(f"给直播伴侣页面登记 Hook 脚本失败（继续尝试直接注入）：{exc}")
    await client.send("Runtime.evaluate", {"expression": HOOK_SCRIPT}, session_id=session_id)


# ── 界面用：探测 + 带调试端口启动（线路3/4 那一栏的「选择 / 调试端口 / 启动」）──
def _install_root(exe: Path | None) -> str:
    """给界面看的「安装目录」：有 launcher_config.json 的根目录优先，否则就是 exe 所在目录。"""
    if exe is None:
        return ""
    try:
        parent = Path(exe).parent
        if (parent / "launcher_config.json").is_file():
            return str(parent)
        if (parent.parent / "launcher_config.json").is_file():
            return str(parent.parent)
        return str(parent)
    except OSError:
        return ""


async def probe(
    configured: str = "",
    port: int = DEFAULT_PORT,
    mode: str = MODE_COMPANION,
) -> dict[str, Any]:
    """线路3/4 那一栏要的一次性探测：exe 在哪、装的是哪版、会不会封调试端口、端口通不通。

    只读文件 + 一次 2 秒的本机 HTTP，不发任何外部请求；任何一步失败都降级成空值，不抛异常。
    mode 决定 blockedHint 的措辞（线路3 是「我们启动伴侣」，线路4 是「接管已启动的伴侣」）。
    """
    exe, source = resolve_exe(configured)
    blocked, patched = debug_port_guard(exe) if exe is not None else (False, False)
    try:
        port_value = int(port)
    except (TypeError, ValueError):
        port_value = DEFAULT_PORT
    if not 0 < port_value < 65536:
        port_value = DEFAULT_PORT
    ready = await debug_port_ready(port_value, timeout=1.0)
    return {
        "exe": str(exe or ""),
        "source": source,
        "installDir": _install_root(exe),
        "version": _version_hint(exe),
        "port": port_value,
        "portReady": ready,
        "blocked": blocked,
        "patched": patched,
        "blockedHint": blocked_message(exe, port_value, mode) if blocked else "",
        "mode": MODE_HOOK if mode == MODE_HOOK else MODE_COMPANION,
    }


async def launch_with_port(
    exe: Path,
    port: int,
    wait: float = 20.0,
) -> dict[str, Any]:
    """以调试端口启动伴侣，并等到端口可用（不接管 CDP，进程留给用户正常用）。

    返回 {ok, message, exited}：message 是直接能显示给主播的中文结论，不需要调用方再拼。
    """
    if await debug_port_ready(port, timeout=1.0):
        return {
            "ok": True,
            "exited": False,
            "message": f"调试端口 {port} 已经就绪：直播伴侣正带着调试端口在运行，直接点「开始监听」即可。",
        }
    try:
        process = launch_companion(exe, port)
    except RuntimeError as exc:
        return {"ok": False, "exited": True, "message": str(exc)}
    ok = await wait_debug_port(port, process, timeout=wait)
    exited = False
    try:
        exited = process.poll() is not None
    except Exception:  # noqa: BLE001
        exited = False
    elevated = bool(getattr(process, "elevated", False))
    if ok:
        tail = "（伴侣是以管理员权限运行的，客户端不会去结束它）" if elevated else ""
        return {
            "ok": True,
            "exited": False,
            "message": f"直播伴侣已带调试端口 {port} 启动，等它进到直播间后点「开始监听」{tail}。",
        }
    if exited:
        return {
            "ok": False,
            "exited": True,
            "message": (
                "启动后伴侣立刻退出了：多半是已经有一个直播伴侣在运行（单实例，不会接受新的启动参数）。"
                "请先从托盘图标完全退出直播伴侣，再点一次「带调试端口启动」。"
            ),
        }
    blocked, _patched = debug_port_guard(exe)
    if blocked:
        return {"ok": False, "exited": False, "message": blocked_message(exe, port, MODE_COMPANION)}
    if elevated:
        return {
            "ok": False,
            "exited": False,
            "message": (
                f"已经用管理员权限拉起了伴侣，但 {wait:.0f} 秒内没等到调试端口 {port}。"
                "如果系统的 UAC 弹窗还在等你点「是」，点完再点一次「启动直播伴侣」就行；"
                "如果伴侣本来在运行（单实例），请先从托盘完全退出再试。"
            ),
        }
    return {
        "ok": False,
        "exited": False,
        "message": (
            f"伴侣已经启动，但 {wait:.0f} 秒内没等到调试端口 {port}。"
            "如果伴侣本来就在运行，新的启动参数不会生效：请先完全退出伴侣再试。"
        ),
    }


# ── 一键解锁（线路3/4 面板的「解锁调试端口」按钮）──
# 打包态脚本在 <安装根>/scripts/companion-cdp-patch.ps1（gui/package.json 的 extraFiles 带过去），
# 源码态在项目根 scripts/；这里统一找一次，找不到就明确报错而不是让用户对着超时猜。
PATCH_SCRIPT_NAME = "companion-cdp-patch.ps1"
UNLOCK_TIMEOUT = 90.0                   # 等用户点 UAC + 脚本改文件 + 写标记的总时长（秒）
UNLOCK_POLL = 0.4


def find_patch_script() -> Path | None:
    """定位随客户端发布的 companion-cdp-patch.ps1（打包态 / 源码态各自的布局）。"""
    roots: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", "")
    if meipass:
        roots.append(Path(meipass))
        roots.append(Path(meipass).parent)
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        roots.extend([exe_dir, exe_dir.parent, exe_dir.parent.parent])
    try:
        source = Path(__file__).resolve()
        # src/utils/sources/douyin_companion.py → parents[3]=项目根
        roots.append(source.parents[3])
    except Exception:  # noqa: BLE001 - 取不到就只看打包路径
        pass
    seen: set[str] = set()
    for root in roots:
        try:
            candidate = root / "scripts" / PATCH_SCRIPT_NAME
            key = str(candidate)
            if key in seen:
                continue
            seen.add(key)
            if candidate.is_file():
                return candidate
        except OSError:
            continue
    return None


def is_admin() -> bool:
    """当前进程是否已是管理员（是的话补丁脚本直接跑，不用再弹 UAC）。"""
    try:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001 - 非 Windows / ctypes 不可用
        return False


def _patch_command(script: Path, exe: Path, port: int) -> list[str]:
    """补丁脚本的参数：-MainScript 直接给 index.js（不受安装根布局影响），-NoLaunch 由客户端拉伴侣。"""
    args = [
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script),
        "patch",
        "-Port",
        str(int(port)),
        "-NoLaunch",
    ]
    script_path = main_script(exe)
    if script_path is not None:
        args.extend(["-MainScript", str(script_path)])
    return args


def _run_patch_script(script: Path, args: list[str]) -> tuple[bool, str]:
    """以管理员权限跑补丁脚本：已是管理员就直接跑并收输出，否则 ShellExecuteW(runas) 弹 UAC。"""
    powershell = "powershell.exe"
    if is_admin():
        try:
            done = subprocess.run(
                [powershell, *args],
                cwd=str(script.parent),
                capture_output=True,
                text=True,
                encoding="mbcs" if os.name == "nt" else "utf-8",
                errors="replace",
                timeout=120,
                **hidden_kwargs(),
            )
        except Exception as exc:  # noqa: BLE001 - 拉起/等待失败都要转成人话
            return False, f"运行解锁脚本失败：{exc}"
        output = (done.stdout or "") + (done.stderr or "")
        if done.returncode != 0:
            lines = [line.strip() for line in output.strip().splitlines() if line.strip()]
            tail = lines[-1] if lines else "没有输出"
            return False, f"解锁脚本失败（退出码 {done.returncode}）：{tail}"
        return True, ""
    try:
        code = _shell_runas(Path(powershell), subprocess.list2cmdline(args), str(script.parent))
    except Exception as exc:  # noqa: BLE001
        return False, f"请求管理员权限运行解锁脚本失败：{exc}"
    if code > 32:
        return True, ""
    if code in (5, 1223):
        return False, (
            "解锁需要管理员权限，但 UAC 弹窗被取消了（点了「否」，或当前账户不是管理员）。"
            "请再点一次并在弹窗里点「是」；或者改用「线路1 · 页面 JS Hook」/「线路2 · 网页 WSS 拦截」。"
        )
    return False, f"请求管理员权限运行解锁脚本失败（ShellExecuteW 返回 {code}）。"


async def unlock_debug_port(exe: Path, port: int, timeout: float = UNLOCK_TIMEOUT) -> dict[str, Any]:
    """一键解锁：改 index.js 短路掉删调试开关的守卫，再按当前端口拉起伴侣并等端口。

    返回 {ok, message, patched, blocked, exited}：message 是可直接显示给主播的中文结论。
    任何失败都不抛异常；没认出守卫的旧版伴侣直接判「无需解锁」。
    """
    blocked, patched = debug_port_guard(exe)
    if not blocked and not patched:
        return {
            "ok": True,
            "blocked": False,
            "patched": False,
            "exited": False,
            "message": (
                "这版直播伴侣没有封锁调试端口（没认出会删开关的守卫），不需要解锁："
                "直接点「启动直播伴侣」/「带端口启动伴侣」即可。"
            ),
        }
    notes: list[str] = []
    if not patched:
        script = find_patch_script()
        if script is None:
            return {
                "ok": False,
                "blocked": True,
                "patched": False,
                "exited": False,
                "message": (
                    "找不到解锁脚本 companion-cdp-patch.ps1（安装包没带 scripts 目录，"
                    "或是源码运行但项目根缺少 scripts）。请改用「线路1 · 页面 JS Hook」或"
                    "「线路2 · 网页 WSS 拦截」。"
                ),
            }
        logger.info(f"解锁直播伴侣调试端口：{exe}（port={int(port)}，脚本={script}）")
        ok, reason = await asyncio.to_thread(_run_patch_script, script, _patch_command(script, exe, port))
        if not ok:
            return {"ok": False, "blocked": True, "patched": False, "exited": False, "message": reason}
        deadline = time.monotonic() + max(3.0, timeout)
        while time.monotonic() < deadline:
            if debug_port_patched(exe):
                break
            await asyncio.sleep(UNLOCK_POLL)
        if not debug_port_patched(exe):
            return {
                "ok": False,
                "blocked": True,
                "patched": False,
                "exited": False,
                "message": (
                    f"等了 {timeout:.0f} 秒还没看到解锁标记：多半是 UAC 弹窗没有点「是」，"
                    "或者直播伴侣换了写法 / 安装目录写不进去。可以点「检测」看状态；"
                    "仍然不行请改用「线路1 · 页面 JS Hook」或「线路2 · 网页 WSS 拦截」。"
                ),
            }
        notes.append("已解锁调试端口（index.js 已短路守卫，原文件备份在 index.js.livestream.bak）")
        if INTEGRITY_MARKER.encode("utf-8") not in _script_bytes(exe):
            notes.append("没认到完整性校验点，若伴侣提示「检测到文件损坏」请改用线路1/线路2")
    else:
        notes.append("调试端口此前已经解锁过（index.js 已改过）")
    result = await launch_with_port(exe, port)
    return {
        "ok": bool(result.get("ok")),
        "exited": bool(result.get("exited")),
        "patched": True,
        "blocked": debug_port_blocked(exe),
        "message": "；".join(notes) + "。" + str(result.get("message") or ""),
    }


# ── 直播源 ──
class _CompanionBase(LiveSource):
    """线路3/4 的公共部分：配置读取、事件解码、连接存活检查、收尾。"""

    MODE = MODE_COMPANION

    def __init__(self, cfg, handler) -> None:
        super().__init__(cfg, handler)
        self._port = 0
        self._exe: Path | None = None
        self._client: Any = None
        self._session_id = ""
        self._target_url = ""
        self._process: Any = None
        self._frames = 0
        self._decoded = 0
        self._hook_events = 0
        self._blocked = False   # 这版伴侣会不会删掉调试开关（启动时探一次，不重复读 index.js）
        self._patched = False   # index.js 里是否已经有解锁标记（跑过 companion-cdp-patch）
        self._decoder = DouyinDecoder(source=self.name)
        self._stop_flag = asyncio.Event()
        self._watch: asyncio.Task | None = None

    # ── 配置 ──
    @property
    def conf(self):
        return getattr(getattr(self.cfg, "sources", None), "douyin", None)

    @property
    def port(self) -> int:
        """线路4 用的调试端口：读 cfg.sources.douyin.companion_port，非法值回落到 19222。"""
        raw = getattr(self.conf, "companion_port", 0)
        try:
            value = int(raw)
        except (TypeError, ValueError):
            value = DEFAULT_PORT
        return value if 0 < value < 65536 else DEFAULT_PORT

    # ── 失败 ──
    def _fail(self, message: str) -> None:
        """写进 status()["error"] 并抛 RuntimeError：界面必须看到真实原因。"""
        self._error = message
        self._connected = False
        logger.warning(f"{self.label}：{message}")
        raise RuntimeError(message)

    # ── 事件解码 ──
    def _decode_frame(self, params: dict) -> list[LiveEvent]:
        """线路3：一帧 Network.webSocketFrameReceived → LiveEvent 列表。"""
        response = (params or {}).get("response") or {}
        try:
            opcode = int(response.get("opcode") or 0)
        except (TypeError, ValueError):
            opcode = 0
        if opcode != 2:  # 只解二进制帧，文本帧是心跳/杂项
            return []
        payload = str(response.get("payloadData") or "")
        if not payload:
            return []
        try:
            raw = base64.b64decode(payload)
        except (TypeError, ValueError):
            return []
        self._frames += 1
        items = self._decoder.decode_frame(raw)
        self._decoded += len(items)
        return items

    def _on_frame(self, params: dict, session_id: str = "") -> None:
        """CDP 事件回调（同步）：解帧后把事件丢给事件循环去 emit。"""
        try:
            items = self._decode_frame(params)
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"{self.label} 解帧失败（跳过这一帧）：{exc}")
            return
        if items:
            asyncio.create_task(self._emit_all(items))

    async def _settle_gifts(self, force: bool = False) -> None:
        """把静默够久的连击礼物结算出来（线路3/4 共用，见 DouyinDecoder.drain）。

        礼物连击的结束帧（repeatEnd=1）丢了不能永远等下去，否则这笔礼物就算没收到。
        """
        try:
            items = self._decoder.drain(force=force)
        except Exception as exc:  # noqa: BLE001 - 结算失败不许打断采集
            logger.debug(f"{self.label} 礼物结算失败：{exc}")
            return
        if not items:
            return
        self._decoded += len(items)
        await self._emit_all(items)

    async def _emit_all(self, items: list[LiveEvent]) -> None:
        for item in items:
            try:
                await self.emit(item)
            except Exception as exc:  # noqa: BLE001 - 单条事件失败不该拖垮采集
                logger.warning(f"{self.label}推送事件失败：{exc}")

    def _on_console(self, params: dict, session_id: str = "") -> None:
        """线路4：Runtime.consoleAPICalled 里的 DY_MSG: → 与线路1 同一套字段解析。

        DY_DBG: 是注入脚本认不出某类消息时打的诊断（目前只有礼物名解析失败），
        只写日志，不进事件流。
        """
        for arg in (params or {}).get("args") or []:
            if not isinstance(arg, dict) or arg.get("type") != "string":
                continue
            value = str(arg.get("value") or "")
            if value.startswith(CONSOLE_PREFIX):
                asyncio.create_task(self._emit_hook(value))
            elif value.startswith("DY_DBG:"):
                logger.info(f"{self.label} 页面 Hook 诊断：{value[len('DY_DBG:'):][:400]}")

    async def _emit_hook(self, text: str) -> None:
        try:
            event = parse_console_payload(
                text[len(CONSOLE_PREFIX):], source=self.name, label=self.label
            )
        except Exception as exc:  # noqa: BLE001 - console 里的脏东西不该打断采集
            logger.debug(f"{self.label} 页面 Hook 消息解析失败：{exc}")
            return
        if event is None:
            return
        self._hook_events += 1
        self._decoded += 1
        await self.emit(event)

    # ── 连接存活 ──
    def _link_problem(self) -> str:
        """连接/进程出问题就返回一句中文原因，正常返回空串。"""
        if self._client is None:
            return "与直播伴侣的调试连接已关闭，采集已停止"
        if getattr(self._client, "closed", False):
            return "与直播伴侣的调试连接已断开（CDP 已关闭），请重新启动采集"
        process = self._process
        if process is not None:
            try:
                code = process.poll()
            except Exception:  # noqa: BLE001
                code = None
            if code is not None:
                return f"直播伴侣进程已退出（退出码 {code}），采集已停止"
        return ""

    async def _watch_loop(self) -> None:
        """每 2 秒看一眼连接：断了就把原因写进 status()["error"]，界面不会停在"已连接"。"""
        while not self._stop_flag.is_set():
            try:
                await asyncio.wait_for(self._stop_flag.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                pass
            except asyncio.CancelledError:
                raise
            if self._stop_flag.is_set():
                return
            await self._settle_gifts()
            problem = self._link_problem()
            if problem:
                self._connected = False
                self._error = problem
                logger.warning(f"{self.label}：{problem}")
                return

    def _attach_watch(self) -> None:
        self._watch = asyncio.create_task(self._watch_loop(), name="douyin-companion-watch")

    # ── 收尾 ──
    async def _stop_process(self) -> None:
        process, self._process = self._process, None
        if process is None:
            return
        await stop_companion(process)

    async def _stop(self) -> None:
        await self._settle_gifts(force=True)
        self._stop_flag.set()
        watch, self._watch = self._watch, None
        if watch is not None and not watch.done():
            watch.cancel()
            try:
                await watch
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        client, self._client = self._client, None
        self._session_id = ""
        if client is not None:
            try:
                await client.close()
            except Exception as exc:  # noqa: BLE001
                logger.debug(f"{self.label}关闭 CDP 连接失败：{exc}")
        await self._stop_process()

    # ── 状态 ──
    def status(self) -> dict[str, Any]:
        base = super().status()
        base.update(
            {
                "mode": self.MODE,
                "port": self._port,
                "exe": str(self._exe or ""),
                "frames": self._frames,
                "decoded": self._decoded,
                # 礼物：收到的礼物帧数 + 还在等结束帧的连击笔数
                "gifts": self._decoder.gift_frames,
                "giftPending": self._decoder.pending_gifts,
                "hookEvents": self._hook_events,
                "target": self._target_url,
                "online": self._decoder.online,
                "debugPortBlocked": self._blocked,
                "debugPortPatched": self._patched,
            }
        )
        return base


class DouyinCompanionSource(_CompanionBase):
    """抖音（伴侣 · 线路3）：带调试端口拉起直播伴侣（已经在跑就直接接管），抓直播 WSS 帧解 protobuf。"""

    name = "douyin_companion"
    label = "抖音（伴侣 · 线路3）"
    MODE = MODE_COMPANION

    async def _start(self) -> None:
        exe, _source = resolve_exe(str(getattr(self.conf, "companion_path", "") or ""))
        if exe is None:
            self._fail(
                "没找到抖音直播伴侣（注册表卸载项和常见安装目录里都没有 直播伴侣.exe）。"
                "请在「直播伴侣」那一栏点「选择」指定 直播伴侣.exe 的路径；"
                "不想装伴侣的话，请改用「线路1 · 页面 JS Hook」或「线路2 · 网页 WSS 拦截」。"
            )
        self._exe = exe
        blocked, patched = debug_port_guard(exe)
        self._blocked = blocked
        self._patched = patched
        # 用界面上「直播伴侣」栏填的那个端口（默认 19222），不再随机挑一个：
        # 主播看到的是哪个端口，采集就用哪个端口，也才能对上「启动直播伴侣」按钮拉起来的那个进程。
        port = self.port
        self._port = port
        # 已经确认这版伴侣会删掉调试开关：别干等 25 秒，8 秒给结论就够了
        timeout = BLOCKED_WAIT_TIMEOUT if blocked else PORT_WAIT_TIMEOUT
        # 主播可能已经点过「启动直播伴侣」（那颗按钮就在「开始监听」旁边）：端口开着就直接接管，
        # 别再拉一个进程——伴侣是单实例，第二个进程会立刻退出，白等一轮超时还报「没等到端口」。
        running = await debug_port_ready(port, timeout=1.0)
        if not running:
            try:
                self._process = launch_companion(exe, port)
            except RuntimeError as exc:
                self._fail(str(exc))
        if not running and not await wait_debug_port(port, self._process, timeout=timeout):
            exited = False
            try:
                exited = self._process.poll() is not None
            except Exception:  # noqa: BLE001
                exited = False
            await self._stop_process()
            if exited and not blocked:
                self._fail(
                    f"直播伴侣启动后立刻退出了，没能给出调试端口 {port}。"
                    "常见原因：安全软件拦截、伴侣需要登录/更新，或已经有一个伴侣实例在运行"
                    "（这时请先完全退出它，或改用「线路4 · 直播伴侣页面 Hook」）。"
                )
            if blocked:
                self._fail(blocked_message(exe, port, MODE_COMPANION))
            self._fail(
                f"直播伴侣已经启动，但 {timeout:.0f} 秒内没等到调试端口 {port}。"
                "如果伴侣本来就在运行，新的启动参数不会生效：请先完全退出伴侣再试，"
                "或改用「线路4 · 直播伴侣页面 Hook」。"
            )
        try:
            client, session_id, target = await attach(port, MODE_COMPANION, on_frame=self._on_frame)
        except Exception as exc:  # noqa: BLE001
            await self._stop_process()
            self._fail(f"直播伴侣已启动，但 CDP 接管失败：{exc}")
        self._client = client
        self._session_id = session_id
        self._target_url = str(target.get("url") or "")
        self._error = ""
        self._attach_watch()
        logger.info(f"{self.label}已开始监听调试端口 {port}")


class DouyinCompanionHookSource(_CompanionBase):
    """抖音（伴侣 · 线路4）：连已经用调试端口启动的伴侣，注入页面 Hook 抓 DY_MSG。"""

    name = "douyin_companion_hook"
    label = "抖音（伴侣 · 线路4）"
    MODE = MODE_HOOK

    async def _start(self) -> None:
        port = self.port
        self._port = port
        if not await debug_port_ready(port, timeout=HTTP_TIMEOUT):
            # 端口连不上时先判断「是不是这版伴侣把调试开关删了」——那样怎么启动都白搭
            exe, _source = resolve_exe(str(getattr(self.conf, "companion_path", "") or ""))
            self._exe = exe
            blocked, patched = debug_port_guard(exe)
            self._blocked = blocked
            self._patched = patched
            if blocked:
                self._fail(blocked_message(exe, port, MODE_HOOK))
            self._fail(
                f"连不上直播伴侣的调试端口 {port}：请先用调试端口启动直播伴侣"
                f"（例如「直播伴侣.exe --remote-debugging-port={port}」），"
                "或在设置里改用「线路3 · 直播伴侣调试端口」（线路3 会自己带调试端口把伴侣拉起来）。"
            )
        try:
            client, session_id, target = await attach(port, MODE_HOOK, on_console=self._on_console)
        except Exception as exc:  # noqa: BLE001
            self._fail(f"接管直播伴侣页面失败：{exc}")
        self._client = client
        self._session_id = session_id
        self._target_url = str(target.get("url") or "")
        try:
            await inject_hook(client, session_id)
        except Exception as exc:  # noqa: BLE001
            await self._stop()
            self._fail(f"把页面 Hook 注入直播伴侣失败：{exc}")
        self._error = ""
        self._attach_watch()
        logger.info(f"{self.label}已开始监听调试端口 {port}（页面 Hook 已注入）")