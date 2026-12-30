r"""把自带 ffmpeg / ffplay 从「提交进仓库」改成「构建期下载」。

为什么要改：两个静态单文件加起来 182 MB（ffmpeg.exe 83.6 MB + ffplay.exe 98.6 MB），
已经钉在 git 历史里；每次 clone、每个 tag 都带着它们，仓库瘦不下来。现在：

- 仓库只保留 LICENSE.txt / NOTICE.md，可执行文件不进 git（.gitignore 已忽略 vendor/ffmpeg）；
- 打包（install.py）或单独需要时运行本脚本，按固定版本 + 固定 SHA-256 下载到
  vendor/ffmpeg/，下载、解压、校验都在这一个文件里完成（只用标准库）；
- 版本固定在 FFMPEG_VERSION，URL 指向 GyanD/codexffmpeg 的 Release 资产（gyan.dev 的
  essentials 构建，跟之前的 7.1 完全一致）；解压后逐个校验 exe 的 SHA-256，
  不匹配就删掉临时文件并报错，绝不把来源不明的二进制放进包；
- 离线 / 内网机器：设置 LIVESTREAM_FFMPEG_ZIP=<本地 zip 路径> 指向预先下好的
  ffmpeg-7.1-essentials_build.zip（或把 zip 放到 .cache/ffmpeg/ 下），
  仍然会校验 exe 的 SHA-256。也可用 LIVESTREAM_FFMPEG_URL 换镜像地址。

用法（在项目根目录）：
    .venv\Scripts\python.exe release\fetch_ffmpeg.py            # 缺就下载，已有且校验通过就跳过
    .venv\Scripts\python.exe release\fetch_ffmpeg.py --check    # 只校验（CI / 自检用），缺了退出码 1
    .venv\Scripts\python.exe release\fetch_ffmpeg.py --force    # 强制重新下载
    .venv\Scripts\python.exe release\fetch_ffmpeg.py --zip D:\path\ffmpeg-7.1-essentials_build.zip

安装包自带（_internal/vendor/ffmpeg）依旧由 build.py 从 vendor/ffmpeg/ 复制，
运行期查找逻辑在 src/core/ffmpeg.py，本脚本不碰它们。
"""
from __future__ import annotations

import argparse
import hashlib
import os
import sys
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent   # release/
ROOT = SCRIPT_DIR.parent                       # 项目根
VENDOR_DIR = ROOT / "vendor" / "ffmpeg"
CACHE_DIR = SCRIPT_DIR / ".cache" / "ffmpeg"

# 与官方 7.1-essentials_build 压缩包对应；升级时同步更新版本号与校验值。
FFMPEG_VERSION = "7.1"
ZIP_NAME = f"ffmpeg-{FFMPEG_VERSION}-essentials_build.zip"
ZIP_URL = (
    "https://github.com/GyanD/codexffmpeg/releases/download/"
    f"{FFMPEG_VERSION}/{ZIP_NAME}"
)
# 解压后逐个校验 exe 的 SHA-256（zip 本身不再单独钉哈希，最终以包内二进制为准）
BINARIES: dict[str, str] = {
    "ffmpeg.exe": "2ce797a0f88d7f067180338fb227f7b1928ea727bd9a4d7a1d022f7c52af71a3",
    "ffplay.exe": "c5072709d93eee7b40891109e282486b5089e84ea7ce02010a48ff1b79e5b11a",
}
DOWNLOAD_TIMEOUT = 60
CHUNK_SIZE = 1024 * 1024


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(CHUNK_SIZE), b""):
            h.update(chunk)
    return h.hexdigest()


def missing_or_invalid(out_dir: Path = VENDOR_DIR, expected: dict[str, str] | None = None) -> list[str]:
    """返回「缺失或哈希不符」的文件名列表（空列表 = 当前可用）。"""
    expected = BINARIES if expected is None else expected
    bad: list[str] = []
    for name, want in expected.items():
        path = out_dir / name
        if not path.is_file():
            bad.append(name)
            continue
        if sha256_file(path).lower() != want.lower():
            bad.append(name)
    return bad


def _download_zip(url: str, dest: Path, log) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    log(f"  下载 {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "livestream-fetch-ffmpeg"})
    try:
        with urllib.request.urlopen(req, timeout=DOWNLOAD_TIMEOUT) as resp, part.open("wb") as out:
            total = int(resp.headers.get("Content-Length") or 0)
            done = 0
            last_print = -1
            while True:
                chunk = resp.read(CHUNK_SIZE)
                if not chunk:
                    break
                out.write(chunk)
                done += len(chunk)
                if total:
                    pct = done * 100 // total
                    if pct // 10 != last_print // 10 or pct == 100:
                        last_print = pct
                        log(f"    {pct:3d}%  {done / 1024 / 1024:.1f} / {total / 1024 / 1024:.1f} MB")
                else:
                    log(f"    {done / 1024 / 1024:.1f} MB")
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        part.unlink(missing_ok=True)
        raise RuntimeError(
            f"下载失败：{exc}。可手动下载 {ZIP_NAME} 后设置 LIVESTREAM_FFMPEG_ZIP 指向它，"
            f"或放到 {dest} 再重试"
        ) from exc
    os.replace(part, dest)
    log(f"  已缓存到 {dest}（{dest.stat().st_size / 1024 / 1024:.1f} MB）")


def _extract_from_zip(zip_path: Path, out_dir: Path, expected: dict[str, str], log) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
        for name, want in expected.items():
            candidates = [
                n for n in names
                if n == f"bin/{name}" or n.endswith(f"/bin/{name}")
            ]
            if not candidates:
                raise RuntimeError(f"{zip_path} 里找不到 {name}（不是 gyan.dev essentials 构建？）")
            member = candidates[0]
            tmp = out_dir / f".{name}.tmp"
            h = hashlib.sha256()
            with zf.open(member) as src, tmp.open("wb") as dst:
                while True:
                    chunk = src.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    dst.write(chunk)
                    h.update(chunk)
            got = h.hexdigest()
            if got.lower() != want.lower():
                tmp.unlink(missing_ok=True)
                raise RuntimeError(
                    f"{name} 的 SHA-256 与预期不一致：期望 {want}，实际 {got}。"
                    f"请确认 {ZIP_NAME} 来源（官方 gyan.dev essentials 构建，ffmpeg {FFMPEG_VERSION}）"
                )
            target = out_dir / name
            os.replace(tmp, target)
            log(f"  已解压并校验 {name}（{target.stat().st_size / 1024 / 1024:.1f} MB）")
            written.append(target)
    return written


def ensure_vendor_ffmpeg(
    out_dir: Path | None = None,
    zip_path: Path | None = None,
    *,
    force: bool = False,
    expected: dict[str, str] | None = None,
    log=print,
) -> list[Path]:
    """确保 out_dir 下的自带 ffmpeg / ffplay 存在且 SHA-256 正确；返回文件路径列表。

    已有且校验通过的文件不动（除非 force）；否则依次找：显式 zip_path、
    环境变量 LIVESTREAM_FFMPEG_ZIP、缓存 zip、网络下载。最终仍以 exe 的 SHA-256 为准。
    """
    out_dir = out_dir or VENDOR_DIR
    expected = BINARIES if expected is None else expected
    bad = missing_or_invalid(out_dir, expected)
    if not bad and not force:
        return [out_dir / name for name in expected]
    if bad and not force:
        log(f"  自带运行时缺失/校验不符：{', '.join(bad)}，开始准备 {ZIP_NAME}")

    src_zip: Path | None = None
    if zip_path is not None:
        src_zip = Path(zip_path)
        if not src_zip.is_file():
            raise RuntimeError(f"指定的 zip 不存在：{src_zip}")
    else:
        env_zip = os.environ.get("LIVESTREAM_FFMPEG_ZIP", "").strip()
        if env_zip:
            src_zip = Path(env_zip)
            if not src_zip.is_file():
                raise RuntimeError(f"环境变量 LIVESTREAM_FFMPEG_ZIP 指向的文件不存在：{src_zip}")
        else:
            cached = CACHE_DIR / ZIP_NAME
            if cached.is_file() and not force:
                src_zip = cached
    if src_zip is None:
        url = os.environ.get("LIVESTREAM_FFMPEG_URL", "").strip() or ZIP_URL
        cached = CACHE_DIR / ZIP_NAME
        if not cached.is_file() or force:
            _download_zip(url, cached, log)
        src_zip = cached

    try:
        written = _extract_from_zip(src_zip, out_dir, expected, log)
    except zipfile.BadZipFile as exc:
        # 缓存坏了：删掉再让调用方重试一次（只对缓存 zip 这样做）
        if src_zip == CACHE_DIR / ZIP_NAME:
            src_zip.unlink(missing_ok=True)
        raise RuntimeError(f"{src_zip} 不是有效的 zip：{exc}") from exc
    return written


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="下载/校验自带 ffmpeg、ffplay（不进 git）")
    parser.add_argument("--check", action="store_true", help="只校验，不下载")
    parser.add_argument("--force", action="store_true", help="强制重新下载")
    parser.add_argument("--zip", dest="zip_path", default="", help=f"本地 {ZIP_NAME} 路径")
    args = parser.parse_args(argv)

    if args.check:
        bad = missing_or_invalid()
        if bad:
            print(f"自带运行时缺失或校验不符：{', '.join(bad)}")
            print("  在项目根目录执行：.venv\\Scripts\\python.exe release\\fetch_ffmpeg.py")
            return 1
        print(f"自带运行时齐全：{', '.join(sorted(BINARIES))}（ffmpeg {FFMPEG_VERSION} essentials）")
        return 0
    try:
        paths = ensure_vendor_ffmpeg(
            zip_path=Path(args.zip_path) if args.zip_path else None,
            force=args.force,
        )
    except Exception as exc:  # noqa: BLE001 - CLI 顶层，给出可操作提示
        print(f"* 准备自带运行时失败：{exc}")
        return 1
    print(f"自带运行时就绪：{', '.join(p.name for p in paths)} -> {VENDOR_DIR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
