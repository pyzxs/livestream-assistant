r"""一键出安装包。

用法（在项目根目录下，或直接 python release\install.py）：
    .venv\Scripts\python.exe release\install.py                 # 前端 → 后端 exe → 安装包（= 默认全流程）
    .venv\Scripts\python.exe release\install.py --clean         # 先清 release/dist、release/build 与旧安装包再打包
    .venv\Scripts\python.exe release\install.py --skip-frontend # 界面没改，跳过 vite 构建（用现有 gui/dist）
    .venv\Scripts\python.exe release\install.py --console       # 后端保留控制台窗口（排查启动问题）
    .venv\Scripts\python.exe release\install.py --smoke         # 打包后拉起成品后端验 /health
    .venv\Scripts\python.exe release\install.py --no-browsers   # 不内置 Chromium（走系统 Edge/Chrome，省 700+ MB）

版本号：每跑一次就把项目根 version 文件的 patch 位 +1（3.5.5 → 3.5.6，下一次 3.5.7），
所以连打两次不会得到两个同名安装包。构建中途失败也会留着这个号（下次接着 +1），
想重打同一版加 --no-bump；指定版本用 --version 3.6.0，进位大/小版本用 --bump minor|major。

默认会内置 Playwright 的 Chromium 内核（约 +700 MB，装完不用再跑 playwright install）。
打包前先确保：uv sync --all-extras（装 playwright）+ playwright install chromium（下载内核）。

产物（默认 release/）：
    直播助手-<版本>-安装包.exe      NSIS 安装包（可选目录、桌面/开始菜单快捷方式）
    LivestreamAssistant-<版本>-x64.zip      免安装压缩包
    LivestreamAssistant-<版本>-x64.exe      单文件便携版（portable：双击即跑，只有这一个 exe）
    win-unpacked/                   解包目录（backend/ 里是内置的 livestream-server.exe）

三步产物必须串起来才是一个能装到主播电脑上的 exe：
    1) gui/scripts/build.mjs     前端 → gui/dist（后端直接托管这份）
    2) release/build.py   PyInstaller → release/dist/livestream-server/livestream-server.exe
    3) electron-builder          壳 + 后端 → release/（nsis + zip + portable）
本脚本只是把这三步按顺序跑一遍并做打包前后校验，任何一步失败立刻停下并给出处置建议。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from build_lock import acquire_build_lock, busy_hint, release_build_lock

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

SCRIPT_DIR = Path(__file__).resolve().parent   # release/（打包脚本目录）
ROOT = SCRIPT_DIR.parent                        # 项目根
GUI = ROOT / "gui"                              # Electron 外壳 + Vue 3 前端源码（src/ → dist/）
GUI_DIST = GUI / "dist"                         # 前端产物唯一落点（后端/打包/electron 都写死这里）
# electron-builder 重写 LivestreamAssistant.exe（asar 完整性资源）时的退避重试垫片，
# 见文件头注释：Windows 上那次 open 偶发 UNKNOWN。builder 26.x 虽有 disableAsarIntegrity，
# 但关掉它会跳过完整性资源写入、削弱防篡改，本项目保留完整性并继续用垫片重试。
ASAR_RETRY_SHIM = GUI / "scripts" / "asar-integrity-retry.cjs"
DIST_DIR = SCRIPT_DIR / "dist"                  # PyInstaller 产物目录
BUILD_DIR = SCRIPT_DIR / "build"                # PyInstaller workpath 目录
BACKEND_DIST = DIST_DIR / "livestream-server"
DEFAULT_RELEASE = SCRIPT_DIR                    # 打包产物默认落点 = release/

IS_WIN = platform.system() == "Windows"
EXE_SUFFIX = ".exe" if IS_WIN else ""
APP_NAME = "livestream-server"
BACKEND_EXE = BACKEND_DIST / (APP_NAME + EXE_SUFFIX)

VENV_PYTHON = ROOT / ".venv" / ("Scripts/python.exe" if IS_WIN else "bin/python")
PYTHON = str(VENV_PYTHON) if VENV_PYTHON.exists() else sys.executable
PYTHON_FROM_VENV = VENV_PYTHON.exists()

NODE = shutil.which("node")
NPM = shutil.which("npm") or shutil.which("npm.cmd")
# Electron 45 的 npm 包要求 Node >= 22.12.0（package.json engines）；打包前检查会拦住旧版。
MIN_NODE_VERSION = (22, 12, 0)
NPM_CACHE = SCRIPT_DIR / ".npm-cache"
# electron-builder / electron 的下载缓存也放工作区：受限环境（沙箱、非管理员）里
# %LOCALAPPDATA%\electron-builder 是只读的，它要往 Cache\nsis\<hash> 建目录会直接
# `mkdir ... Access is denied`（最终表现为 ERR_ELECTRON_BUILDER_CANNOT_EXECUTE）。
EB_CACHE = SCRIPT_DIR / ".eb-cache"
ELECTRON_CACHE = SCRIPT_DIR / ".electron-cache"
# NSIS 阶段还会在 %TEMP% 里 mkdtemp 写脚本头；受限环境里 %TEMP%（AppData\Local\Temp）
# 同样只读，报 `EPERM: operation not permitted, mkdtemp 'C:\Users\…\Temp\t-XXXXXX'`。
EB_TEMP = SCRIPT_DIR / ".tmp" / "electron-builder"

# electron-builder 的壳主程序名 = package.json 的 productName
PRODUCT_NAME_FALLBACK = "LivestreamAssistant"


# ─────────────────────────── 控制台输出 ───────────────────────────

def log(msg: str = "") -> None:
    print(msg, flush=True)


def banner(text: str) -> None:
    log()
    log("=" * 62)
    log("  " + text)
    log("=" * 62)


def step(index: int, total: int, text: str) -> None:
    log()
    log(f"—— 步骤 {index}/{total}：{text} " + "—" * max(0, 8 - len(text)))


def die(title: str, hints: tuple[str, ...] = ()) -> None:
    log()
    log("* 打包失败：" + title)
    for i, hint in enumerate(hints, 1):
        log(f"  {i}) {hint}")
    sys.exit(1)


def run(cmd, cwd: Path, extra_env: dict | None = None, hints: tuple[str, ...] = ()) -> None:
    log("  -> " + " ".join(str(c) for c in cmd))
    env = os.environ.copy()
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    if extra_env:
        env.update(extra_env)
    try:
        subprocess.check_call([str(c) for c in cmd], cwd=str(cwd), env=env)
    except FileNotFoundError:
        die("找不到命令 " + str(cmd[0]), ("确认它已安装并在 PATH 里",))
    except subprocess.CalledProcessError as exc:
        die(f"命令退出码 {exc.returncode}：{' '.join(str(c) for c in cmd)}", hints)


# ─────────────────────────── 下载镜像（国内网络） ───────────────────────────

def _env_first(names: tuple[str, ...], default: str) -> str:
    for name in names:
        value = os.environ.get(name)
        if value:
            return value
    return default


def electron_mirror() -> str:
    """Electron 二进制下载镜像。直连 GitHub 在国内常被重置（ECONNRESET），
    优先读环境变量，再回退 npm 配置的 electron_mirror，最后 npmmirror。"""
    mirror = _env_first(
        ("ELECTRON_MIRROR", "npm_config_electron_mirror", "NPM_CONFIG_ELECTRON_MIRROR"),
        "",
    )
    if mirror:
        return mirror
    try:
        out = subprocess.check_output(
            [NPM, "config", "get", "electron_mirror"], stderr=subprocess.DEVNULL, text=True
        ).strip()
        if out and out.lower() != "undefined":
            return out
    except (OSError, subprocess.CalledProcessError):
        pass
    return "https://npmmirror.com/mirrors/electron/"


def builder_binaries_mirror() -> str:
    """electron-builder 打包时下载 nsis/winCodeSign 等辅助二进制的镜像。"""
    mirror = _env_first(("ELECTRON_BUILDER_BINARIES_MIRROR",), "")
    if mirror:
        return mirror
    return electron_mirror().replace(
        "mirrors/electron", "mirrors/electron-builder-binaries"
    )


def _copy_tree(src: Path, dst: Path) -> None:
    """尽力把已有缓存拷进工作区：只补缺、不覆盖，单个文件失败就跳过。"""
    for item in src.rglob("*"):
        target = dst / item.relative_to(src)
        try:
            if item.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            elif not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(item, target)
        except OSError:
            continue


def prepare_builder_env() -> dict[str, str]:
    """把 electron-builder 的缓存与临时目录都指到工作区，并种子拷贝已有缓存。

    为什么要挪：受限环境（沙箱 / 非管理员）里 `%LOCALAPPDATA%` 是只读的，
    两个阶段会接连失败，而且都报得看不出根因：
    - 下载/解包 NSIS 资源要 `mkdir Cache\\nsis\\<hash>` →
      `Access is denied`（最终只显示 ERR_ELECTRON_BUILDER_CANNOT_EXECUTE）；
    - NSIS 生成脚本头要在 `%TEMP%` 里 `mkdtemp` →
      `EPERM: operation not permitted, mkdtemp 'C:\\Users\\…\\Temp\\t-XXXXXX'`。
    种子是为了不联网重下已有的 nsis / winCodeSign（本机缓存里一直有）。
    显式设了 `ELECTRON_BUILDER_CACHE` / `ELECTRON_CACHE` / `TMP` 的，尊重用户设置。
    """
    EB_CACHE.mkdir(parents=True, exist_ok=True)
    ELECTRON_CACHE.mkdir(parents=True, exist_ok=True)
    EB_TEMP.mkdir(parents=True, exist_ok=True)
    local = os.environ.get("LOCALAPPDATA")
    if local:
        seed = Path(local) / "electron-builder" / "Cache"
        if seed.is_dir():
            _copy_tree(seed, EB_CACHE)
        # 本机已经下过 electron-*.zip 的话直接搬过来，省一次 115MB 下载
        seed_electron = Path(local) / "electron" / "Cache"
        if seed_electron.is_dir():
            _copy_tree(seed_electron, ELECTRON_CACHE)
    env: dict[str, str] = {}
    if not os.environ.get("ELECTRON_BUILDER_CACHE"):
        env["ELECTRON_BUILDER_CACHE"] = str(EB_CACHE)
    if not os.environ.get("ELECTRON_CACHE"):
        env["ELECTRON_CACHE"] = str(ELECTRON_CACHE)
    # electron 的 install.js 走 @electron/get，它只认 npm 风格的 electron_config_cache，
    # 不认 ELECTRON_CACHE；不设就落回 %LOCALAPPDATA%\electron\Cache（受限环境 EPERM）。
    if not os.environ.get("electron_config_cache"):
        env["electron_config_cache"] = str(ELECTRON_CACHE)
    # Windows 一定有 TMP/TEMP，不能靠 setdefault；这里**强制**覆盖成工作区临时目录，
    # 否则 NSIS 又去 %TEMP% 里 mkdtemp，照样 EPERM。
    env["TMP"] = str(EB_TEMP)
    env["TEMP"] = str(EB_TEMP)
    return env


def human_size(num: int) -> str:
    size = float(num)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{int(size)} B" if unit == "B" else f"{size:.2f} {unit}"
        size /= 1024
    return f"{size:.2f} GB"


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def dir_size(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


# ─────────────────────── 产物目录释放（WinError 32） ───────────────────────

def _no_window() -> dict:
    """拉 powershell 枚举进程时别弹黑窗。"""
    if not IS_WIN:
        return {}
    info = subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = 0
    return {"creationflags": 0x08000000, "startupinfo": info}


def terminate_pid(pid: int) -> bool:
    """结束一个进程（最小权限）。

    别用 os.kill：CPython 在 Windows 上按 PROCESS_ALL_ACCESS 打开目标进程，受限环境 /
    权限不匹配时直接 `PermissionError: [WinError 5] 拒绝访问`，明明有终止权也杀不掉。
    这里只要 PROCESS_TERMINATE（0x0001）——能关掉任务管理器里自己的进程就够。
    """
    if not IS_WIN:
        try:
            os.kill(pid, signal.SIGTERM)
            return True
        except OSError:
            return False
    import ctypes
    from ctypes import wintypes

    PROCESS_TERMINATE = 0x0001
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.TerminateProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel32.OpenProcess(PROCESS_TERMINATE, False, int(pid))
    if not handle:
        return False
    try:
        return bool(kernel32.TerminateProcess(handle, 1))
    finally:
        kernel32.CloseHandle(handle)


def processes_under(roots: tuple[Path, ...]) -> list[tuple[int, str]]:
    """列出可执行文件落在 roots 目录下的进程；查不到（无权限 / 非 Windows）就返回空。"""
    if not IS_WIN:
        return []
    script = (
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
        "Get-Process | Where-Object { $_.Path } | "
        "ForEach-Object { $_.Id.ToString() + \"`t\" + $_.Path }"
    )
    try:
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            stderr=subprocess.DEVNULL,
            **_no_window(),
        )
    except (OSError, subprocess.SubprocessError):
        return []
    prefixes = tuple(str(root.resolve()).lower().rstrip("\\/") + "\\" for root in roots)
    found: list[tuple[int, str]] = []
    for line in out.splitlines():
        pid_text, _, path = line.partition("\t")
        pid_text, path = pid_text.strip(), path.strip()
        if not pid_text.isdigit() or not path:
            continue
        if path.lower().startswith(prefixes):
            found.append((int(pid_text), path))
    return found


def free_output_dir(release: Path) -> None:
    """打包前清空 <release>/win-unpacked，并先结束占着里面 exe 的旧应用。

    electron-builder 的 appOutDir 就是 <release>/win-unpacked，它开头要 EnsureEmptyDir。
    上一轮打出来的应用还开着（主播试完界面没退），目录里的 LivestreamAssistant.exe 就删不掉，
    它只打一行
        ⨯ remove ...\\win-unpacked\\LivestreamAssistant.exe: The process cannot access the file
    然后整条 app-builder.exe 链失败成 ERR_ELECTRON_BUILDER_CANNOT_EXECUTE——看起来像
    打包工具坏了，实际只是应用没关。所以这里先关进程、再清目录；真清不掉就直说被谁占着。
    """
    unpacked = release / "win-unpacked"
    if not unpacked.exists():
        return

    holders = processes_under((release,))
    if holders:
        log("  ！release 下的应用还开着，先结束这些进程再打包：")
        for pid, path in holders:
            log(f"    - pid {pid}  {path}")
        failed = [pid for pid, _ in holders if not terminate_pid(pid)]
        if failed:
            log(f"    ！结束失败（pid {', '.join(map(str, failed))}）：多半是权限不够，请手动退出")
        time.sleep(1.5)

    last: OSError | None = None
    for _ in range(3):
        try:
            shutil.rmtree(unpacked)
            log(f"  已清理旧解包目录：{unpacked}")
            return
        except OSError as exc:
            last = exc
            time.sleep(1.0)

    # 还是清不掉：多半是杀软正在扫描刚拷进去的 Chromium/ffmpeg。那种占用来自内核过滤驱动
    # （锁着 chrome.dll），processes_under() 和 Restart Manager 都查不到持有者，等它扫完
    # 可能要几分钟。electron-builder 只认 <release>/win-unpacked 这个名字，所以把旧目录
    # 改名挪开就能继续打包；挪开的残留等占用结束后手动删。
    stale = release / f"win-unpacked.stale-{time.strftime('%Y%m%d-%H%M%S')}"
    try:
        unpacked.rename(stale)
    except OSError:
        die(
            f"清不掉旧解包目录 {unpacked}：{last}",
            (
                "手动退出正在运行的 直播助手 / LivestreamAssistant.exe（托盘图标右键 → 退出）后重试",
                "杀软扫描刚拷进去的 Chromium/ffmpeg 时也会锁住它：等几分钟再试，或手动把目录改名挪开",
                "或换个产物目录：install.py --out-dir <别的路径>",
            ),
        )
    log(f"  ！旧解包目录清不掉（{last}），已改名挪开：{stale.name}")
    log("    等占用它的扫描/进程结束后可手动删除；本次仍会重新生成 win-unpacked/")


# ─────────────────────────── 前置检查 ───────────────────────────

def node_version() -> tuple[int, int, int] | None:
    """读 node --version；读不到返回 None（缺 node 由 check_toolchain 单独报）。"""
    if not NODE:
        return None
    try:
        out = subprocess.check_output(
            [NODE, "--version"], stderr=subprocess.DEVNULL, text=True
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return None
    match = re.match(r"v?(\d+)\.(\d+)\.(\d+)", out)
    if not match:
        return None
    return tuple(int(part) for part in match.groups())


def check_toolchain(browsers: bool = True) -> None:
    banner("直播助手 - 一键打包安装包")

    problems: list[str] = []
    venv_note = ".venv" if PYTHON_FROM_VENV else "当前解释器（未找到 .venv）"
    nv = node_version()
    node_text = NODE or "未找到"
    if nv:
        node_text += "  (" + ".".join(str(x) for x in nv) + ")"
    log(f"  Python  : {sys.version.split()[0]}  ({venv_note})")
    log(f"  Node    : {node_text}")
    log(f"  平台    : {platform.system()} {platform.machine()}")
    log(f"  产物目录: {DEFAULT_RELEASE}")

    if not IS_WIN:
        problems.append("安装包（NSIS）只能在 Windows 上打；当前平台不适用")
    if not NODE:
        problems.append("没找到 node：先装 Node 22.12+（Electron 45 要求）并把 node/npm 加进 PATH")
    elif nv and nv < MIN_NODE_VERSION:
        problems.append(
            f"Node {'.'.join(str(x) for x in nv)} 太旧：Electron 45 要求 Node >= 22.12.0，升级后重装 gui 依赖"
        )
    if not (GUI / "package.json").exists():
        problems.append(f"缺少 {GUI / 'package.json'}，仓库结构不完整")
    if problems:
        die("前置条件不满足", tuple(problems))

    if not VENV_PYTHON.exists():
        log()
        log("  ！没找到 .venv，将用当前 Python；建议先在本目录执行：")
        log("      uv sync --all-extras")
    _check_pyinstaller()
    _check_vendor_runtime()
    if browsers:
        _check_playwright()
    else:
        log("  playwright / Chromium: 跳过（--no-browsers，走系统 Edge/Chrome）")


def _check_vendor_runtime() -> None:
    """包内自带的 ffmpeg/ffplay 是「装完即用」的硬前提：缺了直接拦在打包前。

    主播电脑上不会有人去装 ffmpeg，所以这两个文件必须在仓库的 vendor/ffmpeg/ 里
    （build.py 会把它们复制进 _internal/vendor/ffmpeg，运行时由 src/core/ffmpeg.py 优先命中）。
    """
    vendor = ROOT / "vendor" / "ffmpeg"
    required = ["ffmpeg.exe", "ffplay.exe"]
    # 二进制不进 git（182 MB），这里按固定版本 + SHA-256 自动下载到 vendor/ffmpeg/；
    # 已有且校验通过就跳过。下载失败（离线/网络）再按缺件报错，提示 LIVESTREAM_FFMPEG_ZIP。
    try:
        from fetch_ffmpeg import ensure_vendor_ffmpeg  # noqa: PLC0415

        ensure_vendor_ffmpeg(log=log)
    except Exception as exc:  # noqa: BLE001 - 打包前统一落成可操作提示
        die(
            f"自带运行时准备失败：{exc}",
            (
                "在项目根目录单独运行：.venv\\Scripts\\python.exe release\\fetch_ffmpeg.py",
                "离线机器：下载 ffmpeg-7.1-essentials_build.zip，设置 LIVESTREAM_FFMPEG_ZIP 指向它再重试",
            ),
        )
    missing = [name for name in required if not (vendor / name).is_file()]
    if missing:
        die(
            f"自带运行时缺失：{', '.join(missing)}",
            (
                f"执行 .venv\\Scripts\\python.exe release\\fetch_ffmpeg.py（落点 {vendor}，ffmpeg 7.1 essentials）",
                "ffmpeg 负责音频转码，ffplay 负责音画同步播放；缺任一个装完都用不了",
            ),
        )
    detail = "，".join(f"{name} {human_size((vendor / name).stat().st_size)}" for name in required)
    log(f"  自带运行时: {detail}（静态单文件，装完不用另装 ffmpeg / ffplay）")


def _check_pyinstaller() -> None:
    try:
        subprocess.check_output([PYTHON, "-c", "import PyInstaller"], stderr=subprocess.STDOUT)
    except (subprocess.CalledProcessError, OSError):
        die(
            "PyInstaller 没装（后端 exe 打不出来）",
            ("在项目根目录执行：uv sync --all-extras", "pyproject.toml 的 dev 组里已有 pyinstaller"),
        )


def _check_playwright() -> None:
    """网页采集 + 内置 Chromium 的运行期依赖：现在默认必须装。

    打包版要求「装完即用」，所以既要有 playwright 驱动，也要有它对应修订号的
    Chromium 内核；缺任一个都直接拦在打包前，别打出一个采集残废的包。
    """
    try:
        subprocess.check_output([PYTHON, "-c", "import playwright"], stderr=subprocess.STDOUT)
    except (subprocess.CalledProcessError, OSError):
        die(
            "playwright 没装（内置 Chromium 与网页采集需要它）",
            (
                "在项目根目录执行：uv sync --all-extras",
                "装完再执行：.venv\\Scripts\\python.exe -m playwright install chromium",
            ),
        )
    log("  playwright: 已安装（会一并收进包，内核用包内 .local-browsers）")
    try:
        local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        found = sorted((Path(local) / "ms-playwright").glob("chromium*"))
    except Exception:  # noqa: BLE001 - 只是检查，读不到就交给 build.py 再拦
        found = []
    if not found:
        die(
            "Chromium 内核没下载（默认要内置进安装包）",
            (
                "在项目根目录执行：.venv\\Scripts\\python.exe -m playwright install chromium",
                "只想要瘦身版（用系统 Edge/Chrome）再显式加 --no-browsers",
            ),
        )
    log(f"  Chromium 内核: 本机有 {len(found)} 个，打包时只复制 browsers.json 要求的那个修订号")


def ensure_node_deps() -> None:
    """node_modules 缺了才装；缓存指到工作区（默认缓存在用户目录，受限环境会 EPERM）。"""
    need = [
        GUI / "node_modules" / "electron-builder",
        GUI / "node_modules" / "vite",
        GUI / "node_modules" / "@vitejs" / "plugin-vue",
        GUI / "node_modules" / "terser",
        GUI / "node_modules" / "electron",
    ]
    missing = [p.name for p in need if not p.exists()]
    if missing:
        log()
        log(f"  gui/node_modules 缺 {', '.join(missing)}，先装前端依赖...")
        if not NPM:
            die("找不到 npm，无法安装 gui/node_modules", ("安装 Node 22.12+ 后重试",))
        run(
            [NPM, "install", "--no-audit", "--no-fund", "--ignore-scripts", "--cache", str(NPM_CACHE)],
            cwd=GUI,
        )
    _ensure_electron_binary()


def _ensure_electron_binary() -> None:
    """Electron 42+ 的 npm 包不再有 postinstall，二进制要靠 install.js 单独下载。

    这里不依赖 npm scripts：先查 dist 是否齐全，缺了显式跑 install.js（走 workspace 缓存与国内镜像）。
    """
    marker = GUI / "node_modules" / "electron" / "dist" / ("electron.exe" if IS_WIN else "Electron.app")
    if marker.exists():
        return
    installer = GUI / "node_modules" / "electron" / "install.js"
    if not installer.exists():
        die("electron 包不完整（缺 dist 和 install.js）", ("删除 gui/node_modules 后重新执行本脚本",))
    log("  electron 二进制缺失（Electron 42+ 不再有 postinstall），正在通过 install.js 补装...")
    run(
        [NODE, "install.js"],
        cwd=installer.parent,
        extra_env={"ELECTRON_MIRROR": electron_mirror(), **prepare_builder_env()},
    )


# ─────────────────────────── 三步构建 ───────────────────────────

def build_frontend() -> None:
    # 界面源在 gui（src/ + vite.config.js）。产物固定落 gui/dist，
    # 因为 Python 的 WEB_DIR、build.py 的 --add-data、electron 的 dist 都写死了那个路径。
    run([NODE, "scripts/build.mjs"], cwd=GUI)
    index = GUI_DIST / "index.html"
    if not index.exists():
        die(f"前端产物缺失：{index}", ("cd gui && npm run build 手工跑一遍看报错",))
    files = sum(1 for f in GUI_DIST.rglob("*") if f.is_file())
    log(f"  * 前端产物就绪：{GUI_DIST}（{files} 个文件）")


def build_backend(console: bool, use_upx: bool, browsers: bool = False, version: str = "") -> None:
    cmd = [PYTHON, str(SCRIPT_DIR / "build.py")]
    if console:
        cmd.append("--console")
    if use_upx:
        cmd.append("--upx")
    if browsers:
        # 把 Chromium 内核打进包（约 +738 MB）：客户机可能没有 Edge/Chrome 时才用
        cmd.append("--browsers")
    # 用 prepare_version() 定下的那个版本号（不是这里再读一次文件）：exe 属性、安装包、
    # 界面显示必须是同一个数。
    run(cmd, cwd=ROOT, extra_env={"LIVESTREAM_APP_VERSION": version or read_version()})
    if not BACKEND_EXE.exists():
        die(
            f"后端 exe 没生成：{BACKEND_EXE}",
            ("先用 --console 再跑一次，保留控制台看真实报错", "确认依赖完整：uv sync --all-extras"),
        )
    log(f"  * 后端产物就绪：{BACKEND_EXE}（{human_size(dir_size(BACKEND_DIST))}）")


def build_installer(release: Path, version: str) -> None:
    cli = GUI / "node_modules" / "electron-builder" / "cli.js"
    if not cli.exists():
        die(f"找不到 electron-builder：{cli}", ("cd gui && npm install --ignore-scripts --cache .npm-cache",))
    if not BACKEND_EXE.exists():
        die(
            f"缺后端产物 {BACKEND_EXE}，安装包里会是空的 backend/",
            ("去掉 --skip-backend 重新执行（先跑 build.py 出 exe）",),
        )
    # electron-builder 的版本宏只读 gui/package.json：临时改成 version 文件里的版本，
    # 打完（成功或失败）都还原，避免仓库里留下被改过的版本号
    pkg, original_pkg = _patch_pkg_version(version)
    log(f"  * 安装包版本：v{version}（来自项目根的 version 文件）")
    try:
        cmd = [NODE]
        if ASAR_RETRY_SHIM.is_file():
            # electron-builder 会把刚解压出来的 LivestreamAssistant.exe 整文件重写一遍（塞 asar 完整性
            # 资源），Windows 上那次 open 偶发 UNKNOWN（文件过滤驱动短暂占住新写的 exe）。
            # builder 26.x 虽有 disableAsarIntegrity，但关掉会跳过完整性资源写入，所以继续用预加载垫退避重试。
            cmd += ["-r", str(ASAR_RETRY_SHIM)]
            log("  * asar 完整性写入：已启用退避重试（scripts/asar-integrity-retry.cjs）")
        # directories.output 默认是 gui/release；这里显式覆盖成本脚本的产物目录（默认 release）
        cmd += [str(cli), "--win", "--publish", "never", f"--config.directories.output={release}"]
        run(
            cmd,
            cwd=GUI,
            extra_env={
                "ELECTRON_MIRROR": electron_mirror(),
                "ELECTRON_BUILDER_BINARIES_MIRROR": builder_binaries_mirror(),
                **prepare_builder_env(),
            },
            hints=(
                "报 addWinAsarIntegrity / LivestreamAssistant.exe 的 UNKNOWN: unknown error, open：新写的 exe 被短暂占住，已自动退避重试约 30s，再跑一次通常就过",
                "把 release、release/dist 加进杀软/云同步盘的排除目录（电脑管家、OneDrive 都会抢新 exe 的句柄）",
                "换个产物目录再试：release\\install.py --out-dir D:\\build\\livestream（避开被同步或被索引的目录）",
            ),
        )
    finally:
        pkg.write_text(original_pkg, encoding="utf-8")


# ─────────────────────────── 产物校验 ───────────────────────────

# 版本号唯一来源：项目根的 version 文件（见 src/config/version.py）。以前是在 settings.py 里正则抠 APP_VERSION 那行字面量，
# 那一行改成计算式之后就静默取不到值了，所以改成读文件。
VERSION_FILE = ROOT / "version"


def read_version() -> str:
    """安装包版本号的唯一来源：项目根的 version 文件（一行，如 3.5.0）。

    electron-builder 只认 gui/package.json 的 version，所以 build_installer() 会临时把它
    改成这里的值、打完再还原；package.json 只当兜底（文件读不到时用），避免版本号漂移。
    """
    try:
        for line in VERSION_FILE.read_text(encoding="utf-8").lstrip("﻿").splitlines():
            text = line.strip().strip("\"'").strip()
            if not text or text.startswith("#"):
                continue
            text = text.lstrip("vV").strip()
            if re.fullmatch(r"\d+(?:\.\d+)+", text):
                return text
    except OSError:
        pass
    try:
        data = json.loads((GUI / "package.json").read_text(encoding="utf-8"))
        return str(data.get("version") or "1.0.0")
    except Exception:
        return "1.0.0"


# 按数字段进位：缺段当 0（3.5 → 3.5.1），多段（3.5.5.1）算非法，别在错的位上 +1
_VERSION_PARTS_RE = re.compile(r"(\d+)(?:\.(\d+))?(?:\.(\d+))?")


def bump_version(version: str, part: str = "patch") -> str:
    """按 patch / minor / major 进一位（默认 patch：3.5.5 → 3.5.6）。"""
    text = str(version or "").strip().strip("\"'").strip().lstrip("vV")
    match = _VERSION_PARTS_RE.fullmatch(text)
    if not match:
        raise ValueError(f"version 文件里的版本号不是 x.y.z：{version!r}（{VERSION_FILE}）")
    major, minor, patch = (int(match.group(i) or 0) for i in (1, 2, 3))
    if part == "major":
        major, minor, patch = major + 1, 0, 0
    elif part == "minor":
        minor, patch = minor + 1, 0
    else:
        patch += 1
    return f"{major}.{minor}.{patch}"


def write_version(version: str) -> bool:
    """把版本号写回项目根的 version 文件；返回是否真的改动（值没变就不重写）。"""
    try:
        before = VERSION_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        before = ""
    if before == version:
        return False
    try:
        VERSION_FILE.write_text(version + "\n", encoding="utf-8", newline="\n")
    except OSError as exc:
        die(
            f"写不了版本文件 {VERSION_FILE}：{exc}",
            ("确认项目根目录可写（不是只读挂载、没被别的进程锁住）",),
        )
    return True


def normalize_explicit_version(value: str) -> str:
    """把 --version 的写法收成 x.y.z；不合法直接 die（早失败，别等构建跑完才发现写错）。"""
    text = str(value or "").strip().strip("\"'").strip()
    if text[:1] in ("v", "V"):
        text = text[1:].strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+", text):
        die(f"--version 要写成 x.y.z（例如 3.6.0），收到的是：{value!r}")
    return text


def prepare_version(explicit: str = "", no_bump: bool = False, bump: str = "patch") -> tuple[str, str]:
    """定下本次打包的版本号并写回项目根的 version 文件；返回（原版本, 新版本）。

    默认每次执行 +1 个 patch（3.5.5 → 3.5.6）：不自动加号的话，连打两次会得到两个同名安装包
    （后一个直接覆盖前一个），发出去也分不清是新版还是旧版。
    文件在动手构建**之前**就写：build.py 把 version 文件塞进 exe、_patch_pkg_version() 读它，
    晚一步写就会出现「包内是 3.5.6、仓库还是 3.5.5」。
    不要自动提交/打标签——git 由发版的人决定；打完提一句让它跟着这次改动一起提交。
    """
    previous = read_version()
    if explicit:
        target = normalize_explicit_version(explicit)
    elif no_bump:
        target = previous
    else:
        try:
            target = bump_version(previous, bump)
        except ValueError as exc:
            die(str(exc), ("检查项目根的 version 文件（一行 x.y.z）", "或用 --version 3.6.0 显式指定"))
            raise  # 让类型检查知道这里不会往下走；die() 内部已 sys.exit(1)
    changed = write_version(target)
    log(f"  * 版本：{previous} → {target}" + ("" if changed else "（文件未改动）"))
    return previous, target


def _patch_pkg_version(version: str) -> tuple[Path, str]:
    """把 gui/package.json 的 version 临时改成安装包版本（返回原文本用于还原）。"""
    pkg = GUI / "package.json"
    original = pkg.read_text(encoding="utf-8")
    data = json.loads(original)
    data["version"] = version
    pkg.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return pkg, original


def _product_name() -> str:
    try:
        data = json.loads((GUI / "package.json").read_text(encoding="utf-8"))
        name = (data.get("build") or {}).get("productName")
        return str(name or PRODUCT_NAME_FALLBACK)
    except Exception:
        return PRODUCT_NAME_FALLBACK


def verify_release(release: Path, since: float = 0.0, browsers: bool = True) -> tuple[list[Path], list[str]]:
    """校验安装包内部结构：外壳主程序 + 内置后端 + 前端资源。返回 (成品文件, 问题列表)。

    `since`（Unix 时间戳）用来只认本次构建产出的 .exe/.zip：上一轮失败留下的半成品
    （比如只装了外壳的 188 MB zip）不能算进「成品」里。
    """
    issues: list[str] = []
    product = _product_name()
    unpacked = release / "win-unpacked"

    if not unpacked.exists():
        issues.append(f"缺解包目录 {unpacked}（electron-builder 没跑完？）")
    else:
        checks = [
            (unpacked / f"{product}.exe", "外壳主程序"),
            (unpacked / "backend" / f"{APP_NAME}{EXE_SUFFIX}", "内置后端 livestream-server.exe"),
            (unpacked / "resources" / "app.asar", "前端与外壳资源 app.asar"),
        ]
        for path, label in checks:
            if not path.exists():
                issues.append(f"缺{label}：{path}")
        # 后端包里的界面：PyInstaller onedir 把 --add-data 放进 _internal/gui/dist
        gui_index = [
            p for p in (unpacked / "backend").rglob("index.html")
            if p.parent.name == "dist" and p.parent.parent.name == "gui"
        ]
        if not gui_index:
            issues.append("内置后端里没有 gui/dist/index.html：安装后界面会打不开（要先构建前端再打包）")

        # 自带运行时：ffmpeg 转码 + ffplay 音画同步，缺一个主播那边就哑
        internal = unpacked / "backend" / "_internal"
        for name in ("ffmpeg.exe", "ffplay.exe"):
            if not (internal / "vendor" / "ffmpeg" / name).is_file():
                issues.append(f"内置后端里没有 vendor/ffmpeg/{name}：装完会提示「未找到 ffmpeg/播放器」")

        # 语言包：electron-builder 按 gui/package.json 的 build.electronLanguages 剪枝，
        # 只该剩 zh-CN.pak + en-US.pak（electron 自带 54 个 .pak，约 40 MB）。多出来说明
        # 配置被改回去了；zh-CN 是中文界面，en-US 是其它系统语言下 Chromium 的兜底
        # （GetApplicationLocale 最后回落到 en-US，没有它菜单/对话框字符串会变空串）。
        locales = unpacked / "locales"
        wanted = {"zh-CN.pak", "en-US.pak"}
        if not locales.is_dir():
            issues.append("解包目录里没有 locales/：electron 的 Chromium 资源没拷全，原生菜单会全空")
        else:
            paks = {p.name for p in locales.glob("*.pak")}
            missing = sorted(wanted - paks)
            extra = sorted(paks - wanted)
            if missing:
                issues.append(
                    "locales/ 里缺 " + "、".join(missing)
                    + "：中文界面或其它系统语言用的 en-US 兜底没了，Chromium 自带字符串会变空"
                )
            if extra:
                issues.append(
                    f"locales/ 里还有 {len(extra)} 个多余语言包（应只剩 zh-CN.pak、en-US.pak）："
                    + "、".join(extra[:5]) + ("…" if len(extra) > 5 else "")
                )

        # 网页采集的 Chromium 内核：打包版只认 .local-browsers 下对应修订号
        browser_dir = internal / "playwright" / "driver" / "package" / ".local-browsers"
        has_browser = any(browser_dir.glob("chromium-*"))
        if browsers and not has_browser:
            issues.append("内置后端里没有 Chromium 内核（.local-browsers/chromium-*）：网页采集在没装 Edge/Chrome 的机器上不可用")
        elif has_browser:
            log("  Chromium 内核: 已内置（.local-browsers）")
        else:
            log("  Chromium 内核: 未内置（--no-browsers，走系统 Edge/Chrome）")

    artifacts: list[Path] = []
    stale: list[Path] = []
    if release.exists():
        for p in sorted(release.iterdir()):
            if not p.is_file() or p.suffix.lower() not in (".exe", ".zip"):
                continue
            (artifacts if p.stat().st_mtime >= since - 5 else stale).append(p)
    if stale:
        log()
        log("  ！忽略上一轮留下的旧产物（不是本次生成，别拿它去装）：")
        for f in stale:
            log(f"    - {f.name}（{human_size(f.stat().st_size)}，{time.strftime('%m-%d %H:%M', time.localtime(f.stat().st_mtime))}）")
    if not artifacts:
        issues.append(f"{release} 下没有本次生成的 .exe/.zip 成品")
    for f in artifacts:
        if f.stat().st_size < 1024 * 1024:
            issues.append(f"{f.name} 只有 {human_size(f.stat().st_size)}，像是空包")
    return artifacts, issues


def report(artifacts: list[Path], release: Path, issues: list[str], version: str, bumped: bool = False) -> None:
    banner("打包结果")
    log(f"  输出目录：{release}")
    log()
    sums: list[str] = []
    for f in artifacts:
        digest = sha256_of(f)
        sums.append(f"{digest}  {f.name}")
        log(f"  {f.name}  ({human_size(f.stat().st_size)})")
        log(f"    sha256 {digest}")
    unpacked = release / "win-unpacked"
    if unpacked.exists():
        log()
        log(f"  解包目录 win-unpacked：{human_size(dir_size(unpacked))}（含 backend/{APP_NAME}{EXE_SUFFIX}）")

    if sums:
        try:
            (release / "SHA256SUMS.txt").write_text("\n".join(sums) + "\n", encoding="utf-8")
        except OSError as exc:
            log(f"  ！写 SHA256SUMS.txt 失败：{exc}")

    if issues:
        log()
        log("  ！校验发现问题：")
        for item in issues:
            log("    - " + item)
        log()
        log(f"  产物在 {release}，但上面的问题会影响安装后能否正常启动。")
        sys.exit(1)

    log()
    log(f"  * 完成：v{version} 安装包已生成 -> {release}")
    if bumped:
        log(f"  * version 文件已改成 v{version}：随这次发布一起提交（git add version）")
    if not IS_WIN:
        return
    log("  * 安装包双击即可安装（可选安装目录、建桌面/开始菜单快捷方式）")
    log("  * 安装后数据在 <安装目录>\\data\\，日志在 <安装目录>\\app.log（滚动日志在 <安装目录>\\logs\\）")


# ─────────────────────────── 成品冒烟（可选） ───────────────────────────

def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _smoke_runtime_lines(log_dir: Path, timeout: float = 12.0) -> list[str]:
    """从成品后端日志里捞「自带运行时」自检行。

    打包后 `sys._MEIPASS` / vendor 相对路径到底解析到哪儿，只有成品自己说得准：
    它启动时会写一行 `[环境自检] 自带运行时：ffmpeg 自带（...）、ffplay 自带、浏览器内核 自带`。
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        lines: list[str] = []
        for path in sorted(log_dir.glob("app_*.log")):
            try:
                text = path.read_text("utf-8", "ignore")
            except OSError:
                continue
            lines += [ln.strip() for ln in text.splitlines() if "[环境自检]" in ln]
        if lines:
            return lines
        time.sleep(0.5)
    return []


def smoke_packaged_backend(release: Path, browsers: bool = True) -> None:
    """拉起解包目录里的后端，确认装出来的包能起服务（不装也能验，不污染真机数据）。"""
    exe = release / "win-unpacked" / "backend" / f"{APP_NAME}{EXE_SUFFIX}"
    if not exe.exists():
        log(f"  ！跳过冒烟：找不到 {exe}")
        return
    port = _free_port()
    data_dir = SCRIPT_DIR / ".tmp" / "install-smoke"
    shutil.rmtree(data_dir, ignore_errors=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env.update({"LIVESTREAM_PORT": str(port), "LIVESTREAM_DATA_DIR": str(data_dir), "PYTHONUTF8": "1"})
    log(f"  启动 {exe.name}（端口 {port}，数据目录 {data_dir}）...")
    proc = subprocess.Popen(
        [str(exe)],
        cwd=str(exe.parent),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    url = f"http://127.0.0.1:{port}/health"
    ok = False
    runtime_lines: list[str] = []
    deadline = time.time() + 90
    try:
        while time.time() < deadline:
            if proc.poll() is not None:
                break
            try:
                with urllib.request.urlopen(url, timeout=2) as resp:
                    if resp.status < 400:
                        ok = True
                        break
            except Exception:
                time.sleep(1.0)
    finally:
        if ok:
            # 必须在杀进程、删数据目录之前读日志
            runtime_lines = _smoke_runtime_lines(data_dir / "logs")
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
        shutil.rmtree(data_dir, ignore_errors=True)
    if ok:
        log("  * 冒烟通过：成品后端 /health 正常响应")
        _check_smoke_runtime(runtime_lines, browsers=browsers)
    else:
        die(
            "成品后端起不来（/health 无响应）",
            ("在 win-unpacked\\backend 里直接双击 livestream-server.exe 看控制台报错", "--console 重新打包再试"),
        )


def _check_smoke_runtime(lines: list[str], browsers: bool = True) -> None:
    """成品自检行里必须看到三项运行时都「自带」——这就是「装完不用另装」的证据。"""
    runtime = [ln for ln in lines if "自带运行时" in ln]
    if not runtime:
        log("  ！未能从成品日志读到自带运行时自检（不影响打包，可手工看 /api/env）")
        return
    for line in runtime:
        log(f"  * {line}")
    summary = " ".join(runtime)
    if browsers and "浏览器内核 自带" not in summary:
        die(
            "成品没用到内置 Chromium（自检显示外部浏览器）",
            ("确认 release/build.py 走了默认的 --browsers（没被 --no-browsers 关掉）",
             "确认 win-unpacked\\backend\\_internal\\playwright\\driver\\package\\.local-browsers 里有 chromium-*"),
        )
    if "浏览器内核 自带" not in summary:
        log("  * 浏览器内核: 外部（--no-browsers，走系统 Edge/Chrome）")
    problems = [label for label in ("ffmpeg", "ffplay") if f"{label} 自带" not in summary]
    if problems:
        die(
            f"成品后端用的不是包内自带的 {'/'.join(problems)}",
            ("检查 win-unpacked\\backend\\_internal\\vendor\\ffmpeg 是否完整",
             "环境变量 FFMPEG_BINARY / FFPLAY_BINARY  是否指到了别处"),
        )


# ─────────────────────────── 入口 ───────────────────────────

def check_release_dir(release: Path) -> None:
    """--out-dir 的护栏：--clean 会 rmtree 这个地方，绝不能删到源码树 / 用户目录。

    以前 --out-dir 完全不管：--out-dir .. --clean 或 --out-dir D:\\ --clean
    会把整个项目（含 src）当旧产物删掉，且没有任何确认。这里只拦「明显不能删」
    的路径，不限制合法的自定义落点（比如 D:\\builds\\livestream）。
    """
    resolved = release.resolve()
    if resolved == DEFAULT_RELEASE:
        # 默认 release/ 同时是打包脚本所在目录，由 clean_all() 只清构建产物
        return
    if resolved == Path(resolved.anchor):
        die(f"产物目录不能是盘符根目录：{resolved}",
            ("换成子目录，例如 --out-dir D:\\builds\\livestream",))
    for guard, why in ((ROOT, "项目根目录"),
                       (Path.home().resolve(), "用户主目录")):
        if resolved == guard or resolved in guard.parents:
            die(f"产物目录 {resolved} 会覆盖{why}",
                ("--clean 会整目录 rmtree，请换一个独立的空目录",))
    if resolved.is_dir():
        entries = {p.name for p in resolved.iterdir()}
        looks_like_release = bool(entries) and (
            "win-unpacked" in entries
            or any(name.endswith(".exe") or name.endswith(".zip") for name in entries)
            or "latest.yml" in entries
        )
        if entries and not looks_like_release:
            die(f"产物目录 {resolved} 里已有别的东西（{', '.join(sorted(entries)[:5])}…）",
                ("--clean 会先清空它，请换一个空目录，或删掉内容后重试",))


def clean_all(release: Path) -> None:
    log("* 清理旧产物...")
    # 必须先拿打包锁：另一个 PyInstaller 正在跑时删 build 会让它报 base_library.zip 找不到
    lock = acquire_build_lock("install-clean")
    if lock is None:
        die("另一个打包进程正在运行", (busy_hint(), "等它结束后再执行 --clean"))
    try:
        if release.is_dir():
            if release.resolve() == DEFAULT_RELEASE:
                # 默认 release/ 同时保存打包脚本与缓存：只清构建产物，脚本不能删
                for p in list(release.iterdir()):
                    name = p.name
                    if p.is_file() and p.suffix == ".py":
                        continue
                    if p.is_dir() and name in {".npm-cache", ".eb-cache", ".electron-cache", ".cache", ".tmp", "build"}:
                        continue
                    try:
                        if p.is_dir():
                            shutil.rmtree(p)
                        else:
                            p.unlink()
                    except OSError:
                        pass
            else:
                shutil.rmtree(release, ignore_errors=True)
        if DIST_DIR.is_dir():
            shutil.rmtree(DIST_DIR, ignore_errors=True)
        base = BUILD_DIR
        if base.is_dir():
            for p in list(base.iterdir()):
                if p.name == ".build.lock":
                    continue
                try:
                    if p.is_dir():
                        shutil.rmtree(p)
                    else:
                        p.unlink()
                except OSError:
                    pass
        for spec in BUILD_DIR.glob("*.spec"):
            spec.unlink(missing_ok=True)
    finally:
        release_build_lock(lock)
    log("  已清理旧安装包与 release/dist、release/build")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="直播助手一键打包：前端 → 后端 exe → 安装包（release/）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--clean", action="store_true", help="打包前清理旧安装包与 release/build、release/dist")
    parser.add_argument("--out-dir", default="", help="产物目录（默认 release）")
    parser.add_argument("--console", action="store_true", help="后端保留控制台窗口（调试用）")
    parser.add_argument("--upx", action="store_true", help="启用 UPX 压缩（⚠ 增加杀软误报）")
    parser.add_argument("--skip-frontend", action="store_true", help="跳过前端构建（沿用现有 gui/dist）")
    parser.add_argument("--skip-backend", action="store_true", help="跳过 PyInstaller（沿用现有 release/dist/livestream-server）")
    parser.add_argument("--browsers", dest="browsers", action="store_true", default=True,
                        help=argparse.SUPPRESS)
    parser.add_argument("--no-browsers", dest="browsers", action="store_false",
                        help="不内置 Chromium 内核（默认内置；仅调试/瘦身用）")
    parser.add_argument("--smoke", action="store_true", help="打包后拉起成品后端验证 /health")
    parser.add_argument(
        "--version", default="", metavar="X.Y.Z",
        help="本次打包的版本号；默认把项目根 version 文件的 patch 位 +1（3.5.5 → 3.5.6）",
    )
    parser.add_argument("--no-bump", action="store_true", help="不加版本，沿用当前 version 文件（重打同一版）")
    parser.add_argument(
        "--bump", choices=("patch", "minor", "major"), default="patch",
        help="自动加版本的位（默认 patch；minor/major 会把低位清零）",
    )
    args = parser.parse_args()

    release = Path(args.out_dir).expanduser().resolve() if args.out_dir else DEFAULT_RELEASE
    if args.out_dir:
        check_release_dir(release)

    if args.version:
        # 参数写错要在跑 npm / PyInstaller 之前就报，别等十分钟后才发现
        normalize_explicit_version(args.version)

    started = time.time()
    check_toolchain(browsers=args.browsers)
    ensure_node_deps()

    if args.clean:
        clean_all(release)
    release.mkdir(parents=True, exist_ok=True)

    # 版本号在动手构建之前定下来并写回 version 文件：后端 exe 属性、安装包、界面显示、
    # 应用信息都读这一份，晚一步写就会出现包内版本和仓库版本对不上。
    previous, version = prepare_version(explicit=args.version, no_bump=args.no_bump, bump=args.bump)
    bumped = previous != version

    total = 3
    if args.skip_frontend:
        log()
        log("  跳过前端构建（--skip-frontend）")
    else:
        step(1, total, "构建前端（Vue 3 + Vite → gui/dist）")
        build_frontend()

    if args.skip_backend:
        log()
        log("  跳过后端打包（--skip-backend）")
        if bumped:
            log(f"  ！沿用上一轮的后端 exe（v{previous}），安装包会标成 v{version}")
    else:
        step(2, total, "打包后端（PyInstaller → release/dist/livestream-server）")
        build_backend(console=args.console, use_upx=args.upx, browsers=args.browsers, version=version)

    step(3, total, "出安装包（electron-builder → release/）")
    step3_started = time.time()
    free_output_dir(release)
    build_installer(release, version)

    artifacts, issues = verify_release(release, since=step3_started, browsers=args.browsers)
    report(artifacts, release, issues, version, bumped=bumped)

    if args.smoke:
        log()
        log("* 冒烟：启动成品后端...")
        smoke_packaged_backend(release, browsers=args.browsers)

    log(f"  总耗时 {time.time() - started:.1f}s")


if __name__ == "__main__":
    main()
