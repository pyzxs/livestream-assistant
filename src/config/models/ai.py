# -*- coding: UTF-8 -*-
"""配置模型分片：AI 与回复（由 models 包统一导出）。"""
from __future__ import annotations

import os
from typing import Any

from loguru import logger
from pydantic import BaseModel, Field, field_validator, model_validator

from ..dh_providers import (
    DEFAULT_DIGITAL_HUMAN_PROVIDER,
    DH_STREAM_MODES,
    DIGITAL_HUMAN_PROVIDERS,
    DigitalHumanCustomProvider,
    _default_dh_services,
    dh_provider_meta,
)
from ..endpoints import DEFAULT_PORT, LEGACY_PORTS
from ..gift_catalog import DOUYIN_GIFTS
from ..providers import KEYWORD_MODES, PROVIDERS, PROVIDER_LABELS

from .base import PROVIDERS, PROVIDER_LABELS, _join_lines

# ── AI ──
class ModelConfig(BaseModel):
    api_key: str = ""
    base_url: str = ""
    model: str = ""
    temperature: float = 0.7
    max_tokens: int = 200
    timeout: float = 30.0


def _retired_models(provider: Any) -> list[str]:
    """该平台已经下线的模型 ID（`PROVIDERS[key]["retired"]`）。

    界面不列、`pool_entries()` 跳过、`_migrate` 删条目都认这一份清单，
    比如 DeepSeek 的 deepseek-chat / deepseek-reasoner 已退役（2026-11）。
    """
    preset = PROVIDERS.get(str(provider or "").strip()) or {}
    return [str(m) for m in (preset.get("retired") or [])]


class ModelPoolEntry(BaseModel):
    """一条可参与轮询的模型通道（与 TTS 通道同构，2026-11 按用户要求加）。

    provider 只负责给界面兜 base_url / 模型名的默认值，真正发请求用的是这里的字段，
    所以同一个服务商可以配多条（不同 Key、不同模型），互不冲突。
    """

    id: str = ""
    name: str = ""
    provider: str = "deepseek"
    api_key: str = ""
    base_url: str = ""
    model: str = ""
    temperature: float = 0.7
    max_tokens: int = 200
    timeout: float = 30.0
    enabled: bool = True
    primary: bool = False
    # 这条通道的「思考过程」开关：None = 跟随全局 ai.disable_thinking；True = 关；False = 开
    disable_thinking: bool | None = None
    # 「模型设置」右栏的分组名（模型系列，例如 ChatGPT / DeepSeek）与模型显示名。
    # 都留空时按模型 ID 推断系列、显示 ID 本身；用户在「添加模型」弹窗里填了就照填的来。
    group: str = ""
    display_name: str = ""

    @field_validator("id", "name", "provider", "api_key", "base_url", "model", "group", "display_name", mode="before")
    @classmethod
    def _strip(cls, value: Any) -> str:
        return "" if value is None else str(value).strip()

    def label(self) -> str:
        return self.name or self.model or PROVIDER_LABELS.get(self.provider, self.provider or "模型")

    def resolved(self) -> ModelConfig:
        """按服务商预设补齐地址 / 模型名，转成真正发请求用的 ModelConfig。"""
        preset = PROVIDERS.get(self.provider, {})
        return ModelConfig(
            api_key=self.api_key,
            base_url=self.base_url or preset.get("base_url", ""),
            model=self.model or preset.get("model", ""),
            temperature=self.temperature,
            max_tokens=self.max_tokens,
            timeout=self.timeout,
        )


class AIModelPool(BaseModel):
    """多模型轮询：参考 TTS 通道的做法，几条模型轮流用，单条失败自动换下一条。

    enabled 关掉时完全回到「当前服务」那一条（老配置的行为），配了也不影响。
    """

    enabled: bool = False
    failover: bool = True
    entries: list[ModelPoolEntry] = Field(default_factory=list)


DEFAULT_ROLE_PROMPT = "你是一个资深的电商带货主播，回复要自然、简洁、能促成互动。"
DEFAULT_ROOM_INFO = "直播间定位：新手带货直播，主打物美价实、互动感强。"
DEFAULT_FORBIDDEN = "禁止涉及敏感、违规、医疗承诺、夸大宣传等内容。"


PROMPT_EXAMPLE_LIMIT = 8


class PromptExample(BaseModel):
    """示例对话（few-shot）：一组「观众这么问 → 主播这么答」。"""

    user: str = ""
    assistant: str = ""

    @field_validator("user", "assistant", mode="before")
    @classmethod
    def _text(cls, value: Any) -> str:
        return "" if value is None else str(value).strip()


def _clean_examples(value: Any) -> list[Any]:
    """示例对话最多 PROMPT_EXAMPLE_LIMIT 组。

    半截的行（只填了一边、甚至刚点「新增一组」还没填）也要原样存住：界面上新增一行会立刻
    触发自动保存，如果这里把空格子吃掉，存盘回来的配置就会少一行，看起来就是「表单关了」。
    真正喂给模型时由 ai_client.example_turns() 只取两边都填的成对内容。
    """
    if not value:
        return []
    if isinstance(value, dict):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return []
    out: list[Any] = []
    for item in value:
        if isinstance(item, PromptExample):
            user, assistant = item.user, item.assistant
        elif isinstance(item, dict):
            user = str(item.get("user") or item.get("question") or "").strip()
            assistant = str(item.get("assistant") or item.get("reply") or item.get("answer") or "").strip()
        elif isinstance(item, (list, tuple)) and len(item) == 2:
            user, assistant = str(item[0] or "").strip(), str(item[1] or "").strip()
        else:
            continue
        out.append({"user": user, "assistant": assistant})
        if len(out) >= PROMPT_EXAMPLE_LIMIT:
            break
    return out


class PromptSettings(BaseModel):
    role_prompt: str = DEFAULT_ROLE_PROMPT
    room_info: str = DEFAULT_ROOM_INFO
    forbidden_words: str = DEFAULT_FORBIDDEN
    examples: list[PromptExample] = Field(default_factory=list)

    @field_validator("role_prompt", "room_info", "forbidden_words", mode="before")
    @classmethod
    def _accept_lines(cls, value: Any) -> Any:
        return _join_lines(value)

    @field_validator("examples", mode="before")
    @classmethod
    def _accept_examples(cls, value: Any) -> Any:
        return _clean_examples(value)


class AIConfig(BaseModel):
    current_model: str = "deepseek"
    models: dict[str, ModelConfig] = Field(default_factory=lambda: {
        k: ModelConfig(
            base_url=v["base_url"],
            model=v["model"],
            api_key=os.getenv(f"LIVESTREAM_{k.upper()}_API_KEY", ""),
        )
        for k, v in PROVIDERS.items()
    })
    prompt_settings: PromptSettings = Field(default_factory=PromptSettings)
    # 多模型轮询（模型通道）：开起来后 AI 回复 / 话术生成会在几条通道之间轮，
    # 并发请求分散到不同服务商，也不怕单家限流或挂掉。关掉时行为与老版本完全一致。
    pool: AIModelPool = Field(default_factory=AIModelPool)
    # 关闭思考过程：直播要的是「一秒出声」，不是模型的推理思路。开着时按服务商下发
    # 对应的「不思考」参数（见 ai_client._THINKING_OFF_PARAMS），并在提示词里禁止输出推理。
    disable_thinking: bool = True

    def resolved(self) -> ModelConfig | None:
        conf = self.models.get(self.current_model)
        preset = PROVIDERS.get(self.current_model, {})
        if conf is None:
            if not preset:
                return None
            return ModelConfig(base_url=preset["base_url"], model=preset["model"])
        merged = conf.model_copy()
        merged.base_url = conf.base_url or preset.get("base_url", "")
        merged.model = conf.model or preset.get("model", "")
        return merged

    def pool_entries(self) -> list[ModelPoolEntry]:
        """真正能参与调用的条目：启用 + 有模型 + 有地址 + 有 Key。

        缺 Key / 缺模型的不参与：否则每条弹幕都要先撞一次 401，白白拖慢回复。
        2026-11 用户要求「新增 1 条就是单模型、新增多条就是轮询」，所以**不再看
        pool.enabled**：列表里有条目就按条目走，没有才回落到「当前服务」那一条。
        """
        if not self.pool.entries:
            return []
        out: list[ModelPoolEntry] = []
        for entry in self.pool.entries:
            if str(entry.model or "").strip() in _retired_models(entry.provider):
                continue  # 平台已下线的模型（DeepSeek 的 deepseek-chat / deepseek-reasoner）不参与调用
            conf = entry.resolved()
            if entry.enabled and conf.model and conf.base_url and conf.api_key:
                out.append(entry)
        return out


class CallingConfig(BaseModel):
    """叫弹幕：把用户名 / 弹幕内容自然带回回复里。"""

    enabled: bool = False
    template: str = "{用户名}刚才说{聊天内容}"
    probability: int = 100


class DedupeConfig(BaseModel):
    enabled: bool = False
    window: int = 60


class BatchReplyConfig(BaseModel):
    """AI 批量控制：按时间和数量批量触发。"""

    enabled: bool = False
    interval: float = 3.0
    batch_size: int = 3


# ── 回复过滤规则的出厂默认值 ──
# 2026-12-09 用户：「回复设置里默认要生成一些聊天常要过滤的内容，比如仅数字、表情等，
# 用户名比如粉丝、观众，这些直播中不需要回复」。语法与 src/app/chat/services/filters.py
# 完全一致：不带前缀按「包含」匹配（* 任意多字符、? 单字符），re: 开头按正则匹配，
# # 开头的行是注释（前后端都会跳过），空行忽略 —— 所以下面用 # 分组，主播看得懂也敢删。
#
# 每条都挑「念出来没有内容」或「明显不该接话」的，宁可少写：默认规则误杀正常弹幕，
# 主播只会在「AI 怎么不回」里找半天。主播删改过的不会被回填（见
# migrate_reply_filter_defaults()，只往空字段里填）。
DEFAULT_CONTENT_FILTER_RULES = r"""# ── 纯数字 / 纯符号 / 纯表情：整条没有可回的内容（666、1111、。。。、😂😂、👍） ──
re:^[\d\W_]+$
# ── 括号表情：平台把表情发成 [微笑] [捂脸] [打call] 这种文本时，整条弹幕都只是表情 ──
re:^(\s*\[[^\]]{1,20}\]\s*)+$
# ── 导流广告：对方是来加人的，直播间接话只会帮他导流 ──
re:加\s*[vV微]
私聊*
"""

DEFAULT_USERNAME_FILTER_RULES = r"""# ── 平台自动生成的昵称：用户8888 / 游客1234 / 抖音用户abc / 快手用户abc ──
re:^(用户|游客|抖音用户|快手用户|b站用户|B站用户|小红书用户|视频号用户)
# ── 粉丝 / 观众：这类不是真名，直播里点名回应没有意义 ──
re:^(粉丝|观众)
# ── 纯数字 / 纯下划线的昵称：也是平台占位名 ──
re:^[\d_]+$
"""

# AI 回复「出站」过滤：模型偶尔会顺着弹幕输出联系方式、导流话术或链接，
# 这类回复一旦被 TTS 念出来就是直播事故，所以出厂默认拦下（语法同上，命中即不播报）。
DEFAULT_OUTPUT_FILTER_RULES = r"""# ── 联系方式 / 导流 ──
re:(加|添加)\s*(我|主播)?\s*[微信vV]|v[信xX]|wx|QQ|qq|扣扣
re:(微信|vx|VX|QQ|qq)\s*[:：]?\s*[A-Za-z0-9_-]{5,}
# ── 链接 ──
re:https?://|www\.|\.com\b|\.cn\b
# ── 手机号 / 座机 ──
re:1[3-9]\d{9}
# ── 敏感广告话术 ──
re:私信我|私聊我|扫码|点击链接|进群|代刷|刷单|返利
"""


# 更早版本的出厂「示例规则（使用时请删除）」：老版本把它写进配置当占位文本，新版本不再生成，
# 但升级上来的库里还留着。它不认表情、不认纯数字，留着等于什么都没过滤 ——
# migrate_reply_filter_defaults() 认得这几行原文，把它们当成「还空着」，整段换成正式默认值。
LEGACY_SAMPLE_CONTENT_RULES = frozenset({"*广告*", "*优惠码*", "买*送*", "re:微信.*号"})
LEGACY_SAMPLE_USERNAME_RULES = frozenset({"bot*", "*机器人", "*官方*", "re:^admin.*"})


def _is_factory_sample_rules(raw: str, sample: frozenset[str]) -> bool:
    """是不是老版本那几行「示例规则（使用时请删除）」占位文本（注释行必须还写着「示例」）。"""
    lines = [line.strip() for line in str(raw or "").splitlines() if line.strip()]
    rules = frozenset(line for line in lines if not line.startswith("#"))
    if rules != sample:
        return False
    return all("示例" in line for line in lines if line.startswith("#"))


class AIReplyConfig(BaseModel):
    enabled: bool = True
    # 过滤总开关（界面「过滤规则」标题栏那颗）：关掉后内容 / 用户名 / 输出三类规则一起停用，
    # 弹幕照常显示、照常回复。默认开着，出厂规则才会生效。各类自己的 *_filter_enabled 仍保留，
    # 由界面的逐行开关推导；总开关与它们各自独立，关掉再打开不会丢逐行状态。
    filter_enabled: bool = True
    # 过滤默认开着：出厂的规则就是「不该回的那几类」，关着等于这些默认值看不到效果。
    content_filter_enabled: bool = True
    username_filter_enabled: bool = True
    content_filter_rules: str = DEFAULT_CONTENT_FILTER_RULES
    username_filter_rules: str = DEFAULT_USERNAME_FILTER_RULES
    # 观众档案注入：把粉丝档案（备注/标签/历史）拼进 AI 提示词，回复才会叫得出人、接得上梗
    fan_profile_enabled: bool = True
    # AI 回复出站过滤：命中即拦下不播报（默认拦联系方式/链接/导流话术）
    output_filter_enabled: bool = True
    output_filter_rules: str = DEFAULT_OUTPUT_FILTER_RULES
    # 知识库/话术检索增强：从素材库（话术/播报）里按相关度取几条塞进提示词
    knowledge_enabled: bool = True
    knowledge_top: int = 3
    knowledge_max_chars: int = 800
    calling: CallingConfig = Field(default_factory=CallingConfig)
    dedupe: DedupeConfig = Field(default_factory=DedupeConfig)
    batch: BatchReplyConfig = Field(default_factory=BatchReplyConfig)
    max_reply_per_message: int = 1
    # 冷却 2 秒 / 40 字：一句 40 字在 1.2 倍语速下约 6~8 秒念完，2 秒冷却刚好让
    # 「一条一条念」的节奏跟得上弹幕，也不会因为回复太长把队列堵住（2026-11 调速）。
    cooldown: float = 2.0
    # 回复字数上限：写进提示词；模型写超了由 ai_client.fit_length 先按句号、再按逗号收口，
    # 实在没有标点才按字数硬截（2026-12 用户：「设了 10 个字，回复在中间断了」）。
    max_chars: int = 40
    # AI 回复待播上限：播报队列里（含正在念的那条）已经有这么多条 AI 回复还没出口，
    # 就不再为新弹幕调用模型。热门直播间里弹幕速度远快于「一条一条念」的速度，
    # 不设上限的话回复会越积越多，最后念出来的是几分钟前的弹幕。0 = 不限制。
    max_pending: int = 3
    # 回复带用户名概率：每条 AI 回复生成前按比例决定要不要把观众昵称带进提示词。
    # 有些主播不想每条回复都点名（「小明，你说得对」念多了很机械）：
    # 0 = 都不带（提示词只写「观众说：…」，观众档案也不喂昵称），100 = 每条都带（原行为）。
    mention_user_probability: int = 100
    # AI 回复的年龄预算（秒）：从弹幕到达那一刻起算，超过这个时间还没开播就不念了。
    # 默认 8 秒（低于 broadcast.max_wait 默认 15 秒）：模型 / TTS 慢到十几秒才出来的回复
    # 已经过时，再念出来只会让观众觉得答非所问。0 = 跟随 broadcast.max_wait。
    max_age: float = 8.0
    # 选哪条弹幕回复的评分门槛：不再每条弹幕都调模型，先按「问句 / 粉丝 / 付费 / 最近刚回过」
    # 打分，低于阈值直接跳过（不产生 AI 调用、不占队列）。
    score_enabled: bool = True
    score_threshold: float = 1.0
    score_question: float = 2.0
    score_fan: float = 1.5
    score_paid: float = 1.5
    # 最近一次回复过该观众（在窗口内）再来的弹幕扣分，避免盯着同一个人反复回
    score_recent: float = -2.0
    score_recent_window: float = 120.0

    @field_validator("content_filter_rules", "username_filter_rules", "output_filter_rules", mode="before")
    @classmethod
    def _rules_lines(cls, value: Any) -> Any:
        return _join_lines(value)

    @field_validator("mention_user_probability", mode="before")
    @classmethod
    def _coerce_mention_user_probability(cls, value: Any) -> int:
        """概率护栏：非法值 / 空值落回 100，越界夹到 0..100。"""
        try:
            pct = int(value)
        except (TypeError, ValueError):
            return 100
        return max(0, min(100, pct))


