# -*- coding: UTF-8 -*-
"""大模型客户端：统一走 OpenAI 兼容协议（DeepSeek / 豆包 / 硅基流动系 / OpenAI）。"""
from __future__ import annotations

import asyncio
import random
import re
import time
from collections import deque
from typing import Any

import httpx
from loguru import logger

from src.config import AppConfig, ModelConfig
from src.core import warmup

from src.app.ai.services.ai_reply import *  # noqa: F401,F403
from src.app.ai.services.ai_reply import (_BOUNDARY, _CLAUSE_END, _DEAD_HINTS, _EMOJI, _HTTP_STATUS, _KEY_QUOTES, _KEY_SHELL, _KEY_ZERO_WIDTH, _NO_RETRY_STATUS, _OVERRUN, _SENTENCE_END, _clean_reply, _describe)  # noqa: F401



class AIClient:
    """带上下文的对话客户端；同一实例复用连接与历史。"""

    def __init__(self, cfg: AppConfig) -> None:
        self.cfg = cfg
        self._http: httpx.AsyncClient | None = None
        self._memory: deque[tuple[str, str]] = deque(maxlen=12)
        # 最近一次失败：界面「AI 回复」页据此提示用户，而不是只在日志里留痕
        self.last_error: dict[str, Any] | None = None
        # 模型通道占用表：请求开始时领一条空闲的，结束（成功/失败/取消）立刻释放
        self._model_busy: set[str] = set()
        # 最近一次成功的通道 / 模型：界面「当前模型」在没有固定模型时按它显示
        self.last_used: dict[str, Any] | None = None
        # 已判死的通道：key -> (恢复时间, 原因)。平台禁用/下线模型时停止撞它，
        # 到期自动再试一次（配置改了或平台重新开通都能自己恢复）
        self._dead: dict[str, tuple[float, str]] = {}

    def _client(self) -> httpx.AsyncClient:
        if self._http is None or self._http.is_closed:
            # 复用启动预热好的证书库：httpx 默认每次新建客户端都要重装 150 多张 CA
            # （Windows 上 ~1 秒，2026-12-09 日志里那条卡顿就停在 create_default_context）
            self._http = httpx.AsyncClient(timeout=60.0, verify=warmup.ssl_context())
        return self._http

    async def close(self) -> None:
        if self._http is not None and not self._http.is_closed:
            await self._http.aclose()

    # ── 错误记录 ──
    def _record_error(self, message: str, info: dict[str, Any] | None = None) -> None:
        """记录最近一次失败；info 带 provider/model 时按失败的那条通道记（多模型轮询用）。"""
        conf = self.cfg.ai.resolved()
        info = info or {}
        self.last_error = {
            "message": str(message or "").strip()[:400],
            "ts": time.time(),
            "provider": str(info.get("provider") or self.cfg.ai.current_model),
            "model": str(info.get("model") or (getattr(conf, "model", "") if conf else "")),
        }

    def clear_memory(self) -> int:
        """清空记忆里的最近几轮问答对，返回清掉的条数。

        「开播准备 › 开新一场」要用：上一场的问答留在记忆里，这一场的模型还在按上一场的
        商品和口吻接话（示例：上一场讲面膜，这场讲锅具，回复还在说「这款面膜」）。
        """
        count = len(self._memory)
        self._memory.clear()
        return count

    def note_error(self, exc: BaseException | str) -> None:
        """外部（任务引擎 / 话术接口）把失败交给客户端统一记录。"""
        self._record_error(str(exc))

    # ── 底层调用 ──
    def thinking_params(self, provider: str) -> dict[str, Any]:
        """该服务商「关闭思考过程」要带的请求参数；不认识的服务商返回空（不发未知字段）。"""
        return dict(_THINKING_OFF_PARAMS.get(str(provider or "").lower().strip(), {}))

    async def chat(
        self,
        messages: list[dict[str, str]],
        model: ModelConfig | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
        provider: str | None = None,
        thinking_off: bool | None = None,
        timeout: float | None = None,
    ) -> str:
        """发一条 chat/completions 请求。

        timeout 是**这次调用（含下面的重试）**的总预算，不是单次请求超时；
        多通道轮询（_chat_pooled）会把它一路缩到剩余预算，避免一条弹幕等几分钟。
        """
        # 多模型轮询：没显式指定模型、且配了可用通道时，先按通道表逐条试；
        # 每条仍走下面这段单模型逻辑（两次重试、鉴权/参数错不重试），行为完全一致。
        if model is None:
            entries = self.cfg.ai.pool_entries()
            if entries:
                return await self._chat_pooled(entries, messages, max_tokens, temperature)
        conf = model or self.cfg.ai.resolved()
        name = str(provider or self.cfg.ai.current_model or "").lower().strip()
        if thinking_off is None:
            thinking_off = bool(getattr(self.cfg.ai, "disable_thinking", True))
        extra = self.thinking_params(name) if thinking_off else {}
        if conf is None or not conf.base_url or not conf.model:
            msg = "未配置大模型，请先在「AI 回复 → 模型服务」里选择服务商并填写 API Key"
            self._record_error(msg)
            raise AIError(msg)
        key = clean_api_key(conf.api_key)
        if not key:
            # 报「这次实际要用的 provider」，而不是全局 current_model：
            # 通道测试 / 指定服务商时两者可能不同，提示错人会让人以为选错了模型。
            msg = f"服务商 {name or '未配置'} 缺少 API Key，请先在「AI 回复 → 模型服务」里填写"
            self._record_error(msg)
            raise AIError(msg)
        url = conf.base_url.rstrip("/") + "/chat/completions"
        payload: dict[str, Any] = {
            "model": conf.model,
            "messages": messages,
            "temperature": conf.temperature if temperature is None else temperature,
            "max_tokens": max_tokens or conf.max_tokens,
            "stream": False,
        }
        payload.update(extra)
        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
        last_err: Exception | None = None
        stripped = False
        deadline = time.monotonic() + float(timeout) if timeout else None
        for attempt in range(2):
            left = None if deadline is None else deadline - time.monotonic()
            if left is not None and left <= 1.0:
                self._record_error(str(last_err or "模型响应超时"))
                break                     # 预算用完了：别再发一次注定超时的请求
            req_timeout = conf.timeout if left is None else max(1.0, min(conf.timeout, left))
            try:
                resp = await self._client().post(url, json=payload, headers=headers, timeout=req_timeout)
            except Exception as exc:  # noqa: BLE001 - 网络错误统一走重试
                last_err = AIError(_describe(exc))
                logger.warning("LLM 调用失败（第 {} 次）：{}", attempt + 1, last_err)
                if attempt == 0:
                    await asyncio.sleep(0.25)   # 2026-12 提速：重试退避 0.8 → 0.25 秒
                continue
            if resp.status_code >= 400:
                body = resp.text[:300]
                last_err = AIError(f"HTTP {resp.status_code}: {body}")
                if "model disabled" in body.lower():
                    # 平台的英文报错主播看不懂，补一句中文怎么办
                    last_err = AIError(
                        f"HTTP {resp.status_code}: {body}（模型「{conf.model}」已被平台禁用，"
                        "请换一个模型或去平台控制台开通）")
                elif resp.status_code == 401:
                    # "Please carry the API secret key..." 这句主播看不懂：多半是这把 Key
                    # 属于别家服务商（比如把 DeepSeek 的 Key 填进了 MiniMax 那一栏）
                    last_err = AIError(
                        f"HTTP {resp.status_code}: {body}（API Key 可能无效、已过期，或与服务商"
                        f"「{name or '当前'}」不匹配，请到「AI 回复 → 模型服务」核对）")
                logger.warning("LLM 调用失败（第 {} 次）：{}", attempt + 1, last_err)
                if resp.status_code == 400 and extra and not stripped:
                    # 有的服务商不认「不思考」参数（或者老版本只收固定字段）：去掉再试一次，
                    # 别为了一个可选优化把整条回复弄挂。
                    payload = {k: v for k, v in payload.items() if k not in extra}
                    extra = {}
                    stripped = True
                    logger.debug("模型不接受「关闭思考」参数，已去掉重试：{}", resp.text[:120])
                    continue
                if resp.status_code in _NO_RETRY_STATUS or attempt == 1:
                    break
                await asyncio.sleep(0.25)       # 2026-12 提速：重试退避 0.8 → 0.25 秒
                continue
            try:
                data = resp.json()
            except Exception as exc:  # noqa: BLE001 - 上游返回非 JSON
                last_err = AIError(f"模型返回不是合法 JSON：{_describe(exc)}")
                logger.warning("LLM 返回无法解析（第 {} 次）：{}", attempt + 1, last_err)
                if attempt == 0:
                    await asyncio.sleep(0.25)   # 2026-12 提速：重试退避 0.8 → 0.25 秒
                continue
            choice = (data.get("choices") or [{}])[0]
            msg = choice.get("message") or {}
            text = msg.get("content") or ""
            if not text and msg.get("reasoning_content"):
                # 推理模型（如 deepseek-reasoner）可能只填了 reasoning_content。
                # 但「关闭思考过程」打开时，绝不能把整段推理当回复念出去（TTS 会读几十秒思路），
                # 宁可返回空、让上层报「模型返回空内容」，也不要出声一段思考过程。
                if thinking_off:
                    # 上层只看到「模型返回空内容」很难定位：把真正原因（思考把 max_tokens 耗完）
                    # 记下来，下次有人看日志就知道该调大 max_tokens，而不是去查网络。
                    logger.debug(
                        "模型只返回了思考内容，content 为空已丢弃（finish_reason={}，max_tokens={}，"
                        "思考内容 {} 字）",
                        choice.get("finish_reason"), payload.get("max_tokens"), len(str(msg["reasoning_content"])),
                    )
                text = "" if thinking_off else msg["reasoning_content"]
            self.last_error = None
            self.last_used = {
                "provider": self.cfg.ai.current_model,
                "id": "",
                "name": "",
                "model": conf.model,
                "ts": time.time(),
            }
            return _clean_reply(text)
        message = f"大模型调用失败：{last_err}"
        self._record_error(message)
        raise AIError(message)

    # ── 服务商模型清单（界面「获取模型列表」） ──
    async def list_models(self, base_url: str, api_key: str, timeout: float = 30.0) -> list[str]:
        """拉 OpenAI 兼容的 `GET {base_url}/models`，返回模型 id 列表（去重排序）。

        只做一件事：把服务商真实可用的模型 ID 报给界面。失败一律抛 AIError，
        由接口层原样回给界面，不要静默返回空列表（用户会以为这个平台没有模型）。
        """
        base = str(base_url or "").strip().rstrip("/")
        key = str(api_key or "").strip()
        if not base:
            raise AIError("缺少 API 地址，无法获取模型列表")
        if not key:
            raise AIError("缺少 API Key，无法获取模型列表")
        url = base + "/models"
        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
        try:
            resp = await self._client().get(url, headers=headers, timeout=timeout)
        except Exception as exc:  # noqa: BLE001 - 网络错误要给能看懂的提示
            raise AIError(_describe(exc)) from exc
        if resp.status_code >= 400:
            raise AIError(f"HTTP {resp.status_code}: {resp.text[:300]}")
        try:
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            raise AIError(f"模型列表不是合法 JSON：{_describe(exc)}") from exc
        raw = data.get("data") if isinstance(data, dict) else data
        if not isinstance(raw, list):
            raw = (data or {}).get("models") if isinstance(data, dict) else None
        ids: list[str] = []
        for item in raw or []:
            mid = item.get("id") if isinstance(item, dict) else item
            mid = str(mid or "").strip()
            if mid and mid not in ids:
                ids.append(mid)
        if not ids:
            raise AIError("服务商没有返回任何模型（可能不支持 /models 接口）")
        return sorted(ids)

    # ── 多模型通道（请求时占空闲通道） ──
    def _entry_key(self, entry: Any) -> str:
        """模型通道唯一键：优先 id，老配置没 id 就用 服务|地址|模型|名称。"""
        eid = str(getattr(entry, "id", "") or "").strip()
        if eid:
            return eid
        return "|".join([
            str(getattr(entry, "provider", "") or ""),
            str(getattr(entry, "base_url", "") or ""),
            str(getattr(entry, "model", "") or ""),
            str(getattr(entry, "name", "") or ""),
        ])

    def _ordered_entries(self, entries: list[Any]) -> list[Any]:
        """主通道优先，其余严格按界面列表顺序；不再用轮询指针。"""
        primary = next((e for e in entries if getattr(e, "primary", False)), None)
        rest = [e for e in entries if e is not primary]
        return ([primary] if primary is not None else []) + rest

    def _claim_model_entry(self, entries: list[Any], exclude: set[str] | None = None) -> Any | None:
        """按顺序取第一条空闲模型通道并标记占用；全忙返回 None。"""
        exclude = exclude or set()
        for entry in self._ordered_entries(entries):
            key = self._entry_key(entry)
            if key in exclude or key in self._model_busy:
                continue
            self._model_busy.add(key)
            return entry
        return None

    def _release_model_entry(self, entry: Any) -> None:
        if entry is not None:
            self._model_busy.discard(self._entry_key(entry))

    def _dead_reason(self, exc: Exception) -> str:
        """这条通道是不是「平台侧已经判死」：模型被禁用 / 下线 / 不存在。

        这类失败换通道是正解，但下一次请求不该再撞一遍。只认明确的措辞与
        403/404，避免把配额用完、临时限流也当成永久失败。
        """
        detail = str(exc) or ""
        low = detail.lower()
        if any(hint in low for hint in _DEAD_HINTS):
            return detail
        match = _HTTP_STATUS.search(detail)
        if match and int(match.group(1)) in (403, 404) and ("model" in low or "模型" in detail):
            return detail
        return ""

    def _dead_until(self, key: str) -> float:
        return self._dead.get(key, (0.0, ""))[0]

    def _mark_dead(self, key: str, name: str, detail: str) -> None:
        fresh = key not in self._dead
        self._dead[key] = (time.time() + MODEL_DEAD_COOLDOWN, str(detail)[:200])
        # 同一条通道只提醒一次（除非冷却到期后又失败）：它本来就不该被配置进来
        (logger.warning if fresh else logger.debug)(
            "模型通道「{}」不可用（{}），{} 分钟内先跳过它",
            name, str(detail)[:120], int(MODEL_DEAD_COOLDOWN // 60))

    async def _chat_pooled(self, entries: list[Any], messages: list[dict[str, str]],
                           max_tokens: int | None, temperature: float | None) -> str:
        """请求时按顺序领一条空闲模型通道，结束立刻释放；失败换下一条空闲的。

        并发请求会自然落到不同通道；全忙就等，不硬塞同一条。
        """
        now = time.time()
        ready = [e for e in self._ordered_entries(entries)
                 if (c := e.resolved()).model and c.base_url and c.api_key
                 and self._dead_until(self._entry_key(e)) <= now]
        if not ready:
            cooling = [e for e in self._ordered_entries(entries)
                       if self._dead_until(self._entry_key(e)) > now]
            if cooling:
                msg = (
                    "模型通道都不可用：{} 条刚被平台判定为不能用的模型已暂时跳过，"
                    "请换一个模型或去平台控制台开通"
                ).format(len(cooling))
            else:
                msg = "模型通道都不可用：请检查每条的 API Key / 模型 ID / Base URL"
            self._record_error(msg)
            raise AIError(msg)

        tried: set[str] = set()
        errors: list[str] = []
        attempts = 0
        waited = 0.0
        deadline = time.monotonic() + POOL_TOTAL_BUDGET
        while attempts < MAX_POOL_FAILOVER:
            entry = self._claim_model_entry(ready, tried)
            if entry is None:
                if len(tried) >= len(ready):
                    break
                # 还有没试过的通道正被别的请求占用：等它释放，别抢同一条
                await asyncio.sleep(0.05)
                waited += 0.05
                if waited >= MODEL_CHANNEL_WAIT_TIMEOUT or time.monotonic() >= deadline:
                    msg = (
                        "所有模型通道都被占用，等待 {:.0f} 秒仍无空闲通道："
                        "可能有模型请求卡住，请稍后重试或重启客户端"
                    ).format(max(waited, MODEL_CHANNEL_WAIT_TIMEOUT))
                    self._record_error(msg)
                    logger.warning("模型通道等待超时，busy={}", sorted(self._model_busy))
                    raise AIError(msg)
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 1.0:
                errors.append("模型响应太慢（超过 {:.0f} 秒）".format(POOL_TOTAL_BUDGET))
                self._release_model_entry(entry)
                self._record_error(errors[-1])
                logger.warning("模型通道总预算 {:.0f} 秒用完，这条放弃", POOL_TOTAL_BUDGET)
                raise AIError(errors[-1])
            attempts += 1
            key = self._entry_key(entry)
            conf = entry.resolved()
            name = entry.label()
            try:
                text = await self.chat(messages, model=conf, max_tokens=max_tokens,
                                       temperature=temperature, provider=entry.provider,
                                       thinking_off=getattr(entry, "disable_thinking", None),
                                       timeout=remaining)
            except Exception as exc:  # noqa: BLE001 - 失败要能换下一条通道
                detail = str(exc) or type(exc).__name__
                errors.append(f"{name}：{detail}")
                self._record_error(errors[-1], {"provider": entry.provider, "model": conf.model})
                tried.add(key)
                if self._dead_reason(exc):
                    # 平台禁用/下线了这个模型：先冷处理，下次直接跳过（见 _DEAD_HINTS）
                    self._mark_dead(key, name, detail)
                elif len(tried) < len(ready) and attempts < MAX_POOL_FAILOVER:
                    logger.warning("模型通道「{}」失败，换下一条空闲通道：{}", name, detail)
                if len(tried) >= len(ready) or attempts >= MAX_POOL_FAILOVER:
                    raise AIError(errors[-1]) from exc
                continue
            finally:
                self._release_model_entry(entry)
            self.last_error = None
            self.last_used = {
                "provider": entry.provider,
                "id": entry.id,
                "name": name,
                "model": conf.model,
                "ts": time.time(),
            }
            return text
        raise AIError(errors[-1] if errors else "没有可用的模型通道")

    # ── 提示词 ──
    def persona_head(self) -> str:
        """人设与说话方式 + 直播间介绍：系统提示词里「主播是谁、这场播什么」的那一层。"""
        ps = self.cfg.ai.prompt_settings
        parts = [ps.role_prompt.strip()]
        if ps.room_info.strip():
            parts.append("\n【直播间信息】\n" + ps.room_info.strip())
        return "\n".join(p for p in parts if p)

    def forbidden_block(self) -> str:
        """禁止事项：提示词的最后一段。

        负向约束放最后是有意的——商品段随本场商品变长，禁止事项夹在中间时，模型对
        「不能说什么」的注意力会被中间几千字稀释（用户反馈过回复里冒出绝对化用语）。
        """
        text = self.cfg.ai.prompt_settings.forbidden_words.strip()
        return ("\n【禁止内容】\n" + text) if text else ""

    def persona_prompt(self) -> str:
        """人设 + 直播间信息 + 禁止事项：所有生成场景（回复/话术/改写/测试）共用的完整人设定义。"""
        return "\n".join(p for p in (self.persona_head(), self.forbidden_block()) if p)

    def commerce_block(self, text: str = "") -> str:
        """本场商品上下文：命中的商品给全卡，否则给清单第一件在售 + 一行速览。

        任何异常都吞掉（商品是增强，不是主链路）：读不到商品就当没配。
        """
        commerce = getattr(self.cfg, "commerce", None)
        if not getattr(commerce, "enabled", False):
            return ""
        try:
            from src.app.products.services import product_service
            return product_service.context_block(text)["block"]
        except Exception as exc:  # noqa: BLE001
            logger.warning("商品上下文生成失败（已忽略）：{}", exc)
            return ""

    def system_prompt(self, max_chars: int = 40, user_text: str = "",
                      fan_profile: str = "", knowledge: str = "",
                      mention_user: bool = True) -> str:
        """分层拼接：人设 → 输出要求 → 商品 → 观众档案 → 知识/话术 → 禁止事项（永远最后）。

        ``mention_user=False`` 时不把观众昵称写进提示词，也不要求模型用昵称称呼
        （每次回复是否带用户名由 ``mention_user_probability`` 逐条决定）。
        """
        parts = [
            self.persona_head(),
            # 2026-12 用户报障「设了 10 个字，回复却在中间断了」：光说「最多 N 个字」模型
            # 经常写到两倍长，超出的部分只能被代码截掉。这里把「必须一句话说完」写死，
            # 让模型自己换更短的说法，而不是靠截断收场。
            f"\n【输出要求】只输出主播要念出来的那一句话，不要解释、不要编号、不要表情符号。"
            f"整句（含标点）严格不超过 {max_chars} 个字：一句话说完、意思完整，宁短勿长；"
            f"字不够就把话说短，绝不能写到一半。",
        ]
        if getattr(self.cfg.ai, "disable_thinking", True):
            parts.append("\n不要输出思考过程、推理步骤或自我分析，直接给结论。")
        # 2026-12 用户：商品信息不再分通道开关——总闸（commerce.enabled）开着就自动带进 AI 回复；
        # 旧的 inject_replies 字段只为老配置兼容保留，这里不再读取。
        block = self.commerce_block(user_text)
        if block:
            parts.append("\n" + block)
        if fan_profile and fan_profile.strip():
            profile = fan_profile.strip()
            if mention_user:
                parts.append(
                    "\n【当前观众档案】" + profile +
                    "\n回复时请优先用昵称称呼，可自然结合备注与标签，不要编造档案里没有的信息。"
                )
            else:
                # 不点名时连档案里的昵称也去掉，只留标签 / 备注 / 互动统计，
                # 否则模型还是能从档案第一段看到名字。
                kept = [seg for seg in profile.split("；")
                        if seg.strip() and not seg.strip().startswith("昵称：")]
                if kept:
                    parts.append(
                        "\n【当前观众档案】" + "；".join(kept) +
                        "\n可自然结合备注与标签，不要编造档案里没有的信息。"
                    )
        if knowledge and knowledge.strip():
            parts.append(knowledge.strip())
        parts.append(self.forbidden_block())
        return "\n".join(p for p in parts if p)

    def _guard_price(self, text: str) -> str:
        """回复通道的价格护栏：卡片里没有的价格 / 库存话术整句换成兜底口播。

        判据只看「本场启用」（commerce.enabled）：不开商品却仍让模型说「最后 3 件」，一样是报错价。
        """
        if not getattr(getattr(self.cfg, "commerce", None), "enabled", False):
            return text
        try:
            from src.app.products.services import product_service
            guarded, changed = product_service.guard_reply(text)
            if changed:
                logger.warning("商品价格护栏命中，回复改为兜底话术：{}", text[:80])
            return guarded
        except Exception as exc:  # noqa: BLE001
            logger.warning("商品价格护栏执行失败（已忽略）：{}", exc)
            return text

    def _guard_script(self, text: str) -> str:
        """话术通道的价格护栏：只替换命中的那一句，不把整篇话术作废。

        话术是整篇念出去的（上千字），跟回复不同——整段换成兜底口播等于让主播整场念
        「以购物车为准」。所以这里用按句替换的 guard_script。
        """
        if not getattr(getattr(self.cfg, "commerce", None), "enabled", False):
            return text
        try:
            from src.app.products.services import product_service
            guarded, changed = product_service.guard_script(text)
            if changed:
                logger.warning("商品价格护栏命中（话术），命中句已换兜底话术：{}", text[:80])
            return guarded
        except Exception as exc:  # noqa: BLE001
            logger.warning("话术价格护栏执行失败（已忽略）：{}", exc)
            return text

    def example_turns(self) -> list[dict[str, str]]:
        """人设里配的示例对话，按 user/assistant 成对展开（最多 8 组）。"""
        out: list[dict[str, str]] = []
        for ex in getattr(self.cfg.ai.prompt_settings, "examples", []) or []:
            # 配置走 model_validate 时是 PromptExample；直接赋值（测试/热更新）可能还是 dict
            user = str((ex.get("user") if isinstance(ex, dict) else getattr(ex, "user", "")) or "").strip()
            assistant = str((ex.get("assistant") if isinstance(ex, dict) else getattr(ex, "assistant", "")) or "").strip()
            if user and assistant:
                out.append({"role": "user", "content": user})
                out.append({"role": "assistant", "content": assistant})
        return out

    def history_turns(self, limit: int = 3, mention_user: bool = True) -> list[dict[str, str]]:
        """最近的问答对，按 user/assistant 成对给出（比把用户名和弹幕拼一条更像真对话）。

        ``mention_user=False`` 时把历史问题里的观众昵称去掉，免得旧上下文又把名字带回回复。
        """
        out: list[dict[str, str]] = []
        for question, answer in list(self._memory)[-int(limit or 0) :]:
            if question and answer:
                if not mention_user:
                    question = re.sub(r"^观众「[^」]*」说：", "观众说：", question)
                out.append({"role": "user", "content": question})
                out.append({"role": "assistant", "content": answer})
        return out

    @staticmethod
    def reply_ask(max_chars: int) -> str:
        """最后一条用户消息里的收尾要求：把字数上限在「离模型最近」的位置再说一遍。

        系统提示词里已经写了上限，但模型对**最后一条**消息的服从度明显更高；
        用户设 10 个字、模型却写 20 个字的情况，靠这一句能少一大半（2026-12 用户问
        「是不是应该把字数限制放到提示词里」——两处都放，提示词负责「说完整」，
        代码 fit_length 只做保底）。
        """
        try:
            limit = int(max_chars or 0)
        except (TypeError, ValueError):
            limit = 0
        if limit <= 0:
            return "请直接给出主播的口播回复。"
        return f"请直接给出主播的口播回复（不超过 {limit} 个字，一句话说完）。"

    def _should_mention_user(self) -> bool:
        """这一条回复要不要带观众用户名：按 mention_user_probability 逐条掷一次。"""
        try:
            pct = int(getattr(self.cfg.ai_reply, "mention_user_probability", 100))
        except (TypeError, ValueError):
            pct = 100
        if pct <= 0:
            return False
        if pct >= 100:
            return True
        return random.randint(1, 100) <= pct

    async def reply(self, user: str, content: str, max_chars: int = 40,
                    fan_profile: str = "", knowledge: str = "") -> str:
        mention_user = self._should_mention_user()
        messages: list[dict[str, str]] = [
            {"role": "system",
             "content": self.system_prompt(max_chars, content, fan_profile, knowledge, mention_user)}
        ]
        messages.extend(self.example_turns())
        messages.extend(self.history_turns(3, mention_user))
        question = (f"观众「{user}」说：{content}" if mention_user
                    else f"观众说：{content}")
        messages.append({"role": "user", "content": question + "\n" + self.reply_ask(max_chars)})
        text = self._guard_price(await self.chat(messages))
        if not text:
            msg = "模型返回空内容"
            self._record_error(msg)
            raise AIError(msg)
        # 历史里存「已经截好的那一版」：模型会模仿上下文，存原文等于把超长回复当范例
        # 喂回给它，下一句照样写长（用户设 10 字却总被截断，这也是原因之一）。
        reply = fit_length(text, max_chars)
        self._memory.append((question, reply))
        return reply

    async def reply_batch(self, items: list[dict[str, Any]], max_chars: int = 40) -> list[str]:
        """把一批弹幕合并成一次模型调用，按编号返回每条的口播回复。

        items: [{"user": 昵称, "content": 发给模型的文本, "fan_profile": 可选档案}]
        返回与 items 等长的列表；某条没解析出回复时该位置是空串，由调用方回落单条 reply()。
        一条弹幕一次调用 vs 一批一次调用：批量把 N 次模型往返压成 1 次，也顺带让每句话
        都能看到同一批弹幕的上下文（批量回复循环攒的就是这一批）。
        """
        rows = list(items or [])
        if not rows:
            return []
        try:
            limit = int(max_chars or 0)
        except (TypeError, ValueError):
            limit = 0
        limit = limit if limit > 0 else 40
        mention_user = self._should_mention_user()
        lines: list[str] = []
        profiles: list[str] = []
        for idx, row in enumerate(rows, start=1):
            row = row or {}
            user = str(row.get("user") or "").strip()
            content = str(row.get("content") or "").strip()
            profile = str(row.get("fan_profile") or "").strip()
            if profile:
                profiles.append(f"{idx}. {profile}")
            who = f"观众「{user}」" if mention_user and user else "观众"
            lines.append(f"{idx}. {who}说：{content}")
        system = self.system_prompt(
            limit, user_text=" ".join(str((row or {}).get("content") or "") for row in rows),
            mention_user=mention_user,
        )
        system += (
            f"\n【批量回复】下面一共 {len(rows)} 条观众弹幕。请按编号逐条给出主播要念的口播回复，"
            f"每条严格不超过 {limit} 个字、一句话说完；每条都是独立的一句话，不要合并、不要漏条。"
            "输出格式固定为每行一条：编号. 回复内容，"
            f"必须正好 {len(rows)} 行，不要解释、标题或表情符号。"
        )
        if profiles:
            system += "\n【观众档案（按编号）】\n" + "\n".join(profiles)
        messages: list[dict[str, str]] = [{"role": "system", "content": system}]
        messages.extend(self.example_turns())
        messages.append({
            "role": "user",
            "content": "\n".join(lines)
            + f"\n请按 1~{len(rows)} 的编号逐条给出每条不超过 {limit} 个字的回复。",
        })
        budget = max(300, 100 * len(rows))
        text = await self.chat(messages, max_tokens=budget)
        out: list[str] = [""] * len(rows)
        for raw_line in str(text or "").splitlines():
            match = re.match(r"^\s*(\d+)\s*[\.、:：)）]\s*(.+?)\s*$", raw_line)
            if not match:
                continue
            try:
                idx = int(match.group(1))
            except (TypeError, ValueError):
                continue
            if not (1 <= idx <= len(rows)) or out[idx - 1]:
                continue
            body = match.group(2).strip().strip("`")
            if not body:
                continue
            reply = fit_length(self._guard_price(body), limit)
            if not reply:
                continue
            out[idx - 1] = reply
            row = rows[idx - 1] or {}
            user = str(row.get("user") or "").strip()
            content = str(row.get("content") or "")
            question = (f"观众「{user}」说：{content}" if mention_user and user
                        else f"观众说：{content}")
            self._memory.append((question, reply))
        return out

    async def test_reply(self, text: str, max_chars: int | None = None,
                         model: ModelConfig | None = None,
                         provider: str | None = None,
                         thinking_off: bool | None = None) -> str:
        """「测试回复」用：和真实自动回复同一套人设与输出要求，只是不带历史上下文。"""
        limit = int(max_chars or getattr(self.cfg.ai_reply, "max_chars", 40) or 40)
        messages = [{"role": "system", "content": self.system_prompt(limit, text)}]
        messages.extend(self.example_turns())
        messages.append({"role": "user", "content": f"观众「测试观众」说：{text}\n" + self.reply_ask(limit)})
        reply = self._guard_price(await self.chat(messages, model=model,
                                                 provider=provider, thinking_off=thinking_off))
        if not reply:
            msg = "模型返回空内容"
            self._record_error(msg)
            raise AIError(msg)
        return fit_length(reply, limit)

    async def generate_script(self, prompt: str) -> str:
        # 与 system_prompt 同序：人设 → 思考开关 → 商品（可选）→ 禁止事项最后。
        system = self.persona_head() or "你是一名直播带货主播。"
        if getattr(self.cfg.ai, "disable_thinking", True):
            system = system + "\n不要输出思考过程、推理步骤或自我分析，直接给话术。"
        # 2026-12 用户：实时话术同样只看总闸，不再读旧的 inject_scripts 字段
        block = self.commerce_block(prompt)
        if block:
            system = system + "\n" + block
        forbidden = self.forbidden_block()
        if forbidden:
            system = system + "\n" + forbidden
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": prompt},
        ]
        # 话术动辄上千字，而 max_tokens 常按「一条回复」设成 200 左右，直接用会把话术截断。
        # 轮询时按通道里最大的那个预算走，免得被某条小预算的通道截断。
        pool = self.cfg.ai.pool_entries()
        caps = [int(e.resolved().max_tokens or 0) for e in pool]
        if not caps:
            conf = self.cfg.ai.resolved()
            caps = [int(getattr(conf, "max_tokens", 0) or 0)] if conf else [0]
        budget = max(max(caps), 1500)
        return self._guard_script(await self.chat(messages, max_tokens=budget))

    async def rewrite(self, content: str) -> str:
        prompt = self.cfg.realtime_script.variation_prompt.replace("{content}", content)
        messages: list[dict[str, str]] = []
        system = self.persona_prompt()
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        text = await self.chat(messages, max_tokens=600)
        return text or content

    def stats(self) -> dict[str, Any]:
        entries = self.cfg.ai.pool_entries()
        return {
            "memory": len(self._memory),
            "last_error": self.last_error,
            "has_key": bool(getattr(self.cfg.ai.resolved(), "api_key", "") if self.cfg.ai.resolved() else False) or bool(entries),
            "rotation": {
                "enabled": bool(entries),
                "count": len(entries),
                "failover": True,
            },
            "last_used": self.last_used,
            "ts": time.time(),
        }
