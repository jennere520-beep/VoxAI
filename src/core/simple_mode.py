"""简洁接入模式：一个供应商 API Key 自动覆盖全部在线能力。

持久化配置始终保留高级模式的供应商、模型和开关；本模块只生成运行时副本，
因此在简洁/高级模式之间往返不会破坏用户的专家配置。
"""
from copy import deepcopy

from core.provider_credentials import (canonical_provider_key,
                                       normalize_shared_credentials)


SIMPLE_PROFILE_VERSION = 2

# 每个供应商均只需一个 API Key；实时天气统一由无需 Key 的 Open-Meteo 提供。
SIMPLE_PROVIDERS = {
    "aliyun": {
        "label": "阿里百炼（推荐）",
        "help_url": "https://bailian.console.aliyun.com/#/api-key",
        "credential_base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "stt": {
            "provider": "aliyun", "base_url": "",
            "model": "paraformer-realtime-v2",
        },
        "refine": {
            "provider": "aliyun",
            "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "model": "qwen-turbo",
        },
        "ask": {
            "provider": "aliyun",
            "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "model": "qwen-plus",
        },
    },
    "openai": {
        "label": "OpenAI",
        "help_url": "https://platform.openai.com/api-keys",
        "credential_base_url": "https://api.openai.com/v1",
        "stt": {
            "provider": "openai", "base_url": "https://api.openai.com/v1",
            "model": "gpt-4o-mini-transcribe",
        },
        "refine": {
            "provider": "openai", "base_url": "https://api.openai.com/v1",
            "model": "gpt-4.1-mini",
        },
        "ask": {
            "provider": "openai", "base_url": "https://api.openai.com/v1",
            "model": "gpt-5-mini",
        },
    },
    "zhipu": {
        "label": "智谱",
        "help_url": "https://open.bigmodel.cn/usercenter/apikeys",
        "credential_base_url": "https://open.bigmodel.cn/api/paas/v4",
        "stt": {
            "provider": "zhipu", "base_url": "https://open.bigmodel.cn/api/paas/v4",
            "model": "glm-asr-2512",
        },
        "refine": {
            "provider": "zhipu", "base_url": "https://open.bigmodel.cn/api/paas/v4",
            "model": "glm-4.7-flash",
        },
        "ask": {
            "provider": "zhipu", "base_url": "https://open.bigmodel.cn/api/paas/v4",
            "model": "glm-4.7",
        },
    },
    "siliconflow": {
        "label": "硅基流动",
        "help_url": "https://cloud.siliconflow.cn/account/ak",
        "credential_base_url": "https://api.siliconflow.cn/v1",
        "stt": {
            "provider": "siliconflow", "base_url": "https://api.siliconflow.cn/v1",
            "model": "FunAudioLLM/SenseVoiceSmall",
        },
        "refine": {
            "provider": "siliconflow", "base_url": "https://api.siliconflow.cn/v1",
            "model": "deepseek-ai/DeepSeek-V3.2",
        },
        "ask": {
            "provider": "siliconflow", "base_url": "https://api.siliconflow.cn/v1",
            "model": "deepseek-ai/DeepSeek-V3.2",
        },
    },
}

SIMPLE_PROVIDER_KEYS = tuple(SIMPLE_PROVIDERS)
SIMPLE_PROVIDER_LABELS = tuple(
    SIMPLE_PROVIDERS[key]["label"] for key in SIMPLE_PROVIDER_KEYS)


def simple_provider_by_key(provider_key):
    key = canonical_provider_key(provider_key)
    return SIMPLE_PROVIDERS.get(key) or SIMPLE_PROVIDERS["aliyun"]


def simple_provider_key_by_label(label):
    for key, profile in SIMPLE_PROVIDERS.items():
        if profile["label"] == label:
            return key
    return "aliyun"


def simple_api_key(config, provider_key):
    shared = normalize_shared_credentials(config)
    entry = shared.get(canonical_provider_key(provider_key)) or {}
    return str(entry.get("api_key") or "").strip()


def build_effective_api_config(config):
    """返回实际调用配置；高级配置原对象和嵌套字典均不会被修改。"""
    effective = deepcopy(config if isinstance(config, dict) else {})
    if effective.get("configuration_mode", "advanced") != "simple":
        return effective

    provider_key = canonical_provider_key(
        effective.get("simple_provider", "aliyun"))
    if provider_key not in SIMPLE_PROVIDERS:
        provider_key = "aliyun"
    profile = SIMPLE_PROVIDERS[provider_key]
    api_key = simple_api_key(effective, provider_key)

    stt = dict(profile["stt"])
    refine = dict(profile["refine"])
    ask = dict(profile["ask"])
    for entry in (stt, refine, ask):
        entry["api_key"] = api_key

    stt_providers = deepcopy(effective.get("stt_providers") or {})
    llm_providers = deepcopy(effective.get("llm_providers") or {})
    ask_providers = deepcopy(effective.get("ask_providers") or {})
    stt_providers[stt["provider"]] = {
        "api_key": api_key, "base_url": stt["base_url"], "model": stt["model"],
    }
    llm_providers[refine["provider"]] = {
        "api_key": api_key, "base_url": refine["base_url"], "model": refine["model"],
    }
    ask_providers[ask["provider"]] = {
        "api_key": api_key, "base_url": ask["base_url"], "model": ask["model"],
    }

    effective.update({
        "configuration_mode": "simple",
        "simple_provider": provider_key,
        "simple_profile_version": SIMPLE_PROFILE_VERSION,
        "recognizer": "online",
        "stt_provider": stt["provider"],
        "stt_providers": stt_providers,
        "refine_enabled": True,
        "llm_provider": refine["provider"],
        "llm_providers": llm_providers,
        "refine_base_url": refine["base_url"],
        "refine_api_key": api_key,
        "refine_model": refine["model"],
        "ask_llm_enabled": True,
        "ask_provider": ask["provider"],
        "ask_providers": ask_providers,
        # F7 的本地快捷资料和天气路由都要求先获得转写文本。
        "omni_enabled": False,
        "ask_conversation_enabled": False,
        "weather_provider": "open_meteo",
    })
    return effective


def simple_route_text(provider_key):
    profile = simple_provider_by_key(provider_key)
    return (
        f"语音：{profile['stt']['model']} ｜ "
        f"整理/翻译：{profile['refine']['model']} ｜ "
        f"F7 指令：{profile['ask']['model']} ｜ "
        f"天气：Open-Meteo（无需 Key）"
    )
