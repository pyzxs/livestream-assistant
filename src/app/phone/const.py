# -*- coding: UTF-8 -*-
"""手机摄像头这一域的三条路径 / 默认端口：后端（view / 服务）与前端（画布、绿幕窗口）共用一份。

单独放一个零依赖的小模块，是为了让 video_sync 这种底层服务也能引到常量，
不必把整个 PhoneCam（要 segno / cryptography / uvicorn）拖进它的 import 链。
"""

# 主服务（127.0.0.1）上的 MJPEG 出口：画布预览和绿幕窗口都用 <img> 拉它。
PHONE_STREAM_PATH = "/api/phone/stream"
# 手机页路径（只在那个独立的 https 小服务上）
PHONE_PAGE_PATH = "/phone"
PHONE_WS_PATH = "/phone/ws"
# 手机页的静态资源（同一个 https 小服务）
PHONE_STATIC_PREFIX = "/phone-static"
# 手机连接服务默认端口：18765 是主服务，挨着再占一个，避免和常见端口撞车
DEFAULT_PHONE_PORT = 18766
