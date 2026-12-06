"""语音识别（STT）供应商预设：OpenAI 兼容音频接口 / 百度 / 阿里云百炼

结构复刻 llm_presets.py：各家配置独立记忆在 config["stt_providers"]，
当前使用的供应商 key 存在 config["stt_provider"]。
protocol 决定 RecognizerFactory 用哪个识别器实现：
- openai_audio：OpenAI 兼容 POST {base_url}/audio/transcriptions（硅基流动/OpenAI/Groq/自定义）
- baidu：百度语音识别 REST API（App ID + API Key + Secret Key）
- dashscope：阿里云百炼 DashScope 流式识别（paraformer-realtime-v2，只需 API Key）
"""
from typing import Dict, List, Optional, Tuple

# (key, 显示名, protocol, 默认 base_url, 默认 model)
STT_PROVIDERS: List[Tuple[str, str, str, str, str]] = [
    ("siliconflow", "硅基流动", "openai_audio",
     "https://api.siliconflow.cn/v1", "FunAudioLLM/SenseVoiceSmall"),
    ("openai", "OpenAI", "openai_audio",
     "https://api.openai.com/v1", "whisper-1"),
    ("zhipu", "智谱", "openai_audio",
     "https://open.bigmodel.cn/api/paas/v4", "glm-asr-2512"),
    ("groq", "Groq", "openai_audio",
     "https://api.groq.com/openai/v1", "whisper-large-v3"),
    ("aliyun", "阿里云百炼", "dashscope",
     "", "paraformer-realtime-v2"),
    ("baidu", "百度", "baidu", "", ""),
    ("custom", "自定义(OpenAI兼容)", "openai_audio", "", ""),
]

PROVIDER_KEYS = [p[0] for p in STT_PROVIDERS]
PROVIDER_LABELS = [p[1] for p in STT_PROVIDERS]

# 各供应商 API Key 申请页（设置页与首次配置向导的"获取密钥"按钮用；空串=无引导页）
STT_HELP_URLS = {
    "siliconflow": "https://cloud.siliconflow.cn/account/ak",
    "openai": "https://platform.openai.com/api-keys",
    "zhipu": "https://open.bigmodel.cn/usercenter/apikeys",
    "groq": "https://console.groq.com/keys",
    "aliyun": "https://bailian.console.aliyun.com/#/api-key",
    "aliyun_omni": "https://bailian.console.aliyun.com/#/api-key",
    "baidu": "https://console.bce.baidu.com/ai/#/ai/speech/overview/index",
    "custom": "",
}

# 一体化（音频直出多模态）供应商预设：key / 显示名 / 默认 Base URL / 默认模型 / 密钥申请页
# 一体化（音频直出多模态）供应商预设：key / 显示名 / 默认 Base URL / 默认模型 / 密钥申请页 / 音频格式
# audio_style：阿里=data-URI 前缀；豆包=裸 base64（火山 Chat API 要求，2026-07 官方文档实证）
OMNI_PROVIDERS = [
    ("aliyun_omni", "阿里 Omni", "https://dashscope.aliyuncs.com/compatible-mode/v1",
     "qwen-omni-turbo", "https://bailian.console.aliyun.com/#/api-key", "data_uri"),
    ("volc_doubao", "豆包（火山引擎）", "https://ark.cn-beijing.volces.com/api/v3",
     "doubao-seed-2-0-lite-260428",
     "https://console.volcengine.com/ark/region:ark+cn-beijing/apiKey", "plain"),
    ("custom", "自定义", "", "", "", "data_uri"),
]
OMNI_PROVIDER_KEYS = [p[0] for p in OMNI_PROVIDERS]
OMNI_PROVIDER_LABELS = [p[1] for p in OMNI_PROVIDERS]
OMNI_HELP_URLS = {p[0]: p[4] for p in OMNI_PROVIDERS}


def omni_provider_by_key(key: str):
    for p in OMNI_PROVIDERS:
        if p[0] == key:
            return p
    return OMNI_PROVIDERS[0]


def omni_key_by_label(label: str) -> str:
    for p in OMNI_PROVIDERS:
        if p[1] == label:
            return p[0]
    return "custom"


# 主界面/设置页共用的引擎下拉（本地 / 在线）
ENGINE_OPTIONS = [("whisper", "本地识别"), ("online", "在线识别")]

# 旧版扁平 recognizer 值 → 供应商 key（兼容旧配置）
_LEGACY_RECOGNIZER_MAP = {"siliconflow": "siliconflow", "openai_stt": "openai", "baidu": "baidu"}


def active_stt_key(config: dict) -> str:
    """当前启用的 STT 供应商 key。

    已下线的 aliyun_omni（已并入设置页的「一体化模式」独立区）统一迁移为 siliconflow，
    老配置不会错配到 dashscope 聊天接口。
    """
    key = config.get("stt_provider") or "siliconflow"
    return "siliconflow" if key == "aliyun_omni" else key


def provider_by_key(key: str):
    for p in STT_PROVIDERS:
        if p[0] == key:
            return p
    return STT_PROVIDERS[0]


def key_by_label(label: str) -> str:
    for p in STT_PROVIDERS:
        if p[1] == label:
            return p[0]
    return "custom"


def protocol_of(key: str) -> str:
    return provider_by_key(key)[2]


def migrate_recognizer_value(value: str) -> str:
    """旧版 recognizer 值（siliconflow/openai_stt/baidu）归一为 online；其余原样返回"""
    if value in _LEGACY_RECOGNIZER_MAP:
        return "online"
    return value


def legacy_provider_of(value: str) -> Optional[str]:
    """旧版 recognizer 值对应的供应商 key；非旧值返回 None"""
    return _LEGACY_RECOGNIZER_MAP.get(value)


def normalize_stt_providers(config: dict) -> Dict[str, Dict[str, str]]:
    """读取 stt_providers 配置；没有时从旧扁平字段（siliconflow_*/openai_stt_*/baidu_*）迁移

    返回深拷贝：设置界面会原地改写返回值，直接返回配置里的字典会让
    _apply_settings 的"配置是否变化"比较永远为假（同一对象），
    识别器因此不重建——新填的 API Key 不生效（别名事故）。
    """
    providers = config.get("stt_providers")
    if isinstance(providers, dict) and providers:
        return {k: dict(v) for k, v in providers.items()}
    recognizer = config.get("recognizer", "")
    migrated: Dict[str, Dict[str, str]] = {}
    sf = {
        "api_key": config.get("siliconflow_api_key", ""),
        "base_url": config.get("siliconflow_base_url", "") or "https://api.siliconflow.cn/v1",
        "model": config.get("siliconflow_model", "") or "FunAudioLLM/SenseVoiceSmall",
    }
    if sf["api_key"] or recognizer == "siliconflow":
        migrated["siliconflow"] = sf
    oai = {
        "api_key": config.get("openai_stt_api_key", ""),
        "base_url": config.get("openai_stt_base_url", "") or "https://api.openai.com/v1",
        "model": config.get("openai_stt_model", "") or "whisper-1",
    }
    if oai["api_key"] or recognizer == "openai_stt":
        migrated["openai"] = oai
    bd = {
        "app_id": config.get("baidu_app_id", ""),
        "api_key": config.get("baidu_api_key", ""),
        "secret_key": config.get("baidu_secret_key", ""),
    }
    if bd["api_key"] or bd["secret_key"] or recognizer == "baidu":
        migrated["baidu"] = bd
    return migrated
