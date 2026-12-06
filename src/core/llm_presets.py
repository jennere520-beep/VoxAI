"""LLM 供应商预设：国内主流 + 国际 + 自定义

每项: (key, 显示名, 默认 Base URL, 推荐模型)
小米目前无公开主流 API 平台，预留入口，用户拿到接口后填地址即可。
"""
from typing import Dict, List, Tuple

# (key, 显示名, 默认 base_url, 推荐模型)
LLM_PROVIDERS: List[Tuple[str, str, str, str]] = [
    ("moonshot", "KIMI（Moonshot）", "https://api.moonshot.cn/v1", "moonshot-v1-8k"),
    ("deepseek", "DeepSeek", "https://api.deepseek.com/v1", "deepseek-chat"),
    ("siliconflow", "硅基流动", "https://api.siliconflow.cn/v1", "deepseek-ai/DeepSeek-V3.2"),
    ("aliyun", "阿里百炼", "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-turbo"),
    ("zhipu", "智谱", "https://open.bigmodel.cn/api/paas/v4", "glm-4-flash"),
    ("volc_doubao", "豆包（火山引擎）", "https://ark.cn-beijing.volces.com/api/v3",
     "doubao-1-5-pro-32k-250115"),
    ("xiaomi", "小米（预留）", "", ""),
    ("openai", "OpenAI", "https://api.openai.com/v1", "gpt-4o-mini"),
    ("custom", "自定义", "", ""),
]

PROVIDER_KEYS = [p[0] for p in LLM_PROVIDERS]
PROVIDER_LABELS = [p[1] for p in LLM_PROVIDERS]

# 各供应商 API Key 申请页（设置页与首次配置向导的"获取密钥"按钮用；空串=无引导页）
LLM_HELP_URLS = {
    "moonshot": "https://platform.moonshot.cn/console/api-keys",
    "deepseek": "https://platform.deepseek.com/api_keys",
    "siliconflow": "https://cloud.siliconflow.cn/account/ak",
    "aliyun": "https://bailian.console.aliyun.com/#/api-key",
    "zhipu": "https://open.bigmodel.cn/usercenter/apikeys",
    "xiaomi": "",
    "openai": "https://platform.openai.com/api-keys",
    "custom": "",
}


def provider_by_key(key: str):
    for p in LLM_PROVIDERS:
        if p[0] == key:
            return p
    return LLM_PROVIDERS[0]


def key_by_label(label: str) -> str:
    for p in LLM_PROVIDERS:
        if p[1] == label:
            return p[0]
    return "custom"


def detect_provider(base_url: str) -> str:
    """按 base_url 反推供应商 key（用于旧配置迁移）"""
    u = (base_url or "").lower()
    if "moonshot" in u:
        return "moonshot"
    if "deepseek" in u:
        return "deepseek"
    if "siliconflow" in u:
        return "siliconflow"
    if "dashscope" in u or "aliyun" in u:
        return "aliyun"
    if "bigmodel" in u or "zhipu" in u:
        return "zhipu"
    if "openai" in u:
        return "openai"
    return "custom"


def normalize_providers(config: dict) -> Dict[str, Dict[str, str]]:
    """读取 llm_providers 配置；没有时从旧 refine_* 字段迁移

    返回深拷贝：设置界面会原地改写返回值，直接返回配置里的字典会把
    未保存的编辑（甚至点"取消"的操作）泄漏进运行时配置（别名事故）。
    """
    providers = config.get("llm_providers")
    if isinstance(providers, dict) and providers:
        return {k: dict(v) for k, v in providers.items()}
    # 迁移：把当前 refine_* 作为 moonshot 的条目
    legacy = {
        "api_key": config.get("refine_api_key", ""),
        "base_url": config.get("refine_base_url", "https://api.moonshot.cn/v1"),
        "model": config.get("refine_model", "moonshot-v1-8k"),
    }
    key = detect_provider(legacy["base_url"])
    return {key: legacy}
