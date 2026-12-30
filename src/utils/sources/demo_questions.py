# -*- coding: UTF-8 -*-
"""演示源的弹幕素材：跟着「开播准备 › 主播设置」选的人设走，而不是随机串。

人设与直播间介绍决定这场直播在讲什么、主播是什么路数：
- 「……主推化妆品」→ 演示弹幕问化妆品；「数码家电类目讲解」→ 问数码家电；
- 「轻松陪聊」（人设里写了陪聊 / 直播间介绍写了闲聊）→ 演示弹幕发闲聊内容
  （问候、日常、吐槽、接梗），不再问价格/物流，也不拿商品 FAQ 来凑（2026-12 用户：
  「轻松陪聊产生的就是聊天内容」）；
- 主播自己写的示例对话 / 提示词里现成的观众问句仍然优先原样使用。

做法是纯规则的：拆句 → 去「主推/主打/类目讲解」这类壳 → 过滤形容词与直播套话 →
得到 2~6 字的品类词（iPhone、RTX4090 这类英文型号原样保留），再套进问句模板；
陪聊类主播则直接用内置的闲聊弹幕池。不调模型、不联网，改完提示词 10 秒内生效。

拎不出关键词（提示词是空的/只写了「新人主播求关注」）时退回不指向具体商品的通用问法，
免得演示里冒出一句跟本场毫无关系的「染发膏」；陪聊类主播退回闲聊弹幕池。
"""
from __future__ import annotations

import re

# 句子里能用来断词的分隔符：中英文标点、换行、斜杠、竖线、括号、破折号、波浪号
_SPLIT = re.compile(r"[，。；、,;:：!?！？\s|/\\·—–\-~～()（）\[\]【】《》<>\"'“”‘’]+")

# 并列连接词：只在不是第一个字的地方拆，避免把「和田玉」「共和国」拆坏
_CONJ = ("以及", "与", "和", "及")

# 关键词前面的壳：「主推化妆品」→「化妆品」
_PREFIXES = (
    "直播间", "本场", "今天", "我们", "我是", "你是", "本人", "本店", "咱们", "主要", "主推",
    "主打", "主营", "主卖", "专营", "专做", "专卖", "专注", "经营", "从事",
    "销售", "售卖", "聚焦", "面向", "涵盖", "包含", "包括", "提供", "定位",
    "类目", "品类", "方向", "产品", "商品",
)

# 关键词后面的壳：「数码家电类目讲解」→「数码家电」
_SUFFIXES = (
    "类目", "品类", "方向", "专场", "讲解", "直播", "带货", "主播", "达人", "博主",
    "售卖", "销售", "商品", "产品", "货品", "推荐", "分享", "为主",
)

# 形容词/否定/口播风格的尾巴：「讲解型」「互动感」「不夸大」都不是品类词
_BAD_PREFIX = ("不", "别", "勿", "没", "无", "非")
_BAD_SUFFIX = ("型", "感", "化", "性", "度")

# 命中这些词就不是「品类词」：形容词、直播套话、跟商品无关的动作
_STOP_TOKENS = (
    "直播", "带货", "主播", "粉丝", "观众", "互动", "下单", "优惠", "福利", "活动",
    "抽奖", "关注", "点赞", "欢迎", "物美价实", "性价比", "实惠", "划算", "品质",
    "正品", "包邮", "现货", "爆款", "热销", "氛围", "人气", "闲聊", "聊天", "涨粉",
    "养号", "比价", "参数", "售后", "发货", "物流", "价格", "卖点", "定位", "新手",
    "资深", "专业", "热情", "自然", "简洁", "引导", "转化", "产品", "商品", "东西",
    "品牌", "服务", "体验", "效果", "质量", "保障", "限时", "秒杀", "满减", "赠品",
    "红包", "流量", "账号", "运营", "话题", "情绪", "玩笑", "购物车", "链接",
    "克制", "幽默", "风趣", "稳重", "亲和", "正面", "回答", "建议", "语气", "口播",
)

# 问句模板：都写成「品类词 + 怎么选/有没有/什么价」这种，套「化妆品」「数码家电」都读得通
_QUESTION_TEMPLATES = (
    "{kw}怎么选",
    "有推荐的{kw}吗",
    "{kw}现在什么价",
    "这个{kw}适合新手吗",
    "{kw}有优惠吗",
    "{kw}和别家比怎么样",
    "{kw}今天下单多久发货",
    "能讲讲{kw}吗",
    "刚进来，{kw}看着挺不错的",
    "{kw}之前买过，还行",
)

# 提示词里「观众常问……」这类分句本身就是现成的弹幕：带疑问词的分句优先原样拿来用，
# 别再把「位置好不好找」拆成词去套「怎么选」（2026-12 用户：演示数据要切合直播设置）。
_QUESTION_MARKERS = (
    "什么", "怎么", "怎样", "如何", "多少", "多久", "几", "哪", "吗", "谁",
    "能不能", "可不可以", "有没有", "是不是", "好不好", "行不行",
)
# 这些是在讲「主播应该怎么答 / 不许说什么」，不是观众的话，别当弹幕发出去
_HOST_INSTRUCTION_MARKERS = (
    "回答", "答完", "答什么", "先答", "再答", "补一句", "直接说", "告诉", "提醒",
    "不要", "禁止", "不出现", "不确定", "替商家", "打包票", "引导", "转化", "口播",
    "语气", "开场", "结尾", "节奏",
    # 「观众说什么就接什么」「聊什么就接住」是给主播的应对要求，不是观众会打的弹幕
    # （2026-12 截图现场：轻松陪聊预设里这句被当成弹幕，整场只发这一句）。
    "就接", "就聊", "就回", "就应", "接什么", "聊什么", "接住", "顺着", "把话题", "话题留",
)
# 「主要问套餐里有什么」只留「套餐里有什么」
_QUESTION_CUES = (
    "主要想了解", "主要问", "观众常问", "观众会问", "经常问", "常问", "问的是", "问",
)
_MAX_QUESTION_LEN = 24

# 陪聊类主播（人设写「陪聊」/ 直播间介绍写「闲聊」）的演示弹幕池：
# 观众是来聊天的，不是来问价钱的——问候、日常、接梗、吐槽，不是带货问句。
CHAT_DANMAKU = (
    "晚上好呀主播",
    "刚下班，来听你唠会儿",
    "今天声音好好听",
    "哈哈哈笑死我了",
    "主播今天心情不错呀",
    "我也是刚到家",
    "第一次来，先点个关注",
    "路过进来聊两句",
    "主播晚饭吃了吗",
    "今天好累啊，来看你放松一下",
    "我也是这么想的",
    "有被逗到哈哈哈",
    "主播平时都几点播呀",
    "这个BGM好好听",
    "今天降温了，大家注意保暖",
    "明天还要早起上班",
    "主播讲得挺有意思的",
    "我每天都来蹲一会儿",
    "咱俩想到一块去了",
    "主播别理他，继续聊",
    "屏幕前都是夜猫子啊",
    "夜宵吃啥好呢",
    "我家猫刚才跳我键盘上了",
    "今天加班到九点才回来",
    "哈哈哈主播太真实了",
    "外卖刚到，边吃边听",
    "说得我都想出去走走了",
    "主播你话真多哈哈哈",
    "来晚了，刚才是聊到什么了",
    "大家晚安，我先去睡了",
)

# 人设/直播间介绍里出现这些词，就按「陪聊」主播处理：演示弹幕发闲聊内容。
# 只认明确的陪聊/闲聊类说法，别把「互动感强」的带货直播也当陪聊。
_CHAT_HINTS = ("陪聊", "闲聊", "聊天型", "聊天主播", "陪聊型", "唠嗑", "唠家常", "谈心", "情感主播")

# 提示词里拎不出关键词时的兜底：不指向任何商品，问什么都成立
GENERIC_QUESTIONS = (
    "这个多少钱",
    "有优惠吗",
    "怎么买啊",
    "适合新手吗",
    "多久能发货",
    "能便宜点吗",
    "和别家比怎么样",
    "有链接吗",
)

# 只剩壳的词（「主推」「类目」单独成段时）不是关键词
_SHELL_WORDS = set(_PREFIXES) | set(_SUFFIXES) | set(_STOP_TOKENS)

_CJK = re.compile(r"[\u4e00-\u9fff]")
# 英文/数字型号也算关键词（iPhone、RTX4090 这类），纯数字不要
_ASCII_WORD = re.compile(r"^[A-Za-z][A-Za-z0-9.]{1,14}$")


def _split_conj(segment: str) -> list[str]:
    """按「与 / 以及 / 和 / 及」拆并列，但第一个字不拆（和田玉、共和国）。"""
    parts = [segment]
    for word in _CONJ:
        nxt: list[str] = []
        for part in parts:
            while True:
                at = part.find(word, 1)  # 从第二个字起找，第一个字不拆
                if at <= 0:
                    nxt.append(part)
                    break
                nxt.append(part[:at])
                part = part[at + len(word):]
        parts = nxt
    return [p for p in parts if p]


def _strip_affixes(word: str) -> str:
    """反复去掉前缀/后缀的壳，直到不再变化。"""
    text = word.strip()
    changed = True
    while changed:
        changed = False
        for prefix in _PREFIXES:
            if text.startswith(prefix) and len(text) > len(prefix):
                text = text[len(prefix):]
                changed = True
                break
        for suffix in _SUFFIXES:
            if text.endswith(suffix) and len(text) > len(suffix):
                text = text[: -len(suffix)]
                changed = True
                break
    return text


def prompt_keywords(room_info: str = "", role_prompt: str = "", limit: int = 8) -> list[str]:
    """从直播间信息 / 人设里抠出品类关键词（按出现顺序去重，最多 limit 个）。"""
    text = "\n".join(x for x in (str(room_info or ""), str(role_prompt or "")) if x.strip())
    if not text.strip():
        return []
    out: list[str] = []
    for raw in _SPLIT.split(text):
        for piece in _split_conj(raw):
            word = _strip_affixes(piece)
            if word in _SHELL_WORDS:
                continue
            if word.startswith(_BAD_PREFIX) or word.endswith(_BAD_SUFFIX):
                continue
            if _CJK.search(word):
                if not (2 <= len(word) <= 6):
                    continue
            elif not _ASCII_WORD.match(word):
                continue
            if any(token in word for token in _STOP_TOKENS):
                continue
            if word not in out:
                out.append(word)
            if len(out) >= limit:
                return out
    return out


def _strip_question_cue(text: str) -> str:
    """去掉「主要问 / 观众常问 / 问」这类引导词，只留观众真正会打出来的那句话。"""
    out = str(text or "").strip().strip(" \t\r\n「」『』\"'“”‘’")
    for cue in _QUESTION_CUES:
        if out.startswith(cue) and len(out) > len(cue):
            out = out[len(cue):].lstrip(" ：:，,")
            break
    return out.strip()


def prompt_question_lines(room_info: str = "", role_prompt: str = "", limit: int = 12) -> list[str]:
    """从提示词里摘出「观众会问的话」（原样保留，不套模板）。

    例：直播间介绍写「主要问套餐里有什么、几个人够吃、能用券的时间段和门店位置」，
    人设写「观众问什么就先答什么——位置好不好找、几个人够坐、几点人少、券怎么用」，
    这里就拿出「套餐里有什么 / 几个人够吃 / 位置好不好找 / 几个人够坐 / 几点人少 / 券怎么用」；
    讲主播怎么答（「先答什么」「答完再补一句」「不要…」）的分句会被剔除。
    """
    text = "\n".join(x for x in (str(room_info or ""), str(role_prompt or "")) if x.strip())
    if not text.strip():
        return []
    out: list[str] = []
    for raw in _SPLIT.split(text):
        piece = _strip_question_cue(raw)
        if not (2 <= len(piece) <= _MAX_QUESTION_LEN):
            continue
        if not any(marker in piece for marker in _QUESTION_MARKERS):
            continue
        if any(marker in piece for marker in _HOST_INSTRUCTION_MARKERS):
            continue
        if piece not in out:
            out.append(piece)
        if len(out) >= limit:
            break
    return out


def persona_kind(room_info: str = "", role_prompt: str = "") -> str:
    """当前主播是什么路数：'chat'（陪聊）或 ''（未识别，按带货/讲解处理）。

    人设或直播间介绍里明确写了陪聊/闲聊类说法的，演示弹幕发闲聊内容；
    其余情况维持原来的「商品 > 观众问句 > 品类模板 > 通用问法」。
    """
    text = "\n".join(x for x in (str(room_info or ""), str(role_prompt or "")) if x.strip())
    if not text.strip():
        return ""
    if any(hint in text for hint in _CHAT_HINTS):
        return "chat"
    return ""


def prompt_questions(room_info: str = "", role_prompt: str = "", limit: int = 24,
                     examples: list[str] | None = None) -> list[str]:
    """演示弹幕：示例对话的观众问 + 提示词里的现成问句；都没有才把品类词套进问句模板。

    - 示例对话（人设里的 examples）是主播自己写好的「观众会问」，原样优先；
    - 直播间介绍 / 人设里已经写了「主要问…」「观众问什么——…」的，直接拿这些问句；
    - 陪聊类主播（人设写「陪聊」/ 介绍写「闲聊」）再补上内置闲聊弹幕池，不再套带货问句；
    - 只有品类词（「主推化妆品」）时仍按模板轮转；一条都没抠出来返回空列表，
      由调用方决定要不要退回通用问法。
    """
    out: list[str] = []
    for item in examples or ():
        text = str(item or "").strip()
        if text and text not in out:
            out.append(text)
    for line in prompt_question_lines(room_info, role_prompt):
        if line not in out:
            out.append(line)
    if persona_kind(room_info, role_prompt) == "chat":
        # 陪聊主播：观众是来聊天的，用闲聊弹幕池补足；示例对话和现成问句仍在前面。
        for line in CHAT_DANMAKU:
            if line not in out:
                out.append(line)
            if len(out) >= limit:
                break
        return out[:limit]
    if out:
        return out[:limit]
    words = prompt_keywords(room_info, role_prompt)
    if not words:
        return []
    for index in range(len(_QUESTION_TEMPLATES)):
        for word in words:
            line = _QUESTION_TEMPLATES[index].format(kw=word).strip()
            if line and line not in out:
                out.append(line)
            if len(out) >= limit:
                return out
    return out
