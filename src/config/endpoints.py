# -*- coding: UTF-8 -*-
'''软件名 / 版本 / 正式服 / 本地端口（从 settings.py 拆出；2026-12）。

settings.py 原样重导出，旧导入路径（from src.config.settings import ...）不受影响。'''
from __future__ import annotations

from .version import read_version as _read_version

APP_NAME = "直播助手"
# 版本号唯一来源 = 项目根目录的 version 文件（查找逻辑见 src/config/version.py）。
# 打包时 build.py 用 --add-data 把它放进包里，冻结版照样读得到；别在这里写死数字，

APP_VERSION = _read_version()


# ── 本地服务端口 ──
# 固定用 18765 这一档：它在 Windows 动态端口范围（默认 1024–15000）之外，
# 也躲开 Hyper-V / WSL / Docker 每次开机动态预留的那几段（8xxx–9xxx、50000–50060），
# 不会被临时出站连接或系统预留抢走，也不是常见服务端口。
# 8020、8765 都是历史默认端口（本机先后被别的工具 / 系统预留段撞上），已停用；
# 库里/导入的旧配置里读到它们一律迁到 DEFAULT_PORT（见 ServerConfig 的端口护栏
# 和 migrate_legacy_port()），界面与外部脚本都按迁移后的值走。
DEFAULT_PORT = 18765
LEGACY_PORTS: tuple[int, ...] = (8020, 8765)
