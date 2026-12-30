"""抖音登录态判定：只有登录用户才收得到礼物消息。

为什么单独一个模块：症状是「聊天/点赞/进场/粉丝团全都正常，礼物一条都没有」，
而代码里礼物分支也确实解析得出来 —— 真正的原因是抖音在**游客身份**下压根不下发
`WebcastGiftMessage`（上游同款项目 saermart/DouyinLiveWebFetcher issue #164 已确认是
抖音侧收紧策略：只有带登录 cookie 的请求才推礼物）。

所以「礼物 0 条」要先把这条说给用户听，否则界面只显示「礼物 0」，谁都会以为程序坏了
（2026-12 排查了一整天）。判定只看 cookie 里有没有 sessionid 那一族字段，不做网络探测。
"""
from __future__ import annotations

# 登录态的几种叫法：电脑端网页是 sessionid，站内/移动端是 sid_tt / sid_guard / sessionid_ss
LOGIN_COOKIE_NAMES = ("sessionid", "sessionid_ss", "sid_tt", "sid_guard")

GUEST_GIFT_HINT = (
    "抖音只给登录用户推礼物消息：现在是游客身份，聊天/点赞/进场/粉丝团都正常，"
    "但礼物一条都收不到。点「自动获取Cookie」扫码登录后再重启监听。"
)


def has_login_cookie(cookie: str) -> bool:
    """cookie 串里有没有登录态字段（只认名字，不验有效期）。"""
    raw = str(cookie or "")
    if not raw.strip():
        return False
    for part in raw.split(";"):
        name = part.split("=", 1)[0].strip()
        if name in LOGIN_COOKIE_NAMES:
            return True
    return False


def guest_gift_hint(cookie: str) -> str:
    """游客身份返回礼物提示文案；已登录返回空串。"""
    return "" if has_login_cookie(cookie) else GUEST_GIFT_HINT
