r"""后端 PyInstaller 打包脚本（生成 release/dist/livestream-server/livestream-server.exe）。

用法（在项目根目录下）：
    .venv\Scripts\python.exe release\build.py              # 默认：onedir、无控制台、无 UPX、内置 Chromium
    .venv\Scripts\python.exe release\build.py --clean      # 先清 release/build 与 release/dist
    .venv\Scripts\python.exe release\build.py --console    # 保留控制台窗口（排查启动问题用）
    .venv\Scripts\python.exe release\build.py --no-browsers  # 不内置 Chromium（走系统 Edge/Chrome，省 700+ MB）

产物 release/dist/livestream-server/ 会被 gui/package.json 的 electron-builder extraFiles 拷进
安装包 resources/backend/，Electron 壳启动时去拉 backend/livestream-server.exe。
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

from build_lock import acquire_build_lock, busy_hint, release_build_lock

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

SCRIPT_DIR = Path(__file__).resolve().parent   # release/
ROOT = SCRIPT_DIR.parent                       # 项目根
RELEASE_DIR = SCRIPT_DIR
DIST_DIR = RELEASE_DIR / "dist"
BUILD_DIR = RELEASE_DIR / "build"
APP_NAME = "livestream-server"
# 后端自己托管前端产物：src/main.py 里 FRONTEND_DIR = parents[1]/"gui"，
# 打包后 _MEIPASS/gui/dist 就是这个 --add-data 的落点。
GUI_DIST = ROOT / "gui" / "dist"
# 绿幕页 /wall 的源码（index.html + wall.css + wall.js）：落点必须和包内 __file__ 对齐
# （_internal/src/app/video/wall.py 同级），所以 --add-data 的目标是 src/app/video/wall_page。
WALL_PAGE = ROOT / "src" / "app" / "video" / "wall_page"
# 手机摄像头页（/phone，跑在独立 https 小服务上）：同样是纯静态文件，落点跟 __file__ 对齐
PHONE_PAGE = ROOT / "src" / "app" / "phone" / "page"
# 版本号的唯一来源（项目根的 version 文件）：src/config/settings.py 的 APP_VERSION 从它读，
# 打包后也要跟着走，所以下面用 --add-data 放到包根（冻结版从 sys._MEIPASS/version 找）。
VERSION_FILE = ROOT / "version"
# 直播伴侣解锁脚本（线路3/线路4）：界面里的「解锁调试端口」会调它，冻结版放进 _MEIPASS/scripts
COMPANION_SCRIPTS = ROOT / "scripts"

# 自带的 ffmpeg / ffplay（静态单文件，零 dll、零安装）：音频转码 + 音画同步播放器
# 都需要它们。安装包必须自带，主播机器上不能要求另装 ffmpeg。
VENDOR_FFMPEG = ROOT / "vendor" / "ffmpeg"
REQUIRED_BINARIES = ["ffmpeg.exe", "ffplay.exe"]

IS_WIN = platform.system() == "Windows"
VENV_PYTHON = ROOT / ".venv" / ("Scripts/python.exe" if IS_WIN else "bin/python")
PYTHON = str(VENV_PYTHON) if VENV_PYTHON.exists() else sys.executable
EXE_SUFFIX = ".exe" if IS_WIN else ""

# PyInstaller 静态分析看不见的运行时导入
HIDDEN_IMPORTS = [
    # uvicorn 的自动探测分支全是字符串导入
    "uvicorn.logging",
    "uvicorn.loops.auto",
    "uvicorn.loops.asyncio",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.protocols.websockets.websockets_impl",
    "uvicorn.lifespan.on",
    # 客户端用到的第三方
    "websockets",
    "websockets.legacy",
    "websockets.legacy.server",
    # 手机摄像头的二维码（segno，纯 Python）与自签名证书（cryptography，paramiko 也用它）。
    # 前者在 phone_cam 里是函数内延迟导入、后者在 phone_cert 里也是，静态分析有可能漏掉。
    "segno",
    "cryptography",
    "cryptography.hazmat.primitives.asymmetric.rsa",
    "cryptography.x509",
    # CDP 直连（sources/cdp.py）：浏览器调试端口走这个客户端
    "websockets.asyncio.client",
    "edge_tts",
    "sounddevice",
    "soundfile",
    "loguru",
    # SSH 口令隧道（utils/tts/ssh_tunnel.py）：paramiko 的加密后端全是运行时导入
    "paramiko",
    "paramiko.transport",
    "cryptography",
    "cryptography.hazmat.backends.openssl",
    "bcrypt",
    "nacl",
]

COLLECT_SUBMODULES = ["src"]

COLLECT_PACKAGES = ["pydantic", "typing_extensions"]

COPY_METADATA = ["loguru", "edge_tts"]

EXCLUDE_PACKAGES = [
    "tkinter",
    "test",
    "tests",
    "unittest",
    "pytest",
    "mypy",
    "black",
    "isort",
    "flake8",
    "setuptools",
    "pip",
    "wheel",
    "distutils",
    "scipy",
    "torch",
    "tensorflow",
    "tensorboard",
    "matplotlib",
    "pandas",
    "IPython",
    "jupyter",
    "notebook",
]


def run(cmd, **kwargs):
    print("  -> " + " ".join(cmd))
    return subprocess.check_call(cmd, **kwargs)


def _app_workdir() -> Path:
    """每次构建用自己的 workpath：并发/残留的 build 目录不会互相删除。

    PyInstaller 会把 name 再拼一层，最终是 build/pyi-<pid>/livestream-server。
    """
    return BUILD_DIR / f"pyi-{os.getpid()}"


def clean_stale_build(keep: Path | None = None) -> None:
    """清掉上一次构建留下的 workpath 与 *.spec；**不动** .build.lock（正被持有）。"""
    base = BUILD_DIR
    if base.is_dir():
        for p in list(base.iterdir()):
            if p.name == ".build.lock" or (keep is not None and p == keep):
                continue
            try:
                if p.is_dir():
                    shutil.rmtree(p)
                else:
                    p.unlink()
            except OSError:
                pass
    for spec in BUILD_DIR.glob("*.spec"):
        try:
            spec.unlink()
        except OSError:
            pass


def write_version_file(workdir: Path) -> str:
    version_txt = Path(workdir) / "version_info.txt"
    version_txt.parent.mkdir(parents=True, exist_ok=True)
    from importlib.metadata import version as pkg_version  # noqa: PLC0415

    # install.py 会把 settings.py 的 APP_VERSION 通过环境变量带进来（保证 exe 属性和安装包一致）
    ver = str(os.environ.get("LIVESTREAM_APP_VERSION") or "").strip()
    if not ver:
        # 直接跑 build.py（不经过 install.py）时读项目根的 version 文件，和客户端显示的一致
        try:
            for line in VERSION_FILE.read_text(encoding="utf-8").lstrip("﻿").splitlines():
                if line.strip():
                    ver = line.strip().lstrip("vV").strip()
                    break
        except OSError:
            ver = ""
    if not ver:
        try:
            ver = pkg_version("livestream-assistant")
        except Exception:
            ver = "1.0.0"
    parts = (ver.split(".") + ["0", "0", "0", "0"])[:4]
    try:
        nums = [int(x) for x in parts]
    except ValueError:
        nums = [0, 1, 0, 0]
    vers = ", ".join(str(n) for n in nums)
    content = f"""# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers=({vers}),
    prodvers=({vers}),
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo(
      [
        StringTable(
          u'080404b0',
          [
            StringStruct(u'CompanyName', u'直播助手'),
            StringStruct(u'FileDescription', u'直播助手 本地服务'),
            StringStruct(u'FileVersion', u'{ver}'),
            StringStruct(u'InternalName', u'{APP_NAME}'),
            StringStruct(u'LegalCopyright', u'Copyright (C) 2025'),
            StringStruct(u'OriginalFilename', u'{APP_NAME}.exe'),
            StringStruct(u'ProductName', u'直播助手'),
            StringStruct(u'ProductVersion', u'{ver}'),
          ]
        ),
      ]
    ),
    VarFileInfo([VarStruct(u'Translation', [2052, 1200])]),
  ]
)
"""
    version_txt.write_text(content, encoding="utf-8")
    return str(version_txt)


def build(console: bool = False, use_upx: bool = False, browsers: bool = True) -> None:
    print("=" * 56)
    print("  直播助手 后端 - PyInstaller 打包")
    print("=" * 56)

    try:
        import PyInstaller  # noqa: F401, PLC0415
    except ImportError:
        print("\n  缺少 PyInstaller。请先在项目根目录执行：")
        print("    uv sync        （pyproject.toml 的 dev 组里已有 pyinstaller）")
        sys.exit(1)

    work = _app_workdir()
    shutil.rmtree(DIST_DIR, ignore_errors=True)
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True, exist_ok=True)
    clean_stale_build(work)

    args = [
        PYTHON,
        "-m",
        "PyInstaller",
        "--distpath",
        str(DIST_DIR),
        # 每次构建一个独立 workpath：另一个构建/清理进程删不到它
        "--workpath",
        str(work),
        "--specpath",
        str(work),
        "--name",
        APP_NAME,
        "--onedir",
        "--noconfirm",
    ]

    if IS_WIN:
        args += ["--version-file", write_version_file(work)]
        args += ["--console"] if console else ["--windowed"]
        # exe 图标：与窗口/托盘/安装包同一个 ico（gui/build/icon.ico）
        exe_icon = ROOT / "gui" / "build" / "icon.ico"
        if exe_icon.is_file():
            args += ["--icon", str(exe_icon)]
            print(f"  图标: {exe_icon}")
        else:
            print("  图标: 未找到 gui/build/icon.ico，沿用 PyInstaller 默认图标")

    if use_upx:
        upx = shutil.which("upx") or shutil.which("upx.exe")
        if upx:
            args += ["--upx-dir", str(Path(upx).parent)]
            print(f"  UPX: {upx}（⚠ 可能增加杀软误报）")
        else:
            args += ["--noupx"]
    else:
        args += ["--noupx"]
        print("  UPX: 已禁用（推荐，减少杀软误报）")

    for mod in HIDDEN_IMPORTS:
        args += ["--hidden-import", mod]
    for pkg in COLLECT_PACKAGES:
        args += ["--collect-all", pkg]
    for pkg in COLLECT_SUBMODULES:
        args += ["--collect-submodules", pkg]
    for pkg in EXCLUDE_PACKAGES:
        args += ["--exclude-module", pkg]
    for pkg in COPY_METADATA:
        args += ["--copy-metadata", pkg]

    # playwright 是网页采集 + 内置 Chromium 的运行期依赖：默认必须收进包
    try:
        import playwright  # noqa: F401, PLC0415

        # 只有 --collect-submodules 不够：playwright 的 driver/（node.exe + package）
        # 是包数据，不 collect-data 的话包里根本没有 driver，copy_browsers() 只能跳过。
        args += ["--collect-submodules", "playwright", "--collect-data", "playwright"]
        print("  检测到 playwright：一并打包（driver + Chromium 内核按 browsers.json 的修订号复制进包）")
    except ImportError:
        if browsers:
            print("\n* 打包中止: 未安装 playwright（内置 Chromium 需要它的驱动）")
            print("  先执行: .venv\\Scripts\\python.exe -m pip install playwright")
            print("  或（推荐）: uv sync --all-extras")
            sys.exit(1)
        print("  未安装 playwright：跳过（--no-browsers，网页采集只能走系统 Chrome/Edge）")

    # 前端产物必须一起打包（Electron 壳从 http://127.0.0.1:18765 加载页面）
    # 缺 gui/dist 时直接失败，不再「只提示继续」——否则会打出「装完没有界面」的包，
    # 而且要等到主播电脑上才发现（2026-11 就是栽在这条静默降级上）。
    if (GUI_DIST / "index.html").exists():
        args += ["--add-data", f"{GUI_DIST}{os.pathsep}gui/dist"]
        files = sum(1 for f in GUI_DIST.rglob("*") if f.is_file())
        print(f"  前端: 已打包 gui/dist（{files} 个文件）")
    else:
        print(f"\n* 打包中止: 没有前端产物 {GUI_DIST / 'index.html'}")
        print("  打包版界面由这个目录托管，缺了它装出来的客户端会打不开页面。")
        print("  请先构建前端（任选一种）：")
        print(r"    cd gui ; npm install ; npm run build")
        print(r"    .venv\Scripts\python.exe release\install.py")
        sys.exit(1)

    # 绿幕页（/wall）的 css/js 是纯静态文件，PyInstaller 不会自动带：少了它们页面会
    # 只剩一张空绿底（backend 的 /wall-static 挂载返回 404），所以这里一起打包。
    if (WALL_PAGE / "index.html").exists():
        wall_files = sum(1 for f in WALL_PAGE.rglob("*") if f.is_file())
        args += ["--add-data", f"{WALL_PAGE}{os.pathsep}src/app/video/wall_page"]
        print(f"  挂件页: 已打包 src/app/video/wall_page（{wall_files} 个文件）")
    else:
        print(f"\n* 打包中止: 没有绿幕页源码 {WALL_PAGE / 'index.html'}")
        print("  这个目录（index.html / wall.css / wall.js）是 /wall 的全部内容，缺了它挂件窗口白屏。")
        sys.exit(1)

    # 手机摄像头页（/phone）：手机扫码后加载的就是这几份文件。少一个都只会得到 404，
    # 界面上表现为「二维码扫开是白的」，所以和绿幕页一样缺了就中止打包。
    if (PHONE_PAGE / "phone.html").exists():
        phone_files = sum(1 for f in PHONE_PAGE.rglob("*") if f.is_file())
        args += ["--add-data", f"{PHONE_PAGE}{os.pathsep}src/app/phone/page"]
        print(f"  手机页: 已打包 src/app/phone/page（{phone_files} 个文件）")
    else:
        print(f"\n* 打包中止: 没有手机摄像头页源码 {PHONE_PAGE / 'phone.html'}")
        print("  这三份文件（phone.html / phone.css / phone.js）是手机扫码后打开的全部内容。")
        sys.exit(1)

    # 版本文件：冻结版的 src/config/version.py 会去 sys._MEIPASS 找它，漏带就会静默退回
    # FALLBACK_VERSION —— 装出来的包里版本号是错的，比打包直接失败更难发现，所以缺了就中止。
    if VERSION_FILE.is_file():
        args += ["--add-data", f"{VERSION_FILE}{os.pathsep}."]
        ver_text = VERSION_FILE.read_text(encoding="utf-8").strip() or "?"
        print(f"  版本: {ver_text}（已打包 version 文件）")
    else:
        print(f"\n* 打包中止: 找不到版本文件 {VERSION_FILE}")
        print("  它是版本号的唯一来源，缺了打出来的包版本号是错的。")
        print("  在项目根创建它（一行版本号）。")
        sys.exit(1)

    # 直播伴侣解锁脚本：界面「解锁调试端口」按钮要调用它，缺了按钮会提示找不到脚本。
    for patch_name in ("companion-cdp-patch.ps1", "companion-cdp-patch.bat"):
        patch_file = COMPANION_SCRIPTS / patch_name
        if not patch_file.is_file():
            print(f"\n* 打包中止: 缺少直播伴侣解锁脚本 {patch_file}")
            sys.exit(1)
        args += ["--add-data", f"{patch_file}{os.pathsep}scripts"]
    print("  伴侣解锁脚本: 已打包 scripts/companion-cdp-patch.ps1 和 .bat")

    args.append(str(ROOT / "main.py"))
    print(f"  窗口模式: {'控制台' if console else '后台（无控制台）'}")

    try:
        run(args)
    except subprocess.CalledProcessError as exc:
        print(f"\n* 打包失败: {exc}")
        print("  1) 先 --console 跑一遍看真实报错")
        print("  2) 确认依赖完整: uv sync --all-extras")
        print("  3) 单个模块能否导入: python -c \"import src.main\"")
        sys.exit(1)

    shutil.rmtree(work, ignore_errors=True)

    out_dir = DIST_DIR / APP_NAME
    exe = out_dir / f"{APP_NAME}{EXE_SUFFIX}"
    if not exe.exists():
        print(f"\n  错误: 未找到 {exe}")
        sys.exit(1)

    copy_vendor_ffmpeg(out_dir)
    if browsers:
        copy_browsers(out_dir)

    total = sum(f.stat().st_size for f in out_dir.rglob("*") if f.is_file())
    print(f"\n  * 打包完成 -> {exe}")
    print(f"  * 输出目录大小: {total / 1024 / 1024:.2f} MB")
    if not console and IS_WIN:
        print("  * 日志在安装目录根下（app.log / crash.log；滚动日志在 logs\\）")

    write_start_script(out_dir)


def write_start_script(out_dir: Path) -> None:
    bat = f"""@echo off
chcp 65001 >nul
title 直播助手 本地服务
cd /d "%~dp0"
echo 服务地址 http://127.0.0.1:18765 ，Ctrl+C 停止
{APP_NAME}.exe
pause
"""
    target = out_dir / "start_server.bat"
    target.write_text(bat, encoding="utf-8")
    print(f"  * 已创建启动脚本: {target}")


# 打包版里 Playwright 的 frozen 分支会把 PLAYWRIGHT_BROWSERS_PATH 设成 0，
# 也就是只认 <_internal>/playwright/driver/package/.local-browsers；不把内核塞进去，
# 采集就永远报「Executable doesn't exist」。CDP 直连虽然能退回系统 Chrome/Edge，
# 但主播机器不一定装了，所以默认把 ms-playwright 里已有的内核一起打进包。
MS_PLAYWRIGHT = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / "ms-playwright"


def _dir_size(path: Path) -> int:
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


def copy_vendor_ffmpeg(out_dir: Path) -> None:
    """把自带 ffmpeg/ffplay 复制进包内 _internal/vendor/ffmpeg。

    src/core/ffmpeg.py 的查找顺序里，打包态 _MEIPASS(_internal) 下的 vendor/ffmpeg
    是第一优先落点；缺了它，TTS 转码和音画同步会在主播机器上报「未找到 ffmpeg」。
    所以这里缺件直接中止打包，而不是打出一个「装完哑巴」的包。
    """
    missing = [name for name in REQUIRED_BINARIES if not (VENDOR_FFMPEG / name).is_file()]
    if missing:
        print(f"\n* 打包中止: 自带运行时缺 {', '.join(missing)}")
        print(f"  期望位置: {VENDOR_FFMPEG}")
        print("  这两个都是静态单文件的 gyan.dev essentials 构建（ffmpeg 负责转码、")
        print("  ffplay 负责音画同步），运行 release/fetch_ffmpeg.py 下载并校验后再打包")
        print("  （离线：设置 LIVESTREAM_FFMPEG_ZIP 指向 ffmpeg-7.1-essentials_build.zip）。")
        sys.exit(1)

    target = out_dir / "_internal" / "vendor" / "ffmpeg"
    target.mkdir(parents=True, exist_ok=True)
    for src in sorted(VENDOR_FFMPEG.iterdir()):
        if not src.is_file():
            continue
        shutil.copy2(src, target / src.name)
        print(f"  自带运行时: {src.name}（{src.stat().st_size / 1024 / 1024:.1f} MB）")
    print(f"  自带运行时: 已复制到 {target}（{_dir_size(target) / 1024 / 1024:.1f} MB，静态单文件、无需另装）")


def _required_browser_revisions(driver_dir: Path) -> list[tuple[str, str]]:
    """playwright 驱动 browsers.json 要求的（目录名前缀, 修订号）。

    打包版把 PLAYWRIGHT_BROWSERS_PATH 设成 0，只认 .local-browsers 里与 browsers.json
    完全对应的 revision 目录；多拷别的版本，一个就白占 ~180 MB。
    """
    manifest = driver_dir / "package" / "browsers.json"
    if not manifest.is_file():
        return []
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    pairs: list[tuple[str, str]] = []
    for item in data.get("browsers", []) or []:
        name = str(item.get("name") or "")
        revision = str(item.get("revision") or "")
        if not revision or not item.get("installByDefault", True):
            continue
        if name == "chromium":
            pairs.append(("chromium", revision))
        elif name == "chromium-headless-shell":
            pairs.append(("chromium_headless_shell", revision))
    return pairs


def copy_browsers(out_dir: Path) -> None:
    """把 Chromium 内核复制进 .local-browsers（没有就跳过，运行时会退回系统浏览器）。"""
    driver_dir = out_dir / "_internal" / "playwright" / "driver"
    target = driver_dir / "package" / ".local-browsers"
    if not driver_dir.is_dir():
        print("  浏览器内核: 包里没有 playwright 驱动，跳过（运行时用系统 Chrome/Edge）")
        return

    required = _required_browser_revisions(driver_dir)
    if not required:
        print("  浏览器内核: 读不到 browsers.json，跳过（运行时用系统 Chrome/Edge）")
        return

    target.mkdir(parents=True, exist_ok=True)
    copied = 0
    missing: list[str] = []
    for prefix, revision in required:
        src = MS_PLAYWRIGHT / f"{prefix}-{revision}"
        if not src.is_dir():
            missing.append(src.name)
            continue
        dst = target / src.name
        if dst.exists():
            continue
        print(f"  浏览器内核: 复制 {src.name} ...")
        shutil.copytree(src, dst)
        copied += _dir_size(dst)
    if copied:
        print(f"  浏览器内核: 已复制 {copied / 1024 / 1024:.1f} MB -> {target}")
    if missing:
        # 默认要求内置：缺修订号就直接中止，别打出一个「装完没有 Chrome」的包
        print(f"\n* 打包中止: 浏览器内核缺失 {', '.join(missing)}（browsers.json 要求的正是这个修订号）")
        print("  先下载内核: .venv\\Scripts\\python.exe -m playwright install chromium")
        print("  只想要瘦身版（用系统 Edge/Chrome）再显式加 --no-browsers")
        sys.exit(1)


def main() -> None:
    parser = argparse.ArgumentParser(description="直播助手 后端打包脚本")
    parser.add_argument("--clean", action="store_true", help="打包前清理 release/build 与 release/dist")
    parser.add_argument("--console", action="store_true", help="保留控制台窗口（调试用）")
    parser.add_argument("--upx", action="store_true", help="启用 UPX 压缩（⚠ 增加杀软误报）")
    # 2026-11 起默认把 Chromium 内核打进包（按用户要求：装完即用，不依赖系统 Edge/Chrome）。
    # --no-browsers 只留给调试 / 极限瘦身；真要省 700 MB 再显式关掉。
    parser.add_argument("--browsers", dest="browsers", action="store_true", default=True,
                        help=argparse.SUPPRESS)
    parser.add_argument("--no-browsers", dest="browsers", action="store_false",
                        help="不内置 Chromium 内核（默认内置；仅调试/瘦身用）")
    args = parser.parse_args()

    os.chdir(ROOT)
    # 自带 ffmpeg/ffplay 不再进 git（182 MB），打包前按固定 SHA-256 准备到 vendor/ffmpeg/。
    # 已有且校验通过就跳过；离线机器用 LIVESTREAM_FFMPEG_ZIP 指定本地 zip。
    try:
        from fetch_ffmpeg import ensure_vendor_ffmpeg  # noqa: PLC0415

        ensure_vendor_ffmpeg(log=print)
    except Exception as exc:  # noqa: BLE001 - 打包前统一落成可操作提示
        print(f"\n* 打包中止: 无法准备自带 ffmpeg/ffplay：{exc}")
        print("  在项目根目录执行 .venv\\Scripts\\python.exe release\\fetch_ffmpeg.py 查看详细原因；")
        print("  离线可设置 LIVESTREAM_FFMPEG_ZIP 指向 ffmpeg-7.1-essentials_build.zip 再重试")
        sys.exit(1)
    # 同一时间只允许一个 PyInstaller：并发构建会互相删 workpath，报 base_library.zip 找不到
    lock = acquire_build_lock("pyinstaller")
    if lock is None:
        print("\n* " + busy_hint())
        sys.exit(2)
    try:
        if args.clean:
            print("* 清理构建目录...")
            shutil.rmtree(DIST_DIR, ignore_errors=True)
            clean_stale_build(_app_workdir())
            print("  清理完成")
        build(console=args.console, use_upx=args.upx, browsers=args.browsers)
    finally:
        release_build_lock(lock)


if __name__ == "__main__":
    main()
