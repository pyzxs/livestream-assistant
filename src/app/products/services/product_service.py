# -*- coding: UTF-8 -*-
"""带货商品：本场选品的读写、上下文块、价格护栏、演示弹幕素材。

真源是 SQLite 的 products 表（core/db.py）。这里只做业务：

- 回复 / 话术生成时给模型一段「最小事实集」：命中的那件商品给全卡，没命中就给
  列表里第一件在售的 + 其余在售的一行速览。商品卡是事实来源，模型只准照着说。
- 生成后过一遍价格护栏：出现卡片里没有的「X元 / X块 / X折」或没写库存却说
  「最后 N 件」，整句换成兜底话术（宁可少说一句，也不能报错价）。
- 演示源（mock）的弹幕也从这里取材，保证「弹幕问的」和「商品卡里的」是同一件。

注：2026-12 起界面不再有「正在讲」这一件（用户要求去掉）：商品就是一张有序清单，
弹幕问到哪件就答哪件，没问到就答清单第一件在售的。库里 is_current 列仍保留（不做迁移），
但已经没有任何地方读它来选商品。
"""
from __future__ import annotations

import re
import time
from collections import deque
from typing import Any

from src.core import db

# 一小时内只记最近几次「观众提到哪件」，紧跟其后的「多少钱 / 还有吗」就认这件
MENTION_TTL = 60.0
MAX_ALIAS_SPLIT = re.compile(r"[、,，/|;；\s]+")
PRICE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(元|块|折)")
STOCK_RE = re.compile(r"(最后|仅剩|只剩)\s*\d+\s*(件|单|份|套|个)")
_mentions: deque[tuple[float, int]] = deque(maxlen=20)

# ── 小工具 ──
def _text(value: Any) -> str:
    return str(value or "").strip()


def _lines(value: Any) -> list[str]:
    return [line.strip() for line in str(value or "").splitlines() if line.strip()]


def _money(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return ""
    if not number:
        return ""
    if abs(number - round(number)) < 0.005:
        return "%d" % int(round(number))
    return ("%.2f" % number).rstrip("0").rstrip(".")


def _num(value: Any) -> float:
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        return 0.0


def _int(value: Any) -> int:
    try:
        return max(0, int(float(value)))
    except (TypeError, ValueError):
        return 0


def _media_path(value: Any) -> str:
    """商品图 / 视频路径：允许 http(s) 外链，其余按 data/视频 下的相对路径收干净。"""
    text = _text(value)[:500]
    if not text:
        return ""
    if text.startswith(("http://", "https://", "data:")):
        return text
    text = text.replace("\\", "/").lstrip("/")
    return "/".join(part for part in text.split("/") if part not in ("", ".", ".."))


def normalize_payload(data: dict[str, Any]) -> dict[str, Any]:
    """接口层 -> 数据库字段，顺手把空串 / 负数 / 超长名字收干净。"""
    out: dict[str, Any] = {}
    if "name" in data:
        out["name"] = _text(data.get("name"))[:60]
    if "alias" in data:
        out["alias"] = _text(data.get("alias"))[:200]
    for key in ("price", "original_price"):
        if key in data:
            out[key] = round(_num(data.get(key)), 2)
    for key in ("promo", "spec", "selling_points", "faq", "stock_text", "notes"):
        if key in data:
            out[key] = _text(data.get(key))[:2000]
    for key in ("image", "video"):
        if key in data:
            out[key] = _media_path(data.get(key))
    if "link_no" in data:
        out["link_no"] = _int(data.get("link_no"))
    for key in ("active", "is_current"):
        if key in data:
            out[key] = bool(data.get(key))
    if "sort" in data:
        out["sort"] = _int(data.get("sort"))
    return out


# ── CRUD ──
def list_products(active_only: bool = False) -> list[dict[str, Any]]:
    return db.product_rows(active_only=active_only)


def create_product(data: dict[str, Any]) -> dict[str, Any]:
    payload = normalize_payload(data)
    if not payload.get("name"):
        raise ValueError("商品名不能为空")
    return db.product_create(payload)


def update_product(pid: int, data: dict[str, Any]) -> dict[str, Any]:
    payload = normalize_payload(data)
    if "name" in payload and not payload["name"]:
        raise ValueError("商品名不能为空")
    if not payload:
        return db.product_get(pid) or {}
    row = db.product_update(pid, payload)
    if row is None:
        raise ValueError("商品不存在")
    return row


def delete_product(pid: int) -> bool:
    return db.product_delete(pid)


def set_current(pid: int) -> bool:
    return db.product_set_current(pid)


def reorder(ids: list[int]) -> bool:
    return db.product_reorder([int(i) for i in ids if str(i).strip().isdigit()])


# ── 匹配：弹幕问的是哪件 ──
def _match_text(text: str) -> dict[str, Any] | None:
    """按商品名 / 别名 / 「N号链接」匹配；命中多个时取名字最长的（避免「面膜」抢了「面膜纸」）。"""
    probe = _text(text).lower()
    if not probe:
        return None
    best: tuple[int, dict[str, Any]] | None = None
    for row in db.product_rows(active_only=True):
        tokens = [row["name"]] + [t for t in MAX_ALIAS_SPLIT.split(row.get("alias") or "") if t]
        link = int(row.get("link_no") or 0)
        if link and re.search(r"%d\s*号" % link, probe):
            tokens.append("%d号链接" % link)
        for token in tokens:
            token = token.strip().lower()
            if token and token in probe and (best is None or len(token) > best[0]):
                best = (len(token), row)
    return best[1] if best else None


def _recent_mention() -> dict[str, Any] | None:
    now = time.time()
    while _mentions and now - _mentions[-1][0] > MENTION_TTL:
        _mentions.pop()
    if not _mentions:
        return None
    return db.product_get(_mentions[-1][1])


def remember(product_id: int) -> None:
    if product_id:
        _mentions.append((time.time(), int(product_id)))


def resolve_product(text: str = "") -> tuple[dict[str, Any] | None, str]:
    """给回复用的那件商品 + 匹配方式（hit / recent / first / none）。"""
    hit = _match_text(text)
    if hit is not None:
        remember(hit["id"])
        return hit, "hit"
    recent = _recent_mention()
    if recent is not None:
        return recent, "recent"
    rows = db.product_rows(active_only=True)
    if rows:
        return rows[0], "first"
    return None, "none"


# ── 上下文块 ──
def _faq_pairs(raw: str, limit: int = 3) -> list[str]:
    out: list[str] = []
    for line in _lines(raw):
        for sep in ("→", "->", "=>", "|"):
            if sep in line:
                question, answer = line.split(sep, 1)
                out.append("%s → %s" % (question.strip(), answer.strip()))
                break
        else:
            out.append(line)
        if len(out) >= limit:
            break
    return out


def _card(row: dict[str, Any], with_faq: bool = True) -> list[str]:
    head = "▸ 主推："
    if row.get("link_no"):
        head += "%d号链接 " % int(row["link_no"])
    head += row.get("name") or "（未命名商品）"
    price = _money(row.get("price"))
    if price:
        head += " %s元" % price
        old = _money(row.get("original_price"))
        if old and _num(row.get("original_price")) > _num(row.get("price")):
            head += "（日常价 %s）" % old
    if row.get("spec"):
        head += " / " + row["spec"]
    lines = [head]
    if row.get("promo"):
        lines.append("  优惠：" + row["promo"])
    points = _lines(row.get("selling_points"))[:4]
    if points:
        lines.append("  卖点：" + "；".join(points))
    if with_faq:
        faqs = _faq_pairs(row.get("faq") or "")
        if faqs:
            lines.append("  常见问：" + "；".join(faqs))
    if row.get("stock_text"):
        lines.append("  库存：" + row["stock_text"])
    return lines


def _brief(row: dict[str, Any]) -> str:
    text = row.get("name") or ""
    price = _money(row.get("price"))
    if price:
        text += " " + price + "元"
    if row.get("link_no"):
        text += "(%d号)" % int(row["link_no"])
    return text


def context_block(text: str = "", max_chars: int | None = None,
                  max_products: int | None = None) -> dict[str, Any]:
    """拼给模型看的「本场商品」段；text 是观众这条弹幕，用来挑商品。

    返回 {block, product, match, chars, truncated}：block 为空表示没有可注入的商品。
    """
    from src.config import get_config

    cfg = get_config()
    commerce = getattr(cfg, "commerce", None)
    limit = max(120, int(max_chars or getattr(commerce, "max_chars", 600) or 600))
    others_limit = max(0, int(max_products if max_products is not None else getattr(commerce, "max_products", 5)))
    fallback = str(getattr(commerce, "fallback_line", "") or "具体价格和库存以购物车为准哈")

    row, match = resolve_product(text)
    if row is None:
        return {"block": "", "product": None, "match": "none", "chars": 0, "truncated": False}

    head = "【本场商品｜只能引用下面的事实；卡片里没有的价格 / 库存 / 赠品一律说「%s」，不要编】" % fallback
    lines = [head] + _card(row, with_faq=True)
    truncated = False

    others = [r for r in db.product_rows(active_only=True) if r["id"] != row["id"]][:others_limit]
    if others:
        last = "▸ 其他在售：" + "｜".join(_brief(r) for r in others)
        candidate = "\n".join(lines + [last])
        if len(candidate) <= limit:
            lines.append(last)
        else:
            truncated = True
    block = "\n".join(lines)
    if len(block) > limit:
        # 超预算就先砍 FAQ 再截断，别让整段商品卡把提示词撑爆
        lines = [head] + _card(row, with_faq=False)
        block = "\n".join(lines)
        truncated = True
        if len(block) > limit:
            block = block[: limit - 12].rstrip() + "…（已截断）"
    return {"block": block, "product": row, "match": match, "chars": len(block), "truncated": truncated}


# ── 价格护栏 ──
def _allowed_numbers() -> set[str]:
    out: set[str] = set()
    for row in db.product_rows(active_only=True):
        for key in ("price", "original_price"):
            text = _money(row.get(key))
            if text:
                out.add(text)
                out.add(str(float(text)).rstrip("0").rstrip(".") if "." in str(float(text)) else text)
    return out


def _fallback_text(commerce: Any) -> str:
    return str(getattr(commerce, "fallback_line", "") or "具体价格和库存以购物车为准哈")


def _bad_price_or_stock(segment: str, allowed: set[str], has_stock: bool) -> bool:
    """这一段里有没有「卡片之外的价格」或「卡片没写库存却说最后 N 件」。"""
    for match in PRICE_RE.finditer(segment):
        raw = match.group(1)
        try:
            number = float(raw)
        except ValueError:
            continue
        if not ({raw, _money(number)} & allowed):
            return True
    if not has_stock and STOCK_RE.search(segment):
        return True
    return False


def guard_reply(text: str) -> tuple[str, bool]:
    """卡片之外的价格 / 库存话术一律作废，换成兜底话术。返回 (文本, 是否被改写)。

    只用在「一条弹幕一句话」的回复通道：回复本来就短，整段换成兜底话术不心疼。
    长文（话术生成）走 guard_script，按句替换，别把整篇话术作废。
    """
    from src.config import get_config

    cfg = get_config()
    commerce = getattr(cfg, "commerce", None)
    if not text or not getattr(commerce, "enabled", False):
        return text, False
    if _bad_price_or_stock(text, _allowed_numbers(),
                           any(r.get("stock_text") for r in db.product_rows(active_only=True))):
        return _fallback_text(commerce), True
    return text, False


SCRIPT_SPLIT = re.compile(r"(?<=[。！？；!?;\n])")


def guard_script(text: str) -> tuple[str, bool]:
    """话术护栏：按句 / 按行切，只把出问题的那一句换成兜底话术。

    话术是整篇念出去的（上千字），整段替换等于把整条话术作废——主播开口就只剩
    「具体价格以购物车为准」。所以这里粒度是「句」：命中的句子作废，其余照旧。
    """
    from src.config import get_config

    cfg = get_config()
    commerce = getattr(cfg, "commerce", None)
    if not text or not getattr(commerce, "enabled", False):
        return text, False
    allowed = _allowed_numbers()
    has_stock = any(r.get("stock_text") for r in db.product_rows(active_only=True))
    fallback = _fallback_text(commerce)
    out: list[str] = []
    changed = False
    for segment in SCRIPT_SPLIT.split(text):
        if not segment:
            continue
        body, tail = segment, ""
        if body[-1] in "。！？；!?;\n":
            body, tail = body[:-1], body[-1]
        if body and _bad_price_or_stock(body, allowed, has_stock):
            changed = True
            out.append(fallback + tail)
        else:
            out.append(segment)
    return "".join(out), changed


# ── 演示源素材 ──
MOCK_TEMPLATES = (
    "{name}多少钱",
    "{name}有优惠吗",
    "{name}怎么用啊",
    "{name}适合我吗",
    "这个{name}多久发货",
    "{link}号链接还有吗",
    "{name}跟别家比怎么样",
    "拍两件{name}能便宜点吗",
)


def mock_questions(limit: int = 24) -> list[str]:
    """给演示源的弹幕库：商品名 / 价格 / 链接号 / 常见问都变成提问，保证问的是商品卡里有的东西。"""
    out: list[str] = []
    for row in db.product_rows(active_only=True):
        name = row.get("name") or ""
        if not name:
            continue
        link = int(row.get("link_no") or 0)
        for template in MOCK_TEMPLATES:
            out.append(template.format(name=name, link=link or 1))
        for line in _lines(row.get("faq") or ""):
            for sep in ("→", "->", "=>", "|"):
                if sep in line:
                    question = line.split(sep, 1)[0].strip()
                    if question:
                        out.append(question)
                    break
        if len(out) >= limit:
            break
    return out[:limit]
