# -*- coding: UTF-8 -*-
'''大模型 / TTS 平台清单与播报枚举（从 settings.py 拆出；2026-12）。

改这里等于给所有老用户下一版自动多出 / 调整一行平台或枚举；settings.py 原样重导出。'''
from __future__ import annotations

from typing import Any

# ── 大模型服务（OpenAI 兼容协议）──
# 这个字典就是「模型设置 → 左栏」的平台清单（顺序即显示顺序）：家里有中文名的一律用中文名，
# 每家只给「预设」——地址 / 默认模型 / 候选模型 / 取密钥的官网页，真正的 Key、地址、模型
# 都能在界面上改，也可以「+ 添加」自建。改这里等于给所有老用户下一版自动多出一行平台。
PROVIDERS: dict[str, dict[str, Any]] = {
    # 注意：出厂不再有「直播助手」这一家（2026-12 用户要求「服务端不再提供大模型和 TTS 服务」，
    # 客户端与服务端同时下线）：模型全部由用户自己填地址 / 密钥 / 模型名，或「+ 添加」自建。
    "deepseek": {
        "label": "DeepSeek",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-flash",
        # 2026-11 按官方文档换成 V4 系：deepseek-flash 是 V4.1-Flash 的正名，deepseek-v4-flash 老名仍被接受
        # （deepseek-chat / deepseek-reasoner 已退役，别再往候选里加）
        "models": ["deepseek-flash", "deepseek-v4-pro", "deepseek-v4-flash", "deepseek-v4-flash-vision-exp"],
        # 官方已下线的模型 ID（2026-11 用户要求从界面上去掉）：界面不列、运行时跳过、迁移时把条目删掉
        "retired": ["deepseek-chat", "deepseek-reasoner"],
    },
    "chatgpt": {
        "label": "ChatGPT",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-6.2-astra",
        "models": [
            "gpt-6.2-astra",
            "gpt-6.2-astra-pro",
            "gpt-6.2-sol",
            "gpt-6.2-sol-pro",
            "gpt-6.1-terra",
            "gpt-6.1-terra-pro",
            "gpt-6",
            "gpt-5.2",
            "gpt-5",
            "gpt-4.1",
            "gpt-4.1-mini",
        ],
    },
    "doubao": {
        "label": "豆包（火山方舟）",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "model": "doubao-seed-2-1-pro-260915",
        "models": [
            "doubao-seed-2-1-pro-260915",
            "doubao-seed-2-1-260915",
            "doubao-seed-1-6-250615",
            "doubao-seed-1-6-thinking-250715",
            "doubao-seed-1-6-flash-250828",
            "doubao-1-5-pro-256k-250115",
            "doubao-1-5-lite-32k-250115",
        ],
    },
    "guijiliudong": {
        "label": "硅基流动",
        "base_url": "https://api.siliconflow.cn/v1",
        "model": "deepseek-ai/DeepSeek-V4.1-Flash",
        "models": [
            "deepseek-ai/DeepSeek-V4.1-Flash",
            "Pro/deepseek-ai/DeepSeek-V4-Pro",
            "deepseek-ai/DeepSeek-V4-Pro",
            "Qwen/Qwen4-Max",
            "moonshotai/Kimi-K3.1-Pro",
            "zai-org/GLM-5.3-Flash",
            "MiniMaxAI/MiniMax-M3.1-Flash",
            "Qwen/Qwen3.8-27B",
            "Pro/Qwen/Qwen4-Max",
        ],
    },
    # ── 国内平台（有中文名的一律用中文名：左栏显示的就是 label）──
    "bailian": {
        "label": "阿里云百炼",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen4-max",
        "doc": "https://bailian.console.aliyun.com/",
        "models": [
            "qwen4-max",
            "qwen3.8-max",
            "qwen3.8-flash",
            "qwen3.7-max",
            "qwen3.7-plus",
            "qwen3.7-flash",
            "qwen3.6-plus",
            "qwen3.6-flash",
            "qwen3.5-plus",
            "qwen3.5-flash",
            "qwen-plus",
            "qwen-flash",
        ],
    },
    "moonshot": {
        "label": "月之暗面（Kimi）",
        "base_url": "https://api.moonshot.cn/v1",
        "model": "kimi-k3.1-pro",
        "doc": "https://platform.moonshot.cn/console/api-keys",
        "models": [
            "kimi-k3.1-pro",
            "kimi-k3.1-pro-highspeed",
            "kimi-k3",
            "kimi-k2.7-code",
            "kimi-k2.7-code-highspeed",
            "kimi-k2.6",
        ],
    },
    "zhipu": {
        "label": "智谱 AI",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "model": "glm-5.4",
        "doc": "https://bigmodel.cn/usercenter/apikeys",
        "models": [
            "glm-5.4",
            "glm-5.3",
            "glm-5.3-flash",
            "glm-5.3-flashx",
            "glm-5.2",
            "glm-5.1",
            "glm-5",
            "glm-4.7",
            "glm-4.7-flashx",
            "glm-4.6",
            "glm-4.6v",
            "glm-4.5-flash",
        ],
    },
    "minimax": {
        "label": "MiniMax",
        "base_url": "https://api.minimaxi.com/v1",
        "model": "MiniMax-M3.1-Flash",
        "doc": "https://platform.minimaxi.com/user-center/basic-information/interface-key",
        "models": ["MiniMax-M3.1-Flash", "MiniMax-M3", "MiniMax-M2.5", "MiniMax-M2"],
    },
    "minimax_global": {
        "label": "MiniMax 海外版",
        "base_url": "https://api.minimax.io/v1",
        "model": "MiniMax-M3.1-Flash",
        "doc": "https://platform.minimax.io/user-center/basic-information/interface-key",
        "models": ["MiniMax-M3.1-Flash", "MiniMax-M3", "MiniMax-M2.5", "MiniMax-M2"],
    },
    "hunyuan": {
        "label": "腾讯混元",
        "base_url": "https://api.hunyuan.cloud.tencent.com/v1",
        "model": "hunyuan-a13b",
        "doc": "https://console.cloud.tencent.com/hunyuan/api-key",
        "models": [
            "hunyuan-a13b",
            "hunyuan-t1",
            "hunyuan-turbos-latest",
            "hunyuan-standard-256K",
            "hunyuan-standard",
            "hunyuan-lite",
            "hunyuan-role-latest",
        ],
    },
    "tencent_ti": {
        "label": "腾讯云 TI",
        "base_url": "https://api.lkeap.cloud.tencent.com/v1",
        "model": "deepseek-v3",
        "doc": "https://console.cloud.tencent.com/lkeap",
        "models": [
            "deepseek-v3",
            "deepseek-r1",
            "glm-5",
            "kimi-k2.5",
            "kimi-k2-turbo-preview",
            "minimax-m2.5",
            "hunyuan-turbos-latest",
        ],
    },
    "qianfan": {
        "label": "百度千帆",
        "base_url": "https://qianfan.baidubce.com/v2",
        "model": "ernie-5.0",
        "doc": "https://console.bce.baidu.com/iam/#/iam/apikey/list",
        "models": [
            "ernie-5.0",
            "deepseek-v4-pro",
            "deepseek-v4-flash",
            "deepseek-v3.2",
            "glm-5.2",
            "glm-5.1",
            "glm-5",
            "kimi-k2.6",
        ],
    },
    "stepfun": {
        "label": "阶跃星辰",
        "base_url": "https://api.stepfun.com/v1",
        "model": "step-5-preview",
        "doc": "https://platform.stepfun.com/interface-key",
        "models": [
            "step-5-preview",
            "step-3.7-flash",
            "step-3.5-flash",
            "step-3.5-flash-2603",
            "step-1o-turbo-vision",
            "step-3",
        ],
    },
    "lingyi": {
        "label": "零一万物",
        "base_url": "https://api.lingyiwanwu.com/v1",
        "model": "yi-lightning",
        "doc": "https://platform.lingyiwanwu.com/apikeys",
        "models": ["yi-lightning", "yi-large-turbo", "yi-large", "yi-medium", "yi-medium-200k", "yi-spark"],
    },
    "baichuan": {
        "label": "百川智能",
        "base_url": "https://api.baichuan-ai.com/v1",
        "model": "Baichuan-M3",
        "doc": "https://platform.baichuan-ai.com/console/apikey",
        "models": [
            "Baichuan-M3",
            "Baichuan-M3-Plus",
            "Baichuan-M2-Plus",
            "Baichuan-M2",
            "Baichuan4-Turbo",
            "Baichuan4",
            "Baichuan4-Air",
            "Baichuan3-Turbo",
            "Baichuan3-Turbo-128k",
        ],
    },
    "modelscope": {
        "label": "魔搭 ModelScope",
        "base_url": "https://api-inference.modelscope.cn/v1",
        "model": "Qwen/Qwen3.5-27B",
        "doc": "https://modelscope.cn/my/myaccesstoken",
        "models": [
            "Qwen/Qwen3.5-27B",
            "deepseek-ai/DeepSeek-V4-Pro",
            "deepseek-ai/DeepSeek-V4-Flash",
            "deepseek-ai/DeepSeek-V3.2",
            "Qwen/Qwen3.5-122B-A10B",
            "Qwen/Qwen3.5-35B-A3B",
            "ZhipuAI/GLM-5.2",
            "moonshotai/Kimi-K2.5",
            "Qwen/Qwen3-235B-A22B",
            "Qwen/Qwen3-32B",
            "Qwen/Qwen3-30B-A3B",
            "Qwen/Qwen3-8B",
        ],
    },
    "longcat": {
        "label": "龙猫 LongCat",
        "base_url": "https://api.longcat.chat/openai/v1",
        "model": "LongCat-2.5",
        "doc": "https://longcat.chat/platform/api_keys",
        "models": [
            "LongCat-2.5",
            "LongCat-Flash-Thinking",
            "LongCat-Flash-Thinking-2601",
            "LongCat-Flash-Chat",
        ],
    },
    "huggingface": {
        "label": "Hugging Face",
        "base_url": "https://router.huggingface.co/v1",
        "model": "deepseek-ai/DeepSeek-V4-Flash",
        "doc": "https://huggingface.co/settings/tokens",
        "models": [
            "deepseek-ai/DeepSeek-V4-Flash",
            "openai/gpt-oss-120b",
            "moonshotai/Kimi-K2.6",
            "Qwen/Qwen3.8-27B",
            "meta-llama/Llama-4-Scout-17B-16E-Instruct",
            "google/gemma-4-31B-it",
        ],
    },

    # ── 国际平台 / 中转聚合 / 本机 ──
    "gemini": {
        "label": "谷歌 Gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "model": "gemini-4-neon",
        "doc": "https://aistudio.google.com/app/apikey",
        "models": [
            "gemini-4-neon",
            "gemini-4-hydrogen",
            "gemini-4-carbon",
            "gemini-omni-1.2-flash",
            "gemini-omni-1.1-flash",
            "gemini-3-pro",
            "gemini-3-flash",
            "gemini-2.5-pro",
            "gemini-2.5-flash",
            "gemini-2.5-flash-lite",
        ],
    },
    "xai": {
        "label": "Grok（xAI）",
        "base_url": "https://api.x.ai/v1",
        "model": "grok-4.1",
        "doc": "https://console.x.ai/",
        "models": ["grok-4.1", "grok-4.1-mini", "grok-4", "grok-4-fast-reasoning", "grok-3", "grok-3-mini"],
    },
    "groq": {
        "label": "Groq",
        "base_url": "https://api.groq.com/openai/v1",
        "model": "openai/gpt-oss-120b",
        "doc": "https://console.groq.com/keys",
        "models": [
            "openai/gpt-oss-120b",
            "openai/gpt-oss-20b",
            "llama-3.3-70b-versatile",
            "meta-llama/llama-4-maverick-17b-128e-instruct",
            "moonshotai/kimi-k2-instruct",
            "qwen/qwen3-32b",
            "llama-3.1-8b-instant",
            "groq/compound",
            "groq/compound-mini",
        ],
    },
    "mistral": {
        "label": "Mistral",
        "base_url": "https://api.mistral.ai/v1",
        "model": "mistral-large-latest",
        "doc": "https://console.mistral.ai/api-keys",
        "models": [
            "mistral-large-latest",
            "mistral-medium-latest",
            "mistral-small-latest",
            "magistral-small-latest",
            "devstral-medium-latest",
            "codestral-latest",
            "ministral-8b-latest",
            "ministral-3b-latest",
            "open-mistral-nemo",
            "pixtral-12b-2409",
        ],
    },
    "openrouter": {
        "label": "OpenRouter",
        "base_url": "https://openrouter.ai/api/v1",
        "model": "deepseek/deepseek-v4.1-flash-1017",
        "doc": "https://openrouter.ai/keys",
        "models": [
            "deepseek/deepseek-v4.1-flash-1017",
            "openai/gpt-6.2-astra-pro",
            "openai/gpt-6.2-astra",
            "openai/gpt-6.2-sol",
            "anthropic/claude-fable-5.2",
            "google/gemini-4-neon",
            "google/gemini-4-carbon",
            "qwen/qwen4-max",
            "moonshotai/kimi-k3.1-pro",
            "z-ai/glm-5.3-flash",
            "google/gemini-omni-1.2-flash",
            "mistralai/pixtral-large-2502",
        ],
    },
    "ollama": {
        "label": "Ollama（本机）",
        "base_url": "http://127.0.0.1:11434/v1",
        "model": "qwen3:8b",
        "doc": "https://ollama.com/download",
        "models": [
            "qwen3:8b",
            "qwen3:30b-a3b",
            "qwen3.5:8b",
            "qwen3-coder:30b",
            "deepseek-r1:8b",
            "gpt-oss:20b",
            "qwen2.5:7b",
            "gemma3:12b",
            "llama3.2:3b",
            "llama3.1:8b",
            "mistral:7b",
            "phi4:14b",
        ],
    },
    "ppio": {
        "label": "派欧云 PPIO",
        "base_url": "https://api.ppinfra.com/v3/openai",
        "model": "deepseek/deepseek-v4-pro",
        "doc": "https://www.ppio.com/",
        "models": [
            "deepseek/deepseek-v4-pro",
            "deepseek/deepseek-v4.1",
            "deepseek/deepseek-r1-0528",
            "qwen/qwen3-vl-235b-a22b-instruct",
            "qwen/qwen3-235b-a22b-instruct-2507",
            "zai-org/glm-4.6",
            "moonshotai/kimi-k2-instruct",
            "minimaxai/minimax-m2",
            "meta-llama/llama-3.3-70b-instruct",
        ],
    },
    "ai302": {
        "label": "302.AI",
        "base_url": "https://api.302.ai/v1",
        "model": "deepseek-chat",
        "doc": "https://dash.302.ai/apis/list",
        "models": [
            "deepseek-chat",
            "deepseek-reasoner",
            "gpt-4o",
            "gpt-4o-mini",
            "claude-sonnet-4-5",
            "gemini-2.5-pro",
            "qwen-max",
            "qwen-plus",
            "qwen-turbo",
            "glm-4.6",
        ],
    },
    "qiniu": {
        "label": "七牛云 AI",
        "base_url": "https://openai.qiniu.com/v1",
        "model": "deepseek-v3",
        "doc": "https://portal.qiniu.com/ai-inference/api-key",
        "models": [
            "deepseek-v3",
            "deepseek-v3.1",
            "deepseek-r1",
            "qwen3-235b-a22b",
            "qwen2.5-72b-instruct",
            "qwq-32b",
            "doubao-1.5-pro-32k",
            "gpt-4o",
            "claude-3-5-sonnet",
            "moonshot-v1-128k",
        ],
    },
    "nvidia": {
        "label": "英伟达 NIM",
        "base_url": "https://integrate.api.nvidia.com/v1",
        "model": "moonshotai/kimi-k3.1-pro",
        "doc": "https://build.nvidia.com/settings/api-keys",
        "models": [
            "moonshotai/kimi-k3.1-pro",
            "nvidia/nemotron-3-ultra-550b-a55b",
            "nvidia/nemotron-3.5-super-vl-120b-a12b",
            "nvidia/nemotron-3.5-lightning-30b-a3b",
            "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
            "nvidia/nemotron-3.5-bolt-e4b",
            "mistralai/mistral-large-4-1t-a52b",
            "minimaxai/minimax-m3.1-flash",
            "z-ai/glm-5.3-flash",
            "stepfun-ai/step-5-preview",
            "google/gemma-4-31b-it",
            "meta/muse-glimmer-30b",
        ],
    },
}

PROVIDER_LABELS = {k: v["label"] for k, v in PROVIDERS.items()}

# 同类直播助手里的旧键名 → 新键名（老配置迁移用：ai.current_model 跟着改，ai.models 里的键搬到新键上）。
# kimi / zai / qwen 是老版本留下的英文键名，现在都已经是正式平台（月之暗面 / 智谱 AI / 阿里云百炼），
# 搬家时把 Key 一起带走，左栏就不会再冒出三行英文名的平台。
PROVIDER_ALIASES = {
    "siliconflow": "guijiliudong",
    "openai": "chatgpt",
    "volcengine": "doubao",
    "kimi": "moonshot",
    "zai": "zhipu",
    "qwen": "bailian",
}

# 已经整条下线的服务商（2026-12 用户要求「服务端不再提供大模型和 TTS 服务」）：
# 「直播助手」这一家（服务端模型广场网关）已整体移除。
# 老配置里的残留（ai.models.livestream、pool 里 provider=livestream 的通道、tts.services.livestream、
# 指向它的 current_model / current_service / 通道）在读盘迁移时清掉，免得界面留一行永远 401 的平台。
REMOVED_PROVIDERS = ("livestream",)

# TTS 服务清单（顺序即界面下拉顺序）
TTS_SERVICES: dict[str, str] = {
    "edge_tts": "Edge TTS",
    "aliyun": "阿里语音",
    "chattts": "ChatTTS",
    "moss_tts": "MOSS-TTS",
    "index_tts": "Index TTS",
    "voxcpm2": "VoxCPM2",
    "gpt_sovits": "GPT-SoVITS",
    "kokoro": "Kokoro TTS",
    # OpenAI 兼容云端：第三方网关（api.moark.com / 自建 vLLM-TTS 之类）只要认
    # POST {服务地址}/audio/speech 就能接，模型名、密钥、参考音色都在服务参数里填。
    # 详见 utils/tts/openai_tts.py
    "openai_tts": "OpenAI 兼容云端",
    # 硅基流动：地址/模型都有官方默认值，粘一个 Key 就能用（voice 形如 模型名:音色名）。
    # 见 utils/tts/siliconflow_tts.py
    "siliconflow_tts": "硅基流动",
    # 用户自己的 HTTP 合成接口：地址 / 字段名 / 请求头都在「服务参数」里填，
    # 不内置任何音色表（views._voice_list 读 extra.voice_list）。放在最后：下拉里排末尾。
    "custom": "自定义服务",
}

# 自定义服务商（界面「克隆管理 → ＋ 添加 → 自定义服务商」加的条目）。
# 键形如 custom_ab12cd，值仍是一条 TTSServiceConfig（extra["name"] 存平台名称、
# server_url 存服务地址），由 TTSConfig._merge_services 原样保留，不需要写迁移。
# 出厂那条 "custom" 也算：老配置里可能已经有通道指着它。
CUSTOM_SERVICE_PREFIX = "custom"


def is_custom_service(name: Any) -> bool:
    """是不是「自定义服务商」的名字：出厂 custom + 用户后来加的 custom_xxx 都算。

    这里只按前缀判断（引擎分发用）；要让一个名字真的能用，还得它确实出现在
    配置的 tts.services 里——音色目录解析那边另有一道白名单校验。
    """
    return str(name or "").strip().lower().startswith(CUSTOM_SERVICE_PREFIX)

# 音频类型（优先级 / 队列里显示的名字）
AUDIO_CATEGORIES: dict[str, str] = {
    "script": "直播话术",
    "ai_reply": "AI回复",
    "welcome": "欢迎播报",
    "follow": "关注播报",
    "gift": "礼物播报",
    "like": "点赞播报",
    "timer": "随机插播",
    "keyword_reply": "关键词回复",
    "file": "音频文件",
}

# 播报类型 → 播报回复目录下的文件
# 2026-11-29 用户：欢迎 / 关注 / 点赞 / 礼物 / 粉丝团 都改由 AI 现场回复，
# 不再预置固定播报文案；素材库里只保留「随机插播」（定时插播用）。
BROADCAST_TYPES: dict[str, str] = {
    "timer": "随机插播",
}

# 播报 / 话术里可用的变量
TEMPLATE_VARS: list[str] = [
    "用户名", "礼物名", "礼物数量", "当前时间", "下个整点",
    "在线人数", "聊天内容", "当前星期", "年月日",
]

# 播放模式只有三种实际行为：念原话术 / AI 改写原话术 / AI 按提示词写新话术。
# 老的 5 档里「原话术循环」与「AI改写」已并进前两种（值 2/3 在 _migrate 里收敛成 0/1），
# 前端下拉框直接用这个字典的插入顺序，别再往里加回 2、3。
PLAY_MODES: dict[int, str] = {
    0: "普通播放",
    1: "原话术改写",
    4: "新话术改写",
}

KEYWORD_MODES: dict[str, str] = {
    "contains": "包含",
    "exact": "全匹配",
    "regex": "正则表达式",
}

KEYWORD_SUFFIX: dict[str, str] = {
    "contains": "",
    "exact": "_全匹配",
    "regex": "_正则",
}
