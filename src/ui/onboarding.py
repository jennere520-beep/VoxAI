"""首次启动配置向导：60 秒配好在线识别 + AI 大脑

触发：config["onboarding_done"] 为假（全新安装）时由 app 弹出一次。
设计要点：
- 默认推荐"在线识别 + 硅基流动"，点"获取密钥"自动打开对方密钥管理页
- 硅基流动/阿里百炼/OpenAI 的 Key 与 LLM 平台通用，勾选后一次填写两处生效
- 跳过 = 使用 Whisper 本地免费模型（首次需下载模型文件）
"""
import tkinter as tk
import webbrowser
from typing import Callable, Optional

import customtkinter as ctk

from core.llm_presets import LLM_HELP_URLS, normalize_providers, provider_by_key as llm_by_key
from core.stt_presets import (PROVIDER_LABELS, STT_HELP_URLS,
                              key_by_label as stt_key_by_label,
                              normalize_stt_providers,
                              provider_by_key as stt_by_key)
from ui import theme

# 识别供应商 Key 与 LLM 平台通用的映射（勾选"同时用于 AI 大脑"时自动打通）
_SHARED_LLM_KEYS = {"siliconflow", "aliyun", "openai"}


class OnboardingWizard:
    """首次配置向导（非模态，完成或跳过都写 onboarding_done=True）"""

    def __init__(self, parent: ctk.CTk, config: dict,
                 on_save: Callable[[dict], None]):
        self._config = dict(config)
        self._on_save = on_save
        self._provider_key = "siliconflow"

        w = ctk.CTkToplevel(parent)
        self.window = w
        w.title("欢迎使用 VoxAI")
        w.attributes("-topmost", True)
        theme.make_tool_window(w)
        width, height = 500, 430
        sw, sh = w.winfo_screenwidth(), w.winfo_screenheight()
        w.geometry(f"{width}x{height}+{(sw - width) // 2}+{(sh - height) // 2}")

        ctk.CTkLabel(w, text="欢迎使用 VoxAI",
                     font=("Microsoft YaHei", 17, "bold")).pack(pady=(20, 2))
        ctk.CTkLabel(w, text="花 60 秒完成配置，马上开说",
                     font=("Microsoft YaHei", 11)).pack()

        # 识别方式
        self._mode_var = ctk.StringVar(value="online")
        mode_row = ctk.CTkFrame(w, fg_color="transparent")
        mode_row.pack(fill=tk.X, padx=30, pady=(14, 2))
        ctk.CTkRadioButton(mode_row, text="在线识别（推荐：快、准、无需下载）",
                           variable=self._mode_var, value="online",
                           command=self._sync_mode).pack(anchor="w")
        ctk.CTkRadioButton(mode_row, text="本地识别（无需 API Key）",
                           variable=self._mode_var, value="whisper",
                           command=self._sync_mode).pack(anchor="w", pady=(4, 0))

        # 在线配置区
        self._online_frame = ctk.CTkFrame(w, fg_color="transparent")
        self._online_frame.pack(fill=tk.X, padx=30, pady=(10, 0))

        prov_row = ctk.CTkFrame(self._online_frame, fg_color="transparent")
        prov_row.pack(fill=tk.X, pady=4)
        ctk.CTkLabel(prov_row, text="供应商:", width=70, anchor="w").pack(side=tk.LEFT)
        self._provider_combo = ctk.CTkComboBox(
            prov_row, values=PROVIDER_LABELS, width=170,
            command=self._on_provider_change, state="readonly")
        self._provider_combo.pack(side=tk.LEFT, padx=(0, 6))
        self._provider_combo.set("硅基流动")
        ctk.CTkButton(prov_row, text="获取密钥 ↗", width=86, height=24,
                      command=self._open_help).pack(side=tk.LEFT)

        key_row = ctk.CTkFrame(self._online_frame, fg_color="transparent")
        key_row.pack(fill=tk.X, pady=4)
        ctk.CTkLabel(key_row, text="API Key:", width=70, anchor="w").pack(side=tk.LEFT)
        self._key_entry = ctk.CTkEntry(key_row, width=330,
                                       placeholder_text="粘贴你的 API Key（sk- 开头）")
        self._key_entry.pack(side=tk.LEFT)

        self._llm_link_var = ctk.BooleanVar(value=True)
        self._llm_check = ctk.CTkCheckBox(
            self._online_frame,
            text="同时用于 AI 整理/翻译/指令（硅基流动/阿里/OpenAI 一个 Key 全搞定）",
            variable=self._llm_link_var)
        self._llm_check.pack(anchor="w", pady=(4, 0))

        self._hint = ctk.CTkLabel(w, text="", font=("Microsoft YaHei", 10))
        self._hint.pack(pady=(6, 0))

        btn_row = ctk.CTkFrame(w, fg_color="transparent")
        btn_row.pack(pady=(10, 16))
        ctk.CTkButton(btn_row, text="开始使用", width=150, height=34,
                      font=("Microsoft YaHei", 12, "bold"),
                      command=self._finish).pack(side=tk.LEFT, padx=8)
        ctk.CTkButton(btn_row, text="跳过，用本地免费模型", width=170, height=34,
                      fg_color="#555555", hover_color="#444444",
                      command=self._skip).pack(side=tk.LEFT, padx=8)

        w.protocol("WM_DELETE_WINDOW", self._skip)

    # ─── 交互 ─────────────────────────────────────

    def _sync_mode(self) -> None:
        if self._mode_var.get() == "online":
            self._online_frame.pack(fill=tk.X, padx=30, pady=(10, 0))
        else:
            self._online_frame.pack_forget()

    def _on_provider_change(self, label: str) -> None:
        self._provider_key = stt_key_by_label(label)

    def _open_help(self) -> None:
        url = STT_HELP_URLS.get(self._provider_key, "")
        if url:
            webbrowser.open(url)
        else:
            self._hint.configure(text="该供应商请自行查阅其控制台获取密钥",
                                 text_color="#8A90B8")

    def _save_and_close(self, new_config: dict) -> None:
        new_config["onboarding_done"] = True
        try:
            self._on_save(new_config)
        except Exception:
            pass
        self.window.destroy()

    def _finish(self) -> None:
        if self._mode_var.get() == "whisper":
            self._skip()
            return
        key = self._key_entry.get().strip()
        if not key:
            self._hint.configure(
                text="请填入 API Key（点上方「获取密钥 ↗」免费申请，1 分钟搞定）",
                text_color="#E06C75")
            return
        provider = self._provider_key
        new_config = dict(self._config)
        new_config["recognizer"] = "online"
        new_config["stt_provider"] = provider

        stt_providers = normalize_stt_providers(self._config)
        _k, _label, _proto, def_url, def_model = stt_by_key(provider)
        entry = dict(stt_providers.get(provider) or {})
        entry.update({
            "api_key": key,
            "base_url": entry.get("base_url") or def_url,
            "model": entry.get("model") or def_model,
        })
        stt_providers[provider] = entry
        new_config["stt_providers"] = stt_providers

        # 同平台 LLM 一键打通（一个 Key 识别 + AI 大脑两处生效）
        if self._llm_link_var.get() and provider in _SHARED_LLM_KEYS:
            llm_providers = normalize_providers(self._config)
            _lk, _ll, lurl, lmodel = llm_by_key(provider)
            lentry = dict(llm_providers.get(provider) or {})
            lentry.update({
                "api_key": key,
                "base_url": lentry.get("base_url") or lurl,
                "model": lentry.get("model") or lmodel,
            })
            llm_providers[provider] = lentry
            new_config["llm_provider"] = provider
            new_config["llm_providers"] = llm_providers
            new_config["refine_base_url"] = lentry["base_url"]
            new_config["refine_api_key"] = lentry["api_key"]
            new_config["refine_model"] = lentry["model"]
            new_config["refine_enabled"] = True

        self._save_and_close(new_config)

    def _skip(self) -> None:
        new_config = dict(self._config)
        new_config["recognizer"] = "whisper"
        self._save_and_close(new_config)
