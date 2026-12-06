"""设置弹窗"""
import threading
import sys
import tkinter as tk
from tkinter import filedialog, messagebox
from typing import Callable, List, Optional

import customtkinter as ctk

from core.llm_presets import (LLM_HELP_URLS, PROVIDER_KEYS, PROVIDER_LABELS,
                              key_by_label, normalize_providers,
                              provider_by_key)
from core.steward_defaults import CONFIG_KEY as STEWARD_MEDIA_CONFIG_KEY
from core.steward_voice_session import WAKE_SETTING
from core.local_model_manager import (delete_local_model, download_local_model,
                                      model_status, set_model_operation)
from core.local_asr_preview import (MODELS as PREVIEW_ASR_MODELS, model_files as preview_model_files,
                                    model_key as preview_model_key, preview_root as asr_preview_root)
from core.local_text import (
    ENGINE_LABELS as TEXT_ENGINE_LABELS, COMMAND_ENGINE_LABELS,
    asset_root as local_text_root, asset_is_ready)
from core.config_portability import (PortableConfigError, export_portable_config,
                                     prepare_configuration_import)
from core.prompt_upgrade import (PromptUpgrade, PromptUpgradeError,
                                 apply_prompt_updates,
                                 export_prompt_package)
from core.realtime_tools import RealtimeToolService
from core.simple_mode import (SIMPLE_PROVIDER_KEYS, SIMPLE_PROVIDER_LABELS,
                              build_effective_api_config, simple_provider_by_key,
                              simple_provider_key_by_label, simple_route_text)
from core.recognizer import test_stt_connection
from core.network_transport import ROUTE_LABELS, normalize_route_mode
from core.startup_integration import (
    CLOSE_ACTION_LABELS, StartupRegistration, normalize_close_action)
from core.provider_credentials import (canonical_provider_key,
                                       is_shareable_provider,
                                       normalize_shared_credentials,
                                       propagate_shared_credentials,
                                       remember_shared_credentials,
                                       resolve_provider_entry)
from core.professions import (CUSTOM_MODE_PROMPT_TEMPLATE,
                              DEFAULT_PROMPTS as PROF_DEFAULT_PROMPTS,
                              DEFAULT_VISIBLE, MAX_MODES,
                              MODE_TYPICAL_CONTENT, PROFESSIONS,
                              RECOMMENDED_PROMPTS, build_prompt_request,
                              display_name, get_prompt as get_profession_prompt,
                              normalize_custom_professions)
from core.stt_presets import (ENGINE_OPTIONS, OMNI_HELP_URLS, OMNI_PROVIDER_KEYS,
                              OMNI_PROVIDER_LABELS,
                              PROVIDER_KEYS as STT_PROVIDER_KEYS,
                              PROVIDER_LABELS as STT_PROVIDER_LABELS,
                              STT_HELP_URLS, active_stt_key,
                              key_by_label as stt_key_by_label,
                              migrate_recognizer_value, normalize_stt_providers,
                              omni_key_by_label, omni_provider_by_key,
                              provider_by_key as stt_provider_by_key)
from core.text_refiner import LANG_NAMES, TextRefiner
from ui import theme
from ui.floating_window import FloatingWindow
from ui.pet_assistant_settings import PetAssistantSettingsPanel
from utils.monitors import center_child
from ui.hotkey_entry import HotkeyEntry
from ui.main_window import MainWindow
from utils.i18n import t
from utils.version import APP_BUILD, APP_DISPLAY_VERSION


REALTIME_HELP_URLS = {
    "qweather_host": "https://console.qweather.com/#/setting",
    "qweather_key": "https://console.qweather.com/#/project",
    "open_meteo": "https://open-meteo.com/en/docs",
    "zhipu_search": "https://open.bigmodel.cn/usercenter/proj-mgmt/apikeys",
}


class _TransientToolCache:
    """联网连通性测试专用的内存缓存，不读写用户的长期记忆库。"""

    def __init__(self):
        self._items = {}

    def cache_get(self, key):
        return self._items.get(key)

    def cache_put(self, key, result, _ttl_seconds):
        self._items[key] = result


class SettingsDialog:
    """应用设置弹窗"""

    RECOGNIZERS = ENGINE_OPTIONS
    WHISPER_MODELS = ["tiny", "base", "small", "medium", "large-v3-turbo"]

    def __init__(self, parent: ctk.CTk, config: dict,
                 devices: List[str],
                 on_save: Callable[[dict], None],
                 on_close: Optional[Callable[[], None]] = None,
                 probe_hotkey: Optional[Callable[[str], bool]] = None,
                 on_local_model_ready: Optional[Callable[[str], None]] = None,
                 ui_dispatch: Optional[Callable[[Callable], None]] = None,
                 initial_tab: str = "",
                 binding_path=None,
                 on_refresh_apps: Optional[Callable[[], None]] = None,
                 on_capture_location: Optional[Callable] = None,
                 on_preview_timer_voice: Optional[Callable[[str], bool]] = None,
                 on_open_memo_manager: Optional[Callable[[], None]] = None):
        self.config = dict(config)
        self._shared_credentials = normalize_shared_credentials(self.config)
        self._credential_syncing = False
        self.devices = devices
        self.on_save = on_save
        self.on_close = on_close
        self.probe_hotkey = probe_hotkey
        self._ui_dispatch = ui_dispatch
        self._initial_tab = initial_tab
        self._binding_path = binding_path
        self._on_refresh_apps = on_refresh_apps
        self._on_capture_location = on_capture_location
        self._on_preview_timer_voice = on_preview_timer_voice
        self._on_open_memo_manager = on_open_memo_manager

        self.window = ctk.CTkToplevel(parent)
        self.window.title(f"{t('settings.title')} · {APP_DISPLAY_VERSION}")
        self.on_local_model_ready = on_local_model_ready
        center_child(self.window, parent, 760, 680)
        theme.set_window_icon(self.window)
        # Paint the shell before constructing seven heavy tabs. Section yields keep
        # the main Tk loop (pet/HUD included) responsive during the first build.
        self.window.update()

        self._build_ui()
        if self._initial_tab:
            self.select_tab(self._initial_tab)
        self._yield_build()

        theme.restyle(self.window)
        # theme.restyle 会把树内所有按钮重置为默认样式，分段控件需重新着色
        self._restyle_mode_switch()
        theme.apply_titlebar_mode(self.window)

    def _post_ui(self, callback: Callable) -> None:
        """后台任务统一通过应用 UI 队列返回 Tk 主线程。"""
        if self._ui_dispatch:
            self._ui_dispatch(callback)
        else:
            self.window.after(0, callback)

    def select_tab(self, name: str) -> bool:
        if name not in getattr(self, "_tab_names", ()):
            return False
        self.tabs.set(name)
        return True


    def _yield_build(self) -> None:
        """Let paint and animation events run between large settings sections."""
        try:
            self.window.update()
        except tk.TclError:
            pass

    def _build_ui(self) -> None:        # 容器
        # 分类选项卡：通用 / 宠物助手 / 语音识别 / 其余原有页面
        access_mode_frame = ctk.CTkFrame(self.window)
        access_mode_frame.pack(fill=tk.X, padx=6, pady=(6, 0))
        ctk.CTkLabel(
            access_mode_frame, text="模型接入方式",
            font=("Microsoft YaHei", 12, "bold")
        ).pack(side=tk.LEFT, padx=(10, 12), pady=8)
        self._configuration_mode_labels = {
            "简洁模式": "simple", "高级模式": "advanced"}
        configured_mode = self.config.get("configuration_mode", "advanced")
        if configured_mode not in {"simple", "advanced"}:
            configured_mode = "advanced"
        self.configuration_mode_var = ctk.StringVar(value=configured_mode)
        # 简洁/高级模式切换：自制分段控件（CTkSegmentedButton 无法按段配色，观感差）
        self._mode_switch_buttons = {}
        switch = ctk.CTkFrame(
            access_mode_frame, fg_color=theme.current("BG_CARD_LIGHT"),
            corner_radius=18, border_width=1,
            border_color=theme.current("BORDER"))
        switch.pack(side=tk.LEFT, pady=6)
        for label in self._configuration_mode_labels:
            btn = ctk.CTkButton(
                switch, text=label, width=104, height=30, corner_radius=15,
                font=("Microsoft YaHei", 12, "bold"),
                command=lambda l=label: self._on_configuration_mode_change(l))
            btn.pack(side=tk.LEFT, padx=3, pady=3)
            self._mode_switch_buttons[label] = btn
        self._restyle_mode_switch()
        ctk.CTkLabel(
            access_mode_frame,
            text="简洁：只填一个 Key；高级：分别设置供应商与模型",
            font=("Microsoft YaHei", 9),
            text_color=theme.current("TEXT_MUTED")
        ).pack(side=tk.LEFT, padx=10)

        tabs = ctk.CTkTabview(self.window)
        tabs.pack(fill=tk.BOTH, expand=True, padx=6, pady=6)
        self.tabs = tabs
        self._tab_names = (
            "通用", "宠物助手", "语音识别", "一体化", "模式管理", "AI 接口", "AI 记忆与联网")
        if sys.platform == "win32":
            self._tab_names = (*self._tab_names, "智能管家")
        _tab_map = {}
        for name in self._tab_names:
            tab = tabs.add(name)
            scroll = ctk.CTkScrollableFrame(tab)
            scroll.pack(fill=tk.BOTH, expand=True)
            _tab_map[name] = scroll
        general_container = _tab_map["通用"]
        pet_container = _tab_map["宠物助手"]
        recog_container = _tab_map["语音识别"]
        omni_container = _tab_map["一体化"]
        mode_container = _tab_map["模式管理"]
        llm_container = _tab_map["AI 接口"]
        memory_container = _tab_map["AI 记忆与联网"]
        self.steward_defaults_panel = None
        if "智能管家" in _tab_map:
            from ui.steward_defaults_panel import StewardDefaultsPanel
            self.steward_defaults_panel = StewardDefaultsPanel(
                _tab_map["智能管家"], self.config.get(STEWARD_MEDIA_CONFIG_KEY),
                wake_enabled=self.config.get(WAKE_SETTING, False), online_settings=self.config)
        # ─── 通用设置 ─────────────────────────────────
        general_frame = ctk.CTkFrame(general_container)
        general_frame.pack(fill=tk.X, pady=5)

        ctk.CTkLabel(general_frame, text=t("settings.general"), font=("Microsoft YaHei", 12, "bold")).pack(anchor="w", padx=10, pady=(8, 0))
        self._build_startup_controls(general_frame)
        network_row = ctk.CTkFrame(general_frame, fg_color="transparent")
        network_row.pack(fill=tk.X, padx=10, pady=5)
        ctk.CTkLabel(network_row, text="在线API线路:").pack(side=tk.LEFT)
        self.network_route_combo = ctk.CTkComboBox(
            network_row, values=list(ROUTE_LABELS.values()), width=235,
            state="readonly")
        self.network_route_combo.pack(side=tk.LEFT, padx=6)
        self.network_route_combo.set(ROUTE_LABELS[normalize_route_mode(
            self.config.get("network_route_mode", "auto"))])
        ctk.CTkLabel(
            general_frame, anchor="w", font=("Microsoft YaHei", 10),
            text="自动：国内已知API直连，海外/自定义跟随系统；Clash TUN仍遵循其分流规则。"
        ).pack(anchor="w", padx=10, pady=(0, 4))

        # 全局热键（每行：标签 + 捕获输入框 + 占用检测，标签定宽对齐）
        self._hotkey_probe_labels = {}
        for label_key, attr, config_key, default in (
                ("settings.record_hotkey", "hotkey_var", "hotkey", "ctrl+alt+r"),
                ("settings.translate_hotkey", "hotkey_translate_var", "hotkey_translate", "ctrl+alt+t"),
                ("settings.refine_hotkey", "hotkey_refine_var", "hotkey_refine", "ctrl+alt+p"),
                ("settings.ask_hotkey", "hotkey_ask_var", "hotkey_ask", "ctrl+alt+a")):
            row = ctk.CTkFrame(general_frame, fg_color="transparent")
            row.pack(fill=tk.X, padx=10, pady=2)
            ctk.CTkLabel(row, text=t(label_key), width=90, anchor="w").pack(side=tk.LEFT)
            var = ctk.StringVar(value=self.config.get(config_key, default))
            setattr(self, attr, var)
            HotkeyEntry(row, textvariable=var, width=150).pack(side=tk.LEFT, padx=5)
            ctk.CTkButton(row, text=t("btn.hotkey_probe"), width=50, height=22,
                          command=lambda v=var: self._probe_hotkey(v)).pack(side=tk.LEFT)
            lbl = ctk.CTkLabel(row, text="", font=("Microsoft YaHei", 10))
            lbl.pack(side=tk.LEFT, padx=5)
            self._hotkey_probe_labels[attr] = (var, lbl)

        # 界面语言（重启生效）
        lang_frame = ctk.CTkFrame(general_frame, fg_color="transparent")
        lang_frame.pack(fill=tk.X, padx=10, pady=5)
        ctk.CTkLabel(lang_frame, text=t("settings.lang")).pack(side=tk.LEFT)
        self.ui_lang_var = ctk.StringVar(value=self.config.get("ui_lang", "zh_CN"))
        self.ui_lang_combo = ctk.CTkComboBox(
            lang_frame, values=["中文", "English"], width=110,
            command=lambda c: self.ui_lang_var.set("zh_CN" if c == "中文" else "en_US"),
        )
        self.ui_lang_combo.pack(side=tk.LEFT, padx=5)
        self.ui_lang_combo.set("English" if self.ui_lang_var.get() == "en_US" else "中文")

        # 主题模式（夜晚/白天/跟随系统）
        theme_frame = ctk.CTkFrame(general_frame, fg_color="transparent")
        theme_frame.pack(fill=tk.X, padx=10, pady=5)
        ctk.CTkLabel(theme_frame, text="主题模式:").pack(side=tk.LEFT)
        self.theme_mode_var = ctk.StringVar(value=self.config.get("theme_mode", "system"))
        _theme_labels = {"夜晚": "night", "白天": "day", "跟随系统": "system"}
        self._theme_label_to_key = _theme_labels
        self.theme_mode_combo = ctk.CTkComboBox(
            theme_frame, values=list(_theme_labels.keys()), width=110,
            command=lambda c: self.theme_mode_var.set(_theme_labels[c]),
        )
        self.theme_mode_combo.pack(side=tk.LEFT, padx=5)
        _key_to_label = {v: k for k, v in _theme_labels.items()}
        self.theme_mode_combo.set(_key_to_label.get(self.theme_mode_var.get(), "夜晚"))

        # HUD 显示位置
        hud_pos_frame = ctk.CTkFrame(general_frame, fg_color="transparent")
        hud_pos_frame.pack(fill=tk.X, padx=10, pady=5)
        ctk.CTkLabel(hud_pos_frame, text="抬头显示位置:").pack(side=tk.LEFT)
        from ui.hud import HUD
        self._hud_label_to_key = {v: k for k, v in HUD.POSITIONS.items()}
        self.hud_position_var = ctk.StringVar(value=self.config.get("hud_position", "top_center"))
        self.hud_position_combo = ctk.CTkComboBox(
            hud_pos_frame, values=list(HUD.POSITIONS.values()), width=110,
            command=lambda c: self.hud_position_var.set(self._hud_label_to_key[c]),
        )
        self.hud_position_combo.pack(side=tk.LEFT, padx=5)
        self.hud_position_combo.set(HUD.POSITIONS.get(self.hud_position_var.get(), "顶部居中"))

        # HUD 排版参数：按 HUD 当前所在屏幕的工作区比例计算。
        # 用户可直接调整；10% 高度只是上限，不是默认高度。
        hud_tuning_frame = ctk.CTkFrame(general_frame, fg_color="transparent")
        hud_tuning_frame.pack(fill=tk.X, padx=10, pady=5)
        self.hud_font_size_var = ctk.StringVar(
            value=str(self.config.get("hud_font_size", 14)))
        self.hud_base_height_var = ctk.StringVar(
            value=str(round(float(
                self.config.get("hud_base_height_ratio", 0.075)) * 100, 1)))
        self.hud_max_width_var = ctk.StringVar(
            value=str(round(float(
                self.config.get("hud_max_width_ratio", 0.80)) * 100, 1)))
        self.hud_max_height_var = ctk.StringVar(
            value=str(round(float(
                self.config.get("hud_max_height_ratio", 0.10)) * 100, 1)))

        ctk.CTkLabel(hud_tuning_frame, text="提示字号").pack(side=tk.LEFT)
        self.hud_font_size_combo = ctk.CTkComboBox(
            hud_tuning_frame, width=62,
            values=[str(value) for value in range(11, 46)],
            variable=self.hud_font_size_var,
            command=lambda value: self.hud_font_size_var.set(value))
        self.hud_font_size_combo.pack(side=tk.LEFT, padx=(4, 10))
        ctk.CTkLabel(hud_tuning_frame, text="基础高度").pack(side=tk.LEFT)
        ctk.CTkEntry(
            hud_tuning_frame, width=48,
            textvariable=self.hud_base_height_var).pack(side=tk.LEFT, padx=(4, 1))
        ctk.CTkLabel(hud_tuning_frame, text="%").pack(side=tk.LEFT, padx=(0, 10))
        ctk.CTkLabel(hud_tuning_frame, text="最大宽度").pack(side=tk.LEFT)
        ctk.CTkEntry(
            hud_tuning_frame, width=48,
            textvariable=self.hud_max_width_var).pack(side=tk.LEFT, padx=(4, 1))
        ctk.CTkLabel(hud_tuning_frame, text="%").pack(side=tk.LEFT, padx=(0, 10))
        ctk.CTkLabel(hud_tuning_frame, text="最大高度").pack(side=tk.LEFT)
        ctk.CTkEntry(
            hud_tuning_frame, width=48,
            textvariable=self.hud_max_height_var).pack(side=tk.LEFT, padx=(4, 1))
        ctk.CTkLabel(hud_tuning_frame, text="%").pack(side=tk.LEFT)

        # 悬浮球弹窗不透明度
        opacity_frame = ctk.CTkFrame(general_frame, fg_color="transparent")
        opacity_frame.pack(fill=tk.X, padx=10, pady=5)
        ctk.CTkLabel(opacity_frame, text="弹窗不透明度:").pack(side=tk.LEFT)
        self.popup_opacity_var = ctk.DoubleVar(value=self.config.get("popup_opacity", 0.85))
        self.popup_opacity_slider = ctk.CTkSlider(
            opacity_frame, from_=0.3, to=1.0, variable=self.popup_opacity_var, width=170,
        )
        self.popup_opacity_slider.pack(side=tk.LEFT, padx=5)
        self.popup_opacity_label = ctk.CTkLabel(
            opacity_frame, text=f"{int(self.popup_opacity_var.get() * 100)}%")
        self.popup_opacity_label.pack(side=tk.LEFT, padx=5)
        self.popup_opacity_slider.configure(
            command=lambda v: self.popup_opacity_label.configure(text=f"{int(v * 100)}%"))

        # 提示音反馈（录音开始/结束/成功/失败；可关）
        self.sound_feedback_var = ctk.BooleanVar(value=self.config.get("sound_feedback", True))
        ctk.CTkCheckBox(general_frame, text=t("check.sound_feedback"),
                        variable=self.sound_feedback_var).pack(anchor="w", padx=10, pady=5)

        self._yield_build()

        # 同音纠错：记忆规则按拼音命中同音错字（如 需/虚/须 → 醑），关掉只按字面替换
        self.homophone_enabled_var = ctk.BooleanVar(
            value=self.config.get("correction_homophone_enabled", True))
        ctk.CTkCheckBox(
            general_frame, text="同音纠错（记忆规则按拼音命中同音错字，如 需/虚/须 → 醑）",
            variable=self.homophone_enabled_var).pack(anchor="w", padx=10, pady=5)

        # 宠物外观与助手功能集中在独立页，不再分散在通用/独立弹窗。
        pet_visual_frame = ctk.CTkFrame(pet_container)
        pet_visual_frame.pack(fill=tk.X, pady=5)
        ctk.CTkLabel(pet_visual_frame, text="宠物外观",
                     font=("Microsoft YaHei", 15, "bold")).pack(anchor="w", padx=10, pady=(9, 3))
        pet_frame = ctk.CTkFrame(pet_visual_frame, fg_color="transparent")
        pet_frame.pack(fill=tk.X, padx=10, pady=5)
        ctk.CTkLabel(pet_frame, text=t("settings.pet_model")).pack(side=tk.LEFT)
        self._pet_model_label_to_key = {
            label: key for key, label in FloatingWindow.PET_MODEL_OPTIONS}
        self.pet_model_var = ctk.StringVar(value=self.config.get("pet_model", "robot"))
        self.pet_model_combo = ctk.CTkComboBox(
            pet_frame, values=list(self._pet_model_label_to_key.keys()), width=118,
            command=self._on_pet_model_change,
        )
        self.pet_model_combo.pack(side=tk.LEFT, padx=5)
        _model_key_to_label = {v: k for k, v in self._pet_model_label_to_key.items()}
        self.pet_model_combo.set(
            _model_key_to_label.get(self.pet_model_var.get(), "机器人(自绘)"))

        self._ear_label_to_key = {t("ear.cat"): "cat", t("ear.bear"): "bear", t("ear.rabbit"): "rabbit"}
        self.ear_style_var = ctk.StringVar(value=self.config.get("pet_ear_style", "cat"))
        self._ear_widgets = []
        self._ear_widgets.append(ctk.CTkLabel(pet_frame, text=t("settings.ear_style")))
        self.ear_combo = ctk.CTkComboBox(
            pet_frame, values=list(self._ear_label_to_key.keys()), width=80,
            command=lambda c: self.ear_style_var.set(self._ear_label_to_key[c]),
        )
        self._ear_widgets.append(self.ear_combo)
        _ear_key_to_label = {v: k for k, v in self._ear_label_to_key.items()}
        self.ear_combo.set(_ear_key_to_label.get(self.ear_style_var.get(), t("ear.cat")))
        self._sync_ear_widgets()

        size_frame = ctk.CTkFrame(pet_visual_frame, fg_color="transparent")
        size_frame.pack(fill=tk.X, padx=10, pady=5)
        ctk.CTkLabel(size_frame, text="宠物大小").pack(side=tk.LEFT)
        self.pet_size_var = ctk.DoubleVar(value=max(
            FloatingWindow.MIN_SIZE, min(FloatingWindow.MAX_SIZE,
                                         int(self.config.get("pet_size", 96)))))
        pet_size_slider = ctk.CTkSlider(
            size_frame, from_=FloatingWindow.MIN_SIZE, to=FloatingWindow.MAX_SIZE,
            number_of_steps=(FloatingWindow.MAX_SIZE - FloatingWindow.MIN_SIZE) // 8,
            variable=self.pet_size_var, width=190)
        pet_size_slider.pack(side=tk.LEFT, padx=8)
        pet_size_label = ctk.CTkLabel(
            size_frame, text=f"{int(self.pet_size_var.get())} px", width=62)
        pet_size_label.pack(side=tk.LEFT)
        pet_size_slider.configure(
            command=lambda value: pet_size_label.configure(text=f"{int(float(value))} px"))

        self.pet_assistant_panel = PetAssistantSettingsPanel(
            pet_container, self.config, binding_path=self._binding_path,
            on_refresh_apps=self._on_refresh_apps,
            on_capture_location=self._on_capture_location,
            on_preview_timer_voice=self._on_preview_timer_voice,
            on_open_memo_manager=self._on_open_memo_manager)

        self._yield_build()

        # ─── 识别设置 ─────────────────────────────────
        recog_frame = ctk.CTkFrame(recog_container)
        recog_frame.pack(fill=tk.X, pady=5)

        ctk.CTkLabel(recog_frame, text=t("settings.recognition"), font=("Microsoft YaHei", 12, "bold")).pack(anchor="w", padx=10, pady=(8, 0))

        # 引擎（Whisper 本地 / 在线识别）
        engine_frame = ctk.CTkFrame(recog_frame, fg_color="transparent")
        self._engine_frame = engine_frame
        engine_frame.pack(fill=tk.X, padx=10, pady=5)
        ctk.CTkLabel(engine_frame, text=t("label.engine")).pack(side=tk.LEFT)
        self.engine_var = ctk.StringVar(value=migrate_recognizer_value(self.config.get("recognizer", "whisper")))
        engine_combo = ctk.CTkComboBox(engine_frame, values=[r[1] for r in self.RECOGNIZERS], width=150,
                                       command=self._on_engine_change)
        engine_combo.pack(side=tk.LEFT, padx=5)
        # 反向查找显示文本
        for key, label in self.RECOGNIZERS:
            if key == self.engine_var.get():
                engine_combo.set(label)
                break
        self.engine_combo = engine_combo

        self._simple_recognition_frame = ctk.CTkFrame(
            recog_frame, fg_color="transparent")
        ctk.CTkLabel(
            self._simple_recognition_frame,
            text="简洁模式已自动选择在线语音识别；本地模型管理仍可单独使用。",
            wraplength=560, justify="left",
            text_color=theme.current("TEXT_MUTED")
        ).pack(anchor="w")

        # 本地模型管理始终可见；在线识别时也允许下载、修复和删除缓存。
        self._model_frame = ctk.CTkFrame(recog_frame, fg_color="transparent")
        self._model_frame.pack(fill=tk.X, padx=10, pady=5)
        ctk.CTkLabel(self._model_frame, text="本地模型:").pack(side=tk.LEFT)
        self._preview_asr_root = asr_preview_root()
        saved_model = self.config.get("whisper_model_size", "small")
        if self._preview_asr_root is not None:
            choices = [label for label, _ in PREVIEW_ASR_MODELS.values()]
            saved_model = PREVIEW_ASR_MODELS[preview_model_key(saved_model)][0]
        else:
            choices = self.WHISPER_MODELS
        self.model_var = ctk.StringVar(value=saved_model)
        self.model_combo = ctk.CTkComboBox(
            self._model_frame, values=choices,
            variable=self.model_var, width=235 if self._preview_asr_root else 105,
            state="readonly" if self._preview_asr_root else "normal",
            command=lambda _v: self._refresh_model_status())
        self.model_combo.pack(side=tk.LEFT, padx=5)
        self.model_download_btn = ctk.CTkButton(
            self._model_frame, text="下载/修复", width=66, height=24, command=self._download_model)
        self.model_download_btn.pack(side=tk.LEFT, padx=2)
        self.model_delete_btn = ctk.CTkButton(
            self._model_frame, text="删除", width=48, height=24, command=self._delete_model)
        self.model_delete_btn.pack(side=tk.LEFT, padx=2)
        if self._preview_asr_root is not None:
            self.model_download_btn.pack_forget()
            self.model_delete_btn.pack_forget()

        self.model_status_label = ctk.CTkLabel(
            recog_frame, text="", font=("Microsoft YaHei", 9), anchor="w")
        self.model_status_label.pack(fill=tk.X, padx=78, pady=(0, 3))
        self._refresh_model_status()
        self._yield_build()

        # 在线识别供应商（仅在线引擎显示；各家配置独立记忆，与 LLM 供应商同款交互）
        self._stt_providers = normalize_stt_providers(self.config)
        active_stt = active_stt_key(self.config)
        if active_stt not in STT_PROVIDER_KEYS:
            active_stt = "siliconflow"
        self._stt_provider_key = active_stt
        # 在线字段区是否已加载：引擎=本地时字段区从未显示、vars 全为空串，
        # 此时 stash 会把空值写回覆盖已存密钥（Groq 密钥丢失事故根因），必须拦截
        self._stt_fields_loaded = False

        self._online_frame = ctk.CTkFrame(recog_frame, fg_color="transparent")
        stt_row = ctk.CTkFrame(self._online_frame, fg_color="transparent")
        stt_row.pack(fill=tk.X, padx=10, pady=5)
        ctk.CTkLabel(stt_row, text=t("settings.provider")).pack(side=tk.LEFT)
        self.stt_provider_combo = ctk.CTkComboBox(
            stt_row, values=STT_PROVIDER_LABELS, width=180,
            command=self._on_stt_provider_change)
        self.stt_provider_combo.pack(side=tk.LEFT, padx=5)
        self.stt_provider_combo.set(stt_provider_by_key(active_stt)[1])
        # 获取密钥快捷入口：自动打开该供应商的密钥申请页
        ctk.CTkButton(stt_row, text=t("btn.get_apikey"), width=86, height=24,
                      command=self._open_stt_help).pack(side=tk.LEFT)
        # 测试连接：后台线程轻量请求，验证 Base URL/Key 可用性
        ctk.CTkButton(stt_row, text=t("btn.test_connection"), width=70, height=24,
                      command=self._test_stt).pack(side=tk.LEFT, padx=(5, 0))
        self._stt_test_lbl = ctk.CTkLabel(stt_row, text="", font=("Microsoft YaHei", 10))
        self._stt_test_lbl.pack(side=tk.LEFT, padx=4)

        # 各 protocol 所需字段行（按供应商动态显隐）
        self._stt_rows = {}
        for tag, text, secret in (
                ("app_id", "App ID:", False),
                ("api_key", "API Key:", True),
                ("secret_key", "Secret Key:", True),
                ("base_url", "Base URL:", False),
                ("model", t("settings.model"), False)):
            row = ctk.CTkFrame(self._online_frame, fg_color="transparent")
            ctk.CTkLabel(row, text=text, width=70, anchor="w").pack(side=tk.LEFT)
            var = ctk.StringVar()
            ctk.CTkEntry(row, textvariable=var, width=240,
                         show="*" if secret else "").pack(side=tk.LEFT, padx=5)
            self._stt_rows[tag] = (row, var)

        # 麦克风
        self._device_frame = ctk.CTkFrame(recog_frame, fg_color="transparent")
        self._device_frame.pack(fill=tk.X, padx=10, pady=5)
        ctk.CTkLabel(self._device_frame, text=t("label.mic")).pack(side=tk.LEFT)
        self.device_var = ctk.StringVar(value=self.config.get("audio_device", "默认"))
        ctk.CTkComboBox(self._device_frame, values=self.devices, variable=self.device_var, width=200).pack(side=tk.LEFT, padx=5)

        self.ignore_system_audio_var = ctk.BooleanVar(
            value=self.config.get("ignore_system_audio", False))
        ctk.CTkCheckBox(
            recog_frame,
            text="\u5ffd\u7565\u672c\u673a\u64ad\u653e\u58f0\u97f3\uff08\u6392\u9664\u7acb\u4f53\u58f0\u6df7\u97f3/\u626c\u58f0\u5668\u56de\u73af\uff09",
            variable=self.ignore_system_audio_var
        ).pack(anchor="w", padx=78, pady=(0, 2))
        ctk.CTkLabel(
            recog_frame,
            text="\u4e0d\u4f1a\u89e3\u6790\u672c\u673a\u64ad\u653e\u901a\u9053\uff1b\u5982\u679c\u5916\u653e\u58f0\u97f3\u88ab\u9ea6\u514b\u98ce\u7269\u7406\u6536\u5165\uff0c\u5efa\u8bae\u4f7f\u7528\u8033\u673a\u3002",
            wraplength=500, justify="left",
            font=("Microsoft YaHei", 9),
            text_color=theme.current("TEXT_MUTED")
        ).pack(anchor="w", padx=78, pady=(0, 5))

        long_frame = ctk.CTkFrame(recog_frame)
        self._long_recording_frame = long_frame
        long_frame.pack(fill=tk.X, padx=10, pady=(6, 8))
        self.long_recording_enabled_var = ctk.BooleanVar(
            value=self.config.get("long_recording_enabled", True))
        ctk.CTkCheckBox(
            long_frame, text="会议等长录音模式自动分段并实时转写",
            variable=self.long_recording_enabled_var
        ).grid(row=0, column=0, columnspan=4, sticky="w", padx=8, pady=(8, 4))

        ctk.CTkLabel(long_frame, text="分段间隔").grid(
            row=1, column=0, sticky="w", padx=(8, 2), pady=4)
        self.long_recording_segment_minutes_var = ctk.StringVar(
            value=str(self.config.get("long_recording_segment_minutes", 3.0)))
        ctk.CTkComboBox(
            long_frame, values=["1", "2", "3", "5"], width=70,
            variable=self.long_recording_segment_minutes_var
        ).grid(row=1, column=1, sticky="w", padx=(2, 10), pady=4)
        ctk.CTkLabel(long_frame, text="分钟（优先等短停顿，最长5分钟）").grid(
            row=1, column=2, columnspan=2, sticky="w", padx=2, pady=4)

        ctk.CTkLabel(long_frame, text="长录音模式").grid(
            row=2, column=0, sticky="w", padx=(8, 2), pady=4)
        configured_long_modes = self.config.get("long_recording_modes", []) or []
        self.long_recording_modes_var = ctk.StringVar(
            value="、".join(str(item) for item in configured_long_modes))
        ctk.CTkEntry(
            long_frame, textvariable=self.long_recording_modes_var, width=380,
            placeholder_text="会议、访谈、讲座、采访、课堂记录"
        ).grid(row=2, column=1, columnspan=3, sticky="ew", padx=(2, 8), pady=4)

        self.long_recording_keep_audio_var = ctk.BooleanVar(
            value=self.config.get("long_recording_keep_audio", True))
        ctk.CTkCheckBox(
            long_frame, text="整理完成后保留分段音频（关闭则成功后只保留文字）",
            variable=self.long_recording_keep_audio_var
        ).grid(row=3, column=0, columnspan=4, sticky="w", padx=8, pady=(4, 2))
        ctk.CTkLabel(
            long_frame,
            text="分段前后保留0.8秒重叠，保证边界不断字；这些模式不启用60秒静音自动丢弃。",
            wraplength=540, justify="left", font=("Microsoft YaHei", 9),
            text_color=theme.current("TEXT_MUTED")
        ).grid(row=4, column=0, columnspan=4, sticky="w", padx=8, pady=(2, 8))
        long_frame.grid_columnconfigure(3, weight=1)

        # 按当前引擎显示对应字段区
        self._toggle_engine_fields(self.engine_var.get())

        self._yield_build()

        # ─── 一体化模式（Omni 音频直出；开启后所有模式只用它，不再调用其他识别/LLM）───
        self._simple_omni_frame = ctk.CTkFrame(omni_container)
        ctk.CTkLabel(
            self._simple_omni_frame,
            text=("简洁模式采用“语音转写 → 场景处理 → F7 指令”的稳定链路，"
                  "以便持续记忆用户原话；Omni 音频直答仅在高级模式配置。"),
            wraplength=560, justify="left"
        ).pack(anchor="w", padx=10, pady=12)

        omni_frame = ctk.CTkFrame(omni_container)
        self._omni_frame = omni_frame
        omni_frame.pack(fill=tk.X, pady=5)

        omni_head = ctk.CTkFrame(omni_frame, fg_color="transparent")
        omni_head.pack(fill=tk.X, padx=10, pady=(8, 0))
        ctk.CTkLabel(omni_head, text="一体化模式（Omni）",
                     font=("Microsoft YaHei", 12, "bold")).pack(side=tk.LEFT)
        self.omni_test_lbl = ctk.CTkLabel(omni_head, text="", font=("Microsoft YaHei", 10))
        self.omni_test_lbl.pack(side=tk.RIGHT, padx=4)

        self.omni_enabled_var = ctk.BooleanVar(value=self.config.get("omni_enabled", False))
        ctk.CTkCheckBox(
            omni_frame,
            text="启用一体化模式（所有模式只用一体化模型）",
            variable=self.omni_enabled_var).pack(anchor="w", padx=10, pady=4)
        ctk.CTkLabel(
            omni_frame,
            text="开启后不再调用其他识别/LLM，失败不回落。",
            font=("Microsoft YaHei", 9),
            text_color=theme.current("TEXT_MUTED")).pack(anchor="w", padx=34, pady=(0, 2))

        self._yield_build()

        # 一体化供应商（阿里 Omni / 豆包 / 自定义，各家配置独立记忆）
        self._omni_providers = {
            k: dict(v) for k, v in (self.config.get("omni_providers", {}) or {}).items()}
        omni_active = self.config.get("omni_provider", "aliyun_omni")
        if omni_active not in OMNI_PROVIDER_KEYS:
            omni_active = "aliyun_omni"
        self._omni_provider_key = omni_active

        omni_p = ctk.CTkFrame(omni_frame, fg_color="transparent")
        omni_p.pack(fill=tk.X, padx=10, pady=2)
        ctk.CTkLabel(omni_p, text=t("settings.provider")).pack(side=tk.LEFT)
        self.omni_provider_combo = ctk.CTkComboBox(
            omni_p, values=OMNI_PROVIDER_LABELS, width=170,
            command=self._on_omni_provider_change)
        self.omni_provider_combo.pack(side=tk.LEFT, padx=5)
        self.omni_provider_combo.set(omni_provider_by_key(omni_active)[1])
        ctk.CTkButton(omni_p, text=t("btn.get_apikey"), width=86, height=24,
                      command=self._open_omni_help).pack(side=tk.LEFT)

        omni_f1 = ctk.CTkFrame(omni_frame, fg_color="transparent")
        omni_f1.pack(fill=tk.X, padx=10, pady=2)
        ctk.CTkLabel(omni_f1, text="Base URL:").pack(side=tk.LEFT)
        self.omni_base_url_var = ctk.StringVar(
            value=self.config.get("omni_base_url", "") or
            "https://dashscope.aliyuncs.com/compatible-mode/v1")
        ctk.CTkEntry(omni_f1, textvariable=self.omni_base_url_var, width=280).pack(side=tk.LEFT, padx=5)

        omni_f2 = ctk.CTkFrame(omni_frame, fg_color="transparent")
        omni_f2.pack(fill=tk.X, padx=10, pady=2)
        ctk.CTkLabel(omni_f2, text="API Key:").pack(side=tk.LEFT)
        self.omni_api_key_var = ctk.StringVar(value=self.config.get("omni_api_key", ""))
        ctk.CTkEntry(omni_f2, textvariable=self.omni_api_key_var, width=190, show="*").pack(side=tk.LEFT, padx=5)
        ctk.CTkLabel(omni_f2, text=t("settings.model")).pack(side=tk.LEFT, padx=(8, 0))
        self.omni_model_var = ctk.StringVar(value=self.config.get("omni_model", "") or "qwen-omni-turbo")
        ctk.CTkEntry(omni_f2, textvariable=self.omni_model_var, width=120).pack(side=tk.LEFT, padx=5)
        ctk.CTkButton(omni_f2, text=t("btn.test_connection"), width=70, height=24,
                      command=self._test_omni).pack(side=tk.LEFT, padx=(8, 0))
        self._load_omni_provider_fields(omni_active)

        ctk.CTkLabel(omni_frame, text="包头提示词（随语音一次发完；场景语境与任务提示词自动嵌在后面）:",
                     font=("Microsoft YaHei", 10)).pack(anchor="w", padx=10, pady=(6, 0))
        self.omni_preamble_box = ctk.CTkTextbox(omni_frame, height=44,
                                                font=("Microsoft YaHei", 10), wrap="word")
        self.omni_preamble_box.pack(fill=tk.X, padx=10, pady=(0, 2))
        from core.text_refiner import TextRefiner as _TR
        self.omni_preamble_box.insert(
            "1.0", self.config.get("omni_preamble", "") or _TR.DEFAULT_OMNI_PREAMBLE)
        pre_btn_row = ctk.CTkFrame(omni_frame, fg_color="transparent")
        pre_btn_row.pack(fill=tk.X, padx=10, pady=(0, 8))
        ctk.CTkButton(pre_btn_row, text=t("btn.reset_default"), width=70, height=22,
                      command=lambda: (self.omni_preamble_box.delete("1.0", "end"),
                                       self.omni_preamble_box.insert("1.0", _TR.DEFAULT_OMNI_PREAMBLE))
                      ).pack(side=tk.LEFT)
        self.preamble_opt_btn = ctk.CTkButton(
            pre_btn_row, text=t("btn.ai_optimize_prompt"), width=94, height=22,
            command=self._optimize_preamble)
        self.preamble_opt_btn.pack(side=tk.LEFT, padx=(6, 0))

        self._yield_build()

        # ─── 输入设置 ─────────────────────────────────
        input_frame = ctk.CTkFrame(recog_container)
        input_frame.pack(fill=tk.X, pady=5)

        ctk.CTkLabel(input_frame, text=t("settings.input"), font=("Microsoft YaHei", 12, "bold")).pack(anchor="w", padx=10, pady=(8, 0))

        self.auto_input_var = ctk.BooleanVar(value=self.config.get("auto_input", True))
        ctk.CTkCheckBox(input_frame, text=t("check.auto_input"),
                        variable=self.auto_input_var).pack(anchor="w", padx=10, pady=5)

        self.edit_before_input_var = ctk.BooleanVar(value=self.config.get("edit_before_input", False))
        ctk.CTkCheckBox(input_frame, text=t("check.edit_first"),
                        variable=self.edit_before_input_var).pack(anchor="w", padx=10, pady=5)

        # 识别结果默认复制到剪贴板（粘贴后不再恢复原剪贴板）
        self.copy_clipboard_var = ctk.BooleanVar(value=self.config.get("copy_result_clipboard", False))
        ctk.CTkCheckBox(input_frame, text=t("check.copy_clipboard"),
                        variable=self.copy_clipboard_var).pack(anchor="w", padx=10, pady=5)

        # This path is mandatory; disabling it restores the corrupting injector.
        self.wechat_reliable_input_var = ctk.BooleanVar(value=True)
        ctk.CTkCheckBox(
            input_frame,
            text=t("check.wechat_safe_input"),
            variable=self.wechat_reliable_input_var,
            state="disabled",
        ).pack(anchor="w", padx=10, pady=(5, 1))
        ctk.CTkLabel(
            input_frame,
            text=t("hint.wechat_safe_input"),
            text_color=theme.current("TEXT_MUTED"), wraplength=560,
            justify="left",
        ).pack(anchor="w", padx=30, pady=(0, 6))

        self._yield_build()

        # ─── 模式管理（默认 4 行，可添加/移除，超 6 行双列）─────────────
        prof_frame = ctk.CTkFrame(mode_container)
        prof_frame.pack(fill=tk.X, pady=5)

        head = ctk.CTkFrame(prof_frame, fg_color="transparent")
        head.pack(fill=tk.X, padx=10, pady=(8, 0))
        ctk.CTkLabel(head, text=t("settings.professions"),
                     font=("Microsoft YaHei", 12, "bold")).pack(side=tk.LEFT)
        ctk.CTkButton(head, text="＋ 添加模式", width=96, height=24,
                      command=self._add_mode_dialog).pack(side=tk.RIGHT)
        ctk.CTkLabel(prof_frame, text=t("settings.professions_hint"),
                     font=("Microsoft YaHei", 10)).pack(anchor="w", padx=10, pady=(0, 2))

        # 行数据：内置行（默认 4）+ 自定义行；_prof_name_vars 供改名/提示词联动复用
        self._custom_professions = normalize_custom_professions(self.config)
        self._prof_name_vars = {}
        self._mode_rows = []   # [{kind: "builtin"|"custom", name, name_var}]
        prof_names_map = self.config.get("profession_names", {})
        for name in (self.config.get("professions_visible") or DEFAULT_VISIBLE):
            if name in PROFESSIONS:
                var = ctk.StringVar(value=display_name(name, prof_names_map))
                self._mode_rows.append({"kind": "builtin", "name": name, "name_var": var})
                self._prof_name_vars[name] = var
        for e in self._custom_professions:
            self._mode_rows.append({"kind": "custom", "name": e["name"],
                                    "name_var": ctk.StringVar(value=e["name"])})
        self._mode_rows_area = ctk.CTkFrame(prof_frame, fg_color="transparent")
        self._mode_rows_area.pack(fill=tk.X, padx=4, pady=2)
        self._render_mode_rows()

        self._yield_build()

        # Text routing is independent of which provider transcribes speech.
        text_route = ctk.CTkFrame(llm_container)
        text_route.pack(fill=tk.X, pady=5)
        text_row = ctk.CTkFrame(text_route, fg_color="transparent")
        text_row.pack(fill=tk.X, padx=10, pady=(8, 3))
        ctk.CTkLabel(text_row, text="整理 / 翻译：").pack(side=tk.LEFT)
        self.text_processing_combo = ctk.CTkComboBox(
            text_row, values=list(TEXT_ENGINE_LABELS.values()), width=170, state="readonly")
        self.text_processing_combo.pack(side=tk.LEFT, padx=5)
        self.text_processing_combo.set(TEXT_ENGINE_LABELS.get(
            self.config.get("text_processing_engine", "online"), TEXT_ENGINE_LABELS["online"]))
        command_row = ctk.CTkFrame(text_route, fg_color="transparent")
        command_row.pack(fill=tk.X, padx=10, pady=(2, 3))
        ctk.CTkLabel(command_row, text="F7 指令理解：").pack(side=tk.LEFT)
        self.command_processing_combo = ctk.CTkComboBox(
            command_row, values=list(COMMAND_ENGINE_LABELS.values()), width=170, state="readonly")
        self.command_processing_combo.pack(side=tk.LEFT, padx=5)
        self.command_processing_combo.set(COMMAND_ENGINE_LABELS.get(
            self.config.get("command_processing_engine", "inherit"), COMMAND_ENGINE_LABELS["inherit"]))
        local_ready = asset_is_ready(local_text_root())
        ctk.CTkLabel(
            text_route,
            text=("本地模式支持中英互译、轻度整理和 F7 短问答；计时、应用等仍走原规则。"
                  if local_ready else "此版本未预装本地文本模型；在线接口仍可用。"),
            wraplength=540, justify="left", font=("Microsoft YaHei", 9),
            text_color=theme.current("TEXT_MUTED"),
        ).pack(anchor="w", padx=10, pady=(0, 6))

        # ─── 简洁接入：一个供应商 Key 自动覆盖全部在线能力 ───
        self._simple_mode_frame = ctk.CTkFrame(llm_container)
        ctk.CTkLabel(
            self._simple_mode_frame, text="简洁模式｜一个 API Key 使用全部功能",
            font=("Microsoft YaHei", 12, "bold")
        ).pack(anchor="w", padx=10, pady=(10, 2))
        ctk.CTkLabel(
            self._simple_mode_frame,
            text="软件会自动选择语音识别、整理、翻译、F7 指令模型；天气统一使用 Open-Meteo。",
            text_color=theme.current("TEXT_MUTED"), font=("Microsoft YaHei", 9)
        ).pack(anchor="w", padx=10, pady=(0, 6))
        simple_row = ctk.CTkFrame(self._simple_mode_frame, fg_color="transparent")
        simple_row.pack(fill=tk.X, padx=10, pady=4)
        ctk.CTkLabel(simple_row, text="模型供应商:", width=86, anchor="w").pack(side=tk.LEFT)
        simple_active = self.config.get("simple_provider", "aliyun")
        if simple_active not in SIMPLE_PROVIDER_KEYS:
            simple_active = "aliyun"
        self._simple_provider_key = simple_active
        self.simple_provider_combo = ctk.CTkComboBox(
            simple_row, values=list(SIMPLE_PROVIDER_LABELS), width=190,
            state="readonly", command=self._on_simple_provider_change)
        self.simple_provider_combo.pack(side=tk.LEFT, padx=5)
        self.simple_provider_combo.set(simple_provider_by_key(simple_active)["label"])
        ctk.CTkButton(
            simple_row, text="获取 API Key", width=96, height=24,
            command=self._open_simple_help).pack(side=tk.LEFT, padx=(5, 0))
        ctk.CTkButton(
            simple_row, text="测试全部功能", width=104, height=24,
            command=self._test_simple_mode).pack(side=tk.LEFT, padx=(5, 0))
        simple_key_row = ctk.CTkFrame(
            self._simple_mode_frame, fg_color="transparent")
        simple_key_row.pack(fill=tk.X, padx=10, pady=4)
        ctk.CTkLabel(simple_key_row, text="API Key:", width=86, anchor="w").pack(side=tk.LEFT)
        self.simple_api_key_var = ctk.StringVar()
        self.simple_base_url_var = ctk.StringVar()
        ctk.CTkEntry(
            simple_key_row, textvariable=self.simple_api_key_var, width=350, show="*",
            placeholder_text="只需粘贴一次该供应商的 API Key"
        ).pack(side=tk.LEFT, padx=5)
        ctk.CTkLabel(
            self._simple_mode_frame,
            text=("密钥使用 Windows DPAPI 加密，并备份到当前用户配置目录；"
                  "覆盖升级或解压到新目录后会自动恢复，无需重新填写。"),
            wraplength=560, justify="left", font=("Microsoft YaHei", 9),
            text_color=theme.current("TEXT_MUTED"),
        ).pack(anchor="w", padx=10, pady=(0, 4))
        self._simple_test_lbl = ctk.CTkLabel(
            self._simple_mode_frame, text="", font=("Microsoft YaHei", 10))
        self._simple_test_lbl.pack(anchor="w", padx=106, pady=(0, 2))
        self._simple_route_lbl = ctk.CTkLabel(
            self._simple_mode_frame, text="", wraplength=550, justify="left",
            text_color=theme.current("TEXT_MUTED"))
        self._simple_route_lbl.pack(anchor="w", padx=10, pady=(3, 10))
        self._load_simple_provider_fields(simple_active)

        self._yield_build()

        # ─── 智能整理 / 翻译 / 指令（在线 LLM）─────────
        refine_frame = ctk.CTkFrame(llm_container)
        self._advanced_llm_frame = refine_frame
        refine_frame.pack(fill=tk.X, pady=5)

        ctk.CTkLabel(refine_frame, text=t("settings.llm"),
                     font=("Microsoft YaHei", 12, "bold")).pack(anchor="w", padx=10, pady=(8, 0))
        ctk.CTkLabel(
            refine_frame,
            text="同一供应商的 API Key 与 Base URL 自动共享；各功能只需选择不同模型名。",
            font=("Microsoft YaHei", 9), text_color=theme.current("TEXT_MUTED")
        ).pack(anchor="w", padx=10, pady=(0, 3))

        self.refine_enabled_var = ctk.BooleanVar(value=self.config.get("refine_enabled", False))
        ctk.CTkCheckBox(refine_frame, text=t("settings.llm_enable"),
                        variable=self.refine_enabled_var).pack(anchor="w", padx=10, pady=5)

        self._yield_build()

        # 供应商预设（各家配置独立记忆）
        self._llm_providers = normalize_providers(self.config)
        active = self.config.get("llm_provider", "") or next(iter(self._llm_providers))
        if active not in PROVIDER_KEYS:
            active = "moonshot"
        self._provider_key = active

        provider_row = ctk.CTkFrame(refine_frame, fg_color="transparent")
        provider_row.pack(fill=tk.X, padx=10, pady=5)
        ctk.CTkLabel(provider_row, text=t("settings.provider")).pack(side=tk.LEFT)
        self.provider_combo = ctk.CTkComboBox(
            provider_row, values=PROVIDER_LABELS, width=200,
            command=self._on_provider_change,
        )
        self.provider_combo.pack(side=tk.LEFT, padx=5)
        self.provider_combo.set(provider_by_key(active)[1])
        # 获取密钥快捷入口：自动打开该供应商的密钥申请页
        ctk.CTkButton(provider_row, text=t("btn.get_apikey"), width=86, height=24,
                      command=self._open_llm_help).pack(side=tk.LEFT)
        # 测试连接：1 token 轻量请求，同时验证 Base URL/Key/模型名
        ctk.CTkButton(provider_row, text=t("btn.test_connection"), width=70, height=24,
                      command=self._test_llm).pack(side=tk.LEFT, padx=(5, 0))
        self._llm_test_lbl = ctk.CTkLabel(provider_row, text="", font=("Microsoft YaHei", 10))
        self._llm_test_lbl.pack(side=tk.LEFT, padx=4)

        ctk.CTkLabel(refine_frame, text="Base URL:").pack(anchor="w", padx=10, pady=(5, 0))
        self.refine_base_url_var = ctk.StringVar()
        ctk.CTkEntry(refine_frame, textvariable=self.refine_base_url_var, width=350).pack(anchor="w", padx=10, pady=2)

        ctk.CTkLabel(refine_frame, text="API Key:").pack(anchor="w", padx=10, pady=(5, 0))
        self.refine_api_key_var = ctk.StringVar()
        ctk.CTkEntry(refine_frame, textvariable=self.refine_api_key_var, width=350, show="*").pack(anchor="w", padx=10, pady=2)

        model_row = ctk.CTkFrame(refine_frame, fg_color="transparent")
        model_row.pack(fill=tk.X, padx=10, pady=5)
        ctk.CTkLabel(model_row, text=t("settings.model")).pack(side=tk.LEFT)
        self.refine_model_var = ctk.StringVar()
        ctk.CTkEntry(model_row, textvariable=self.refine_model_var, width=170).pack(side=tk.LEFT, padx=(5, 15))
        ctk.CTkLabel(model_row, text=t("label.translate_target")).pack(side=tk.LEFT)
        self.translate_target_var = ctk.StringVar(value=self.config.get("translate_target", "en"))
        self.translate_target_combo = ctk.CTkComboBox(
            model_row, values=[name for name, _ in MainWindow.LANG_OPTIONS], width=100,
            command=self._on_translate_target_pick,
        )
        self.translate_target_combo.pack(side=tk.LEFT, padx=5)
        for name, code in MainWindow.LANG_OPTIONS:
            if code == self.translate_target_var.get():
                self.translate_target_combo.set(name)
                break
        else:
            self.translate_target_combo.set(self.translate_target_var.get())

        # 载入当前供应商的字段
        self._load_provider_fields(active)

        # 提示词：类型下拉 + 单编辑框
        prompt_row = ctk.CTkFrame(refine_frame, fg_color="transparent")
        prompt_row.pack(fill=tk.X, padx=10, pady=(8, 0))
        ctk.CTkLabel(prompt_row, text=t("settings.prompt")).pack(side=tk.LEFT)
        self._prompt_type_items = self._build_prompt_type_items()
        self.prompt_type_combo = ctk.CTkComboBox(
            prompt_row, values=[label for _, label in self._prompt_type_items],
            width=220, command=self._on_prompt_type_change,
        )
        self.prompt_type_combo.pack(side=tk.LEFT, padx=5)
        # 名称编辑框实时联动：改名（未保存）逐字立即反映到下拉里，
        # 不能靠点击展开事件刷新（展开用的是刷新前的旧选项，会落后一拍）
        for _var in self._prof_name_vars.values():
            _var.trace_add("write", lambda *a: self._refresh_prompt_type_items())
        # 展开前再兜底刷新一次
        self.prompt_type_combo.bind("<Button-1>", self._refresh_prompt_type_items)
        ctk.CTkButton(prompt_row, text=t("btn.reset_default"), width=70, height=22,
                      command=self._reset_prompt_box).pack(side=tk.RIGHT)
        ctk.CTkLabel(refine_frame, text="整理、翻译、指令问答及各模式提示词，本地与在线共用。直接执行的工具不受提示词控制。",
                     anchor="w", justify="left", wraplength=470).pack(fill=tk.X, padx=10, pady=(3, 0))

        self.prompt_box = ctk.CTkTextbox(refine_frame, height=90, font=("Microsoft YaHei", 10), wrap="word")
        self.prompt_box.pack(fill=tk.X, padx=10, pady=(2, 2))

        prompt_btns = ctk.CTkFrame(refine_frame, fg_color="transparent")
        prompt_btns.pack(fill=tk.X, padx=10, pady=(0, 8))
        ctk.CTkButton(prompt_btns, text=t("btn.recommend_prompt"), width=96, height=22,
                      command=self._insert_recommended_prompt).pack(side=tk.LEFT, padx=(0, 5))
        ctk.CTkButton(prompt_btns, text=t("btn.copy_prompt_template"), width=112, height=22,
                      command=self._copy_prompt_template).pack(side=tk.LEFT, padx=(0, 5))
        # AI 优化：点击后弹窗输入烦恼（多行可见全部文字），确认后重写当前提示词
        self.optimize_btn = ctk.CTkButton(
            prompt_btns, text=t("btn.ai_optimize_prompt"), width=94, height=22,
            command=self._optimize_prompt)
        self.optimize_btn.pack(side=tk.LEFT, padx=(0, 5))
        ctk.CTkButton(prompt_btns, text="查看发送版", width=82, height=22,
                      command=self._show_transmission_prompt).pack(side=tk.LEFT, padx=(0, 5))
        ctk.CTkButton(prompt_btns, text="导出提示词", width=88, height=22,
                      command=self._open_prompt_export).pack(side=tk.LEFT)

        self._prompt_stash: dict = {}
        self._prompt_type_key = self._prompt_type_items[0][0]
        self.prompt_type_combo.set(self._prompt_type_items[0][1])
        self._load_prompt_box(self._prompt_type_key)

        self._yield_build()

        # ─── 指令模式（F7）独立接口（可选；启用后不再共用上面的供应商）───
        sep = ctk.CTkFrame(refine_frame, height=1, fg_color=theme.current("BORDER"))
        sep.pack(fill=tk.X, padx=10, pady=(4, 2))
        self.ask_llm_enabled_var = ctk.BooleanVar(value=self.config.get("ask_llm_enabled", False))
        ctk.CTkCheckBox(refine_frame, text=t("settings.ask_llm_enable"),
                        variable=self.ask_llm_enabled_var).pack(anchor="w", padx=10, pady=2)

        self._ask_providers = {
            k: dict(v) for k, v in (self.config.get("ask_providers", {}) or {}).items()}
        ask_active = self.config.get("ask_provider", "") or "moonshot"
        if ask_active not in PROVIDER_KEYS:
            ask_active = "moonshot"
        self._ask_provider_key = ask_active

        ask_row = ctk.CTkFrame(refine_frame, fg_color="transparent")
        ask_row.pack(fill=tk.X, padx=10, pady=2)
        ctk.CTkLabel(ask_row, text=t("settings.ask_provider")).pack(side=tk.LEFT)
        self.ask_provider_combo = ctk.CTkComboBox(
            ask_row, values=PROVIDER_LABELS, width=170,
            command=self._on_ask_provider_change)
        self.ask_provider_combo.pack(side=tk.LEFT, padx=5)
        self.ask_provider_combo.set(provider_by_key(ask_active)[1])
        ctk.CTkButton(ask_row, text=t("btn.get_apikey"), width=86, height=24,
                      command=self._open_ask_help).pack(side=tk.LEFT)
        ctk.CTkButton(ask_row, text=t("btn.test_connection"), width=70, height=24,
                      command=self._test_ask_llm).pack(side=tk.LEFT, padx=(5, 0))
        self._ask_test_lbl = ctk.CTkLabel(ask_row, text="", font=("Microsoft YaHei", 10))
        self._ask_test_lbl.pack(side=tk.LEFT, padx=4)

        self.ask_base_url_var = ctk.StringVar()
        self.ask_api_key_var = ctk.StringVar()
        self.ask_model_var = ctk.StringVar()
        ask_f1 = ctk.CTkFrame(refine_frame, fg_color="transparent")
        ask_f1.pack(fill=tk.X, padx=10, pady=2)
        ctk.CTkLabel(ask_f1, text="Base URL:").pack(side=tk.LEFT)
        ctk.CTkEntry(ask_f1, textvariable=self.ask_base_url_var, width=280).pack(side=tk.LEFT, padx=5)
        ask_f2 = ctk.CTkFrame(refine_frame, fg_color="transparent")
        ask_f2.pack(fill=tk.X, padx=10, pady=2)
        ctk.CTkLabel(ask_f2, text="API Key:").pack(side=tk.LEFT)
        ctk.CTkEntry(ask_f2, textvariable=self.ask_api_key_var, width=190, show="*").pack(side=tk.LEFT, padx=5)
        ctk.CTkLabel(ask_f2, text=t("settings.model")).pack(side=tk.LEFT, padx=(8, 0))
        ctk.CTkEntry(ask_f2, textvariable=self.ask_model_var, width=120).pack(side=tk.LEFT, padx=5)
        self._load_ask_provider_fields(ask_active)

        self._yield_build()

        # ─── F7 持续对话、长期记忆与联网工具 ──────────
        memory_frame = ctk.CTkFrame(memory_container)
        memory_frame.pack(fill=tk.X, pady=5)
        ctk.CTkLabel(memory_frame, text="F7 持续对话与长期记忆",
                     font=("Microsoft YaHei", 12, "bold")).pack(anchor="w", padx=10, pady=(8, 2))
        self.ask_conversation_enabled_var = ctk.BooleanVar(
            value=self.config.get("ask_conversation_enabled", True))
        ctk.CTkCheckBox(memory_frame, text="F7 跨气泡、跨重启延续当前对话",
                        variable=self.ask_conversation_enabled_var).pack(anchor="w", padx=10, pady=4)
        self.realtime_tools_enabled_var = ctk.BooleanVar(
            value=self.config.get("realtime_tools_enabled", True))
        ctk.CTkCheckBox(memory_frame, text="允许 F7 查询实时天气和联网热点",
                        variable=self.realtime_tools_enabled_var).pack(anchor="w", padx=10, pady=4)
        self.prompt_cache_enabled_var = ctk.BooleanVar(
            value=self.config.get("prompt_cache_mode", "auto") != "off")
        ctk.CTkCheckBox(memory_frame, text="自动使用供应商上下文缓存（支持时）",
                        variable=self.prompt_cache_enabled_var).pack(anchor="w", padx=10, pady=4)

        budget_row = ctk.CTkFrame(memory_frame, fg_color="transparent")
        budget_row.pack(fill=tk.X, padx=10, pady=4)
        ctk.CTkLabel(budget_row, text="F7 上下文预算:").pack(side=tk.LEFT)
        self.ask_context_budget_var = ctk.StringVar(
            value=str(self.config.get("ask_context_budget", 5500)))
        ctk.CTkEntry(budget_row, textvariable=self.ask_context_budget_var,
                     width=90).pack(side=tk.LEFT, padx=(5, 16))
        ctk.CTkLabel(budget_row, text="最近原始轮次:").pack(side=tk.LEFT)
        self.ask_recent_turns_var = ctk.StringVar(
            value=str(self.config.get("ask_recent_turns", 6)))
        ctk.CTkComboBox(budget_row, values=["3", "4", "6", "8", "10"],
                        variable=self.ask_recent_turns_var, width=72).pack(side=tk.LEFT, padx=5)

        self._yield_build()

        weather_row = ctk.CTkFrame(memory_frame, fg_color="transparent")
        self._advanced_weather_row = weather_row
        weather_row.pack(fill=tk.X, padx=10, pady=4)
        ctk.CTkLabel(weather_row, text="天气服务:").pack(side=tk.LEFT)
        self._weather_labels = {
            "自动（和风优先）": "auto", "Open-Meteo": "open_meteo", "和风天气": "qweather"}
        current_weather = self.config.get("weather_provider", "auto")
        self.weather_provider_var = ctk.StringVar(value=current_weather)
        weather_label = next(
            (label for label, key in self._weather_labels.items() if key == current_weather),
            "自动（和风优先）")
        self.weather_provider_display_var = ctk.StringVar(value=weather_label)
        self.weather_provider_combo = ctk.CTkComboBox(
            weather_row, values=list(self._weather_labels), width=150,
            variable=self.weather_provider_display_var,
            command=lambda choice: self.weather_provider_var.set(self._weather_labels[choice]))
        self.weather_provider_combo.pack(side=tk.LEFT, padx=5)
        self.weather_provider_combo.set(weather_label)

        ctk.CTkButton(
            weather_row, text="Open-Meteo 文档", width=112, height=24,
            command=lambda: self._open_realtime_help("open_meteo")
        ).pack(side=tk.LEFT, padx=(4, 0))
        ctk.CTkButton(
            weather_row, text="测试所选", width=76, height=24,
            command=self._test_weather_connection
        ).pack(side=tk.LEFT, padx=(5, 0))
        self._weather_test_lbl = ctk.CTkLabel(
            weather_row, text="", font=("Microsoft YaHei", 10))
        self._weather_test_lbl.pack(side=tk.LEFT, padx=4)

        self.qweather_api_host_var = ctk.StringVar(value=self.config.get("qweather_api_host", ""))
        self.qweather_api_key_var = ctk.StringVar(value=self.config.get("qweather_api_key", ""))
        self.zhipu_search_api_key_var = ctk.StringVar(
            value=(self.config.get("zhipu_search_api_key", "")
                   or (self._shared_credentials.get("zhipu") or {}).get("api_key", "")))

        self._yield_build()

        qhost_row = ctk.CTkFrame(memory_frame, fg_color="transparent")
        self._advanced_qhost_row = qhost_row
        qhost_row.pack(fill=tk.X, padx=10, pady=3)
        ctk.CTkLabel(qhost_row, text="和风 API Host:", width=122, anchor="w").pack(side=tk.LEFT)
        ctk.CTkEntry(qhost_row, textvariable=self.qweather_api_host_var,
                     width=280).pack(side=tk.LEFT, padx=5)
        ctk.CTkButton(
            qhost_row, text="获取 Host", width=86, height=24,
            command=lambda: self._open_realtime_help("qweather_host")
        ).pack(side=tk.LEFT, padx=(4, 0))

        qkey_row = ctk.CTkFrame(memory_frame, fg_color="transparent")
        self._advanced_qkey_row = qkey_row
        qkey_row.pack(fill=tk.X, padx=10, pady=3)
        ctk.CTkLabel(qkey_row, text="和风 API Key:", width=122, anchor="w").pack(side=tk.LEFT)
        ctk.CTkEntry(qkey_row, textvariable=self.qweather_api_key_var,
                     width=220, show="*").pack(side=tk.LEFT, padx=5)
        ctk.CTkButton(
            qkey_row, text="获取 Key", width=76, height=24,
            command=lambda: self._open_realtime_help("qweather_key")
        ).pack(side=tk.LEFT, padx=(4, 0))
        ctk.CTkButton(
            qkey_row, text="测试和风", width=76, height=24,
            command=lambda: self._test_weather_connection("qweather")
        ).pack(side=tk.LEFT, padx=(5, 0))

        self._yield_build()

        search_row = ctk.CTkFrame(memory_frame, fg_color="transparent")
        self._advanced_search_row = search_row
        search_row.pack(fill=tk.X, padx=10, pady=3)
        ctk.CTkLabel(search_row, text="备用智谱搜索 Key:", width=122,
                     anchor="w").pack(side=tk.LEFT)
        ctk.CTkEntry(search_row, textvariable=self.zhipu_search_api_key_var,
                     width=220, show="*").pack(side=tk.LEFT, padx=5)
        ctk.CTkButton(
            search_row, text="获取 Key", width=76, height=24,
            command=lambda: self._open_realtime_help("zhipu_search")
        ).pack(side=tk.LEFT, padx=(4, 0))
        ctk.CTkButton(
            search_row, text="测试搜索", width=76, height=24,
            command=self._test_search_connection
        ).pack(side=tk.LEFT, padx=(5, 0))
        self._search_test_lbl = ctk.CTkLabel(
            memory_frame, text="", font=("Microsoft YaHei", 10))
        self._search_test_lbl.pack(anchor="w", padx=137, pady=(0, 2))
        self._simple_realtime_note = ctk.CTkLabel(
            memory_frame,
            text="简洁模式：天气固定使用无需 Key 的 Open-Meteo；不提供热点联网搜索。",
            wraplength=560, justify="left",
            text_color=theme.current("TEXT_MUTED"))

        ctk.CTkLabel(
            memory_frame,
            text=("调用顺序：先判断是否需要实时工具并获取数据，再由“AI 接口 > 指令模式”模型结合记忆生成答案；"
                  "联网工具不会替换指令模型。未配置和风时，自动使用无需 Key 的 Open-Meteo。"),
            wraplength=570, justify="left", text_color=theme.current("TEXT_MUTED")
        ).pack(anchor="w", padx=10, pady=(4, 3))
        self._realtime_route_lbl = ctk.CTkLabel(
            memory_frame, text="", wraplength=570, justify="left",
            font=("Microsoft YaHei", 10, "bold"))
        self._realtime_route_lbl.pack(anchor="w", padx=10, pady=(0, 10))
        for variable in (
                self.ask_llm_enabled_var, self.realtime_tools_enabled_var,
                self.ask_base_url_var, self.ask_api_key_var, self.ask_model_var,
                self.refine_base_url_var, self.refine_api_key_var, self.refine_model_var,
                self.weather_provider_var, self.qweather_api_host_var,
                self.qweather_api_key_var, self.zhipu_search_api_key_var):
            variable.trace_add("write", lambda *_args: self._refresh_realtime_route_label())
        self._yield_build()
        self._refresh_realtime_route_label()
        self._yield_build()
        self._bind_shared_credential_traces()
        self._yield_build()
        self._apply_configuration_mode_visibility()
        self._yield_build()

        # r18 取消持续对话、语义记忆和热点配置；旧值仍在配置中保留以便回滚。
        # Remove only the selector button. CTkTabview.delete() recursively destroys
        # the already-built hidden page (about 1.2s) and freezes every main window.
        # Keeping the hidden frame also preserves legacy values for sparse saves.
        tabs._segmented_button.delete("AI 记忆与联网")

        self._yield_build()

        # ─── 保存/取消 ────────────────────────────────
        btn_frame = ctk.CTkFrame(self.window, fg_color="transparent")
        btn_frame.pack(fill=tk.X, padx=15, pady=10)

        ctk.CTkButton(
            btn_frame, text="\u5bfc\u51fa\u5df2\u4fdd\u5b58\u914d\u7f6e\uff08\u4e0d\u542b\u5bc6\u94a5\uff09",
            width=150, command=self._export_portable_config
        ).pack(side=tk.LEFT, padx=5)
        ctk.CTkButton(
            btn_frame, text="\u5bfc\u5165\u914d\u7f6e", width=92,
            command=self._import_portable_config
        ).pack(side=tk.LEFT, padx=5)

        ctk.CTkButton(btn_frame, text=t("btn.save"), width=80, command=self._save).pack(side=tk.RIGHT, padx=5)
        ctk.CTkButton(btn_frame, text=t("btn.cancel"), width=80, command=self._cancel).pack(side=tk.RIGHT, padx=5)

    def _export_portable_config(self) -> None:
        path = filedialog.asksaveasfilename(
            parent=self.window,
            title="\u5bfc\u51fa VoxAI \u914d\u7f6e\uff08\u4e0d\u542b\u5bc6\u94a5\uff09",
            defaultextension=".json",
            initialfile=f"VoxAI-config-{APP_BUILD}.json",
            filetypes=[("VoxAI \u914d\u7f6e", "*.json"), ("JSON", "*.json")])
        if not path:
            return
        try:
            summary = export_portable_config(self.config, path)
            messagebox.showinfo(
                "\u914d\u7f6e\u5bfc\u51fa\u5b8c\u6210",
                f"\u5df2\u5bfc\u51fa {summary.setting_count} \u9879\u914d\u7f6e\u3002\n"
                f"\u5df2\u6392\u9664 {summary.ignored_secret_count} \u4e2a\u5bc6\u94a5/\u8ba4\u8bc1\u5b57\u6bb5\u3002\n\n{summary.path}",
                parent=self.window)
        except Exception as exc:
            messagebox.showerror(
                "\u914d\u7f6e\u5bfc\u51fa\u5931\u8d25", str(exc), parent=self.window)

    def _import_portable_config(self) -> None:
        path = filedialog.askopenfilename(
            parent=self.window, title="导入 VoxAI 配置或提示词",
            filetypes=[("VoxAI JSON", "*.json"), ("JSON", "*.json")])
        if not path:
            return
        try:
            merged, preview = prepare_configuration_import(path, self.config)
        except (PortableConfigError, OSError, ValueError) as exc:
            messagebox.showerror(
                "导入校验失败", str(exc), parent=self.window)
            return

        if preview.kind == "prompts":
            labels = {key: label for key, label in self._prompt_type_items}
            labels["omni"] = "Omni 前置提示词"
            target_lines = [labels.get(key, key) for key in preview.fields]
            shown = "\n".join(f"• {item}" for item in target_lines)
            title = "导入提示词"
            question = (
                f"文件包含 {len(target_lines)} 项提示词：\n{shown}\n\n"
                "只更新上述提示词；其他提示词、模型、URL、开关和 API Key 全部保持不变。\n"
                "当前窗口中未保存的修改会被放弃。是否继续？")
        else:
            fields = list(preview.fields)
            visible = fields[:12]
            shown = "\n".join(f"• {item}" for item in visible)
            if len(fields) > len(visible):
                shown += f"\n……另有 {len(fields) - len(visible)} 项"
            title = "导入配置"
            question = (
                f"文件中存在以下 {len(fields)} 个可导入字段：\n{shown or '• 无'}\n\n"
                "只更新文件中存在的字段；未出现的本机设置全部保持不变。\n"
                "API Key/Secret/Token 永不从导入文件覆盖。\n"
                "当前窗口中未保存的修改会被放弃。是否继续？")
        if not messagebox.askyesno(title, question, parent=self.window):
            return
        try:
            self.on_save(merged)
            if preview.kind == "prompts":
                message = (f"已导入 {len(preview.fields)} 项提示词。\n"
                           "其他设置及 API Key 均未改变。")
            else:
                message = (f"已稀疏导入 {len(preview.fields)} 个配置字段。\n"
                           "文件未包含的设置及本机密钥均未改变。")
            messagebox.showinfo(
                "导入完成", message, parent=self.window)
            self._close()
        except Exception as exc:
            messagebox.showerror(
                "导入失败", str(exc), parent=self.window)

    def _on_translate_target_pick(self, choice: str) -> None:
        for name, code in MainWindow.LANG_OPTIONS:
            if name == choice:
                self.translate_target_var.set(code)
                break

    def _on_configuration_mode_change(self, label: str) -> None:
        self.configuration_mode_var.set(
            self._configuration_mode_labels.get(label, "advanced"))
        self._restyle_mode_switch()
        self._apply_configuration_mode_visibility()

    def _restyle_mode_switch(self) -> None:
        """简洁/高级分段控件按当前值重着色：选中实心靛蓝白字，未选透明弱字"""
        current = ("简洁模式" if self.configuration_mode_var.get() == "simple"
                   else "高级模式")
        for label, btn in getattr(self, "_mode_switch_buttons", {}).items():
            if label == current:
                btn.configure(fg_color=theme.current("ACCENT_INDIGO"),
                              hover_color=theme.current("ACCENT_PURPLE"),
                              text_color="#FFFFFF")
            else:
                btn.configure(fg_color="transparent",
                              hover_color=theme.current("BORDER"),
                              text_color=theme.current("TEXT_MUTED"))
        self._refresh_realtime_route_label()

    def _apply_configuration_mode_visibility(self) -> None:
        simple = self.configuration_mode_var.get() == "simple"
        if simple:
            self._simple_mode_frame.pack(
                fill=tk.X, pady=5, before=self._advanced_llm_frame)
            self._advanced_llm_frame.pack_forget()
            self._engine_frame.pack_forget()
            self._online_frame.pack_forget()
            self._simple_recognition_frame.pack(
                fill=tk.X, padx=10, pady=5, before=self._model_frame)
            self._simple_omni_frame.pack(
                fill=tk.X, pady=5, before=self._omni_frame)
            self._omni_frame.pack_forget()
            for widget in (self._advanced_weather_row, self._advanced_qhost_row,
                           self._advanced_qkey_row, self._advanced_search_row,
                           self._search_test_lbl):
                widget.pack_forget()
            self._simple_realtime_note.pack(
                anchor="w", padx=10, pady=4, before=self._realtime_route_lbl)
        else:
            self._simple_mode_frame.pack_forget()
            self._advanced_llm_frame.pack(fill=tk.X, pady=5)
            self._simple_recognition_frame.pack_forget()
            self._engine_frame.pack(
                fill=tk.X, padx=10, pady=5, before=self._model_frame)
            self._toggle_engine_fields(self.engine_var.get())
            self._simple_omni_frame.pack_forget()
            self._omni_frame.pack(fill=tk.X, pady=5)
            self._simple_realtime_note.pack_forget()
            self._advanced_weather_row.pack(
                fill=tk.X, padx=10, pady=4, before=self._realtime_route_lbl)
            self._advanced_qhost_row.pack(
                fill=tk.X, padx=10, pady=3, before=self._realtime_route_lbl)
            self._advanced_qkey_row.pack(
                fill=tk.X, padx=10, pady=3, before=self._realtime_route_lbl)
            self._advanced_search_row.pack(
                fill=tk.X, padx=10, pady=3, before=self._realtime_route_lbl)
            self._search_test_lbl.pack(
                anchor="w", padx=137, pady=(0, 2),
                before=self._realtime_route_lbl)
        self._refresh_realtime_route_label()

    def _load_simple_provider_fields(self, key: str) -> None:
        profile = simple_provider_by_key(key)
        shared = self._shared_credentials.get(canonical_provider_key(key)) or {}
        self._credential_syncing = True
        try:
            self.simple_api_key_var.set(shared.get("api_key", ""))
            self.simple_base_url_var.set(profile["credential_base_url"])
        finally:
            self._credential_syncing = False
        self._simple_route_lbl.configure(text=simple_route_text(key))

    def _on_simple_provider_change(self, label: str) -> None:
        remember_shared_credentials(
            self._shared_credentials, self._simple_provider_key,
            self.simple_api_key_var.get(), self.simple_base_url_var.get())
        self._simple_provider_key = simple_provider_key_by_label(label)
        self._load_simple_provider_fields(self._simple_provider_key)
        self._refresh_realtime_route_label()

    def _open_simple_help(self) -> None:
        import webbrowser
        url = simple_provider_by_key(self._simple_provider_key).get("help_url", "")
        if url:
            webbrowser.open(url)

    def _test_simple_mode(self) -> None:
        provider_key = self._simple_provider_key
        profile = simple_provider_by_key(provider_key)
        api_key = self.simple_api_key_var.get().strip()
        route_mode = self._network_route_mode()
        if not api_key:
            self._simple_test_lbl.configure(
                text="✗ 请先填写 API Key", text_color=theme.current("DANGER"))
            return

        def test():
            stt = profile["stt"]
            ok, msg = test_stt_connection(stt["provider"], {
                "api_key": api_key, "base_url": stt["base_url"],
                "model": stt["model"],
            }, network_route_mode=route_mode)
            if not ok:
                return False, f"语音识别失败：{msg}"
            for label, section in (("整理/翻译", profile["refine"]),
                                   ("F7 指令", profile["ask"])):
                refiner = TextRefiner(
                    base_url=section["base_url"], api_key=api_key,
                    model=section["model"], network_route_mode=route_mode)
                try:
                    ok, msg = refiner.test_connection()
                finally:
                    refiner.close()
                if not ok:
                    return False, f"{label}失败：{msg}"
            effective = build_effective_api_config({
                "configuration_mode": "simple",
                "simple_provider": provider_key,
                "provider_credentials": {provider_key: {
                    "api_key": api_key,
                    "base_url": profile["credential_base_url"]}},
            })
            ask_entry = effective["ask_providers"][effective["ask_provider"]]
            weather = RealtimeToolService(_TransientToolCache(), effective)
            try:
                prepared = weather.prepare("北京天气", effective["ask_provider"], ask_entry)
                result = prepared.result
                if not result or result.error:
                    return False, f"天气服务失败：{getattr(result, 'error', '未返回数据')}"
            finally:
                weather.close()
            return True, "语音、整理、翻译、F7 指令与 Open-Meteo 天气均可用"

        self._run_test(self._simple_test_lbl, test)

    # ─── 连通性测试 ─────────────────────────────

    def _open_realtime_help(self, kind: str) -> None:
        """打开实时工具的官方配置或密钥页面。"""
        import webbrowser
        url = REALTIME_HELP_URLS.get(kind, "")
        if url:
            webbrowser.open(url)

    def _credential_channel(self, channel: str):
        if channel == "simple":
            return (self._simple_provider_key, self.simple_api_key_var,
                    self.simple_base_url_var)
        if channel == "llm":
            return self._provider_key, self.refine_api_key_var, self.refine_base_url_var
        if channel == "ask":
            return self._ask_provider_key, self.ask_api_key_var, self.ask_base_url_var
        if channel == "omni":
            return self._omni_provider_key, self.omni_api_key_var, self.omni_base_url_var
        if channel == "stt":
            return (self._stt_provider_key, self._stt_rows["api_key"][1],
                    self._stt_rows["base_url"][1])
        if channel == "zhipu_search":
            return "zhipu", self.zhipu_search_api_key_var, None
        return "", None, None

    def _bind_shared_credential_traces(self) -> None:
        for channel in ("simple", "llm", "ask", "omni", "stt", "zhipu_search"):
            _key, api_var, base_var = self._credential_channel(channel)
            if api_var is not None:
                api_var.trace_add(
                    "write", lambda *_args, source=channel:
                    self._on_shared_credential_edit(source))
            if base_var is not None:
                base_var.trace_add(
                    "write", lambda *_args, source=channel:
                    self._on_shared_credential_edit(source))

    def _on_shared_credential_edit(self, source_channel: str) -> None:
        if self._credential_syncing:
            return
        provider_key, api_var, base_var = self._credential_channel(source_channel)
        if api_var is None or not is_shareable_provider(provider_key):
            return
        canonical = canonical_provider_key(provider_key)
        prior = self._shared_credentials.get(canonical) or {}
        api_key = api_var.get().strip()
        base_url = base_var.get().strip() if base_var is not None else prior.get("base_url", "")
        remember_shared_credentials(
            self._shared_credentials, provider_key, api_key, base_url)
        shared = self._shared_credentials.get(canonical) or {}
        self._credential_syncing = True
        try:
            for channel in ("simple", "llm", "ask", "omni", "stt", "zhipu_search"):
                if channel == source_channel:
                    continue
                other_key, other_api, other_base = self._credential_channel(channel)
                if other_api is None or canonical_provider_key(other_key) != canonical:
                    continue
                if other_api.get() != shared.get("api_key", ""):
                    other_api.set(shared.get("api_key", ""))
                if other_base is not None and other_base.get() != shared.get("base_url", ""):
                    other_base.set(shared.get("base_url", ""))
        finally:
            self._credential_syncing = False
        self._refresh_realtime_route_label()

    def _refresh_realtime_route_label(self) -> None:
        """显示实际的答案模型、天气数据源和热点搜索通道。"""
        if not hasattr(self, "_realtime_route_lbl"):
            return
        try:
            if not self._realtime_route_lbl.winfo_exists():
                return
        except Exception:
            return
        if (hasattr(self, "configuration_mode_var") and
                self.configuration_mode_var.get() == "simple"):
            profile = simple_provider_by_key(self._simple_provider_key)
            ready = bool(self.simple_api_key_var.get().strip())
            self._realtime_route_lbl.configure(
                text=(f"当前路由｜{profile['label']}｜{simple_route_text(self._simple_provider_key)}"
                      + ("" if ready else "｜尚未填写 API Key")),
                text_color=(theme.current("SUCCESS") if ready
                            else theme.current("WARNING")))
            return
        ask_entry = {
            "base_url": self.ask_base_url_var.get().strip(),
            "api_key": self.ask_api_key_var.get().strip(),
            "model": self.ask_model_var.get().strip(),
        }
        ask_ready = self.ask_llm_enabled_var.get() and all(ask_entry.values())
        if ask_ready:
            provider_key, entry = self._ask_provider_key, ask_entry
            fallback = ""
        else:
            provider_key = self._provider_key
            entry = {
                "base_url": self.refine_base_url_var.get().strip(),
                "api_key": self.refine_api_key_var.get().strip(),
                "model": self.refine_model_var.get().strip(),
            }
            fallback = "（专用接口未启用或不完整，已回退通用接口）" if self.ask_llm_enabled_var.get() else ""
        try:
            provider_name = provider_by_key(provider_key)[1]
        except Exception:
            provider_name = provider_key or "未配置"
        model_name = entry.get("model") or "未配置模型"

        if not self.realtime_tools_enabled_var.get():
            weather_route = search_route = "已关闭"
        else:
            weather_key = self.weather_provider_var.get()
            if weather_key == "qweather":
                weather_route = "和风天气" if (
                    self.qweather_api_host_var.get().strip()
                    and self.qweather_api_key_var.get().strip()) else "和风天气（配置不完整）"
            elif weather_key == "auto" and self.qweather_api_host_var.get().strip()                     and self.qweather_api_key_var.get().strip():
                weather_route = "和风天气（自动优先）"
            else:
                weather_route = "Open-Meteo（无需 Key）"

            native = RealtimeToolService.native_search_capability(provider_key, entry)
            if native == "aliyun":
                search_route = "阿里百炼原生搜索"
            elif native == "openai":
                search_route = "OpenAI web_search"
            elif ((provider_key == "zhipu" or "bigmodel.cn" in entry.get("base_url", "").lower())
                  and entry.get("api_key")):
                search_route = "智谱搜索（复用答案模型 Key）"
            elif self.zhipu_search_api_key_var.get().strip():
                search_route = "备用智谱搜索"
            else:
                search_route = "未配置"
        self._realtime_route_lbl.configure(
            text=(f"当前路由｜答案模型：{provider_name} / {model_name}{fallback}｜"
                  f"天气数据：{weather_route}｜热点搜索：{search_route}"),
            text_color=(theme.current("WARNING") if search_route == "未配置"
                        else theme.current("SUCCESS")),
        )

    def _current_tool_test_config(self, force_weather_provider: str = "") -> dict:
        """用设置页当前未保存的字段构造测试配置。"""
        config = dict(self.config)
        config.update({
            "realtime_tools_enabled": True,
            "weather_provider": force_weather_provider or self.weather_provider_var.get(),
            "qweather_api_host": self.qweather_api_host_var.get().strip(),
            "qweather_api_key": self.qweather_api_key_var.get().strip(),
            "zhipu_search_api_key": self.zhipu_search_api_key_var.get().strip(),
        })
        return config

    def _test_weather_connection(self, force_provider: str = "") -> None:
        """测试当前所选天气服务；和风按钮会强制验证和风 Host 与 Key。"""
        def test():
            config = self._current_tool_test_config(force_provider)
            if config.get("weather_provider") == "qweather" and (
                    not config.get("qweather_api_host") or not config.get("qweather_api_key")):
                return False, "请先填写和风 Host 与 Key"
            service = RealtimeToolService(_TransientToolCache(), config)
            try:
                prepared = service.prepare("北京天气", "custom", {})
                result = prepared.result
                if not result:
                    return False, "未触发天气服务"
                if result.error:
                    return False, str(result.error)[:100]
                source = result.sources[0].title if result.sources else "天气服务"
                return True, f"{source}连接正常"
            finally:
                service.close()

        self._run_test(self._weather_test_lbl, test)

    def _test_search_connection(self) -> None:
        """独立验证备用智谱 Web Search API，不借用指令模型密钥。"""
        def test():
            config = self._current_tool_test_config()
            if not config.get("zhipu_search_api_key"):
                return False, "请先填写备用智谱搜索 Key"
            service = RealtimeToolService(_TransientToolCache(), config)
            try:
                prepared = service.prepare("联网搜索 VoxAI 官方网站", "custom", {})
                result = prepared.result
                if not result:
                    return False, "未触发联网搜索"
                if result.error:
                    return False, str(result.error)[:100]
                return True, f"智谱搜索连接正常，返回 {len(result.sources)} 条来源"
            finally:
                service.close()

        self._run_test(self._search_test_lbl, test)

    def _test_stt(self) -> None:
        # 先把当前输入落回内存条目，测的就是界面上看到的这份配置
        self._stash_stt_fields(self._stt_provider_key)
        entry = dict(self._stt_providers.get(self._stt_provider_key) or {})
        key = self._stt_provider_key
        route_mode = self._network_route_mode()
        self._run_test(self._stt_test_lbl,
                       lambda: test_stt_connection(
                           key, entry, network_route_mode=route_mode))

    def _network_route_mode(self) -> str:
        combo = getattr(self, "network_route_combo", None)
        if combo is not None:
            return next((key for key, label in ROUTE_LABELS.items()
                         if label == combo.get()), "auto")
        return normalize_route_mode(self.config.get("network_route_mode", "auto"))

    def _test_llm(self) -> None:
        self._stash_provider_fields(self._provider_key)
        entry = dict(self._llm_providers.get(self._provider_key) or {})
        refiner = TextRefiner(base_url=entry.get("base_url", ""),
                              api_key=entry.get("api_key", ""),
                              model=entry.get("model", ""),
                              network_route_mode=self._network_route_mode())
        self._run_test(self._llm_test_lbl, refiner.test_connection)

    def _run_test(self, label, fn) -> None:
        """后台线程跑测试（界面不卡死），结果回主线程上屏"""
        label.configure(text=t("msg.testing"), text_color=theme.current("TEXT_MUTED"))

        def work():
            try:
                ok, msg = fn()
            except Exception as exc:
                ok, msg = False, f"测试失败：{exc}"

            def show():
                try:
                    label.configure(text=("✓ " if ok else "✗ ") + msg,
                                    text_color=theme.current("SUCCESS") if ok
                                    else theme.current("DANGER"))
                except Exception:
                    pass

            self._post_ui(show)

        threading.Thread(target=work, daemon=True).start()

    # ─── 热键冲突检测 ─────────────────────────────

    def _probe_hotkey(self, var) -> None:
        """试注册检测该热键当前是否可用；被占用时顺带推荐一个可用组合"""
        attr = next(a for a, (v, _l) in self._hotkey_probe_labels.items() if v is var)
        lbl = self._hotkey_probe_labels[attr][1]
        combo = var.get().strip()
        if not combo:
            lbl.configure(text=t("probe.invalid"), text_color=theme.WARNING)
            return
        if not self.probe_hotkey:
            lbl.configure(text="-", text_color=theme.TEXT_MUTED)
            return
        if self.probe_hotkey(combo):
            lbl.configure(text=t("probe.ok"), text_color=theme.SUCCESS)
            return
        suggest = self._suggest_hotkey()
        if suggest:
            lbl.configure(text=t("probe.taken") + " → " + suggest,
                          text_color=theme.WARNING)
        else:
            lbl.configure(text=t("probe.taken"), text_color=theme.DANGER)

    def _suggest_hotkey(self):
        """从候选组合里找第一个当前可用的（替代方案：Windows 无法查询占用方）"""
        if not self.probe_hotkey:
            return None
        for key in "jklmnuiophg":
            combo = f"ctrl+alt+{key}"
            if self.probe_hotkey(combo):
                return combo
        return None

    # ─── 供应商预设 ─────────────────────────────────

    def _stash_provider_fields(self, key: str) -> None:
        """把当前输入框内容存回指定供应商条目"""
        api_key = self.refine_api_key_var.get().strip()
        base_url = self.refine_base_url_var.get().strip()
        remember_shared_credentials(self._shared_credentials, key, api_key, base_url)
        self._llm_providers[key] = {
            "api_key": api_key, "base_url": base_url,
            "model": self.refine_model_var.get().strip(),
        }

    def _load_provider_fields(self, key: str) -> None:
        """载入指定供应商条目；没有则用预设默认"""
        entry = self._llm_providers.get(key)
        if not entry:
            _k, _label, url, model = provider_by_key(key)
            entry = {"api_key": "", "base_url": url, "model": model}
        entry = resolve_provider_entry(
            {"provider_credentials": self._shared_credentials}, key, entry)
        self._credential_syncing = True
        try:
            self.refine_api_key_var.set(entry.get("api_key", ""))
            self.refine_base_url_var.set(entry.get("base_url", ""))
            self.refine_model_var.set(entry.get("model", ""))
        finally:
            self._credential_syncing = False

    def _on_provider_change(self, label: str) -> None:
        new_key = key_by_label(label)
        # 先存当前，再切新的
        self._stash_provider_fields(self._provider_key)
        self._provider_key = new_key
        self._load_provider_fields(new_key)
        self._refresh_realtime_route_label()

    # ─── STT 供应商预设 ─────────────────────────────

    # 各 protocol 需要的字段（按此顺序显示）
    _STT_PROTOCOL_FIELDS = {
        "openai_audio": ("base_url", "api_key", "model"),
        "baidu": ("app_id", "api_key", "secret_key"),
        "dashscope": ("api_key", "model"),
    }

    def _refresh_model_status(self) -> None:
        try:
            root = getattr(self, "_preview_asr_root", None)
            if root is not None:
                files = preview_model_files(root, preview_model_key(self.model_var.get()))
                ready = all(file.is_file() for file in files)
                size = sum(file.stat().st_size for file in files) / 1_000_000 if ready else 0
                self.model_status_label.configure(text=(f"试用模型已预装 · {size:.0f} MB · 请选择本地识别并保存"
                                                        if ready else "试用模型缺失，请检查完整试用目录"))
                return
            name = self.model_var.get()
            active = (self.config.get("recognizer", "whisper") == "whisper"
                      and self.config.get("whisper_model_size", "small") == name)
            status = model_status(name, active=active)
            mb = status.size_bytes / 1048576
            labels = {
                "missing": "未下载",
                "partial": f"缓存不完整 · {mb:.0f} MB",
                "ready": f"已下载 · {mb:.0f} MB",
                "current": f"当前使用中 · {mb:.0f} MB",
                "downloading": "\u6b63\u5728\u4e0b\u8f7d",
                "deleting": "\u6b63\u5728\u5220\u9664",
            }
            self.model_status_label.configure(text=labels[status.state])
            self.model_download_btn.configure(text="重新下载" if status.ready else "下载/修复")
            self.model_delete_btn.configure(
                state="normal" if status.exists and not status.active else "disabled")
        except Exception as e:
            self.model_status_label.configure(text=f"状态读取失败: {e}")

    def _set_model_busy(self, busy: bool, text: str = "") -> None:
        state = "disabled" if busy else "normal"
        self.model_combo.configure(state=state)
        self.model_download_btn.configure(state=state)
        self.model_delete_btn.configure(state=state)
        if text:
            self.model_status_label.configure(text=text)

    def _download_model(self) -> None:
        name = self.model_var.get()
        set_model_operation(name, "downloading")
        self._set_model_busy(True, f"正在下载 {name}…")

        def work():
            error = ""
            try:
                download_local_model(name)
            except Exception as e:
                error = str(e)
            finally:
                set_model_operation(name, None)


            def finish():
                self._set_model_busy(False)
                self._refresh_model_status()
                if error:
                    messagebox.showerror("本地模型", f"下载失败：{error}", parent=self.window)
                else:
                    if self.on_local_model_ready:
                        self.on_local_model_ready(name)
                    messagebox.showinfo("本地模型", f"{name} 下载完成并已可用", parent=self.window)
            self._post_ui(finish)

        threading.Thread(target=work, daemon=True).start()

    def _delete_model(self) -> None:
        name = self.model_var.get()
        active_local = (self.config.get("recognizer", "whisper") == "whisper"
                        and self.config.get("whisper_model_size", "small") == name)
        if active_local:
            messagebox.showwarning(
                "本地模型", "该模型当前正在使用。请先切换到在线识别并保存设置，再删除。",
                parent=self.window)
            return
        if not messagebox.askyesno("删除本地模型", f"确定删除已下载的 {name} 模型？",
                                   parent=self.window):
            return
        set_model_operation(name, "deleting")
        self._set_model_busy(True, f"正在删除 {name}…")

        def work():
            error, freed = "", 0
            try:
                freed = delete_local_model(name)
            except Exception as e:
                error = str(e)
            finally:
                set_model_operation(name, None)


            def finish():
                self._set_model_busy(False)
                self._refresh_model_status()
                if error:
                    messagebox.showerror("本地模型", f"删除失败：{error}", parent=self.window)
                else:
                    messagebox.showinfo("本地模型", f"已删除 {name}，释放 {freed / 1048576:.0f} MB",
                                        parent=self.window)
            self._post_ui(finish)

        threading.Thread(target=work, daemon=True).start()

    def _on_pet_model_change(self, label: str) -> None:
        self.pet_model_var.set(self._pet_model_label_to_key[label])
        self._sync_ear_widgets()

    def _sync_ear_widgets(self) -> None:
        """耳朵样式子项仅 robot 模型显示（V2 主题自带耳朵与动画）"""
        show = self.pet_model_var.get() == "robot"
        for w in getattr(self, "_ear_widgets", []):
            if show:
                w.pack(side=tk.LEFT, padx=(0, 5))
            else:
                w.pack_forget()

    def _on_engine_change(self, label: str) -> None:
        for key, lab in self.RECOGNIZERS:
            if lab == label:
                self.engine_var.set(key)
                self._toggle_engine_fields(key)
                break

    def _toggle_engine_fields(self, engine_key: str) -> None:
        """本地模型管理始终显示，只按引擎切换在线供应商字段。"""
        if (hasattr(self, "configuration_mode_var") and
                self.configuration_mode_var.get() == "simple"):
            self._online_frame.pack_forget()
            self._refresh_model_status()
            return
        if engine_key == "online":
            self._online_frame.pack(fill=tk.X, before=self._device_frame)
            self._load_stt_fields(self._stt_provider_key)
        else:
            # 离开在线视图前暂存未保存编辑（从未加载过则自动跳过），切回不丢输入
            self._stash_stt_fields(self._stt_provider_key)
            self._online_frame.pack_forget()
        self._refresh_model_status()

    def _load_stt_fields(self, key: str) -> None:
        """载入指定 STT 供应商条目，并按其 protocol 显示所需字段"""
        _k, _label, protocol, def_url, def_model = stt_provider_by_key(key)
        entry = resolve_provider_entry(
            {"provider_credentials": self._shared_credentials}, key,
            self._stt_providers.get(key) or {})
        defaults = {"app_id": "", "api_key": "", "secret_key": "",
                    "base_url": def_url, "model": def_model}
        self._credential_syncing = True
        try:
            for tag, (row, var) in self._stt_rows.items():
                var.set(entry.get(tag, "") or defaults[tag])
                row.pack_forget()
        finally:
            self._credential_syncing = False
        for tag in self._STT_PROTOCOL_FIELDS.get(protocol, ()):  # 按固定顺序重排
            self._stt_rows[tag][0].pack(fill=tk.X, padx=10, pady=2)
        self._stt_fields_loaded = True

    def _stash_stt_fields(self, key: str) -> None:
        """把当前字段内容写回指定 STT 供应商条目（空字段一并写入，切换不丢已填内容）

        防护：在线字段区从未加载过（引擎=本地时 vars 全是空串）时不得写回，
        否则一次"什么都没碰"的保存就会把已存密钥清空。
        """
        if not getattr(self, "_stt_fields_loaded", False):
            return
        entry = {
            tag: var.get().strip() for tag, (_row, var) in self._stt_rows.items()
        }
        remember_shared_credentials(
            self._shared_credentials, key,
            entry.get("api_key", ""), entry.get("base_url", ""))
        self._stt_providers[key] = entry

    def _on_stt_provider_change(self, label: str) -> None:
        new_key = stt_key_by_label(label)
        # 先存当前，再切新的
        self._stash_stt_fields(self._stt_provider_key)
        self._stt_provider_key = new_key
        self._load_stt_fields(new_key)

    def _open_stt_help(self) -> None:
        """打开当前 STT 供应商的密钥申请页"""
        import webbrowser
        url = STT_HELP_URLS.get(self._stt_provider_key, "")
        if url:
            webbrowser.open(url)

    def _open_llm_help(self) -> None:
        """打开当前 LLM 供应商的密钥申请页"""
        import webbrowser
        url = LLM_HELP_URLS.get(self._provider_key, "")
        if url:
            webbrowser.open(url)

    # ─── 指令模式（F7）独立接口 ─────────────────────

    def _stash_ask_provider_fields(self, key: str) -> None:
        """把指令接口当前输入写回指定供应商条目"""
        api_key = self.ask_api_key_var.get().strip()
        base_url = self.ask_base_url_var.get().strip()
        remember_shared_credentials(self._shared_credentials, key, api_key, base_url)
        self._ask_providers[key] = {
            "api_key": api_key, "base_url": base_url,
            "model": self.ask_model_var.get().strip(),
        }

    def _load_ask_provider_fields(self, key: str) -> None:
        """载入指令接口指定供应商条目，空缺回退预设默认"""
        entry = self._ask_providers.get(key) or {}
        _k, _label, def_url, def_model = provider_by_key(key)
        entry = resolve_provider_entry(
            {"provider_credentials": self._shared_credentials}, key, entry)
        self._credential_syncing = True
        try:
            self.ask_api_key_var.set(entry.get("api_key", ""))
            self.ask_base_url_var.set(entry.get("base_url", "") or def_url)
            self.ask_model_var.set(entry.get("model", "") or def_model)
        finally:
            self._credential_syncing = False

    def _on_ask_provider_change(self, label: str) -> None:
        self._stash_ask_provider_fields(self._ask_provider_key)
        self._ask_provider_key = key_by_label(label)
        self._load_ask_provider_fields(self._ask_provider_key)
        self._refresh_realtime_route_label()

    def _open_ask_help(self) -> None:
        """打开指令接口当前供应商的密钥申请页"""
        import webbrowser
        url = LLM_HELP_URLS.get(self._ask_provider_key, "")
        if url:
            webbrowser.open(url)

    def _test_ask_llm(self) -> None:
        """指令接口连通性测试（先暂存当前输入，测的就是界面上看到的配置）"""
        self._stash_ask_provider_fields(self._ask_provider_key)
        entry = dict(self._ask_providers.get(self._ask_provider_key) or {})
        refiner = TextRefiner(base_url=entry.get("base_url", ""),
                              api_key=entry.get("api_key", ""),
                              model=entry.get("model", ""),
                              network_route_mode=self._network_route_mode())
        self._run_test(self._ask_test_lbl, refiner.test_connection)

    def _test_omni(self) -> None:
        """一体化音频通道测试（发真实音频，模态不支持也能测出来）"""
        self._stash_omni_provider_fields(self._omni_provider_key)
        entry = dict(self._omni_providers.get(self._omni_provider_key) or {})
        style = omni_provider_by_key(self._omni_provider_key)[5]
        refiner = TextRefiner(base_url=entry.get("base_url", ""),
                              api_key=entry.get("api_key", ""),
                              model=entry.get("model", ""),
                              audio_style=style,
                              network_route_mode=self._network_route_mode())
        self._run_test(self.omni_test_lbl, refiner.test_audio_connection)

    # ─── 一体化供应商字段暂存/载入 ─────────────────

    def _stash_omni_provider_fields(self, key: str) -> None:
        api_key = self.omni_api_key_var.get().strip()
        base_url = self.omni_base_url_var.get().strip()
        remember_shared_credentials(self._shared_credentials, key, api_key, base_url)
        self._omni_providers[key] = {
            "api_key": api_key, "base_url": base_url,
            "model": self.omni_model_var.get().strip(),
        }

    def _load_omni_provider_fields(self, key: str) -> None:
        """载入一体化供应商条目；aliyun_omni 回退旧扁平字段，其余回退预设默认"""
        entry = self._omni_providers.get(key) or {}
        _k, _label, def_url, def_model, _help, _style = omni_provider_by_key(key)
        legacy = self.config.get
        entry = dict(entry)
        entry.setdefault("api_key", legacy("omni_api_key", "") if key == "aliyun_omni" else "")
        entry.setdefault("base_url", legacy("omni_base_url", "") if key == "aliyun_omni" else "")
        entry = resolve_provider_entry(
            {"provider_credentials": self._shared_credentials}, key, entry)
        self._credential_syncing = True
        try:
            self.omni_api_key_var.set(entry.get("api_key") or "")
            self.omni_base_url_var.set(entry.get("base_url") or def_url)
            self.omni_model_var.set(
                entry.get("model") or (legacy("omni_model", "") if key == "aliyun_omni" else "") or def_model)
        finally:
            self._credential_syncing = False

    def _on_omni_provider_change(self, label: str) -> None:
        self._stash_omni_provider_fields(self._omni_provider_key)
        self._omni_provider_key = omni_key_by_label(label)
        self._load_omni_provider_fields(self._omni_provider_key)

    def _open_omni_help(self) -> None:
        """打开当前一体化供应商的密钥申请页"""
        import webbrowser
        url = OMNI_HELP_URLS.get(self._omni_provider_key, "")
        if url:
            webbrowser.open(url)

    def _optimize_preamble(self) -> None:
        """AI 优化一体化包头：弹窗写烦恼 → 当前 LLM 重写（保持输出契约语义）"""
        dlg = ctk.CTkToplevel(self.window)
        dlg.title(t("btn.ai_optimize_prompt"))
        dlg.transient(self.window)
        dlg.attributes("-topmost", True)
        self.window.update_idletasks()
        w, h = 400, 190
        x = self.window.winfo_rootx() + (self.window.winfo_width() - w) // 2
        y = self.window.winfo_rooty() + (self.window.winfo_height() - h) // 2
        dlg.geometry(f"{w}x{h}+{x}+{y}")
        ctk.CTkLabel(dlg, text=t("settings.pain_hint"), anchor="w",
                     font=("Microsoft YaHei", 10)).pack(fill=tk.X, padx=10, pady=(10, 2))
        box = ctk.CTkTextbox(dlg, font=("Microsoft YaHei", 10), wrap="word")
        box.pack(fill=tk.BOTH, expand=True, padx=10, pady=2)
        box.focus_set()
        btns = ctk.CTkFrame(dlg, fg_color="transparent")
        btns.pack(fill=tk.X, padx=10, pady=8)
        ctk.CTkButton(btns, text=t("btn.confirm"), width=80, height=24,
                      command=lambda: self._preamble_pain_confirm(dlg, box)).pack(side=tk.RIGHT, padx=(5, 0))
        ctk.CTkButton(btns, text=t("btn.cancel"), width=80, height=24,
                      command=dlg.destroy).pack(side=tk.RIGHT)
        dlg.bind("<Control-Return>", lambda e: self._preamble_pain_confirm(dlg, box))
        dlg.grab_set()

    # 包头优化的 meta 提示词：保持"音频是数据、只出结果、不对话"的契约不变
    _PREAMBLE_OPT_META = (
        "你是提示词工程专家。用户会给你一段「一体化语音模型包头提示词」"
        "（作用：告诉模型音频是待处理数据、只输出最终结果、不闲聊不解释），"
        "以及他在使用中的烦恼。请重写这段提示词：保持上述核心契约不变，"
        "针对烦恼做定向改进。只输出新提示词本身，不要解释、不要加前后缀、"
        "不要用引号或代码块包裹。"
    )

    def _preamble_pain_confirm(self, dlg, box) -> None:
        pain = box.get("1.0", "end").strip()
        dlg.destroy()
        if not pain:
            messagebox.showinfo(t("settings.title"), t("msg.enter_pain"), parent=self.window)
            return
        current = self.omni_preamble_box.get("1.0", "end").strip()
        errors = []
        refiner = TextRefiner(
            base_url=self.refine_base_url_var.get(),
            api_key=self.refine_api_key_var.get(),
            model=self.refine_model_var.get(),
            status_callback=errors.append,
            network_route_mode=self._network_route_mode())
        self.preamble_opt_btn.configure(text=t("msg.optimizing"), state="disabled")

        def work():
            user = (f"【当前提示词】\n{current}\n\n【使用烦恼】\n{pain}")
            result = refiner._chat(self._PREAMBLE_OPT_META, user)
            self.window.after(0, lambda: self._preamble_opt_done(result, errors))

        threading.Thread(target=work, daemon=True).start()

    def _preamble_opt_done(self, result, errors) -> None:
        self.preamble_opt_btn.configure(text=t("btn.ai_optimize_prompt"), state="normal")
        if result:
            self.omni_preamble_box.delete("1.0", "end")
            self.omni_preamble_box.insert("1.0", result)
        else:
            reason = errors[-1] if errors else ""
            messagebox.showwarning(
                t("settings.title"),
                f"{t('msg.optimize_failed')}: {reason}" if reason else t("msg.optimize_failed"),
                parent=self.window)

    # ─── 模式管理：行渲染 / 添加 / 移除 ─────────────

    def _render_mode_rows(self) -> None:
        """重绘模式行：≤6 行单列，>6 行双列"""
        for w in self._mode_rows_area.winfo_children():
            w.destroy()
        rows = self._mode_rows
        two_col = len(rows) > 6
        half = (len(rows) + 1) // 2 if two_col else len(rows) or 1
        columns = []
        for _ in range(2 if two_col else 1):
            col = ctk.CTkFrame(self._mode_rows_area, fg_color="transparent")
            col.pack(side=tk.LEFT, fill=tk.X, expand=True)
            columns.append(col)
        for i, r in enumerate(rows):
            parent = columns[i // half] if two_col else columns[0]
            row = ctk.CTkFrame(parent, fg_color="transparent")
            row.pack(fill=tk.X, padx=2, pady=1)
            tag = "内置" if r["kind"] == "builtin" else "自定义"
            ctk.CTkLabel(row, text=tag, width=40, anchor="w",
                         font=("Microsoft YaHei", 9),
                         text_color=theme.current("TEXT_MUTED")).pack(side=tk.LEFT)
            placeholder = r["name"] if r["kind"] == "builtin" else "模式名称"
            ctk.CTkEntry(row, textvariable=r["name_var"], width=110,
                         placeholder_text=placeholder).pack(side=tk.LEFT, padx=4)
            ctk.CTkButton(row, text="移除", width=44, height=22,
                          fg_color="#555555", hover_color="#444444",
                          command=lambda rr=r: self._remove_mode_row(rr)).pack(side=tk.LEFT)

    def _remove_mode_row(self, target) -> None:
        self._mode_rows = [r for r in self._mode_rows if r is not target]
        if target["kind"] == "builtin":
            self._prof_name_vars.pop(target["name"], None)
        else:
            self._custom_professions = [
                e for e in self._custom_professions if e["name"] != target["name"]]
        self._render_mode_rows()
        self._refresh_prompt_type_items()

    def _add_mode_dialog(self) -> None:
        if len(self._mode_rows) >= MAX_MODES:
            messagebox.showinfo(t("settings.title"),
                                f"模式数量已达上限 {MAX_MODES} 个", parent=self.window)
            return
        present = {r["name"] for r in self._mode_rows}
        remaining = [n for n in PROFESSIONS if n not in present]

        dlg = ctk.CTkToplevel(self.window)
        dlg.title("添加模式")
        center_child(dlg, self.window, 300, 330)
        theme.apply_titlebar_mode(dlg)
        dlg.grab_set()

        if remaining:
            ctk.CTkLabel(dlg, text="内置模式：", anchor="w").pack(anchor="w", padx=12, pady=(10, 2))
            grid = ctk.CTkFrame(dlg, fg_color="transparent")
            grid.pack(fill=tk.X, padx=12)
            names_map = self.config.get("profession_names", {})
            for i, name in enumerate(remaining):
                ctk.CTkButton(grid, text=display_name(name, names_map),
                              width=110, height=26,
                              command=lambda n=name: self._add_builtin_mode(n, dlg)).grid(
                    row=i // 2, column=i % 2, padx=3, pady=3)
        ctk.CTkLabel(dlg, text="自定义（AI 按名称自动生成提示词）：",
                     anchor="w").pack(anchor="w", padx=12, pady=(12, 2))
        name_var = ctk.StringVar()
        ctk.CTkEntry(dlg, textvariable=name_var, width=240,
                     placeholder_text="如：嵌入式工程师、客服、主播").pack(padx=12)
        gen_btn = ctk.CTkButton(dlg, text="生成并添加", width=110, height=26,
                                command=lambda: self._add_custom_mode(dlg, name_var, gen_btn))
        gen_btn.pack(pady=10)

    def _add_builtin_mode(self, name: str, dlg) -> None:
        if len(self._mode_rows) >= MAX_MODES:
            messagebox.showinfo(t("settings.title"),
                                f"模式数量已达上限 {MAX_MODES} 个", parent=dlg)
            return
        var = ctk.StringVar(value=display_name(name, self.config.get("profession_names", {})))
        self._mode_rows.append({"kind": "builtin", "name": name, "name_var": var})
        self._prof_name_vars[name] = var
        self._render_mode_rows()
        self._refresh_prompt_type_items()
        dlg.destroy()

    def _add_custom_mode(self, dlg, name_var, btn) -> None:
        """自定义模式：按名称让 LLM 自动生成场景提示词（免手写）"""
        name = name_var.get().strip()
        if not name:
            return
        if name in PROFESSIONS or any(r["name"] == name for r in self._mode_rows):
            messagebox.showwarning(t("settings.title"), "已存在同名模式", parent=dlg)
            return
        if len(self._mode_rows) >= MAX_MODES:
            messagebox.showinfo(t("settings.title"),
                                f"模式数量已达上限 {MAX_MODES} 个", parent=dlg)
            return
        btn.configure(state="disabled", text="生成中…")
        refiner = TextRefiner(
            base_url=self.refine_base_url_var.get(),
            api_key=self.refine_api_key_var.get(),
            model=self.refine_model_var.get(),
            network_route_mode=self._network_route_mode())
        system = CUSTOM_MODE_PROMPT_TEMPLATE.replace("{scene}", name)

        def work():
            prompt = refiner._chat(system, f"场景名：{name}")
            self._post_ui(lambda: finish(prompt))

        def finish(prompt):
            self._custom_professions.append(
                {"name": name, "prompt": (prompt or "").strip(), "visible": True})
            self._mode_rows.append({"kind": "custom", "name": name,
                                    "name_var": ctk.StringVar(value=name)})
            self._render_mode_rows()
            self._refresh_prompt_type_items()
            try:
                dlg.destroy()
            except Exception:
                pass
            if not prompt:
                messagebox.showwarning(
                    t("settings.title"),
                    "提示词生成失败（LLM 未配置或网络异常），已添加空白提示词，"
                    "可在下方提示词页选择该模式手动编辑", parent=self.window)

        threading.Thread(target=work, daemon=True).start()

    # ─── 提示词下拉 ─────────────────────────────────

    def _build_prompt_type_items(self):
        items = [
            ("refine", "整理提示词"),
            ("translate", "翻译提示词（{lang}=目标语言）"),
            ("ask", "指令提示词"),
        ]
        items += [(f"prof:{n}", f"模式-{self._live_prof_name(n)}") for n in PROFESSIONS]
        items += [(f"prof:{e['name']}", f"模式-{e['name']}·自定义")
                  for e in getattr(self, "_custom_professions", [])]
        return items

    def _live_prof_name(self, name: str) -> str:
        """模式显示名：优先取名称编辑框的实时值（改名未保存也生效），否则配置映射"""
        var = self._prof_name_vars.get(name)
        if var is not None and var.get().strip():
            return var.get().strip()
        return display_name(name, self.config.get("profession_names", {}))

    def _refresh_prompt_type_items(self, _event=None) -> None:
        """下拉展开前重建选项：模式改名后（未保存）也能立即显示新名"""
        current_key = self._prompt_type_key
        self._prompt_type_items = self._build_prompt_type_items()
        self.prompt_type_combo.configure(
            values=[label for _, label in self._prompt_type_items])
        for key, label in self._prompt_type_items:
            if key == current_key:
                self.prompt_type_combo.set(label)
                break

    def _prompt_default(self, key: str) -> str:
        if key == "refine":
            return TextRefiner.DEFAULT_REFINE_PROMPT
        if key == "translate":
            return TextRefiner.DEFAULT_TRANSLATE_PROMPT
        if key == "ask":
            return TextRefiner.DEFAULT_ASK_PROMPT
        if key.startswith("prof:"):
            return PROF_DEFAULT_PROMPTS.get(key[5:], "")
        return ""

    def _prompt_current(self, key: str) -> str:
        """该类型当前生效内容（自定义优先，否则默认）"""
        if key in self._prompt_stash:
            return self._prompt_stash[key]
        if key == "refine":
            return self.config.get("refine_prompt") or self._prompt_default(key)
        if key == "translate":
            return self.config.get("translate_prompt") or self._prompt_default(key)
        if key == "ask":
            return self.config.get("ask_prompt") or self._prompt_default(key)
        if key.startswith("prof:"):
            name = key[5:]
            # 自定义模式：提示词存 custom_professions，不回退内置默认
            for e in getattr(self, "_custom_professions", []):
                if e["name"] == name:
                    return e["prompt"] or self._prompt_default(key)
            customs = self.config.get("profession_prompts", {})
            return customs.get(name) or self._prompt_default(key)
        return ""

    def _load_prompt_box(self, key: str) -> None:
        self.prompt_box.delete("1.0", "end")
        self.prompt_box.insert("1.0", self._prompt_current(key))

    def _stash_prompt_box(self) -> None:
        self._prompt_stash[self._prompt_type_key] = self.prompt_box.get("1.0", "end").strip()

    def _on_prompt_type_change(self, label: str) -> None:
        self._stash_prompt_box()
        for key, lab in self._prompt_type_items:
            if lab == label:
                self._prompt_type_key = key
                self.prompt_type_combo.set(label)
                break
        self._load_prompt_box(self._prompt_type_key)

    def _reset_prompt_box(self) -> None:
        self.prompt_box.delete("1.0", "end")
        self.prompt_box.insert("1.0", self._prompt_default(self._prompt_type_key))

    def _insert_recommended_prompt(self) -> None:
        """插入该模式的推荐提示词（可再编辑）；仅对模式类提示词有效"""
        key = self._prompt_type_key
        content = RECOMMENDED_PROMPTS.get(key[5:], "") if key.startswith("prof:") else ""
        if not content:
            messagebox.showinfo(t("settings.title"), t("msg.no_recommended_prompt"), parent=self.window)
            return
        self.prompt_box.delete("1.0", "end")
        self.prompt_box.insert("1.0", content)

    def _copy_prompt_template(self) -> None:
        """Copy an expert request containing the current prompt and local evidence."""
        self._stash_prompt_box()
        key = self._prompt_type_key
        scene, typical = "", ""
        if key.startswith("prof:"):
            name = key[5:]
            typical = MODE_TYPICAL_CONTENT.get(name, "")
            names_map = self.config.get("profession_names", {})
            scene = display_name(name, names_map)
        current = self.prompt_box.get("1.0", "end-1c").strip()
        rows = self.config.get("_correction_prompt_context", []) or []
        evidence = "\n".join(
            f"- {row.get('wrong')} → {row.get('corrected')}；命中 {row.get('hits', 0)} 次；"
            f"确认 {row.get('confirms', 0)} 次"
            for row in rows) or "- 暂无高频纠错记录，请根据我补充的问题描述优化。"
        request = (
            build_prompt_request(key, scene, typical)
            + "\n\n当前场景/功能：" + (scene or key)
            + "\n当前完整提示词：\n---\n" + current + "\n---"
            + "\n本地纠错证据：\n" + evidence
            + "\n问题描述：请重点降低上述识别错误，同时保持原提示词已有要求。"
            + "\n只返回可追加到原提示词末尾的增量规则，不要重写或省略原提示词，不要解释。")
        try:
            import pyperclip
            pyperclip.copy(request)
            messagebox.showinfo(t("settings.title"), t("msg.copied"), parent=self.window)
        except Exception:
            pass

    def _compile_prompt_preview(self) -> str:
        key = self._prompt_type_key
        if key.startswith("prof:"):
            task = "refine"
            function_display = self._prompt_current("refine")
            scene_key = key
        else:
            task = key
            function_display = self._prompt_current(key)
            scene_key = f"prof:{self.config.get('scene', '通用')}"
        function_display = function_display.strip() or self._prompt_default(task)
        name = scene_key[5:]
        scene_config = {**self.config, "custom_professions": getattr(
            self, "_custom_professions", self.config.get("custom_professions", []))}
        scene_display = get_profession_prompt(name, {name: self._prompt_current(scene_key)}, scene_config)
        target = self.translate_target_var.get() if task == "translate" else ""
        if task == "translate":
            target = LANG_NAMES.get(target.lower(), target)
            function_display = function_display.replace("{lang}", target)
        return TextRefiner.compile_transmission_prompt(
            task, function_display, scene_display, target)

    def _show_transmission_prompt(self) -> None:
        """预览和实际模型请求采用相同的场景展开规则。"""
        self._stash_prompt_box()
        transmitted = self._compile_prompt_preview()

        dlg = ctk.CTkToplevel(self.window)
        dlg.title("本地与在线共用的提示词")
        dlg.transient(self.window)
        center_child(dlg, self.window, 620, 430)
        ctk.CTkLabel(
            dlg, text="下方是两种引擎共用的内容；实际发送时可附加相应的输出检查，工具权限不变。",
            anchor="w", justify="left", wraplength=560).pack(fill=tk.X, padx=12, pady=(12, 4))
        box = ctk.CTkTextbox(dlg, wrap="word", font=("Consolas", 11))
        box.pack(fill=tk.BOTH, expand=True, padx=12, pady=4)
        box.insert("1.0", transmitted)
        box.configure(state="disabled")
        ctk.CTkButton(dlg, text="关闭", width=80, command=dlg.destroy).pack(pady=10)
        theme.apply_titlebar_mode(dlg)
        dlg.grab_set()
        dlg.after_idle(dlg.focus_force)

    def _prompt_export_snapshot(self, all_prompts: bool) -> dict:
        """Build an export snapshot including unsaved prompt editor values."""
        self._stash_prompt_box()
        keys = ([key for key, _label in self._prompt_type_items]
                if all_prompts else [self._prompt_type_key])
        updates = {}
        for key in keys:
            value = self._prompt_current(key).strip()
            if value:
                updates[key] = value
        snapshot = apply_prompt_updates(
            self.config,
            PromptUpgrade("settings export", APP_BUILD, updates, True),
        )
        if all_prompts and hasattr(self, "omni_preamble_box"):
            preamble = self.omni_preamble_box.get("1.0", "end-1c").strip()
            if preamble:
                snapshot["omni_preamble"] = preamble
        return snapshot

    def _open_prompt_export(self) -> None:
        """Choose a single prompt or the complete prompt set for export."""
        current_label = next(
            (label for key, label in self._prompt_type_items
             if key == self._prompt_type_key), self._prompt_type_key)
        dlg = ctk.CTkToplevel(self.window)
        dlg.title("导出提示词")
        dlg.transient(self.window)
        center_child(dlg, self.window, 500, 270)
        ctk.CTkLabel(
            dlg,
            text=("导出文件只包含提示词，不包含模型、URL、开关或 API Key。\n"
                  "之后可在设置页底部点击“导入配置”导入，只会更新文件中存在的提示词。"),
            justify="left", anchor="w", wraplength=460,
        ).pack(fill=tk.X, padx=18, pady=(18, 14))
        current_btn = ctk.CTkButton(
            dlg, height=34,
            text=f"导出当前单个：{current_label}",
            command=lambda: self._export_prompt_scope(dlg, False),
        )
        current_btn.pack(fill=tk.X, padx=38, pady=5)
        ctk.CTkButton(
            dlg, height=34,
            text="导出全部提示词（含 Omni、场景和自定义模式）",
            command=lambda: self._export_prompt_scope(dlg, True),
        ).pack(fill=tk.X, padx=38, pady=5)
        ctk.CTkButton(
            dlg, text="取消", width=88, fg_color="transparent",
            border_width=1, text_color=theme.current("TEXT_PRIMARY"),
            command=dlg.destroy,
        ).pack(pady=(9, 12))
        self._prompt_export_dlg = dlg
        self._prompt_export_current_btn = current_btn
        theme.apply_titlebar_mode(dlg)
        dlg.grab_set()

    def _export_prompt_scope(self, dlg: ctk.CTkToplevel,
                             all_prompts: bool) -> None:
        selected = None if all_prompts else self._prompt_type_key
        snapshot = self._prompt_export_snapshot(all_prompts)
        try:
            dlg.grab_release()
        except Exception:
            pass
        dlg.destroy()
        scope_name = "all" if all_prompts else "single"
        path = filedialog.asksaveasfilename(
            parent=self.window, title="导出 VoxAI 提示词",
            defaultextension=".json",
            initialfile=f"VoxAI-prompts-{scope_name}-{APP_BUILD}.json",
            filetypes=[("VoxAI 提示词", "*.json"), ("JSON", "*.json")],
        )
        if not path:
            return
        try:
            summary = export_prompt_package(snapshot, path, selected_key=selected)
            messagebox.showinfo(
                "提示词导出完成",
                f"已导出 {summary.target_count} 项提示词。\n\n"
                "文件不包含模型、URL、开关和 API Key；"
                "可从设置底部的“导入配置”重新导入。",
                parent=self.window,
            )
        except (PromptUpgradeError, OSError) as exc:
            messagebox.showerror(
                "提示词导出失败", str(exc), parent=self.window)

    def _optimize_prompt(self) -> None:
        """AI 优化提示词：弹窗输入烦恼（多行可见全部文字），确认后发给 LLM 重写"""
        dlg = ctk.CTkToplevel(self.window)
        dlg.title(t("btn.ai_optimize_prompt"))
        center_child(dlg, self.window, 400, 190)

        ctk.CTkLabel(dlg, text=t("settings.pain_hint"), anchor="w",
                     font=("Microsoft YaHei", 10)).pack(fill=tk.X, padx=10, pady=(10, 2))
        box = ctk.CTkTextbox(dlg, font=("Microsoft YaHei", 10), wrap="word")
        box.pack(fill=tk.BOTH, expand=True, padx=10, pady=2)
        box.focus_set()
        btns = ctk.CTkFrame(dlg, fg_color="transparent")
        btns.pack(fill=tk.X, padx=10, pady=8)
        ctk.CTkButton(btns, text=t("btn.confirm"), width=80, height=24,
                      command=lambda: self._pain_confirm(dlg, box)).pack(side=tk.RIGHT, padx=(5, 0))
        ctk.CTkButton(btns, text=t("btn.cancel"), width=80, height=24,
                      command=dlg.destroy).pack(side=tk.RIGHT)
        dlg.bind("<Control-Return>", lambda e: self._pain_confirm(dlg, box))
        dlg.grab_set()  # 模态：关掉之前不操作设置窗口
        self._pain_dlg = dlg
        self._pain_box = box

    def _pain_confirm(self, dlg: ctk.CTkToplevel, box: ctk.CTkTextbox) -> None:
        """弹窗确认：取烦恼 → 关窗 → 按钮转"优化中…" → 后台调 LLM"""
        pain = box.get("1.0", "end").strip()
        dlg.destroy()
        if not pain:
            messagebox.showinfo(t("settings.title"), t("msg.enter_pain"), parent=self.window)
            return
        current = self.prompt_box.get("1.0", "end").strip()
        errors = []
        refiner = TextRefiner(
            base_url=self.refine_base_url_var.get(),
            api_key=self.refine_api_key_var.get(),
            model=self.refine_model_var.get(),
            status_callback=errors.append,
            network_route_mode=self._network_route_mode(),
        )
        self.optimize_btn.configure(text=t("msg.optimizing"), state="disabled")

        def work():
            result = refiner.optimize_prompt(current, pain)
            # 回到 UI 线程落结果
            self._post_ui(lambda: self._optimize_done(result, errors))

        threading.Thread(target=work, daemon=True).start()

    def _optimize_done(self, result: Optional[str], errors: list) -> None:
        self.optimize_btn.configure(text=t("btn.ai_optimize_prompt"), state="normal")
        if result:
            self.prompt_box.delete("1.0", "end")
            self.prompt_box.insert("1.0", result)
            self._stash_prompt_box()   # 同步进暂存，切类型/保存时不丢
        else:
            reason = errors[-1] if errors else ""
            messagebox.showwarning(
                t("settings.title"),
                f"{t('msg.optimize_failed')}: {reason}" if reason else t("msg.optimize_failed"),
                parent=self.window)

    @staticmethod
    def _safe_int(value, default, minimum, maximum):
        try:
            number = int(str(value).strip())
        except (TypeError, ValueError):
            number = default
        return max(minimum, min(maximum, number))

    def _save(self) -> None:
        if getattr(self, "_startup_save_pending", False):
            return
        if getattr(self, "_startup_read_pending", False):
            messagebox.showinfo("设置", "正在读取 Windows 自启动状态，请稍后再保存。", parent=self.window)
            return
        # 热键查重：四键不允许重复，重复则中止保存
        combos = [self.hotkey_var.get().strip(), self.hotkey_translate_var.get().strip(),
                  self.hotkey_refine_var.get().strip(), self.hotkey_ask_var.get().strip()]
        nonempty = [c for c in combos if c]
        if len(set(nonempty)) != len(nonempty):
            messagebox.showwarning(t("settings.title"), t("msg.hotkey_dup"), parent=self.window)
            return

        try:
            pet_updates = self.pet_assistant_panel.collect()
            steward_panel = getattr(self, "steward_defaults_panel", None)
            steward_updates = steward_panel.collect() if steward_panel is not None else None
            pet_size = int(round(float(self.pet_size_var.get())))
            hud_font_size = max(
                11, min(45, int(float(self.hud_font_size_var.get()))))
            hud_base_height_ratio = max(
                0.035, min(0.095,
                           float(self.hud_base_height_var.get()) / 100.0))
            hud_max_width_ratio = max(
                0.30, min(0.90,
                          float(self.hud_max_width_var.get()) / 100.0))
            hud_max_height_ratio = max(
                0.04, min(0.10,
                          float(self.hud_max_height_var.get()) / 100.0))
            long_segment_minutes = max(
                0.5, min(5.0, float(
                    self.long_recording_segment_minutes_var.get() or 3.0)))
        except (ValueError, TypeError) as exc:
            messagebox.showerror("设置", str(exc), parent=self.window)
            return

        # 获取引擎 key
        engine_key = self.engine_var.get()
        for key, label in self.RECOGNIZERS:
            if label == self.engine_combo.get():
                engine_key = key
                break

        new_config = {
            "text_processing_engine": next(
                (key for key, label in TEXT_ENGINE_LABELS.items()
                 if self.text_processing_combo.get() == label), "online"),
            "command_processing_engine": next(
                (key for key, label in COMMAND_ENGINE_LABELS.items()
                 if self.command_processing_combo.get() == label), "inherit"),
            "network_route_mode": self._network_route_mode(),
            "autostart_enabled": bool(self.autostart_var.get()),
            "window_close_action": next(
                (key for key, label in CLOSE_ACTION_LABELS.items()
                 if label == self.window_close_combo.get()), "ask"),
            "ui_lang": self.ui_lang_var.get(),
            "configuration_mode": self.configuration_mode_var.get(),
            "simple_provider": self._simple_provider_key,
            "simple_profile_version": 2,
            "theme_mode": self.theme_mode_var.get(),
            "hud_position": self.hud_position_var.get(),
            "hud_font_size": hud_font_size,
            "hud_base_height_ratio": round(hud_base_height_ratio, 3),
            "hud_max_width_ratio": round(hud_max_width_ratio, 3),
            "hud_max_height_ratio": round(hud_max_height_ratio, 3),
            "popup_opacity": round(self.popup_opacity_var.get(), 2),
            "sound_feedback": self.sound_feedback_var.get(),
            "correction_homophone_enabled": self.homophone_enabled_var.get(),
            "pet_model": self.pet_model_var.get(),
            "pet_ear_style": self.ear_style_var.get(),
            "pet_size": max(FloatingWindow.MIN_SIZE, min(FloatingWindow.MAX_SIZE, pet_size)),
            "hotkey": self.hotkey_var.get().strip(),
            "hotkey_translate": self.hotkey_translate_var.get().strip(),
            "hotkey_refine": self.hotkey_refine_var.get().strip(),
            "hotkey_ask": self.hotkey_ask_var.get().strip(),
            "recognizer": engine_key,
            "whisper_model_size": (preview_model_key(self.model_var.get())
                                   if getattr(self, "_preview_asr_root", None) else self.model_var.get()),
            "audio_device": self.device_var.get(),
            "ignore_system_audio": self.ignore_system_audio_var.get(),
            "long_recording_enabled": self.long_recording_enabled_var.get(),
            "long_recording_segment_minutes": long_segment_minutes,
            "long_recording_modes": [
                item.strip() for item in self.long_recording_modes_var.get()
                .replace("，", ",").replace("、", ",").split(",")
                if item.strip()],
            "long_recording_keep_audio": self.long_recording_keep_audio_var.get(),
            "auto_input": self.auto_input_var.get(),
            "edit_before_input": self.edit_before_input_var.get(),
            "copy_result_clipboard": self.copy_clipboard_var.get(),
            "wechat_reliable_input": self.wechat_reliable_input_var.get(),
            "omni_enabled": self.omni_enabled_var.get(),
            "omni_base_url": self.omni_base_url_var.get().strip(),
            "omni_api_key": self.omni_api_key_var.get().strip(),
            "omni_model": self.omni_model_var.get().strip(),
            "refine_enabled": self.refine_enabled_var.get(),
            "translate_target": self.translate_target_var.get().strip(),
            "ask_conversation_enabled": False,
            "ask_context_budget": self._safe_int(self.ask_context_budget_var.get(), 5500, 1200, 30000),
            "ask_recent_turns": self._safe_int(self.ask_recent_turns_var.get(), 6, 1, 20),
            "memory_write_policy": "confirm",
            "prompt_cache_mode": "auto" if self.prompt_cache_enabled_var.get() else "off",
            "realtime_tools_enabled": False,
            "web_search_provider": "off",
            "weather_provider": "open_meteo",
            "qweather_api_host": self.qweather_api_host_var.get().strip(),
            "qweather_api_key": self.qweather_api_key_var.get().strip(),
            "zhipu_search_api_key": self.zhipu_search_api_key_var.get().strip(),
            "ask_popup_ms": 8000,
        }
        new_config.update(pet_updates)
        if steward_updates is not None:
            new_config[STEWARD_MEDIA_CONFIG_KEY] = steward_updates
            new_config.update(steward_panel.collect_voice())
            new_config.update(steward_panel.collect_online())

        # 一体化供应商：stash 当前字段并写回（各家独立记忆）
        self._stash_omni_provider_fields(self._omni_provider_key)
        new_config["omni_provider"] = self._omni_provider_key
        new_config["omni_providers"] = self._omni_providers

        # 供应商：先把当前输入框内容stash，再写回全部供应商配置
        self._stash_provider_fields(self._provider_key)
        new_config["llm_provider"] = self._provider_key
        new_config["llm_providers"] = self._llm_providers
        active_entry = self._llm_providers.get(self._provider_key, {})
        new_config["refine_base_url"] = active_entry.get("base_url", "")
        new_config["refine_api_key"] = active_entry.get("api_key", "")
        new_config["refine_model"] = active_entry.get("model", "")

        # 指令模式（F7）独立接口：stash 当前字段并写回
        self._stash_ask_provider_fields(self._ask_provider_key)
        new_config["ask_llm_enabled"] = self.ask_llm_enabled_var.get()
        new_config["ask_provider"] = self._ask_provider_key
        new_config["ask_providers"] = self._ask_providers

        # 一体化包头：与内置默认一致时存空串（=使用默认）
        preamble = self.omni_preamble_box.get("1.0", "end").strip()
        new_config["omni_preamble"] = (
            "" if preamble == TextRefiner.DEFAULT_OMNI_PREAMBLE else preamble)

        # STT 供应商：stash 当前字段并写回
        self._stash_stt_fields(self._stt_provider_key)
        new_config["stt_provider"] = self._stt_provider_key
        new_config["stt_providers"] = self._stt_providers

        # 提示词：stash 当前编辑框，逐项写回（与默认一致存空串）
        self._stash_prompt_box()

        # 模式管理：行列表 → 可见内置子集 + 改名映射 + 自定义模式（先算出，供提示词回写）
        new_config["professions_visible"] = [
            r["name"] for r in self._mode_rows if r["kind"] == "builtin"]
        new_config["profession_names"] = {
            r["name"]: r["name_var"].get().strip()
            for r in self._mode_rows if r["kind"] == "builtin"
            and r["name_var"].get().strip() not in ("", r["name"])
        }
        customs = []
        for r in self._mode_rows:
            if r["kind"] != "custom":
                continue
            new_name = r["name_var"].get().strip() or r["name"]
            entry = next((e for e in self._custom_professions
                          if e["name"] == r["name"]), {})
            customs.append({"name": new_name,
                            "prompt": entry.get("prompt", ""),
                            "visible": True})
        custom_names = {e["name"] for e in customs}

        for key in ("refine", "translate", "ask"):
            content = self._prompt_stash.get(key) or self._prompt_current(key)
            new_config[f"{key}_prompt"] = "" if content == self._prompt_default(key).strip() else content
        profession_prompts = {}
        for key, _label in self._prompt_type_items:
            if not key.startswith("prof:"):
                continue
            name = key[5:]
            content = self._prompt_stash.get(key)
            if name in custom_names:
                # 自定义模式提示词：编辑过就回写 custom_professions（不入内置映射）
                if content is not None:
                    for e in customs:
                        if e["name"] == name:
                            e["prompt"] = content
                continue
            if content is None:
                content = self.config.get("profession_prompts", {}).get(name, "")
            if content and content != self._prompt_default(key).strip():
                profession_prompts[name] = content
        new_config["profession_prompts"] = profession_prompts
        new_config["custom_professions"] = customs
        simple_profile = simple_provider_by_key(self._simple_provider_key)
        remember_shared_credentials(
            self._shared_credentials, self._simple_provider_key,
            self.simple_api_key_var.get(), simple_profile["credential_base_url"])
        propagate_shared_credentials(new_config, self._shared_credentials)

        try:
            self.pet_assistant_panel.commit_binding()
        except OSError as exc:
            messagebox.showerror("宠物助手设置", f"软件绑定保存失败：{exc}", parent=self.window)
            return

        self._save_startup_preferences(new_config)

    def _save_startup_preferences(self, new_config) -> None:
        """Task Scheduler work stays off the recording/animation UI thread."""
        if asr_preview_root() is not None or self._startup_read_error is not None:
            new_config.pop("autostart_enabled", None)
            self.on_save(new_config)
            self._close()
            return
        self._startup_save_pending = True
        self.autostart_switch.configure(state="disabled")

        def finish(error):
            self._startup_save_pending = False
            self.autostart_switch.configure(state="normal")
            if error:
                messagebox.showerror("开机自启动", f"自启动设置未保存：{error}", parent=self.window)
                return
            self.on_save(new_config)
            self._close()

        def worker():
            try:
                StartupRegistration().set_enabled(new_config["autostart_enabled"])
                error = None
            except OSError as exc:
                error = str(exc)
            self._post_ui(lambda: finish(error))

        threading.Thread(target=worker, name="VoxAI-StartupSave", daemon=True).start()

    def _build_startup_controls(self, parent) -> None:
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill=tk.X, padx=10, pady=8)
        self.autostart_var = tk.BooleanVar(master=self.window, value=False)
        self.autostart_switch = ctk.CTkSwitch(
            row, text="开机自启动", variable=self.autostart_var)
        self.autostart_switch.pack(side=tk.LEFT, padx=(0, 20))
        ctk.CTkLabel(row, text="关闭主窗口时").pack(side=tk.LEFT, padx=(0, 6))
        self.window_close_combo = ctk.CTkComboBox(
            row, values=list(CLOSE_ACTION_LABELS.values()), width=175, state="readonly")
        self.window_close_combo.pack(side=tk.LEFT)
        self.startup_status_label = ctk.CTkLabel(
            parent, text="读取自启动状态…", text_color=theme.current("TEXT_MUTED"),
            font=("Microsoft YaHei", 11))
        self.startup_status_label.pack(anchor="w", padx=10, pady=(0, 4))
        self.refresh_startup_preferences(self.config)

    def refresh_startup_preferences(self, config) -> None:
        """Refresh even when reusing the settings window or remembering a choice."""
        panel = getattr(self, "steward_defaults_panel", None)
        if panel is not None:
            panel.refresh_voice(config.get(WAKE_SETTING, False))
            panel.refresh_online(config)
        if asr_preview_root() is not None:
            self._startup_read_error = None
            self._startup_read_pending = False
            self.autostart_switch.configure(state="disabled")
            self.startup_status_label.configure(text="试用版不修改 Windows 自启动；正式版设置不受影响。")
            self.window_close_combo.set(CLOSE_ACTION_LABELS[
                normalize_close_action(config.get("window_close_action", "ask"))])
            return
        if getattr(self, "_startup_save_pending", False):
            return
        self._startup_read_error = None
        self._startup_read_pending = True
        generation = getattr(self, "_startup_read_generation", 0) + 1
        self._startup_read_generation = generation
        self.autostart_switch.configure(state="disabled")
        self.startup_status_label.configure(text="读取自启动状态…")
        self.window_close_combo.set(CLOSE_ACTION_LABELS[
            normalize_close_action(config.get("window_close_action", "ask"))])

        def finish(enabled, error):
            if generation != self._startup_read_generation:
                return
            self._startup_read_pending = False
            self._startup_read_error = error
            self.autostart_var.set(enabled)
            self.autostart_switch.configure(state="disabled" if error else "normal")
            self.startup_status_label.configure(text=(
                "无法读取 Windows 自启动状态；其他设置仍可保存。" if error else
                "登录后延迟 15 秒启动并收进托盘；保留原管理员权限。"))

        def worker():
            try:
                enabled, error = StartupRegistration().is_enabled(), None
            except OSError as exc:
                enabled, error = bool(config.get("autostart_enabled", False)), str(exc)
            self._post_ui(lambda: finish(enabled, error))

        threading.Thread(target=worker, name="VoxAI-StartupRead", daemon=True).start()

    def _cancel(self) -> None:
        """取消：走统一关闭路径，确保 App 侧引用被清理"""
        self._close()

    def _close(self) -> None:
        if self.on_close:
            self.on_close()
        else:
            self.window.destroy()

    @staticmethod
    def _effective_prompt(textbox: ctk.CTkTextbox, default: str) -> str:
        """文本框内容与默认一致时存空串（=使用内置默认），否则存自定义内容"""
        content = textbox.get("1.0", "end").strip()
        return "" if content == default.strip() else content
