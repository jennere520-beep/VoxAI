"""配置管理模块"""
import base64
import json
import os
from copy import deepcopy
from pathlib import Path
from typing import Any, Optional

import win32crypt

from utils.paths import ensure_dir

# 需要加密存储的敏感字段（API 密钥类）
SENSITIVE_KEYS = {
    "baidu_api_key", "baidu_secret_key",
    "siliconflow_api_key", "openai_stt_api_key",
    "refine_api_key", "omni_api_key",
}
_ENCRYPT_PREFIX = "dpapi:"


def _encrypt_value(value: str) -> str:
    """用 Windows DPAPI 按当前用户加密，换机器/换用户无法解密"""
    if not value or value.startswith(_ENCRYPT_PREFIX):
        return value
    blob = win32crypt.CryptProtectData(value.encode("utf-8"), None, None, None, None, 0)
    return _ENCRYPT_PREFIX + base64.b64encode(blob).decode("ascii")


def _decrypt_value(value: str) -> str:
    """解密；非加密内容原样返回（兼容旧的明文配置）"""
    if not value or not isinstance(value, str) or not value.startswith(_ENCRYPT_PREFIX):
        return value
    try:
        blob = base64.b64decode(value[len(_ENCRYPT_PREFIX):])
        return win32crypt.CryptUnprotectData(blob, None, None, None, 0)[1].decode("utf-8")
    except Exception:
        # 换机器/换用户后解不开，按空处理让用户重新填写
        return ""


class ConfigManager:
    """管理应用配置的读写"""

    DEFAULT_CONFIG = {
        "network_route_mode": "auto",
        "input_lang": "zh-CN",       # 识别语言，zh-CN/en-US/...，auto 表示自动检测
        "scene": "通用",
        "audio_device": "默认",
        "ignore_system_audio": False,  # reject stereo-mix/speaker loopback capture devices
        "recognizer": "online",     # online / whisper / baidu
        "whisper_model_size": "small",  # tiny / base / small / medium
        "device": "cpu",
        "whisper_beam_size": 1,     # 1 最快；复杂口音可调高到 3-5
        "vad_filter": True,          # VAD 静音过滤；轻声环境识别不到时可关闭
        "auto_input": True,          # 识别完成后自动输入到目标窗口
        "edit_before_input": False,  # 输入前先显示在编辑框让用户确认
        "copy_result_clipboard": False,  # 识别结果默认复制到剪贴板（粘贴后不再恢复）
        "input_compatibility_mode": "auto",  # auto / fast / compatible
        "wechat_reliable_input": True,  # paced direct WeChat input; never uses OLE/clipboard
        "hotkey": "ctrl+alt+r",
        "hotkey_translate": "ctrl+alt+t",  # 翻译模式录音
        "hotkey_refine": "ctrl+alt+p",     # 智能整理模式录音
        "hotkey_ask": "ctrl+alt+a",        # 语音自由指令录音
        "floating_window": False,    # 是否显示悬浮窗
        "popup_opacity": 0.85,       # 状态弹窗不透明度 0.3-1.0
        "pet_ear_style": "cat",      # 悬浮球耳朵样式 cat / bear / rabbit
        "theme_mode": "system",      # 界面主题 night / day / system（跟随系统）
        "hud_position": "top_center",  # HUD 位置：top_center/bottom_center/bottom_left/bottom_right/top_right/top_left
        "minimize_to_tray": True,
        "sound_feedback": True,      # 提示音反馈（开始/结束/成功/失败）
        "ui_lang": "zh_CN",          # 界面语言 zh_CN / en_US
        # 在线 API 降级配置
        "baidu_app_id": "",
        "baidu_api_key": "",
        "baidu_secret_key": "",
        # 硅基流动在线识别（SenseVoiceSmall）
        "siliconflow_api_key": "",
        "siliconflow_base_url": "https://api.siliconflow.cn/v1",
        "siliconflow_model": "FunAudioLLM/SenseVoiceSmall",
        # 通用 OpenAI 兼容在线识别（OpenAI 官方/Groq 等）
        "openai_stt_api_key": "",
        "openai_stt_base_url": "https://api.openai.com/v1",
        "openai_stt_model": "whisper-1",
        # 在线智能整理/翻译（OpenAI 兼容接口）
        "refine_enabled": True,
        "refine_base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "refine_api_key": "",
        "refine_model": "qwen-turbo",
        "translate_target": "en",
        # 自定义提示词，留空使用内置默认；翻译提示词中 {lang} 为目标语言占位符
        "prompt_policy_version": 2,  # transmitted prompt contract version
        "refine_prompt": "",
        "translate_prompt": "",
        "ask_prompt": "",
        # LLM 供应商预设（各家配置独立记忆）
        "llm_provider": "aliyun",
        "llm_providers": {},
        # 场景模式自定义提示词 {模式名: 提示词}
        "profession_prompts": {},
        # 自定义模式 [{name, prompt, visible}]（设置页"添加模式"创建，可 AI 生成提示词）
        "custom_professions": [],
        # 指令模式（F7）独立 AI 接口：启用后不再与整理/翻译共用供应商；各家配置独立记忆
        "ask_llm_enabled": True,
        "ask_provider": "siliconflow",
        "ask_providers": {},
        # 一体化模式（Omni 音频直出）：开启后所有模式只用一体化模型，停止调用其他识别/LLM
        "omni_enabled": False,
        "omni_provider": "aliyun_omni",
        "omni_providers": {},
        "omni_base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "omni_api_key": "",
        "omni_model": "qwen-omni-turbo",
        # 一体化包头提示词：留空用内置默认；场景语境与任务提示词自动嵌在后面，一次随语音发完
        "omni_preamble": "",
        # 一体化开启时 F7 指令路径：dedicated=独立接口（转写+独立LLM） / omni=一体化一次出结果
        "ask_route_with_omni": "dedicated",
        # 主界面展示的模式子集（空列表 = 全部显示）；模式改名映射 {内置名: 显示名}
        "professions_visible": [],
        "profession_names": {},
        # 在线语音识别供应商（各家配置独立记忆）
        "stt_provider": "siliconflow",
        "stt_providers": {},
    }

    def __init__(self, config_dir: Optional[Path] = None):
        if config_dir is None:
            # 项目根目录/可执行文件所在目录下的 config
            self.config_dir = ensure_dir("config")
        else:
            self.config_dir = Path(config_dir)
        self.config_dir.mkdir(parents=True, exist_ok=True)
        self.config_file = self.config_dir / "settings.json"
        self._data = self._load()

    def _load(self) -> dict:
        if self.config_file.exists():
            try:
                with open(self.config_file, 'r', encoding='utf-8') as f:
                    loaded = json.load(f)
                # 敏感字段透明解密
                for key in SENSITIVE_KEYS:
                    if key in loaded:
                        loaded[key] = _decrypt_value(loaded[key])
                # 供应商嵌套密钥解密（LLM / 在线识别 / 一体化 供应商同构）
                for dict_key in ("llm_providers", "stt_providers", "omni_providers"):
                    providers = loaded.get(dict_key)
                    if isinstance(providers, dict):
                        for entry in providers.values():
                            if isinstance(entry, dict):
                                for field in ("api_key", "secret_key"):
                                    if entry.get(field):
                                        entry[field] = _decrypt_value(entry[field])
                # 合并默认值，确保新增字段存在
                config = deepcopy(self.DEFAULT_CONFIG)
                config.update(loaded)
                return config
            except Exception as e:
                print(f"[ConfigManager] 加载配置失败: {e}，使用默认配置")
                return deepcopy(self.DEFAULT_CONFIG)
        return deepcopy(self.DEFAULT_CONFIG)

    def save(self) -> bool:
        try:
            # 敏感字段落盘前加密，内存中保持明文
            to_write = deepcopy(self._data)
            for key in SENSITIVE_KEYS:
                if to_write.get(key):
                    to_write[key] = _encrypt_value(to_write[key])
            # 供应商嵌套密钥加密（LLM / 在线识别 / 一体化 供应商同构）
            for dict_key in ("llm_providers", "stt_providers", "omni_providers"):
                providers = to_write.get(dict_key)
                if isinstance(providers, dict):
                    providers = {k: dict(v) for k, v in providers.items()}
                    for entry in providers.values():
                        if isinstance(entry, dict):
                            for field in ("api_key", "secret_key"):
                                if entry.get(field):
                                    entry[field] = _encrypt_value(entry[field])
                    to_write[dict_key] = providers
            temp_file = self.config_file.with_suffix(".json.tmp")
            with open(temp_file, 'w', encoding='utf-8') as f:
                json.dump(to_write, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temp_file, self.config_file)
            return True
        except Exception as e:
            print(f"[ConfigManager] 保存配置失败: {e}")
            return False

    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, default)

    def set(self, key: str, value: Any) -> None:
        # 值未变化时不写盘，避免高频调用频繁写 JSON
        if self._data.get(key) == value:
            return
        self._data[key] = value
        self.save()

    def update(self, updates: dict) -> None:
        if all(self._data.get(k) == v for k, v in updates.items()):
            return
        self._data.update(updates)
        self.save()

    def update_checked(self, updates: dict) -> bool:
        """Persist one confirmed patch or restore the prior in-memory values."""
        if all(self._data.get(key) == value for key, value in updates.items()):
            return True
        old = self._data.copy()
        self._data.update(updates)
        if self.save():
            return True
        self._data = old
        return False

    def get_all(self) -> dict:
        return deepcopy(self._data)


# Release defaults are generated from the maintainer-approved, effective UI
# configuration. The generated mapping intentionally excludes credentials,
# activation data, personal databases and transient runtime state.
from utils.release_defaults import RELEASE_DEFAULTS

ConfigManager.DEFAULT_CONFIG.update(deepcopy(RELEASE_DEFAULTS))
