# -*- coding: UTF-8 -*-
"""网页直播源的 WebSocket 帧采集：注入 JS 抓帧 + 宽松 JSON 解析。

为什么需要它：淘宝 / 美团 / 快手 / 小红书 / 京东的弹幕主通道都是页面内的
WebSocket（快手是 protobuf，其余多为 JSON），DOM 里只有渲染出来的那几条，
虚拟列表滚动后旧节点会被回收，中控台的徽标又常和正文糊在同一个节点里。
参考实现（思路，不复制代码）：

  * Superheroff/kuaishou_websocket —— 快手：page.on("websocket") 只认弹幕连接
    （当时是 URL 含 "/websocket"；2026-12 起 websocketinfo 下发的是
    livejs.../groupN，本项目的 WS_URL_HINTS 同时覆盖新旧地址），帧是 protobuf
    （SocketMessage.payloadType == 310 时 payload 解成 SCWebFeedPush，
    commentFeeds[].user.userName + content）。
  * hzw-object/SkyComment —— 淘宝：猜 selectors 之外还读 pagesocket 的
    {"messages": [{"type": "chat", "user": {"nickname"}, "content"}]}。
  * markadc/meituan-live —— 美团：干脆不用浏览器，直接轮询官方 HTTP 接口。

本模块只做平台无关的那一半：把帧从页面里弄出来（ws_hook_script）、把一帧还原成
可解析的对象（decode_frame）、再从任意 JSON 里宽松地找出「昵称 + 内容」形状的
聊天记录（extract_chats）。精确解析（快手 protobuf 等）留在各自的源文件里。
"""
from __future__ import annotations

import base64
import binascii
import json
from typing import Any, Iterable

# 注入脚本打 console 时用的前缀；web_base 里按这个前缀路由 console 行
FRAME_PREFIX = "ZBWS:"

MAX_FRAME_CHARS = 120_000   # 单帧上限（超出只记个截断标记，避免 console 消息过大）
MAX_CHAT_CHARS = 300        # 单条聊天内容上限，与 web_base.MAX_LINE_LEN 对齐
MAX_CHATS = 60              # 一帧里最多取多少条聊天
MAX_DEPTH = 6               # JSON 递归深度（防止把整棵页面状态树走一遍）

# 正文键（按优先级）：不同平台各叫各的
CONTENT_KEYS = (
    "content", "text", "msg", "message", "danmu", "comment", "say", "words", "txt",
)
# 昵称键（按优先级）
NICK_KEYS = (
    "nick", "nickName", "nickname", "uname", "userName", "username", "user_name",
    "senderName", "sender_name", "displayName", "display_name", "authorName",
    "author_name", "name",
)
# 昵称可能挂在下面这些子对象里（淘宝 user.nickname、美团 imUserDTO.userName 等）
USER_HOLDERS = (
    "user", "sender", "from", "author", "userInfo", "user_info", "imUserDTO",
    "im_user_dto", "member", "userDTO",
)
# 子对象里再套一层的容器名
NESTED_HOLDERS = ("baseInfo", "base_info", "base", "profile", "info")
# 消息 ID 键（用于跨帧去重）
ID_KEYS = (
    "id", "uid", "userId", "user_id", "principalId", "principal_id",
    "commentId", "comment_id", "msgId", "msg_id", "messageId",
)


def ws_hook_script(hints: Iterable[str] = (), prefix: str = FRAME_PREFIX) -> str:
    """生成注入脚本：patch window.WebSocket，把收发的帧打成 console.debug 行。

    hints 是 URL 子串白名单（小写比较，空 = 全抓）。只抓这几条连接，避免把埋点、
    心跳、IM 客服之类的 socket 也灌进采集器。
    """
    wanted = [str(item).strip().lower() for item in hints if str(item).strip()]
    return (
        "(() => {"
        "  if (window.__livestreamWsHook) { return; }"
        "  window.__livestreamWsHook = true;"
        f"  var PREFIX = {json.dumps(prefix)};"
        f"  var HINTS = {json.dumps(wanted, ensure_ascii=False)};"
        f"  var LIMIT = {MAX_FRAME_CHARS};"
        "  var Native = window.WebSocket;"
        "  if (!Native || !Native.prototype) { return; }"
        "  function emit(obj) {"
        "    try {"
        "      var text = PREFIX + JSON.stringify(obj);"
        "      if (text.length > LIMIT + 400) {"
        "        text = PREFIX + JSON.stringify({url: (obj && obj.url) || '', dir: (obj && obj.dir) || '', truncated: true});"
        "      }"
        "      console.debug(text);"
        "    } catch (e) {}"
        "  }"
        "  function b64(buf) {"
        "    try {"
        "      var bytes = new Uint8Array(buf);"
        "      var out = '';"
        "      var chunk = 0x8000;"
        "      for (var i = 0; i < bytes.length; i += chunk) {"
        "        out += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));"
        "      }"
        "      return btoa(out);"
        "    } catch (e) { return ''; }"
        "  }"
        "  function wanted(url) {"
        "    if (!HINTS.length) { return true; }"
        "    var low = String(url || '').toLowerCase();"
        "    for (var i = 0; i < HINTS.length; i += 1) {"
        "      if (low.indexOf(HINTS[i]) >= 0) { return true; }"
        "    }"
        "    return false;"
        "  }"
        "  function sendFrame(ws, out, dir) {"
        "    out.url = String((ws && ws.url) || '');"
        "    out.dir = dir;"
        "    emit(out);"
        "  }"
        "  function readBlob(ws, blob, dir) {"
        "    try {"
        "      if (blob.size > LIMIT) { sendFrame(ws, {truncated: true}, dir); return; }"
        "      var reader = new FileReader();"
        "      reader.onload = function () {"
        "        try {"
        "          var enc = b64(reader.result);"
        "          if (enc) { sendFrame(ws, {b64: enc}, dir); }"
        "        } catch (e) {}"
        "      };"
        "      reader.onerror = function () {};"
        "      reader.readAsArrayBuffer(blob);"
        "    } catch (e) {}"
        "  }"
        "  function tap(ws, data, dir) {"
        "    try {"
        "      if (typeof data === 'string') {"
        "        sendFrame(ws, {text: data.slice(0, LIMIT)}, dir);"
        "        return;"
        "      }"
        "      /* 页面没设 binaryType 时二进制帧是 Blob（页面自己用 FileReader 读）；"
        "         以前只认 byteLength，这类帧全丢，表现是「已连接、零弹幕」。 */"
        "      if (typeof Blob !== 'undefined' && data instanceof Blob) {"
        "        readBlob(ws, data, dir);"
        "        return;"
        "      }"
        "      if (data && typeof data.byteLength === 'number') {"
        "        var buf = data;"
        "        if (data.buffer && typeof data.byteOffset === 'number') {"
        "          buf = (data.byteOffset === 0 && data.byteLength === data.buffer.byteLength)"
        "            ? data.buffer"
        "            : data.buffer.slice(data.byteOffset, data.byteOffset + data.byteLength);"
        "        }"
        "        var enc = b64(buf);"
        "        if (enc) { sendFrame(ws, {b64: enc}, dir); }"
        "      }"
        "    } catch (e) {}"
        "  }"
        "  var proto = Native.prototype;"
        "  var nativeAdd = proto.addEventListener;"
        "  if (nativeAdd) {"
        "    proto.addEventListener = function (type, listener, opts) {"
        "      if (type !== 'message' || typeof listener !== 'function' || !wanted(this.url)) {"
        "        return nativeAdd.call(this, type, listener, opts);"
        "      }"
        "      var self = this;"
        "      var wrapped = function (ev) { tap(self, ev && ev.data, 'in'); return listener.call(this, ev); };"
        "      return nativeAdd.call(this, type, wrapped, opts);"
        "    };"
        "  }"
        "  var nativeSend = proto.send;"
        "  if (nativeSend) {"
        "    proto.send = function (data) { tap(this, data, 'out'); return nativeSend.apply(this, arguments); };"
        "  }"
        "  var desc = Object.getOwnPropertyDescriptor(proto, 'onmessage');"
        "  if (desc && desc.set) {"
        "    Object.defineProperty(proto, 'onmessage', {"
        "      configurable: true,"
        "      enumerable: desc.enumerable,"
        "      get: desc.get,"
        "      set: function (fn) {"
        "        if (typeof fn !== 'function' || !wanted(this.url)) { return desc.set.call(this, fn); }"
        "        var self = this;"
        "        var wrapped = function (ev) { tap(self, ev && ev.data, 'in'); return fn.call(this, ev); };"
        "        return desc.set.call(this, wrapped);"
        "      }"
        "    });"
        "  }"
        "})();"
    )


def decode_frame(frame: dict[str, Any]) -> tuple[str, Any]:
    """把注入脚本打出的一帧还原成 (kind, payload)。

    kind 取值：json（文本且是 JSON）/ text（文本但不是 JSON）/
    bytes（二进制，已 base64 解码）/ empty（认不出来）。
    """
    if not isinstance(frame, dict):
        return "empty", None
    if frame.get("truncated"):
        return "empty", None
    raw = frame.get("b64")
    if isinstance(raw, str) and raw:
        try:
            data = base64.b64decode(raw, validate=False)
        except (binascii.Error, ValueError):
            return "empty", None
        # 非法 base64 在 validate=False 下会被解成空字节，按「认不出来」处理
        return ("bytes", data) if data else ("empty", None)
    text = frame.get("text")
    if isinstance(text, str) and text:
        stripped = text.strip()
        if stripped[:1] in ("{", "["):
            try:
                return "json", json.loads(stripped)
            except ValueError:
                return "text", text
        return "text", text
    return "empty", None


def _clean(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    text = " ".join(value.split())
    return text[:MAX_CHAT_CHARS]


def _first_text(node: dict[str, Any], keys: Iterable[str]) -> str:
    for key in keys:
        text = _clean(node.get(key))
        if text:
            return text
    return ""


def nick_of(node: dict[str, Any]) -> str:
    """从一条记录里找昵称（直接字段 → user/sender 子对象 → 子对象再套一层）。"""
    text = _first_text(node, NICK_KEYS)
    if text:
        return text
    for holder in USER_HOLDERS:
        sub = node.get(holder)
        if not isinstance(sub, dict):
            continue
        text = _first_text(sub, NICK_KEYS)
        if text:
            return text
        for inner in NESTED_HOLDERS:
            deep = sub.get(inner)
            if isinstance(deep, dict):
                text = _first_text(deep, NICK_KEYS)
                if text:
                    return text
    return ""


def record_id(node: dict[str, Any]) -> str:
    """消息 ID（字符串化；没有返回空串）。"""
    for key in ID_KEYS:
        value = node.get(key)
        if isinstance(value, (str, int)) and str(value).strip():
            return str(value).strip()
    for holder in USER_HOLDERS:
        sub = node.get(holder)
        if isinstance(sub, dict):
            for key in ID_KEYS:
                value = sub.get(key)
                if isinstance(value, (str, int)) and str(value).strip():
                    return str(value).strip()
    return ""


def _as_chat(node: dict[str, Any]) -> dict[str, str] | None:
    """一条记录看起来像聊天就返回 {user, content, id}，否则 None。"""
    content = _first_text(node, CONTENT_KEYS)
    if not content:
        return None
    user = nick_of(node)
    if not user and not any(key in node for key in USER_HOLDERS):
        # 连昵称容器都没有的 {"text": ...} 多半是 UI 配置，不是弹幕
        return None
    if content == user:
        return None
    return {"user": user, "content": content, "id": record_id(node)}


def extract_chats(obj: Any, limit: int = MAX_CHATS) -> list[dict[str, str]]:
    """在任意 JSON 结构里递归找出聊天记录（同名同内容的只留一条）。"""
    found: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def walk(node: Any, depth: int) -> None:
        if len(found) >= limit or depth > MAX_DEPTH:
            return
        if isinstance(node, list):
            for item in node:
                walk(item, depth + 1)
                if len(found) >= limit:
                    return
            return
        if not isinstance(node, dict):
            return
        record = _as_chat(node)
        if record is not None:
            key = (record["user"], record["content"])
            if key not in seen:
                seen.add(key)
                found.append(record)
            return
        for value in node.values():
            walk(value, depth + 1)
            if len(found) >= limit:
                return

    walk(obj, 0)
    return found
