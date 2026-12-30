r"""应用后端入口：起本地服务（默认 127.0.0.1:18765）。

开发：python main.py
打包：python release\build.py -> release/dist/livestream-server/livestream-server.exe（Electron 壳会去拉它）

真正的 FastAPI 应用在 src/main.py（src/ 就是 Python 包，包名 src）；这个文件只负责
「让打包后的进程也有地方写日志」——Electron 用 --windowed 方式拉起 exe 时没有控制台，
stdout/stderr 全丢，所以这里把输出 tee 到 <数据根>\app.log，并且把整个启动流程包在
try/except 里，任何未捕获异常都落到 <数据根>\crash.log。

打包版的日志落点（数据根默认就是安装目录，规则见 src/config/settings.py 的 _resolve_root()）：
  <安装目录>\app.log              原始 stdout/stderr（本文件 tee 的，排查问题先看这个）
  <安装目录>\crash.log            启动异常 / 硬崩溃栈
  <安装目录>\logs\app_*.log       loguru 结构化日志（滚动，见 src/core/logging_setup.py）
app.log 故意放在安装目录根下：一眼能找到，
也不用在 C 盘用户目录里留文件。装到只读位置（Program Files）时才退回
%APPDATA%\LivestreamAssistant\app.log。
"""
import io
import os
import sys
import traceback
from pathlib import Path

APP_DATA_DIR = "LivestreamAssistant"


def _appdata_root() -> Path:
    """安装目录不可写时的回退根：%APPDATA%\\LivestreamAssistant（和 settings.APP_DATA_ROOT_NAME 同一个）。"""
    base = os.environ.get("APPDATA") or os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(base) / APP_DATA_DIR


def _install_root() -> Path | None:
    """打包后的安装目录；源码运行返回 None。

    后端 exe 在 <安装目录>\\backend\\livestream-server.exe（electron-builder 的 extraFiles），
    所以安装目录是 exe 所在目录的上一级（与 settings.install_root() 一致）。
    """
    if not getattr(sys, "frozen", False):
        return None
    return Path(sys.executable).resolve().parent.parent


def _writable(path: Path) -> bool:
    """真写一个探针文件再删：只读位置（Program Files / 只读 U 盘）必须能识别出来。"""
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".livestream-write-test"
        probe.write_text("", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def _log_root() -> Path:
    """日志根目录 = 数据根。优先级与 src/config/settings.py 的 _resolve_root() 完全一致：
    LIVESTREAM_DATA_DIR > PORTABLE_EXECUTABLE_DIR（可写时）> 安装目录（可写时）> %APPDATA%\\LivestreamAssistant。

    **不能直接 import src.config.settings 来拿 ROOT**：本文件是「连 src.main 都 import 失败」
    时的兜底，先把它依赖的 pydantic / loguru / 业务模块拉进来就没兜底了。
    改这里的规则必须同步改 settings._resolve_root()（同一个场景下两边的结果必须一模一样）。
    """
    env = os.environ.get("LIVESTREAM_DATA_DIR")
    if env:
        return Path(env).expanduser().resolve()
    portable = os.environ.get("PORTABLE_EXECUTABLE_DIR")
    if portable:
        candidate = Path(portable).expanduser()
        return candidate if _writable(candidate / "data") else _appdata_root()
    install = _install_root()
    if install is not None:
        return install if _writable(install / "data") else _appdata_root()
    return Path(__file__).resolve().parent  # 项目根（源码树）


def _app_log() -> Path:
    """原始输出日志：放在数据根（打包版 = 安装目录）根下，不进 logs\\ 子目录。"""
    return _log_root() / "app.log"


def _crash_log() -> Path:
    """崩溃日志：和 app.log 放一起，src/main.py 的 faulthandler 也写这个文件。"""
    return _log_root() / "crash.log"


# ── 强制 UTF-8 编码 ──
# Windows 中文版控制台默认 GBK，日志里的 emoji/中文会炸；这里统一改成 UTF-8。
for _name in ("stdout", "stderr"):
    _stream = getattr(sys, _name)
    if _stream is None:
        continue
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    elif hasattr(_stream, "buffer"):
        try:
            setattr(sys, _name, io.TextIOWrapper(_stream.buffer, encoding="utf-8", errors="replace"))
        except Exception:
            pass


if getattr(sys, "frozen", False):
    try:
        _log_path = _app_log()
        _log_path.parent.mkdir(parents=True, exist_ok=True)
        _log_fh = open(_log_path, "a", encoding="utf-8", buffering=1)
        _log_fh.write("\n" + "=" * 60 + "\n直播助手 后端启动\n" + "=" * 60 + "\n")
        _log_fh.write("日志文件: " + str(_log_path) + "\n")

        _orig_out = sys.__stdout__
        _orig_err = sys.__stderr__

        # TeeWriter 必须带 fileno()：windowed 打包版没有控制台，Playwright 拿
        # sys.stderr.fileno() 当 node.exe 的 stderr，拿不到就退回复制继承来的
        # STD_ERROR_HANDLE，受限环境里直接 [WinError 50]（详见 src/core/tee.py）。
        from src.core.tee import TeeWriter

        sys.stdout = TeeWriter(_orig_out, _log_fh)
        sys.stderr = TeeWriter(_orig_err, _log_fh)
    except Exception:
        pass


if __name__ == "__main__":
    try:
        from src.main import main

        main()
    except Exception:
        try:
            crash = _crash_log()
            crash.parent.mkdir(parents=True, exist_ok=True)
            with open(crash, "a", encoding="utf-8") as _f:
                _f.write("\n[CRASH] 未捕获异常:\n")
                traceback.print_exc(file=_f)
                _f.write("\n")
        except Exception:
            traceback.print_exc()
        sys.exit(1)