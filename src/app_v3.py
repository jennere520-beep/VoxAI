"""主应用模块：整合录音、识别、后处理、注入、UI"""
import ctypes
import gc
import queue
import sys
import threading
import time
import tkinter as tk
from collections import deque
from pathlib import Path
from typing import Optional

import customtkinter as ctk

# 将 src 加入路径
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ui import theme
from core.audio_recorder import AudioRecorder
from core.hotkey_manager import HotkeyManager
from core.local_text import (
    LocalTextRefiner, LocalTextWorker, asset_root, uses_local_command, uses_local_text)
from core.provider_credentials import resolve_provider_entry
from core.simple_mode import build_effective_api_config
from core.professions import get_prompt as get_profession_prompt
from core.professions import (DEFAULT_VISIBLE, merged_prompt_map,
                              normalize_custom_professions,
                              display_name as profession_display_name)
from core.long_recording import (
    LongRecordingSession, create_session_directory,
    is_long_recording_scene, recoverable_session_directories)
from core.recognizer import OmniAudioRecognizer, RecognizerFactory
from core.stt_presets import migrate_recognizer_value
from core.text_injector import TextInjector
from core.text_processor import TextProcessor
from core.text_refiner import LANG_NAMES, TextRefiner
from core.conversation import ConversationContext, LLMResult
from core.conversation_refiner import ConversationTextRefiner
from core.correction_memory import (CorrectionMemoryStore, CorrectionResult,
                                    CorrectionTrace)
from core.personal_snippets import PersonalSnippetStore
from core.weather_service import WeatherService
from ui.floating_window import FloatingWindow
from ui.hud import HUD
from ui.main_window import MainWindow
from ui.correction_manager import CorrectionManagerWindow
from ui.correction_dialog import CorrectionDialog
from ui.snippet_manager import SnippetManagerWindow
from ui.feedback import FeedbackAction, FeedbackEvent, FeedbackPresenter
from ui.settings_dialog import SettingsDialog
from ui.status_popup import StatusPopup
from ui.tray_icon import TrayIcon
from utils.monitors import center_child
from utils.config_manager_r14 import R14ConfigManager as ConfigManager
from utils.i18n import set_lang as set_ui_lang
from utils.i18n import bilingual as bi, localize_runtime, t
from utils.logger import setup_logger
from utils.paths import ensure_dir, get_project_root
from utils import sound


class VoiceInputApp:
    """AI 语音输入法主应用"""

    def __init__(self):
        # 日志
        self.logger = setup_logger("voice_input")
        self.logger.info("应用启动")

        # 配置与记忆
        self.config = ConfigManager()
        self.runtime_config = build_effective_api_config(self.config.get_all())
        set_ui_lang(self.config.get("ui_lang", "zh_CN"))
        theme.set_theme_mode(theme.resolve_mode(self.config.get("theme_mode", "system")))
        self.corrections = CorrectionMemoryStore()
        self.corrections.homophone_enabled = bool(
            self.config.get("correction_homophone_enabled", True))
        self.snippets = PersonalSnippetStore()
        self.weather = WeatherService()
        self.text_processor = TextProcessor(scene=self.config.get("scene", "通用"))
        sound.set_enabled(self.config.get("sound_feedback", True))

        # 核心组件
        self.recorder = AudioRecorder(status_callback=self._update_status)
        self.injector = TextInjector(
            status_callback=self._update_status,
            config_getter=self.config.get)
        self._ui_queue = queue.Queue()
        self.hotkey = HotkeyManager()
        self.hotkey.set_typing_activity_callback(
            lambda: self._ui_dispatch(self._on_typing_activity))
        self.refiner = self._make_refiner()
        self._local_text = LocalTextRefiner(
            LocalTextWorker(asset_root()), target_lang=self.config.get("translate_target", "en"),
            status_callback=self._update_status, refine_prompt_getter=lambda: self.refiner.refine_prompt,
            translate_prompt_getter=lambda: self.refiner.translate_prompt,
            ask_prompt_getter=lambda: self.config.get("ask_prompt", ""))
        self.ask_refiner = self._make_ask_refiner()
        self.omni_refiner = self._make_omni_refiner()

        # 识别器（延迟加载）；旧版扁平引擎值（siliconflow/openai_stt/baidu）迁移为 online
        self.recognizer = None
        self._recognizer_type = migrate_recognizer_value(
            self.runtime_config.get("recognizer", "whisper"))
        self._settings_window: Optional[SettingsDialog] = None
        self._settings_creating = False
        self._memory_window: Optional[CorrectionManagerWindow] = None
        self._snippet_window: Optional[SnippetManagerWindow] = None
        self._feedback: Optional[FeedbackPresenter] = None
        self._last_correction_trace: Optional[CorrectionTrace] = None
        self._last_injection_receipt = None
        self._keyboard_generation = 0
        self._input_lock = threading.Lock()
        self._correction_editing = False
        self._floating_window: Optional[FloatingWindow] = None
        self._status_popup: Optional[StatusPopup] = None
        self._hud: Optional[HUD] = None
        self._tray_icon: Optional[TrayIcon] = None
        self._closing = False
        self._close_behavior_dialog = None
        self._silence_watchdog_after = None
        self._last_voice_at = 0.0
        self._record_action = "normal"
        self._long_recording_session = None
        self._long_recovery_active = False
        # 任务状态：停止录音后的识别/整理阶段为"处理中"；处理中按功能键 = 取消任务
        self._processing = False
        self._retired_recognizers = []
        self._cancel_requested = threading.Event()
        # 最近结果历史（最新在前，上限 10 条，主界面"历史"按钮取回用）
        self._history = deque(maxlen=10)
        self._history_window = None
        self._init_recognizer()

        # UI
        self.window = MainWindow(
            on_toggle_recording=self.toggle_recording,
            on_scene_changed=self._on_scene_changed,
            on_recognizer_changed=self._on_recognizer_changed,
            on_device_changed=self._on_device_changed,
            on_auto_input_changed=self._on_auto_input_changed,
            on_edit_before_input_changed=self._on_edit_before_input_changed,
            on_open_settings=self._open_settings,
            on_open_memory=self._open_memory,
            on_manual_input=self._on_manual_input,
            on_remember_correction=self._on_remember_correction,
            on_toggle_floating=self._toggle_floating_window,
            on_translate_target_changed=self._on_translate_target_changed,
            on_open_history=self._open_history,
            on_open_snippets=self._open_snippets,
            on_open_memos=getattr(self, "_open_memo_manager", None),
            on_open_disk_manager=(getattr(self, "_open_disk_manager", None) if sys.platform == "win32" else None),
            on_open_steward=(getattr(self, "_open_steward", None) if sys.platform == "win32" else None),
            on_open_file_search=(getattr(self, "_open_file_search", None) if sys.platform == "win32" else None),
            on_text_recording=self._hotkey_action,
        )

        # 从配置恢复 UI 状态（无可见子集配置时落默认 4 行，与设置页口径一致）
        self.window.set_professions(self.config.get("professions_visible") or DEFAULT_VISIBLE,
                                    self.config.get("profession_names", {}),
                                    self._custom_mode_names())
        self.window.set_scene(self.config.get("scene", "通用"))
        self.window.set_recognizer(self._recognizer_type)
        self.window.auto_input_var.set(self.config.get("auto_input", True))
        self.window.edit_before_input_var.set(self.config.get("edit_before_input", False))
        self.window.set_translate_target(self.config.get("translate_target", "en"))

        # 刷新设备列表
        self._refresh_devices()

        # 注册热键
        self._register_hotkey()
        # 热键泵看门狗：泵死亡时 30s 内自动重建
        self._start_hotkey_watchdog()
        # UI 调度队列（跨线程动作统一经此回主循环）与主循环心跳
        # 队列在识别器后台加载前创建，避免极快的在线引擎回调竞态。
        self._start_ui_dispatch_pump()
        self._start_heartbeat()

        # 关闭协议
        self.window.root.protocol("WM_DELETE_WINDOW", self._request_window_close)

        # Keep native minimize on the Windows taskbar. Only the explicitly
        # labelled tray action is allowed to withdraw the main window.

        # 悬浮窗与系统托盘
        self._init_floating_window()
        self._init_tray_icon()
        # Delay crash recovery until the final V4 subclass has completed its
        # own initialization and the recognition engine has had time to load.
        self.window.root.after(2500, self._recover_next_long_recording)

    # ─── 初始化 ───────────────────────────────────

    def _make_refiner(self) -> TextRefiner:
        """按运行时配置创建在线文本整理器。"""
        config = self.runtime_config
        provider_key = config.get("llm_provider", "")
        entry = (config.get("llm_providers", {}) or {}).get(provider_key, {}) or {
            "base_url": config.get("refine_base_url", ""),
            "api_key": config.get("refine_api_key", ""),
            "model": config.get("refine_model", "moonshot-v1-8k"),
        }
        entry = resolve_provider_entry(config, provider_key, entry)
        return ConversationTextRefiner(
            base_url=entry.get("base_url", ""),
            api_key=entry.get("api_key", ""),
            model=entry.get("model", "moonshot-v1-8k"),
            target_lang=config.get("translate_target", "en"),
            refine_prompt=config.get("refine_prompt", ""),
            translate_prompt=config.get("translate_prompt", ""),
            ask_prompt=config.get("ask_prompt", ""),
            enabled=config.get("refine_enabled", False),
            provider_key=provider_key,
            network_route_mode=config.get("network_route_mode", "auto"),
            prompt_cache_mode=config.get("prompt_cache_mode", "auto"),
            status_callback=self._update_status,
        )

    def _make_ask_refiner(self):
        """指令模式（F7）独立 AI 接口：启用且配置完整时返回独立 TextRefiner，
        否则返回 None（调用方回退到共用 refiner）。"""
        config = self.runtime_config
        if not config.get("ask_llm_enabled", False):
            return None
        providers = config.get("ask_providers", {}) or {}
        provider_key = config.get("ask_provider", "")
        entry = resolve_provider_entry(
            config, provider_key, providers.get(provider_key, {}) or {})
        if not (entry.get("base_url") and entry.get("api_key") and entry.get("model")):
            return None
        return ConversationTextRefiner(
            base_url=entry["base_url"],
            api_key=entry["api_key"],
            model=entry["model"],
            target_lang=config.get("translate_target", "en"),
            ask_prompt=config.get("ask_prompt", ""),
            enabled=True,
            provider_key=provider_key,
            network_route_mode=config.get("network_route_mode", "auto"),
            prompt_cache_mode=config.get("prompt_cache_mode", "auto"),
            status_callback=self._update_status,
        )

    def _make_omni_refiner(self):
        """一体化全局接口：开启且配齐密钥时返回音频直出 TextRefiner，否则 None"""
        config = self.runtime_config
        if not config.get("omni_enabled", False):
            return None
        providers = config.get("omni_providers", {}) or {}
        provider_key = config.get("omni_provider", "")
        entry = resolve_provider_entry(
            config, provider_key, providers.get(provider_key, {}) or {})
        # 优先共享供应商凭据，回退到一体化区扁平字段（旧配置兼容）
        key = (entry.get("api_key") or config.get("omni_api_key", "") or "").strip()
        if not key:
            return None
        base = (entry.get("base_url") or config.get("omni_base_url", "")
                or "https://dashscope.aliyuncs.com/compatible-mode/v1").strip()
        model = (entry.get("model") or config.get("omni_model", "")
                 or "qwen-omni-turbo").strip()
        from core.stt_presets import omni_provider_by_key
        style = omni_provider_by_key(
            config.get("omni_provider", "aliyun_omni"))[5]
        return ConversationTextRefiner(
            base_url=base, api_key=key, model=model,
            target_lang=config.get("translate_target", "en"),
            refine_prompt=config.get("refine_prompt", ""),
            translate_prompt=config.get("translate_prompt", ""),
            ask_prompt=config.get("ask_prompt", ""),
            enabled=True,
            audio_style=style,
            provider_key=provider_key,
            network_route_mode=config.get("network_route_mode", "auto"),
            prompt_cache_mode=config.get("prompt_cache_mode", "auto"),
            status_callback=self._update_status,
        )

    def _omni_system(self, mode: str, profession_prompt: str) -> str:
        """一体化包头式提示词：包头（可编辑）+ 场景语境 + 任务提示词，随语音一次发完"""
        preamble = (self.config.get("omni_preamble", "") or "").strip() \
            or TextRefiner.DEFAULT_OMNI_PREAMBLE
        rf = self.refiner
        target = (rf.target_lang or "en").strip()
        lang_name = LANG_NAMES.get(target.lower(), target)
        display_map = {
            "normal": TextRefiner.DEFAULT_TRANSCRIBE_PROMPT,
            "refine": rf.refine_prompt or TextRefiner.DEFAULT_REFINE_PROMPT,
            "translate": (rf.translate_prompt or TextRefiner.DEFAULT_TRANSLATE_PROMPT
                          ).replace("{lang}", lang_name),
            "ask": rf.ask_prompt or TextRefiner.DEFAULT_ASK_PROMPT,
        }
        task = "transcribe" if mode == "normal" else mode
        compiled = TextRefiner.compile_transmission_prompt(
            task, display_map.get(mode, display_map["ask"]),
            profession_prompt, lang_name)
        return preamble + "\n" + compiled

    def _init_recognizer(self) -> None:
        """根据配置创建识别器；切换前先释放旧模型占用的内存"""
        old = self.recognizer
        self.recognizer = RecognizerFactory.create(
            self._recognizer_type,
            self.runtime_config,
            status_callback=self._update_status
        )
        if old is not None and old is not self.recognizer:
            if self._processing:
                self._retired_recognizers.append(old)
            else:
                try:
                    old.close()
                except Exception as e:
                    self.logger.warning(f"释放旧识别器失败: {e}")
                gc.collect()
        # 在后台线程加载模型，避免 UI 卡顿
        threading.Thread(target=self._load_model, args=(self.recognizer,), daemon=True).start()

    def _load_model(self, target=None) -> None:
        target = target or self.recognizer
        if not target:
            return
        success = target.load()
        # 在线引擎加载极快，可能先于主窗口创建完成，需容错
        try:
            self._ui_dispatch(lambda: (
                self.window.set_engine_status(
                    f"引擎: {target.name()} {'就绪' if success else '未就绪'}")
                if target is self.recognizer else None))
        except (AttributeError, RuntimeError):
            pass

    def _init_floating_window(self) -> None:
        """初始化悬浮窗与状态弹窗，默认按配置决定是否显示"""
        try:
            self._floating_window = FloatingWindow(
                master=self.window.root,
                on_toggle=self.toggle_recording,
                on_hold_start=self._float_hold_start,
                on_hold_action=self._float_hold_action,
                on_pause=self._toggle_pause,
                on_hide=self._hide_floating,
                on_show_main=self._show_window,
                on_open_snippets=self._open_snippets,
                on_model_changed=lambda m: self._apply_settings({"pet_model": m}),
                on_size_changed=self._save_pet_size,
                ear_style=self.config.get("pet_ear_style", "cat"),
                pet_model=self.config.get("pet_model", "robot"),
                pet_size=self.config.get("pet_size", 96),
            )
            self._floating_window._menu.add_separator()
            self._floating_window._menu.add_command(label=t("tray.exit") + " VoxAI", command=self._on_close)
            if self.config.get("floating_window", False):
                self._floating_window.show()
            else:
                self._floating_window.hide()
        except Exception as e:
            self.logger.warning(f"悬浮窗初始化失败: {e}")
            self._floating_window = None

        # 磨砂状态弹窗（贴悬浮球）与 HUD（悬浮窗隐藏时的抬头显示）
        try:
            if self._floating_window:
                fw = self._floating_window
                self._status_popup = StatusPopup(
                    master=self.window.root,
                    anchor=fw.visual_bounds,
                    rms=lambda: self.recorder.rms,
                    anchor_window=lambda: fw._window,
                )
                self._status_popup.set_opacity(self.config.get("popup_opacity", 0.85))
                self._status_popup.set_layout_options(
                    font_size=self.config.get("hud_font_size", 14),
                    base_height_ratio=self.config.get(
                        "hud_base_height_ratio", 0.075),
                    max_width_ratio=self.config.get(
                        "hud_max_width_ratio", 0.80),
                    max_height_ratio=self.config.get(
                        "hud_max_height_ratio", 0.10),
                )
        except Exception as e:
            self.logger.warning(f"状态弹窗初始化失败: {e}")
            self._status_popup = None
        try:
            self._hud = HUD(self.window.root)
            self._hud.set_position(self.config.get("hud_position", "top_center"))
            self._hud.set_opacity(self.config.get("popup_opacity", 0.85))
            self._hud.set_layout_options(
                font_size=self.config.get("hud_font_size", 14),
                base_height_ratio=self.config.get(
                    "hud_base_height_ratio", 0.075),
                max_width_ratio=self.config.get(
                    "hud_max_width_ratio", 0.80),
                max_height_ratio=self.config.get(
                    "hud_max_height_ratio", 0.10),
            )
            self._hud.set_enabled(not self._floating_visible())
            self._hud.set_rms_callback(lambda: self.recorder.rms)
        except Exception as e:
            self.logger.warning(f"HUD 初始化失败: {e}")
            self._hud = None

        self._feedback = FeedbackPresenter(
            self.window.root,
            popup_getter=lambda: self._status_popup,
            hud_getter=lambda: self._hud,
            pet_visible=self._floating_visible,
            on_action=lambda: getattr(
                self, "_cancel_active_speech", lambda: None)(),
        )
        self.hotkey.set_confirmation_key_callback(
            lambda: self._ui_dispatch(self._confirm_feedback_by_keyboard))

    def _confirm_feedback_by_keyboard(self) -> None:
        if (getattr(self, "_close_behavior_dialog", None) is not None
                or time.monotonic() < getattr(self, "_close_enter_suppressed_until", 0.0)):
            return
        presenter = self._feedback
        if presenter is not None:
            presenter.confirm_by_keyboard()

    def _floating_visible(self) -> bool:
        try:
            return bool(self._floating_window and self._floating_window.is_visible())
        except Exception:
            return False

    def _init_tray_icon(self) -> None:
        """初始化系统托盘图标；托盘回调切到主线程执行，避免 Tk 线程安全问题"""
        try:
            def run_on_main(fn):
                def wrapper():
                    self._ui_dispatch(fn)
                return wrapper

            self._tray_icon = TrayIcon(
                title="VoxAI",
                on_show=run_on_main(self._show_window),
                on_toggle_record=run_on_main(self.toggle_recording),
                on_settings=run_on_main(self._open_settings),
                on_exit=run_on_main(self._on_close),
                on_admin_restart=run_on_main(self._restart_as_admin),
            )
            self._tray_icon.start()
        except Exception as e:
            self.logger.warning(f"系统托盘初始化失败: {e}")
            self._tray_icon = None

    # ─── 事件处理 ─────────────────────────────────

    def _on_scene_changed(self, scene: str) -> None:
        self.config.set("scene", scene)
        self.text_processor.set_scene(scene)
        self._update_status(f"场景已切换为: {scene}")

    def _on_recognizer_changed(self, recognizer_type: str) -> None:
        if self.config.get("configuration_mode", "advanced") == "simple":
            managed = migrate_recognizer_value(
                self.runtime_config.get("recognizer", "online"))
            self.window.set_recognizer(managed)
            self._update_status("简洁模式会自动管理语音识别；可在设置中切换为高级模式。")
            return
        self.config.set("recognizer", recognizer_type)
        self.runtime_config = build_effective_api_config(self.config.get_all())
        self._recognizer_type = recognizer_type
        self._init_recognizer()

    def _on_device_changed(self, device_name: str) -> None:
        self.config.set("audio_device", device_name)
        self._update_status(f"麦克风已切换为: {device_name}")

    def _on_auto_input_changed(self, enabled: bool) -> None:
        self.config.set("auto_input", enabled)

    def _on_edit_before_input_changed(self, enabled: bool) -> None:
        self.config.set("edit_before_input", enabled)

    def _on_translate_target_changed(self, code: str) -> None:
        self.config.set("translate_target", code)
        # 直接更新 refiner 目标语言，无需重建
        self.refiner.target_lang = code
        if getattr(self, "_local_text", None) is not None:
            self._local_text.target_lang = code
        lang_name = dict(MainWindow.LANG_OPTIONS).get(code, code)
        self._update_status(f"翻译目标已切换为: {lang_name}")

    def _custom_mode_names(self) -> list:
        """自定义模式名列表（主界面下拉追加用）"""
        return [e["name"] for e in normalize_custom_professions(
            {"custom_professions": self.config.get("custom_professions")})]

    def _merged_prompt_map(self) -> dict:
        """内置自定义提示词 + 自定义模式提示词（注入整理/翻译/指令用）"""
        return merged_prompt_map(self.config.get_all())

    def _register_hotkey(self) -> None:
        """注册三个全局热键：录音切换 / 翻译录音 / 智能整理录音"""
        bindings = [
            ("record", self.config.get("hotkey", "ctrl+alt+r"),
             lambda: self._ui_dispatch(self.toggle_recording)),
            ("translate", self.config.get("hotkey_translate", "ctrl+alt+t"),
             lambda: self._ui_dispatch(lambda: self._hotkey_action("translate"))),
            ("refine", self.config.get("hotkey_refine", "ctrl+alt+p"),
             lambda: self._ui_dispatch(lambda: self._hotkey_action("refine"))),
            ("ask", self.config.get("hotkey_ask", "ctrl+alt+a"),
             lambda: self._ui_dispatch(lambda: self._hotkey_action("ask"))),
        ]
        # 热键回调运行在泵线程，经调度队列切回主循环，不做跨线程 tk 调用
        ok = self.hotkey.register_all({
            name: (hotkey, cb) for name, hotkey, cb in bindings
        })
        if ok:
            self._update_status("全局热键已注册")
        else:
            failures = getattr(self.hotkey, "last_failures", {}) or {}
            for name, err in failures.items():
                self.logger.warning(f"热键注册失败 {name}: {err}")
            bad = "、".join(failures.keys()) or "未知"
            self._update_status(f"热键冲突：{bad} 被其他程序占用，可在设置中检测/更换")
        self._update_hotkey_hint()

    def _start_hotkey_watchdog(self) -> None:
        """每 30s 检查热键泵：不只看线程存活，还发任务探活；
        泵卡死（线程活着但消息不转）时自动重启进程——卡死的泵线程
        无法从外部释放其热键注册（线程亲和），重启是唯一可靠修复。"""
        def tick():
            try:
                if not (self.hotkey.is_healthy() and self.hotkey.ping(timeout=0.8)):
                    self.logger.warning("热键泵卡死（探活无响应），自动重启应用以恢复热键")
                    self._restart_for_hotkey()
                    return
            except Exception as e:
                self.logger.warning(f"热键看门狗异常: {e}")
            try:
                self.window.root.after(30_000, tick)
            except Exception:
                pass

        try:
            self.window.root.after(30_000, tick)
        except Exception:
            pass

    def _restart_for_hotkey(self) -> None:
        """热键泵卡死后的自愈：拉起新进程并退出当前进程（注册随进程释放）"""
        import os
        import subprocess
        try:
            subprocess.Popen([sys.executable], cwd=str(get_project_root()))
        except Exception as e:
            self.logger.warning(f"自愈拉起新进程失败: {e}")
            return
        os._exit(0)

    # ─── 跨线程 UI 调度与主循环心跳 ────────────────

    def _ui_dispatch(self, fn) -> None:
        """把任意线程的动作安全投递到主循环执行（热键泵/托盘线程专用通道）"""
        try:
            self._ui_queue.put(fn)
        except Exception:
            pass

    def _start_ui_dispatch_pump(self) -> None:
        """Bound each UI slice so audio/status bursts cannot starve clicks or repaint."""
        def pump():
            deadline = time.perf_counter() + .006
            while time.perf_counter() < deadline:
                try:
                    fn = self._ui_queue.get_nowait()
                except queue.Empty:
                    break
                try:
                    fn()
                except Exception as e:
                    self.logger.warning(f"UI 调度执行异常: {e}")
            try:
                self.window.root.after(25 if self._ui_queue.empty() else 1, pump)
            except Exception:
                pass

        try:
            self.window.root.after(25, pump)
        except Exception:
            pass

    def _start_heartbeat(self) -> None:
        """主循环心跳（30s）：心跳中断即主循环失去响应（热键/HUD 失效排查铁证）"""
        def beat():
            self.logger.info("主循环心跳")
            # 测试版：每 20 拍（10 分钟）复检授权，失效即自毁退出
            if getattr(self, "_beta_payload", None):
                self._beta_ticks = getattr(self, "_beta_ticks", 0) + 1
                if self._beta_ticks % 20 == 0:
                    self._beta_recheck()
            try:
                self.window.root.after(30_000, beat)
            except Exception:
                pass

        try:
            self.window.root.after(30_000, beat)
        except Exception:
            pass

    # ─── 测试版授权（仅 BETA 构建生效）──────────────

    def set_beta_info(self, payload: dict) -> None:
        """测试版：标题水印（测试者+剩余天数）+ 开启心跳周期复检"""
        self._beta_payload = payload
        self._beta_ticks = 0
        from utils.license_guard import days_left
        from utils.version import APP_BUILD, APP_VERSION
        name = payload.get("name", "测试者")
        self.window.root.title(
            f"VoxAI v{APP_VERSION}-beta ({APP_BUILD}) · "
            f"测试授权:{name} · 剩余{days_left(payload)}天")

    def _beta_recheck(self) -> None:
        """周期复检：授权被吊销/到期/时钟异常 → 清授权并自毁退出"""
        from utils import beta_config
        from utils.license_guard import (LicenseState, load_public_key,
                                         self_destruct)
        state = LicenseState()
        payload, reason = state.current(load_public_key(beta_config.PUBLIC_KEY_B64))
        if payload is not None:
            return
        self.logger.warning(f"[BETA] 授权复检失败({reason})，执行自毁")
        self_destruct(state=state)
        import os
        os._exit(0)

    def _update_hotkey_hint(self) -> None:
        def pretty(h: str) -> str:
            return "+".join(p.capitalize() for p in h.split("+"))

        hint = (f"录音 {pretty(self.config.get('hotkey', 'ctrl+alt+r'))} | "
                f"翻译 {pretty(self.config.get('hotkey_translate', 'ctrl+alt+t'))} | "
                f"整理 {pretty(self.config.get('hotkey_refine', 'ctrl+alt+p'))} | "
                f"智能管家 {pretty(self.config.get('hotkey_ask', 'ctrl+alt+a'))}")
        self.window.set_hotkey_hint(hint)

    def _hotkey_action(self, action: str) -> None:
        """热键调度：空闲→以该动作开始录音；录音中→同键停止并处理，异键取消当前任务；
        处理中（识别/整理阶段）→按任意功能键取消当前任务（不开始新录音）"""
        if self.recorder.is_recording:
            if action != getattr(self, "_record_action", "normal"):
                # 异键取消：丢弃本次录音，不识别不输出；该热键动作本次不执行
                self._stop_recording(action="cancel")
            else:
                self._stop_recording(action=action)
        elif self._processing:
            # 处理中取消：丢弃进行中的识别/整理，不输出文字
            self._cancel_requested.set()
            self._update_status("正在取消当前任务...")
        else:
            self._start_recording(action=action)

    # ─── 录音控制 ─────────────────────────────────

    def toggle_recording(self) -> None:
        """录音开关（录音键/悬浮球单击/托盘共用，等同 normal 动作热键）"""
        self._hotkey_action("normal")

    def _float_hold_start(self) -> None:
        """悬浮窗长按开始：按住说话"""
        if not self.recorder.is_recording:
            self._start_recording()

    def _float_hold_action(self, action: str) -> None:
        """悬浮窗长按松开：按方向手势处理本次录音"""
        if not self.recorder.is_recording:
            return
        self._stop_recording(action=action)

    def _is_long_recording_mode(self) -> bool:
        scene = str(self.config.get("scene", "通用") or "通用")
        shown = profession_display_name(
            scene, self.config.get("profession_names", {}) or {})
        return is_long_recording_scene(scene, shown, self.config)

    def _long_recording_root(self) -> Path:
        return ensure_dir("recordings") / "long_sessions"

    def _recognize_long_segment(self, audio_path: Path):
        """Transcribe one bounded segment; never send a whole meeting at once."""
        if self._cancel_requested.is_set():
            return ""
        if self.omni_refiner is not None:
            return self.omni_refiner.chat_audio(
                TextRefiner.DEFAULT_TRANSCRIBE_PROMPT, audio_path,
                cancel_check=self._cancel_requested.is_set) or ""
        if not self.recognizer:
            return ""
        if not self.recognizer.is_ready and not self.recognizer.load():
            return ""
        return self.recognizer.recognize(
            audio_path, cancel_check=self._cancel_requested.is_set)

    def _on_long_segment_progress(self, transcript: str, index: int,
                                  done_count: int, failed_indices: tuple) -> None:
        suffix = f"\n\n[长录音进行中｜已识别 {done_count} 段"
        if failed_indices:
            suffix += f"｜待重试 {len(failed_indices)} 段"
        suffix += "]"
        self._ui_dispatch(
            lambda text=(transcript + suffix): self.window.set_result(text, []))
        self._update_status(
            f"长录音继续拾取中：第 {index} 段处理完成，已识别 {done_count} 段")

    def _new_long_recording_session(self, scene: str, action: str):
        directory = create_session_directory(self._long_recording_root(), scene)
        return LongRecordingSession(
            directory, scene, action,
            recognize_callback=self._recognize_long_segment,
            progress_callback=self._on_long_segment_progress,
            status_callback=self._update_status,
            cancel_check=self._cancel_requested.is_set)

    def _start_recording(self, action: str = "normal") -> None:
        # 解析设备（兼容旧配置里的 "default" 写法）
        device_name = self.config.get("audio_device", "默认")
        device_index = None
        if device_name not in ("默认", "default"):
            for idx, name in self.recorder.list_devices():
                if name == device_name:
                    device_index = idx
                    break

        self._cancel_requested.clear()
        scene = str(self.config.get("scene", "通用") or "通用")
        long_mode = self._is_long_recording_mode() and action != "ask"
        long_session = None
        recorder_options = {}
        if long_mode:
            try:
                long_session = self._new_long_recording_session(scene, action)
                target_minutes = max(0.5, min(
                    5.0, float(self.config.get(
                        "long_recording_segment_minutes", 3.0))))
                max_minutes = max(target_minutes, min(
                    10.0, float(self.config.get(
                        "long_recording_max_segment_minutes", 5.0))))
                overlap_seconds = max(0.3, min(
                    2.0, float(self.config.get(
                        "long_recording_overlap_seconds", 0.8))))
                recorder_options = {
                    "segment_dir": long_session.directory,
                    "segment_callback": long_session.accept_segment,
                    "segment_seconds": target_minutes * 60.0,
                    "segment_max_seconds": max_minutes * 60.0,
                    "segment_overlap_seconds": overlap_seconds,
                    "segment_silence_rms": float(self.config.get(
                        "long_recording_cut_silence_rms", 140.0)),
                }
            except Exception as exc:
                self.logger.warning(f"创建长录音会话失败: {exc}")
                self._update_status(f"长录音准备失败: {exc}")
                return

        if action == "ask" and sys.platform == "win32" and device_name in ("默认", "default"):
            def capture_status(stream, ready):
                def deliver():
                    if self.recorder._stream is not stream or not self.recorder.is_recording:
                        return
                    if ready:
                        sound.play("start")
                        self._update_status("正在录音，请说话（已开启回声消除）")
                        ready_hook = getattr(self, "_on_command_mic_ready", None)
                        if callable(ready_hook):
                            ready_hook()
                    else:
                        self._stop_recording("cancel")
                        self._update_status("默认麦克风未就绪或已断开，未执行指令。请检查 Windows 输入设备，或在 VoxAI 选择麦克风。")
                self._ui_dispatch(deliver)
            recorder_options["command_aec"] = capture_status
        success = self.recorder.start(
            device=device_index,
            ignore_system_audio=bool(
                self.config.get("ignore_system_audio", False)),
            **recorder_options)
        if success:
            self._long_recording_session = long_session
            preparing = bool(recorder_options.get("command_aec") and hasattr(getattr(self.recorder, "_stream", None), "ready"))
            if not preparing:
                sound.play("start")
            self._record_action = action
            self._noise_floor = None
            self._last_voice_at = time.monotonic()
            # Meetings/interviews must survive long pauses. Their disk-backed
            # lane intentionally does not enable the 60-second discard guard.
            if not long_mode:
                self._schedule_silence_watchdog()
            if action in {"refine", "translate"}:
                self.window.set_recording(True, action)
            else:
                self.window.set_recording(True)
            self.window.set_result("")
            if self._floating_window:
                self._floating_window.set_active(True)
            action_hint = {"translate": "，停止后翻译", "refine": "，停止后智能整理"}.get(action, "")
            if long_mode:
                self._update_status(
                    f"正在录音 · {scene}：分段识别会实时显示，停止后统一整理")
            elif preparing:
                self.window.set_status("正在准备管家麦克风…")
            else:
                self._update_status(f"正在录音，请说话{action_hint}...")
        else:
            if long_session is not None:
                long_session.finish_capture()
                long_session.fail_finalization("录音设备启动失败")
            self._update_status("录音启动失败")

    def _stop_recording(self, action: Optional[str] = None) -> None:
        self._cancel_silence_watchdog()
        # 未显式指定动作时，沿用开始录音时挂起的动作（如翻译热键启动的录音）
        if action is None:
            action = getattr(self, "_record_action", "normal") or "normal"
        self._record_action = "normal"

        self.recorder.stop()
        sound.play("stop")
        self.window.set_recording(False)
        if self._floating_window:
            self._floating_window.set_active(False)

        long_session = self._long_recording_session
        self._long_recording_session = None
        if long_session is not None:
            # A mismatched hotkey must not discard an hour-long meeting. Stop
            # capture and finalize using the action chosen when it started.
            if action in ("cancel", "auto_silence"):
                action = long_session.action
            long_session.finish_capture()
            self._processing = True
            self._cancel_requested.clear()
            self._update_status("长录音已停止，正在等待剩余分段并统一整理...")
            threading.Thread(
                target=self._finalize_long_recording,
                args=(long_session, action, False),
                name="VoxAI-LongFinalize", daemon=True).start()
            return

        if action == "auto_silence":
            # 静音看门狗触发：不识别不输出，明确告知用户是自动停止
            self.recorder.discard()
            self._update_status("已连续 1 分钟无声音，自动停止录音")
            return
        if action == "cancel":
            self.recorder.discard()
            self._react_floating("sulking")   # 任务被取消：生闷气 1.5s
            self._update_status("已取消本次识别")
            return

        self._update_status("录音结束，正在处理...")

        # 保存音频并识别
        temp_path = get_project_root() / "temp_recording.wav"
        filepath = self.recorder.save(temp_path)
        if filepath:
            # 标记先于线程启动置位：堵住"停止后线程未跑"的窗口期，
            # 此时按功能键应走"处理中取消"而不是误开新录音
            self._processing = True
            self._cancel_requested.clear()
            threading.Thread(target=self._recognize_and_input, args=(filepath, action), daemon=True).start()
        else:
            self._update_status("没有录到音频")

    # ─── 识别与输入 ───────────────────────────────

    # ─── 静音看门狗 ─────────────────────────────

    def _schedule_silence_watchdog(self) -> None:
        """录音期间每秒检查一次音量（录音开始时启动）"""
        self._cancel_silence_watchdog()
        try:
            self._silence_watchdog_after = self.window.root.after(
                1000, self._silence_watchdog)
        except Exception:
            self._silence_watchdog_after = None

    def _cancel_silence_watchdog(self) -> None:
        job = getattr(self, "_silence_watchdog_after", None)
        self._silence_watchdog_after = None
        if job:
            try:
                self.window.root.after_cancel(job)
            except Exception:
                pass

    def _silence_watchdog(self) -> None:
        """连续 SILENCE_AUTO_STOP_S 秒无音量 → 自动停止（防误触热键挂着录音）。

        有音量（RMS 超阈值）就刷新计时；用户主动暂停不算误触，不计时。
        """
        self._silence_watchdog_after = None
        if not self.recorder.is_recording:
            return
        now = time.monotonic()
        # 自适应阈值：底噪 = 本次录音最低 RMS，有声音 = 超过 max(固定阈值, 底噪×2.5)。
        # 不同麦克风底噪差异巨大（实测安静环境 50~1300 都有），固定阈值会失灵
        rms = self.recorder.rms
        floor = getattr(self, "_noise_floor", None)
        floor = rms if floor is None else min(floor, rms)
        self._noise_floor = floor
        threshold = max(self.SILENCE_RMS_THRESHOLD, floor * 2.5)
        if self.recorder.is_paused or rms >= threshold:
            self._last_voice_at = now
        if now - getattr(self, "_last_voice_at", now) >= self.SILENCE_AUTO_STOP_S:
            self.logger.info("连续无音量超时，自动停止录音")
            self._stop_recording(action="auto_silence")
            return
        self._schedule_silence_watchdog()

    def _recognize_and_input(self, audio_path: Path, mode: str = "normal") -> None:
        """识别并按模式输出。mode: normal / refine（智能重整理）/ translate（翻译）/ ask（指令）

        处理中可随时经 _cancel_requested 取消：取消后不注入任何文字。
        进入与退出由 _stop_recording / finally 配对维护 _processing 标记。
        """
        def cancelled() -> bool:
            if self._cancel_requested.is_set():
                self._update_status("已取消，本次不输出")
                return True
            return False

        try:
            # 静音门：整段录音 RMS 过低说明没说话，直接跳过识别——
            # 否则 whisper 会在静音上"幻觉"出文本（尤其 VAD 回退路径），
            # 导致上次的文本或乱码被写进输入框
            if self.recorder.recorded_rms < self.SILENCE_RMS_THRESHOLD:
                self.recorder.discard()
                self._update_status("未检测到语音，本次不识别")
                return

            if not self.recognizer:
                self._update_status("识别器未初始化")
                return

            if not self.recognizer.is_ready:
                self._update_status(f"正在等待 {self.recognizer.name()} 模型加载...")
                # 等待模型加载，最多 30 秒（可被取消打断）
                for _ in range(30):
                    if self.recognizer.is_ready or self._cancel_requested.is_set():
                        break
                    time.sleep(1)
                if cancelled():
                    return
                if not self.recognizer.is_ready:
                    self._update_status("模型加载超时，请检查网络或模型配置")
                    return

            local_text = uses_local_text(self.config, mode)
            local_command = mode == "ask" and uses_local_command(self.config)
            # 明确选择本地文本处理时，不能被在线一体化覆盖。
            if self.omni_refiner is not None and not (local_text or local_command):
                omni_started = time.monotonic()
                outcome = self._run_omni_pipeline(audio_path, mode)
                if mode == "refine":
                    self.logger.info("智能整理耗时 online-omni=%.2fs（转写+整理）", time.monotonic() - omni_started)
                if outcome is None:
                    return
                processed_text, ambiguities, answered = outcome
                self._deliver_result(processed_text, ambiguities, answered, mode, None)
                return

            self._react_floating("thinking")
            asr_started = time.monotonic()
            result = self.recognizer.recognize(audio_path, cancel_check=self._cancel_requested.is_set)
            asr_seconds = time.monotonic() - asr_started
            raw_text = result.text
            if cancelled():
                return

            if not raw_text:
                self._react_floating("empty")   # 没听清（软失败）：沮丧
                self._update_status("未能识别到有效语音")
                return

            # 局部纠错先于标点、整理、翻译和 F7；不比较整句相似度。
            scene = self.config.get("scene", "通用")
            correction_result = self.corrections.apply(raw_text, scene)
            corrected_text = correction_result.text
            profession_prompt = get_profession_prompt(
                scene, self._merged_prompt_map(), self.config)
            processed_text, ambiguities = self.text_processor.process(
                corrected_text, None, preserve_content=mode == "refine")
            processed_source = processed_text

            # 在线整理/翻译/指令：成功则用其结果，失败回退到规则处理结果
            # 模式语境：注入到整理/翻译/指令，消除同音多语义歧义
            # 流式：边生成边刷新主窗口结果框；取消即断流并整体丢弃
            answered = None
            stream_cb = self._make_stream_callback()
            if (not local_text and isinstance(self.recognizer, OmniAudioRecognizer)
                    and mode not in ("normal", "ask")):
                # Omni 一体化：识别+后处理一次请求（省一次网络往返，实测 TTFT ≈1s）
                self._update_status({
                    "refine": "正在智能整理文本...",
                    "translate": "正在翻译...",
                    "ask": "正在理解指令..."}.get(mode, "正在处理..."))
                self._react_floating("thinking")
                rf = self.refiner
                target = (rf.target_lang or "en").strip()
                lang_name = LANG_NAMES.get(target.lower(), target)
                display_map = {
                    "refine": rf.refine_prompt or TextRefiner.DEFAULT_REFINE_PROMPT,
                    "translate": (rf.translate_prompt or TextRefiner.DEFAULT_TRANSLATE_PROMPT
                                  ).replace("{lang}", lang_name),
                    "ask": rf.ask_prompt or TextRefiner.DEFAULT_ASK_PROMPT,
                }
                system = TextRefiner.compile_transmission_prompt(
                    mode, display_map.get(mode, display_map["ask"]),
                    profession_prompt, lang_name)
                out = self.recognizer.chat_audio(system, audio_path, stream_cb,
                                                 self._cancel_requested.is_set)
                if cancelled():
                    return
                if not out:
                    self._react_fail()
                    self._update_status("处理失败，请重试")
                    return
                processed_text, ambiguities = out, []
                if mode == "ask":
                    answered = out
            elif mode == "refine":
                self._update_status("正在智能整理文本...")
                self._react_floating("thinking")
                refiner = self._local_text if local_text else self.refiner
                refine_started = time.monotonic()
                refined = refiner.refine(processed_text, self.config.get("scene", "通用"),
                                              profession_prompt=profession_prompt,
                                              stream_callback=stream_cb,
                                              cancel_check=self._cancel_requested.is_set)
                self.logger.info("智能整理耗时 engine=%s asr=%.2fs refine=%.2fs 总计=%.2fs",
                                 "local" if local_text else "online", asr_seconds,
                                 time.monotonic() - refine_started, time.monotonic() - asr_started)
                if cancelled():
                    return
                if refined:
                    processed_text, ambiguities = refined, []
                else:
                    self._ui_dispatch(lambda value=processed_source: self.window.set_result(value, []))
                    self._update_status("整理未完成，原文保留在结果区，未输入")
                    return
            elif mode == "translate":
                self._update_status("正在翻译...")
                self._react_floating("thinking")
                refiner = self._local_text if local_text else self.refiner
                translated = refiner.translate(processed_text,
                                                    profession_prompt=profession_prompt,
                                                    stream_callback=stream_cb,
                                                    cancel_check=self._cancel_requested.is_set)
                if cancelled():
                    return
                if translated:
                    processed_text, ambiguities = translated, []
                elif local_text:
                    self._ui_dispatch(lambda value=processed_source: self.window.set_result(value, []))
                    self._update_status("本地翻译未完成，原文只在结果区保留，未输入")
                    return
                else:
                    self._update_status("翻译失败，已按原文输出")
            elif mode == "ask":
                self._update_status("正在理解指令...")
                self._react_floating("thinking")
                asker = self.ask_refiner or self.refiner
                f7_literal = getattr(self, "_f7_literal_input", None)
                request = raw_text if f7_literal and f7_literal(raw_text) else processed_text
                answered = self._ask_single_turn(request, profession_prompt, stream_cb, asker)
                if cancelled():
                    return
                if answered:
                    processed_text, ambiguities = answered, []
                elif local_command:
                    self._ui_dispatch(lambda value=processed_source: self.window.set_result(value, []))
                    self._update_status("本地指令未返回结果，保留原文但不输入")
                    return
                else:
                    self._update_status("指令失败，已按原文输出")

            trace = CorrectionTrace(
                raw_transcript=raw_text, corrected_transcript=corrected_text,
                processed_source=processed_source, final_output=processed_text,
                scene=scene, action=mode, correction_result=correction_result,
            )
            self._deliver_result(processed_text, ambiguities, answered, mode, trace)

        except Exception as e:
            self.logger.exception("识别流程异常")
            sound.play("fail")
            self._react_fail()
            self._update_status(f"识别异常: {e}")
        finally:
            # 任务终态：解除"处理中"，清掉取消标记供下一任务复用
            self._processing = False
            self._cancel_requested.clear()
            self.recorder.discard()
            try:
                Path(audio_path).unlink(missing_ok=True)
            except Exception:
                pass

            retired, self._retired_recognizers = self._retired_recognizers, []
            for engine in retired:
                try:
                    engine.close()
                except Exception as e:
                    self.logger.warning(f"延迟释放旧识别器失败: {e}")
            if retired:
                gc.collect()

    @staticmethod
    def _long_text_chunks(text: str, limit: int = 18000) -> list:
        """Split oversized transcripts on semantic punctuation for LLM fallback."""
        text = str(text or "").strip()
        if len(text) <= limit:
            return [text] if text else []
        chunks = []
        start = 0
        while start < len(text):
            end = min(len(text), start + limit)
            if end < len(text):
                candidates = [text.rfind(mark, start + limit // 2, end)
                              for mark in ("\n", "。", "！", "？", ";", "；")]
                boundary = max(candidates)
                if boundary > start:
                    end = boundary + 1
            chunks.append(text[start:end].strip())
            start = end
        return [chunk for chunk in chunks if chunk]

    def _arrange_long_transcript(self, text: str, scene: str, action: str):
        """Arrange the complete text once; use bounded hierarchy only if huge."""
        profession_prompt = get_profession_prompt(
            scene, self._merged_prompt_map(), self.config)
        stream_cb = self._make_stream_callback()
        if uses_local_text(self.config, "translate" if action == "translate" else "refine"):
            if action == "translate":
                return self._local_text.translate(text, profession_prompt=profession_prompt,
                                                  cancel_check=self._cancel_requested.is_set)
            return self._local_text.refine(text, scene, profession_prompt=profession_prompt,
                                           stream_callback=stream_cb, cancel_check=self._cancel_requested.is_set)
        if action == "translate":
            return self.refiner.translate(
                text, profession_prompt=profession_prompt,
                stream_callback=stream_cb,
                cancel_check=self._cancel_requested.is_set)

        chunks = self._long_text_chunks(text)
        if len(chunks) == 1:
            return self.refiner.refine(
                text, scene, profession_prompt=profession_prompt,
                stream_callback=stream_cb,
                cancel_check=self._cancel_requested.is_set)

        # Extremely long meetings may exceed an API context window. Preserve
        # every chunk, arrange each, then make one final whole-text pass when
        # the intermediate result fits. No chunk is silently dropped.
        arranged_chunks = []
        for index, chunk in enumerate(chunks, 1):
            if self._cancel_requested.is_set():
                return None
            self._update_status(
                f"会议文本较长，正在分层整理 {index}/{len(chunks)}...")
            arranged = self.refiner.refine(
                chunk, scene, profession_prompt=profession_prompt,
                cancel_check=self._cancel_requested.is_set)
            if not arranged and action == "refine":
                return None
            arranged_chunks.append(arranged or chunk)
            partial = "\n".join(arranged_chunks)
            self._ui_dispatch(
                lambda value=partial: self.window.set_result(value, []))
        intermediate = "\n".join(arranged_chunks)
        if len(intermediate) <= 48000:
            final = self.refiner.refine(
                intermediate, scene, profession_prompt=profession_prompt,
                stream_callback=stream_cb,
                cancel_check=self._cancel_requested.is_set)
            return final if action == "refine" else final or intermediate
        return intermediate

    def _finalize_long_recording(self, session, action: str,
                                 recovered: bool = False) -> None:
        try:
            session.wait()
            transcript = session.transcript()
            failed = session.failed_indices
            if self._cancel_requested.is_set():
                session.fail_finalization("用户取消最终处理；分段音频和已转写文本均已保留")
                if transcript:
                    self._ui_dispatch(
                        lambda value=transcript: self.window.set_result(value, []))
                self._update_status(
                    f"已取消统一整理，录音资料保留在 {session.directory.name}")
                return
            if failed:
                session.fail_finalization(
                    f"以下分段仍未识别: {','.join(map(str, failed))}")
                if transcript:
                    self._ui_dispatch(
                        lambda value=transcript: self.window.set_result(value, []))
                self._update_status(
                    f"第 {','.join(map(str, failed))} 段识别失败，音频已保留，"
                    "下次启动会自动恢复后再统一整理")
                return
            if not transcript:
                session.fail_finalization("没有获得有效转写")
                self._update_status("长录音没有获得有效转写，音频已保留")
                return

            scene = session.scene
            correction = self.corrections.apply(transcript, scene)
            processed_source, marks = self.text_processor.process(
                correction.text, None,
                preserve_content=action != "translate")
            self._update_status(
                f"{scene}分段转写完成，正在按当前模式统一整理全文...")
            arranged = self._arrange_long_transcript(
                processed_source, scene, action)
            if self._cancel_requested.is_set():
                session.fail_finalization("用户取消统一整理；完整转写仍保留")
                return
            final_text = arranged or processed_source
            keep_audio = bool(self.config.get(
                "long_recording_keep_audio", True))
            session.complete(final_text, keep_audio=keep_audio)
            if not arranged and action == "refine":
                self._ui_dispatch(lambda value=processed_source: self.window.set_result(value, []))
                self._update_status("长录音整理未完成，原文已保留，未输入")
                return
            if not arranged and action == "translate" and uses_local_text(self.config, action):
                self._ui_dispatch(lambda value=processed_source: self.window.set_result(value, []))
                self._update_status("长录音本地翻译未完成，原文已保留，未输入")
                return
            trace = CorrectionTrace(
                raw_transcript=transcript,
                corrected_transcript=correction.text,
                processed_source=processed_source,
                final_output=final_text,
                scene=scene, action=action,
                correction_result=correction)
            if recovered:
                self._ui_dispatch(
                    lambda value=final_text: self.window.set_result(value, []))
                if final_text and (not self._history or self._history[0] != final_text):
                    self._history.appendleft(final_text)
                self._update_status(
                    f"已恢复并完成上次中断的{scene}录音，结果已显示")
            else:
                self._deliver_result(final_text, marks, None, action, trace)
        except Exception as exc:
            self.logger.exception("长录音最终处理异常")
            try:
                session.fail_finalization(str(exc))
            except Exception:
                pass
            self._update_status(f"长录音处理异常，音频已保留: {exc}")
        finally:
            self._processing = False
            self._cancel_requested.clear()
            if recovered:
                self._long_recovery_active = False
                self._ui_dispatch(lambda: self.window.root.after(
                    1500, self._recover_next_long_recording))

    def _recover_next_long_recording(self) -> None:
        """Resume one interrupted session at a time without auto-typing it."""
        if (self._closing or self._long_recovery_active
                or self.recorder.is_recording or self._processing):
            if not self._closing:
                try:
                    self.window.root.after(5000, self._recover_next_long_recording)
                except Exception:
                    pass
            return
        directories = recoverable_session_directories(
            self._long_recording_root())
        if not directories:
            return
        directory = directories[0]
        try:
            session = LongRecordingSession(
                directory, "通用", "normal",
                recognize_callback=self._recognize_long_segment,
                progress_callback=self._on_long_segment_progress,
                status_callback=self._update_status,
                cancel_check=self._cancel_requested.is_set,
                existing=True)
            self._long_recovery_active = True
            self._processing = True
            self._cancel_requested.clear()
            session.finish_capture()
            self._update_status(
                f"发现上次中断的{session.scene}录音，正在自动恢复分段")
            threading.Thread(
                target=self._finalize_long_recording,
                args=(session, session.action, True),
                name="VoxAI-LongRecovery", daemon=True).start()
        except Exception as exc:
            self._long_recovery_active = False
            self._processing = False
            self.logger.warning(f"恢复长录音失败: {exc}")
            self._update_status(f"恢复上次长录音失败: {exc}")

    def _ask_provider_info(self, asker):
        config = self.runtime_config
        if asker is self.ask_refiner and self.ask_refiner is not None:
            key = config.get("ask_provider", "")
            entry = (config.get("ask_providers", {}) or {}).get(key, {}) or {}
        elif asker is self.omni_refiner and self.omni_refiner is not None:
            key = config.get("omni_provider", "")
            entry = (config.get("omni_providers", {}) or {}).get(key, {}) or {}
            if "aliyun" in key or "dashscope" in (entry.get("base_url", "") or ""):
                key = "aliyun"
        else:
            key = config.get("llm_provider", "")
            entry = (config.get("llm_providers", {}) or {}).get(key, {}) or {
                "base_url": config.get("refine_base_url", ""),
                "api_key": config.get("refine_api_key", ""),
                "model": config.get("refine_model", ""),
            }
        return key, resolve_provider_entry(config, key, entry)

    def _ask_single_turn(self, text: str, profession_prompt: str, stream_cb,
                         asker=None):
        """F7 one-shot route: local snippets, Open-Meteo, then one LLM call."""
        snippet = self.snippets.resolve(text)
        if snippet.matched:
            return snippet.value
        if snippet.status == "missing":
            return f"快捷资料中尚未设置“{snippet.label}”。"
        if snippet.status == "conflict":
            return "快捷资料存在多个匹配项，请在主界面的“快捷资料”中确认：" + "、".join(snippet.choices)
        if self.weather.is_unsupported_realtime_query(text):
            return "当前版本不提供热点或新闻联网；请勿将模型旧知识当作实时信息。"

        if self.weather.is_weather_query(text):
            self._update_status("正在读取 Open-Meteo 实时天气...")
        preparation = self.weather.prepare(
            text, self.snippets.default_city(), self._cancel_requested.is_set)
        tool_result = preparation.result
        if tool_result and tool_result.error:
            if tool_result.error == "cancelled":
                return None
            return tool_result.content or f"天气获取失败：{tool_result.error}"
        # Open-Meteo already produced the complete answer. Do not invoke the LLM:
        # its streamed partials plus the final fallback caused repeated output and
        # overloaded the result box, pet bubble and HUD.
        if tool_result:
            return tool_result.content
        return self._text_only_answer(text, profession_prompt, stream_cb, asker)

    def _text_only_answer(self, text, profession_prompt, stream_cb, asker=None, *, content_contract=""):
        """Use the configured F7 backend; there is no desktop or search tool here."""
        if uses_local_command(self.config):
            return self._local_text.answer(text, cancel_check=self._cancel_requested.is_set,
                                           profession_prompt=profession_prompt,
                                           **({"content_contract": content_contract} if content_contract else {}))
        asker = asker or self.ask_refiner or self.refiner or self.omni_refiner
        if not asker or not getattr(asker, "available", False):
            return None

        display = asker.ask_prompt or TextRefiner.DEFAULT_ASK_PROMPT
        system = ConversationTextRefiner.compile_context_system(display, profession_prompt)
        if content_contract:
            system += "\n" + content_contract
        messages = [{"role": "system", "content": system}]
        messages.append({"role": "user", "content": text})
        context = ConversationContext(
            messages=tuple(messages), summary="", memories=(), recent_turns=(),
            estimated_tokens=max(1, sum(len(m["content"]) for m in messages) // 4),
        )
        result = asker.ask_with_context(
            context, text, native_search="", stream_callback=stream_cb,
            cancel_check=self._cancel_requested.is_set)
        if not result or self._cancel_requested.is_set() or not result.text.strip():
            return None
        return result.text

    def _deliver_result(self, processed_text, ambiguities, answered, mode,
                        trace: Optional[CorrectionTrace] = None):
        """统一输出尾部：上屏结果框、记历史、自动输入/确认、指令答案驻留"""
        self._ui_dispatch(
            lambda text=processed_text, marks=ambiguities: self.window.set_result(text, marks))
        # 结果历史：与最新一条不同才记（供"历史"按钮取回/重复制）
        if processed_text and (not self._history or self._history[0] != processed_text):
            self._history.appendleft(processed_text)

        # 自动输入或等待确认
        self._last_correction_trace = trace
        auto_input = self.config.get("auto_input", True)
        edit_before = self.config.get("edit_before_input", False)
        if auto_input and not edit_before:
            self._update_status("识别完成")
            self._ui_dispatch(lambda text=processed_text, tr=trace: self.window.root.after(
                100, lambda: self._do_input(text, tr)))
        else:
            hint = "识别完成，编辑确认后按 Enter 输入"
            if ambiguities:
                hint += f"（检测到 {len(ambiguities)} 处歧义，已用橙色标出）"
            self._update_status(hint)
            # 确认模式下"识别后复制到剪贴板"：识别完成即进剪贴板
            if self.config.get("copy_result_clipboard", False):
                try:
                    import pyperclip
                    pyperclip.copy(processed_text)
                except Exception:
                    pass

        # 指令模式：AI 答案驻留展示到悬浮球气泡（仅 ask，其它模式不展示）
        if mode == "ask" and answered:
            self._show_ask_result(answered)
            self._react_floating("celebrate_ask")   # 指令成功：搞怪得意

    def _run_omni_pipeline(self, audio_path: Path, mode: str):
        """一体化全局管线：所有模式只用一体化模型（音频直出，不调用其他识别/LLM）。

        F7 可选独立接口路径：一体化转写 → 独立 LLM 指令（默认，可切回一体化）。
        返回 (processed_text, ambiguities, answered)；取消/失败返回 None（状态已报）。
        """
        def cancelled() -> bool:
            if self._cancel_requested.is_set():
                self._update_status("已取消，本次不输出")
                return True
            return False

        profession_prompt = get_profession_prompt(
            self.config.get("scene", "通用"), self._merged_prompt_map(), self.config)
        stream_cb = self._make_stream_callback()

        # F7 永远先转写，再走本地快捷资料/天气/单轮模型，绝不读取历史。
        if mode == "ask":
            self._update_status("正在使用一体化转写...")
            self._react_floating("thinking")
            system = self._omni_system("normal", profession_prompt)
            transcript = self.omni_refiner.chat_audio(
                system, audio_path, stream_cb, self._cancel_requested.is_set)
            if cancelled():
                return None
            if not transcript:
                self._react_fail()
                self._update_status("一体化识别失败，请重试")
                return None
            self._update_status("正在理解指令...")
            self._react_floating("thinking")
            asker = self.ask_refiner or self.refiner or self.omni_refiner
            scene = self.config.get("scene", "通用")
            correction = self.corrections.apply(transcript, scene)
            processed_source, marks = self.text_processor.process(correction.text, None)
            answered = self._ask_single_turn(
                processed_source, profession_prompt, stream_cb, asker)
            if cancelled():
                return None
            if not answered:
                # 独立指令失败：提示后按转写原文输出
                self._update_status("指令失败，已按原文输出")
                processed, marks = self.text_processor.process(transcript, None)
                return processed, marks, None
            return answered, [], answered

        # 一体化单请求路径（F4/F5/F6，及 F7 选一体化时）
        self._update_status({
            "normal": "正在使用一体化识别...",
            "refine": "正在智能整理文本...",
            "translate": "正在翻译...",
            "ask": "正在理解指令..."}.get(mode, "正在处理..."))
        self._react_floating("thinking")
        system = self._omni_system(mode, profession_prompt)
        out = self.omni_refiner.chat_audio(
            system, audio_path, stream_cb, self._cancel_requested.is_set)
        if cancelled():
            return None
        if not out and mode != "normal":
            # 处理失败：降级为纯转写，提示后按原文输出（比什么都没有强）
            fallback_sys = self._omni_system("normal", profession_prompt)
            out = self.omni_refiner.chat_audio(
                fallback_sys, audio_path, stream_cb, self._cancel_requested.is_set)
            if cancelled():
                return None
            if out:
                if mode == "refine":
                    self._ui_dispatch(lambda value=out: self.window.set_result(value, []))
                    self._update_status("整理未完成，原文保留在结果区，未输入")
                    return None
                self._update_status("处理失败，已按原文输出")
                processed, marks = self.text_processor.process(out, None)
                return processed, marks, None
        if not out:
            self._react_fail()
            self._update_status("一体化处理失败，请重试")
            return None
        if mode == "normal":
            processed, marks = self.text_processor.process(out, None)
            return processed, marks, None
        return out, [], (out if mode == "ask" else None)

    def _make_stream_callback(self):
        """LLM 流式增量 → 主窗口结果框实时刷新（80ms 合帧，避免刷爆 Tk 事件队列）"""
        state = {"scheduled": False, "latest": ""}

        def _flush():
            state["scheduled"] = False
            try:
                self.window.set_result(state["latest"])
            except Exception:
                pass

        def _on_delta(partial: str):
            state["latest"] = partial
            if not state["scheduled"]:
                state["scheduled"] = True
                self._ui_dispatch(_flush)

        return _on_delta

    # 静音 RMS 阈值（int16 量级）：环境底噪一般 <60，正常说话 >300
    SILENCE_RMS_THRESHOLD = 100
    # 连续无音量自动停止秒数：防误触热键后一直挂着录音
    SILENCE_AUTO_STOP_S = 60.0

    @staticmethod
    def _is_silent(audio_path: Path) -> bool:
        """判断录音文件是否整体静音（没说话）"""
        try:
            import wave
            import numpy as np
            with wave.open(str(audio_path), "rb") as wf:
                data = wf.readframes(wf.getnframes())
            if not data:
                return True
            arr = np.frombuffer(data, dtype=np.int16).astype(np.float32)
            if arr.size == 0:
                return True
            rms = float(np.sqrt(np.mean(arr ** 2)))
            return rms < VoiceInputApp.SILENCE_RMS_THRESHOLD
        except Exception:
            # 读不出来别拦着，交给识别流程自己报错
            return False

    def _do_input(self, text: str, trace: Optional[CorrectionTrace] = None) -> None:
        """Inject text off the Tk thread so strict WeChat pacing cannot freeze UI."""
        if not text:
            return
        if not self._input_lock.acquire(blocking=False):
            self._update_status("上一次文字仍在输入，请稍候")
            return
        copy_enabled = self.config.get("copy_result_clipboard", False)
        keyboard_generation = self._keyboard_generation
        try:
            target_hwnd = int(ctypes.windll.user32.GetForegroundWindow() or 0)
        except Exception:
            target_hwnd = 0
        self._update_status("正在输入到目标窗口…")

        def finish(receipt) -> None:
            if receipt is not None and receipt.success:
                self._last_injection_receipt = receipt
                sound.play("success")
                self._fail_streak = 0
                self._react_floating("celebrate")
                count = (len(trace.correction_result.replacements)
                         if trace and trace.correction_result else 0)
                suffix = f"（已按记忆修正 {count} 处）" if count else ""
                self._update_status(f"已输入到目标窗口{suffix}")
                # Keep the correction bubble. Only its Modify action opens the editor.
                if trace and self.config.get("correction_coach_enabled", True):
                    self.window.root.after(
                        260, lambda tr=trace: self._show_correction_prompt(tr))
            else:
                sound.play("fail")
                self._react_fail()
                self._update_status("输入失败，请手动复制粘贴")

        def work() -> None:
            receipt = None
            try:
                receipt = self.injector.inject_with_receipt(
                    text, copy_to_clipboard=copy_enabled,
                    keyboard_generation=keyboard_generation,
                    target_hwnd=target_hwnd)
            except Exception as exc:
                self.logger.warning(f"文字注入异常: {exc}")
            finally:
                self._input_lock.release()
            self._ui_dispatch(lambda result=receipt: finish(result))

        try:
            threading.Thread(
                target=work, name="VoxAI-TextInjector", daemon=True).start()
        except Exception:
            self._input_lock.release()
            self._update_status("输入任务启动失败")

    # ─── 设备管理 ─────────────────────────────────

    def _refresh_devices(self) -> None:
        devices = self.recorder.list_devices()
        device_names = ["默认"] + [name for _, name in devices]
        current = self.config.get("audio_device", "默认")
        self.window.update_devices(device_names, current)

    # ─── UI 辅助 ──────────────────────────────────

    def _update_status(self, text: str) -> None:
        text = localize_runtime(text)
        self.logger.info(text)
        self._ui_dispatch(lambda t=text: self.window.set_status(t))
        self._dispatch_status_display(text)

    def _dispatch_status_display(self, text: str) -> None:
        """把状态分发到磨砂弹窗（悬浮窗可见）或 HUD（悬浮窗隐藏）

        驻留规则：录音类与 busy（正在…）中间状态常驻，直到下一条状态顶掉；
        只有终态（完成/失败/提示类）定时自动消失。
        """
        lower = text.casefold()
        kind = "info"
        if (any(k in text for k in ("失败", "错误", "异常", "冲突", "未配置", "超时"))
                or any(k in lower for k in (
                    "failed", "failure", "error", "conflict",
                    "not configured", "timed out", "timeout"))):
            kind = "error"
        elif (any(k in text for k in ("正在", "等待", "下载", "加载"))
              or any(k in lower for k in (
                  "processing", "recording", "waiting", "downloading",
                  "loading", "recognizing", "translating"))):
            kind = "busy"
        elif (any(k in text for k in ("完成", "已输入", "就绪"))
              or any(k in lower for k in (
                  "complete", "completed", "entered", "ready",
                  "re-entered", "saved", "learned"))):
            kind = "ok"

        def _show():
            # 异常吞没兜底：状态显示失败必须见日志（HUD/气泡定格排查用）
            try:
                is_recording = (
                    "录音" in text or "recording" in lower
                    or lower.startswith("record paused")
                    or lower.startswith("record resumed"))
                sticky = (kind == "busy"
                          or ("录音" in text and "请说话" in text)
                          or text.startswith("正在录音")
                          or text.startswith("录音已暂停")
                          or text.startswith("录音继续")
                          or lower.startswith("recording")
                          or lower.startswith("record paused")
                          or lower.startswith("record resumed"))
                if self._feedback:
                    event_kind = ("recording" if is_recording and sticky else
                                  "busy" if kind == "busy" else
                                  "error" if kind == "error" else
                                  "success" if kind == "ok" else "status")
                    self._feedback.publish(FeedbackEvent(
                        event_id=f"status-{time.monotonic_ns()}", kind=event_kind,
                        text=text, duration_ms=5000 if kind == "error" else 3500,
                        sticky=sticky), force=True)
                elif self._floating_visible():
                    if self._status_popup:
                        self._status_popup.show_status(text, sticky=sticky)
                elif self._hud:
                    self._hud.notify(text, kind, sticky=sticky)
            except Exception as e:
                self.logger.warning(f"状态显示异常: {e}")

        self._ui_dispatch(_show)

    def _on_typing_activity(self) -> None:
        """主线程接收无内容的全局打字活动信号，驱动桌宠生气状态。"""
        if not self._correction_editing:
            self._keyboard_generation += 1
        if self._floating_window:
            try:
                self._floating_window.note_typing_activity()
            except Exception:
                pass

    def _show_correction_prompt(self, trace: CorrectionTrace) -> None:
        if (not self._feedback or trace is not self._last_correction_trace
                or self.recorder.is_recording or self._processing
                or self._correction_editing):
            return
        count = len(trace.correction_result.replacements) if trace.correction_result else 0
        text = bi("识别完成", "Recognition complete")
        if count:
            text += bi(
                f" · 已按记忆修正 {count} 处",
                f" · Corrected {count} item(s) from memory")
        event = FeedbackEvent(
            event_id=f"correction-{time.monotonic_ns()}", kind="correction",
            text=text, duration_ms=self._correction_feedback_duration_ms(), sticky=False,
            actions=(
                FeedbackAction(
                    bi("识别正确", "Correct"),
                    lambda: self._feedback.dismiss()),
                FeedbackAction(
                    bi("修改", "Edit"),
                    lambda tr=trace: self._open_correction_dialog(tr)),
                FeedbackAction(
                    bi("关闭", "Close"),
                    lambda: self._feedback.dismiss()),
            ), correction_trace=trace,
        )
        self._feedback.publish(event, force=True)

    def _correction_feedback_duration_ms(self) -> int:
        """Return the shared lifetime for correction prompts and terminal states."""
        try:
            duration = int(self.config.get("correction_prompt_ms", 15000))
        except (TypeError, ValueError):
            duration = 15000
        return max(1000, min(60000, duration))

    def _open_correction_dialog(self, trace: Optional[CorrectionTrace] = None) -> None:
        # 已有弹窗：拉到最前而不是静默忽略（弹窗被其他窗口盖住时用户会"找不到"）
        existing = getattr(self, "_correction_dialog", None)
        if existing is not None:
            try:
                win = existing.window
                if win.winfo_exists():
                    win.deiconify()
                    win.lift()
                    win.attributes("-topmost", True)
                    win.after_idle(lambda w=win: w.attributes("-topmost", False))
                    win.focus_force()
                    return
            except Exception:
                pass
            self._correction_dialog = None
            self._correction_editing = False
        if self._correction_editing:
            # 防御：标记残留但窗口已不在（异常关闭路径漏网），自救重置
            self._correction_editing = False
        trace = trace or self._last_correction_trace
        if not trace:
            self._update_status("本次结果没有可编辑的识别源文本")
            return
        self._correction_editing = True
        try:
            def _closed():
                self._correction_editing = False
                self._correction_dialog = None
            self._correction_dialog = CorrectionDialog(
                self.window.root, trace,
                on_save=lambda edited, candidates, complete: self._save_correction(
                    trace, edited, candidates, complete),
                on_close=_closed)
        except Exception:
            self._correction_editing = False
            self._correction_dialog = None
            raise

    def _save_correction(self, trace: CorrectionTrace, edited: str, candidates,
                         completion) -> None:
        """Commit selected rules first; only then reprocess and replace the input."""
        selected = tuple(candidates or ())

        def work():
            if selected:
                saved = self.corrections.remember_candidates_atomic(selected)
                if not saved.success:
                    message = bi(f"修改点保存失败：{saved.error}",
                                 f"Failed to save correction: {saved.error}")
                    def finish_save_failure():
                        completion(False, message)
                        self._publish_correction_done(
                            message, trace, failed=True)
                    self._ui_dispatch(finish_save_failure)
                    return
                repeated = any(rule.confirm_count >= 3 for rule in saved.rules)
                suffix = bi(
                    "；该问题已重复 3 次，可在设置中复制专家优化话术",
                    "; this issue has occurred three times; you can copy the expert prompt in Settings"
                ) if repeated else ""
                self._update_status(bi(
                    f"已核验保存 {len(saved.rules)} 个局部修改点{suffix}，正在修改原输入...",
                    f"Saved and verified {len(saved.rules)} local correction(s){suffix}; updating the original input..."))
            else:
                self._update_status(bi(
                    "正在修改本次输入（不写入纠错记忆）...",
                    "Updating this input without saving a correction rule..."))
            self._reprocess_after_correction(
                trace, edited, selected, completion,
                exact_only=not bool(selected))

        threading.Thread(target=work, daemon=True).start()

    def _reprocess_after_correction(self, trace: CorrectionTrace, edited: str,
                                    candidates, completion,
                                    exact_only: bool = False) -> None:
        """Re-run the selected function from corrected source, never from final output."""
        try:
            # Manual edits are authoritative for this correction, including punctuation.
            # Do not normalize or auto-punctuate them a second time.
            source = edited.strip()
            ambiguities = []
            output = source
            answered = None
            scene_prompt = get_profession_prompt(
                trace.scene, self._merged_prompt_map(), self.config)
            stream_cb = self._make_stream_callback()
            # “仅修改本次” means the editor text is authoritative. Do not
            # send it through refine/translate/ask again, because a model may
            # normalize away punctuation that the user explicitly corrected.
            if not exact_only and trace.action == "refine":
                refiner = self._local_text if uses_local_text(self.config, "refine") else self.refiner
                result = refiner.refine(
                    source, trace.scene, profession_prompt=scene_prompt,
                    stream_callback=stream_cb,
                    cancel_check=self._cancel_requested.is_set)
                if not result:
                    self._ui_dispatch(lambda: completion(False, "整理未完成，未替换已输入内容"))
                    return
                output = result
            elif not exact_only and trace.action == "translate":
                local_text = uses_local_text(self.config, "translate")
                refiner = self._local_text if local_text else self.refiner
                result = refiner.translate(
                    source, profession_prompt=scene_prompt,
                    stream_callback=stream_cb,
                    cancel_check=self._cancel_requested.is_set)
                if not result and local_text:
                    self._ui_dispatch(lambda: completion(False, "本地翻译未完成，未替换已输入内容"))
                    return
                output = result or source
            elif not exact_only and trace.action == "ask":
                asker = self.ask_refiner or self.refiner
                answered = self._ask_single_turn(source, scene_prompt, stream_cb, asker)
                if not answered and uses_local_command(self.config):
                    self._ui_dispatch(lambda: completion(False, "本地指令未返回结果，未替换原文本"))
                    return
                output = answered or source
            new_trace = CorrectionTrace(
                raw_transcript=trace.raw_transcript,
                corrected_transcript=edited, processed_source=source,
                final_output=output, scene=trace.scene, action=trace.action,
                correction_result=trace.correction_result)
            receipt = self._last_injection_receipt
            current = getattr(self.injector, "last_receipt", None)
            replace_timeout = max(
                300.0, float(self.config.get(
                    "correction_safe_replace_timeout_s", 60)))
            can_replace = (
                trace is self._last_correction_trace
                and self.injector.can_replace(
                    receipt, timeout_s=replace_timeout,
                    current_generation=getattr(current, "generation", -1),
                    keyboard_generation=self._keyboard_generation))
            replaced = False
            if can_replace:
                replacement = self.injector.replace_receipt(
                    receipt, output,
                    copy_to_clipboard=self.config.get("copy_result_clipboard", False),
                    keyboard_generation=self._keyboard_generation)
                replaced = replacement.success
                if replaced:
                    self._last_injection_receipt = replacement
            learned_text = "、".join(
                f"{item.wrong} → {item.corrected}" for item in candidates[:3])
            learned_text = learned_text or bi(
                "本次未写入新的局部规则",
                "No new local correction rule was saved")
            success_message = (
                bi(
                    f"已学习：{learned_text}\n修正文字已重新输入到原文本框",
                    f"Learned: {learned_text}\nCorrected text was re-entered in the original textbox")
                if candidates else
                bi(
                    "本次文字已修正\n修正文字已重新输入到原文本框",
                    "This text was corrected\nCorrected text was re-entered in the original textbox"))

            if replaced:
                def finish_success():
                    self._last_correction_trace = new_trace
                    self.window.set_result(output, ambiguities)
                    completion(True, success_message)
                    self._publish_correction_done(success_message, new_trace)
                self._ui_dispatch(finish_success)
                return

            failure_message = (
                bi(f"已学习：{learned_text}\n", f"Learned: {learned_text}\n")
                + (bi(
                    "原输入位置或内容已变化，未执行自动替换。",
                    "The original input position or content changed; automatic replacement was skipped.")
                   if not can_replace else bi(
                    "未能切回原输入框并删除本次旧文字；未追加修正文，请直接点击重试。",
                    "Could not return to the original textbox and remove the previous voice input. No correction was appended; click Retry.")))
            retry = (
                bi("重试修改原文本", "Retry original-text update"),
                lambda done, r=receipt, tr=new_trace:
                    self._retry_correction_replacement(r, tr, done))

            def finish_failure():
                self._last_correction_trace = new_trace
                self.window.set_result(output, ambiguities)
                completion(False, failure_message, retry)
                self._publish_correction_done(
                    failure_message, new_trace,
                    retry_receipt=receipt, failed=True)
            self._ui_dispatch(finish_failure)
        except Exception as exc:
            self.logger.exception("重新处理纠错文字失败")
            retry = (
                bi("重试处理并修改", "Retry processing and update"),
                lambda done: threading.Thread(
                    target=self._reprocess_after_correction,
                    args=(trace, edited, candidates, done),
                    kwargs={"exact_only": exact_only}, daemon=True).start())
            error = str(exc)
            def finish_processing_failure(err=error):
                message = bi(
                    f"修改点已保存，但重新处理失败：{err}",
                    f"Correction was saved, but reprocessing failed: {err}")
                completion(False, message, retry)
                self._publish_correction_done(message, trace, failed=True)
            self._ui_dispatch(finish_processing_failure)

    def _retry_correction_replacement(self, receipt, trace: CorrectionTrace,
                                      completion=None) -> None:
        """Retry replacement without saving the already committed rules again."""
        def work():
            retry = (
                "重试修改原文本",
                lambda done: self._retry_correction_replacement(
                    receipt, trace, done))
            current = getattr(self.injector, "last_receipt", None)
            safe = self.injector.can_replace(
                receipt,
                timeout_s=max(300.0, float(self.config.get(
                    "correction_safe_replace_timeout_s", 60))),
                current_generation=getattr(current, "generation", -1),
                keyboard_generation=self._keyboard_generation)
            if not safe:
                message = bi(
                    "原输入位置或内容已经变化，为避免误删未执行替换。",
                    "The original input position or content changed; replacement was skipped to avoid deleting other text.")
                def finish_unsafe():
                    if completion:
                        completion(False, message, retry)
                    self._publish_correction_done(
                        message, trace, retry_receipt=receipt, failed=True)
                self._ui_dispatch(finish_unsafe)
                return
            replacement = self.injector.replace_receipt(
                receipt, trace.final_output,
                copy_to_clipboard=self.config.get("copy_result_clipboard", False),
                keyboard_generation=self._keyboard_generation)
            if replacement.success:
                self._last_injection_receipt = replacement
                message = bi(
                    "修改点已学习\n修正文字已重新输入到原文本框",
                    "Correction learned\nCorrected text was re-entered in the original textbox")
                def finish():
                    if completion:
                        completion(True, message)
                    self._publish_correction_done(message, trace)
                self._ui_dispatch(finish)
                return
            message = bi(
                "仍未能切回原输入框并删除本次旧文字，未追加修正文。",
                "Still could not return to the original textbox and remove the old voice input; no correction was appended.")
            def finish_replace_failure():
                if completion:
                    completion(False, message, retry)
                self._publish_correction_done(
                    message, trace, retry_receipt=receipt, failed=True)
            self._ui_dispatch(finish_replace_failure)
        threading.Thread(target=work, daemon=True).start()

    def _publish_correction_done(self, text: str, trace: CorrectionTrace,
                                 retry_receipt=None, *, failed: bool = False) -> None:
        if not self._feedback:
            self._update_status(text)
            return
        actions = []
        if retry_receipt is not None:
            actions.append(FeedbackAction(
                bi("再次修改原文字", "Edit original text again"),
                lambda r=retry_receipt, tr=trace:
                    self._retry_correction_replacement(r, tr)))
        if self.config.get("copy_result_clipboard", False):
            def copy_result():
                import pyperclip
                pyperclip.copy(trace.final_output)
            actions.append(FeedbackAction(bi("复制结果", "Copy result"), copy_result))
        actions.append(FeedbackAction(bi("关闭", "Close"), self._feedback.dismiss))
        self._feedback.publish(FeedbackEvent(
            event_id=f"correction-done-{time.monotonic_ns()}",
            kind="error" if failed else "correction_done", text=text,
            duration_ms=self._correction_feedback_duration_ms(), sticky=False,
            actions=tuple(actions), correction_trace=trace), force=True)

    def _react_floating(self, kind: str) -> None:
        """让悬浮球做短暂情绪反应（未启用悬浮窗时静默跳过）"""
        if self._floating_window:
            try:
                self._floating_window.react(kind)
            except Exception:
                pass

    def _react_fail(self) -> None:
        """失败情绪分级：首次不开心，连续失败(≥2)愤怒；成功时在 _do_input 清零"""
        self._fail_streak = getattr(self, "_fail_streak", 0) + 1
        self._react_floating("angry" if self._fail_streak >= 2 else "sad")

    def _show_ask_result(self, text: str) -> None:
        """指令模式的 AI 答案压轴展示：等"识别完成/已输入"状态播完后再登场，
        气泡或 HUD 驻留最长 8 秒（可被新状态打断）"""
        def _do():
            try:
                duration = int(self.config.get("ask_popup_ms", 8000))
                if self._feedback:
                    self._feedback.publish(FeedbackEvent(
                        event_id=f"ask-{time.monotonic_ns()}", kind="success",
                        text=text, duration_ms=duration), force=True)
            except Exception:
                pass

        self._ui_dispatch(
            lambda: self.window.root.after(2500, _do))

    def _open_settings(self, initial_tab: str = "") -> None:
        if self._settings_creating:
            return
        if self._settings_window is not None:
            try:
                window = self._settings_window.window
                if window.winfo_exists():
                    self._settings_window.refresh_startup_preferences(self.config.get_all())
                    if initial_tab:
                        self._settings_window.select_tab(initial_tab)
                    window.deiconify()
                    window.lift()
                    window.after_idle(window.focus_force)
                    return
            except Exception:
                pass
            self._settings_window = None

        devices = ["默认"] + [name for _, name in self.recorder.list_devices()]

        def on_save(new_config: dict):
            self._apply_settings(new_config)

        settings_config = self.config.get_all()
        scene = self.config.get("scene", "通用")
        rules = sorted(self.corrections.rules_for(scene),
                       key=lambda rule: (rule.hit_count, rule.confirm_count), reverse=True)
        settings_config["_correction_prompt_context"] = [
            {"wrong": rule.wrong, "corrected": rule.corrected,
             "hits": rule.hit_count, "confirms": rule.confirm_count}
            for rule in rules[:12]
        ]
        self._settings_creating = True
        try:
            self._settings_window = SettingsDialog(
                self.window.root,
                settings_config,
                devices,
                on_save=on_save,
                on_close=self._close_settings,
                probe_hotkey=self.hotkey.probe,
                on_local_model_ready=self._on_local_model_ready,
                ui_dispatch=self._ui_dispatch,
                initial_tab=initial_tab,
                binding_path=ensure_dir("config") / "app_bindings.json",
                on_refresh_apps=getattr(self, "_refresh_v4_app_catalog", None),
                on_capture_location=getattr(
                    self, "_capture_location_reference", None),
                on_preview_timer_voice=getattr(
                    self, "_preview_timer_voice", None),
                on_open_memo_manager=getattr(
                    self, "_open_memo_manager", None),
            )
            self._settings_window.window.protocol(
                "WM_DELETE_WINDOW", self._close_settings)
        finally:
            self._settings_creating = False
    def _on_local_model_ready(self, model_name: str) -> None:
        """下载当前选中模型后立即重载，无需重启应用。"""
        if (self._recognizer_type == "whisper"
                and self.config.get("whisper_model_size", "small") == model_name):
            self._init_recognizer()
            self._update_status(f"{model_name} 下载完成，正在加载本地模型…")

    def _close_settings(self) -> None:
        """Hide and reuse the heavy settings widget tree instead of destroying it."""
        if self._settings_window:
            try:
                if self._settings_window.window.winfo_exists():
                    self._settings_window.window.withdraw()
            except Exception:
                pass
    def _save_pet_size(self, size: int) -> None:
        """Persist only the pet size without applying unrelated settings."""
        self.config.set("pet_size", int(size))

    def _apply_settings(self, new_config: dict) -> None:
        """应用新的设置"""
        # 先读旧值再更新，否则比较永远为 False
        old_hotkey = self.config.get("hotkey", "ctrl+alt+r")
        old_hotkey_translate = self.config.get("hotkey_translate", "ctrl+alt+t")
        old_hotkey_refine = self.config.get("hotkey_refine", "ctrl+alt+p")
        old_hotkey_ask = self.config.get("hotkey_ask", "ctrl+alt+a")
        old_ui_lang = self.config.get("ui_lang", "zh_CN")
        old_runtime = self.runtime_config
        old_recognizer = migrate_recognizer_value(old_runtime.get("recognizer", "whisper"))
        old_model_size = old_runtime.get("whisper_model_size", "small")
        old_stt_provider = old_runtime.get("stt_provider", "")
        old_stt_providers = old_runtime.get("stt_providers", {})

        self.config.update(new_config)
        self.runtime_config = build_effective_api_config(self.config.get_all())
        self.corrections.homophone_enabled = bool(
            self.config.get("correction_homophone_enabled", True))

        # 热键变更（四个热键任一变化都重注册）
        if self.config.get("hotkey", "ctrl+alt+r") != old_hotkey or \
           self.config.get("hotkey_translate", "ctrl+alt+t") != old_hotkey_translate or \
           self.config.get("hotkey_refine", "ctrl+alt+p") != old_hotkey_refine or \
           self.config.get("hotkey_ask", "ctrl+alt+a") != old_hotkey_ask:
            self._register_hotkey()

        # 识别器变更（引擎/模型大小/在线供应商或其配置任一变化都重建）
        new_recognizer = migrate_recognizer_value(
            self.runtime_config.get("recognizer", "whisper"))
        if new_recognizer != old_recognizer or \
           self.runtime_config.get("whisper_model_size", "small") != old_model_size or \
           self.runtime_config.get("stt_provider", "") != old_stt_provider or \
           self.runtime_config.get("stt_providers", {}) != old_stt_providers:
            self._recognizer_type = new_recognizer
            self._init_recognizer()
            self.window.set_recognizer(self._recognizer_type)

        # 在线整理配置变更：重建 refiner（创建成本极低，直接重建）
        old_refiner = self.refiner
        old_ask_refiner = self.ask_refiner
        old_omni_refiner = self.omni_refiner
        self.refiner = self._make_refiner()
        if getattr(self, "_local_text", None) is not None:
            self._local_text.target_lang = self.config.get("translate_target", "en")
        self.ask_refiner = self._make_ask_refiner()
        self.omni_refiner = self._make_omni_refiner()

        try:
            old_refiner.close()
        except Exception:
            pass
        if old_ask_refiner is not None and old_ask_refiner is not old_refiner:
            try:
                old_ask_refiner.close()
            except Exception:
                pass
        if old_omni_refiner is not None:
            try:
                old_omni_refiner.close()
            except Exception:
                pass

        # 弹窗不透明度即时生效
        if self._status_popup and "popup_opacity" in new_config:
            self._status_popup.set_opacity(new_config["popup_opacity"])
        if self._hud and "popup_opacity" in new_config:
            self._hud.set_opacity(new_config["popup_opacity"])

        # 提示音反馈开关即时生效
        if "sound_feedback" in new_config:
            sound.set_enabled(new_config["sound_feedback"])

        # 悬浮球耳朵样式即时生效
        if self._floating_window and "pet_ear_style" in new_config:
            self._floating_window.set_ear_style(new_config["pet_ear_style"])

        # 悬浮球模型（robot / V2 主题）即时生效
        if self._floating_window and "pet_model" in new_config:
            self._floating_window.set_pet_model(new_config["pet_model"])

        # HUD 位置即时生效
        if self._hud and "hud_position" in new_config:
            self._hud.set_position(new_config["hud_position"])
        if self._hud and any(key in new_config for key in (
                "hud_font_size", "hud_base_height_ratio",
                "hud_max_width_ratio", "hud_max_height_ratio")):
            self._hud.set_layout_options(
                font_size=self.config.get("hud_font_size", 14),
                base_height_ratio=self.config.get(
                    "hud_base_height_ratio", 0.075),
                max_width_ratio=self.config.get(
                    "hud_max_width_ratio", 0.80),
                max_height_ratio=self.config.get(
                    "hud_max_height_ratio", 0.10),
            )
        if self._status_popup and any(key in new_config for key in (
                "hud_font_size", "hud_base_height_ratio",
                "hud_max_width_ratio", "hud_max_height_ratio")):
            self._status_popup.set_layout_options(
                font_size=self.config.get("hud_font_size", 14),
                base_height_ratio=self.config.get(
                    "hud_base_height_ratio", 0.075),
                max_width_ratio=self.config.get(
                    "hud_max_width_ratio", 0.80),
                max_height_ratio=self.config.get(
                    "hud_max_height_ratio", 0.10),
            )

        # 主题模式变更：即时切换（原位重着色，不销毁窗口）
        new_mode = theme.resolve_mode(new_config.get("theme_mode", theme.get_mode()))
        if "theme_mode" in new_config and new_mode != theme.get_mode():
            theme.set_theme_mode(new_mode)
            self.window.restyle()
            theme.apply_titlebar_mode(self.window.root)
            if self._settings_window:
                theme.restyle(self._settings_window.window)
                theme.apply_titlebar_mode(self._settings_window.window)
            if self._memory_window:
                theme.restyle(self._memory_window.window)
                theme.apply_titlebar_mode(self._memory_window.window)
            if self._status_popup:
                self._status_popup.restyle()
            if self._hud:
                self._hud.restyle()

        # 模式显示子集/改名/自定义模式变更：即时刷新主界面下拉
        if ("professions_visible" in new_config or "profession_names" in new_config
                or "custom_professions" in new_config):
            self.window.set_professions(
                self.config.get("professions_visible") or DEFAULT_VISIBLE,
                self.config.get("profession_names", {}),
                self._custom_mode_names())
            self.window.set_scene(self.config.get("scene", "通用"))

        # 刷新设备列表
        self._refresh_devices()
        # 界面语言变更提示（重启生效）
        if new_config.get("ui_lang") and new_config.get("ui_lang") != old_ui_lang:
            self._update_status(t("msg.restart_needed"))
        else:
            self._update_status("设置已保存")
        # 窗口关闭由 SettingsDialog 的 on_close 统一处理，这里不再销毁

    def _open_memory(self) -> None:
        if self._memory_window is not None:
            # 同样做存活检查，防止死引用导致打不开
            try:
                if self._memory_window.window.winfo_exists():
                    self._memory_window.window.lift()
                    return
            except Exception:
                pass
            self._memory_window = None

        self._memory_window = CorrectionManagerWindow(
            self.window.root, self.corrections,
            self.config.get("scene", "通用"), on_close=self._close_memory,
            last_trace=self._last_correction_trace)
        self._memory_window.window.protocol("WM_DELETE_WINDOW",
                                            lambda: self._close_memory())

    def _close_memory(self) -> None:
        if self._memory_window:
            try:
                if self._memory_window.window.winfo_exists():
                    self._memory_window.window.destroy()
            except Exception:
                pass
            self._memory_window = None

    def _on_manual_input(self) -> None:
        text = self.window.get_result()
        if text:
            trace = self._last_correction_trace
            self._do_input(text, trace if trace and trace.final_output == text else None)
        else:
            self._update_status("没有可输入的内容")

    def _on_remember_correction(self) -> None:
        self._open_correction_dialog(self._last_correction_trace)

    def _open_snippets(self) -> None:
        if self._snippet_window is not None:
            try:
                window = self._snippet_window.window
                if window.winfo_exists():
                    window.deiconify()
                    window.lift()
                    window.after_idle(window.focus_force)
                    return
            except Exception:
                pass
            self._snippet_window = None
        self._snippet_window = SnippetManagerWindow(
            self.window.root, self.snippets, on_close=self._close_snippets)

    def _close_snippets(self) -> None:
        """Hide and reuse local snippet entries for instant close/reopen."""
        if self._snippet_window:
            try:
                if self._snippet_window.window.winfo_exists():
                    self._snippet_window.window.withdraw()
            except Exception:
                pass
    def _open_history(self) -> None:
        """最近结果历史弹窗：取回任意一条到结果框（可复制/再次输入）"""
        if self._history_window is not None:
            try:
                if self._history_window.winfo_exists():
                    self._history_window.lift()
                    return
            except Exception:
                pass
            self._history_window = None

        win = ctk.CTkToplevel(self.window.root)
        self._history_window = win
        win.title(t("history.title"))
        center_child(win, self.window.root, 440, 340)
        win.minsize(360, 260)
        theme.apply_titlebar_mode(win)
        win.protocol("WM_DELETE_WINDOW", self._close_history)

        if not self._history:
            ctk.CTkLabel(win, text=t("history.empty")).pack(pady=30)
            return
        list_frame = ctk.CTkScrollableFrame(win)
        list_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        for text in self._history:
            row = ctk.CTkFrame(list_frame, fg_color="transparent")
            row.pack(fill=tk.X, pady=2)
            row.grid_columnconfigure(0, weight=1)
            preview = text.replace("\n", " ")
            preview = preview[:36] + ("…" if len(preview) > 36 else "")
            ctk.CTkLabel(
                row, text=preview, anchor="w", justify="left", wraplength=285,
                font=("Microsoft YaHei", 11)).grid(
                    row=0, column=0, sticky="ew", padx=(4, 6), pady=2)

            def restore(s=text):
                self.window.set_result(s)
                self._close_history()

            # The action owns a fixed right-side grid column, so long text or a
            # narrow window can wrap the preview but can never hide the button.
            ctk.CTkButton(
                row, text=t("history.restore"), width=72, height=24,
                command=restore).grid(
                    row=0, column=1, sticky="e", padx=(2, 4), pady=2)

    def _close_history(self) -> None:
        if self._history_window:
            try:
                if self._history_window.winfo_exists():
                    self._history_window.destroy()
            except Exception:
                pass
            self._history_window = None

    # ─── 悬浮窗与托盘辅助 ─────────────────────────

    def _toggle_pause(self) -> None:
        """切换录音暂停状态（悬浮窗右键菜单用）"""
        if not self.recorder.is_recording:
            return
        if self.recorder.is_paused:
            self.recorder.resume()
            if self._floating_window:
                self._floating_window.set_paused(False)
            self._update_status("录音继续")
        else:
            self.recorder.pause()
            if self._floating_window:
                self._floating_window.set_paused(True)
            self._update_status("录音已暂停")

    def _hide_floating(self) -> None:
        """隐藏悬浮窗"""
        if self._floating_window:
            self._floating_window.hide()
            self.config.set("floating_window", False)
        if self._status_popup:
            self._status_popup.hide()
        if self._hud:
            self._hud.set_enabled(True)
        if self._feedback:
            self._feedback.transfer()

    def _show_floating(self) -> None:
        """显示悬浮窗"""
        if self._floating_window:
            self._floating_window.show()
            self.config.set("floating_window", True)
        if self._hud:
            self._hud.set_enabled(False)
        if self._feedback:
            self._feedback.transfer()

    def _toggle_floating_window(self) -> None:
        """主界面按钮：切换悬浮窗显示/隐藏"""
        if not self._floating_window:
            return
        if self._floating_window.is_visible():
            self._hide_floating()
        else:
            self._show_floating()

    def _show_window(self) -> None:
        """托盘/热键：显示主窗口"""
        try:
            self.window.restore_from_tray()
            self.window.root.lift()
            self.window.root.attributes("-topmost", True)
            self.window.root.attributes("-topmost", False)
        except Exception as e:
            self.logger.warning(f"显示主窗口失败: {e}")

    def _restart_as_admin(self) -> None:
        """以管理员身份重启（前台为提权应用时，UIPI 会拦截普通进程的热键消息）"""
        try:
            from tkinter import messagebox
            ok = messagebox.askyesno(
                "VoxAI",
                "将以管理员身份重启 VoxAI（用于前台是提权应用/游戏时热键才可达）。\n"
                "系统会弹出 UAC 确认，请选择『是』；若选择『否』，请手动重新打开 VoxAI。",
                parent=self.window.root)
            if not ok:
                return
            import ctypes
            ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, None, None, 1)
            self._on_close()
        except Exception as e:
            self.logger.warning(f"管理员重启失败: {e}")

    def _tray_reachable(self) -> bool:
        tray = self._tray_icon
        return tray is not None and tray.is_available()

    def _check_hidden_tray(self) -> None:
        self._tray_recovery_job = None
        root = self.window.root
        if self._closing or root.state() != "withdrawn":
            return
        if self._tray_reachable():
            self._tray_recovery_job = root.after(2000, self._check_hidden_tray)
        else:
            # Restore a taskbar entry without bringing the window to front.
            root.iconify()

    # ─── 生命周期 ─────────────────────────────────

    def _minimize_main_to_tray(self) -> None:
        """Preserve the explicitly chosen tray action when a tray icon exists."""
        root = self.window.root
        if getattr(self, "_tray_recovery_job", None) is not None:
            root.after_cancel(self._tray_recovery_job)
            self._tray_recovery_job = None
        if self._tray_reachable():
            root.withdraw()
            self._tray_recovery_job = root.after(2000, self._check_hidden_tray)
        else:
            root.iconify()

    def _request_window_close(self) -> None:
        from core.startup_integration import normalize_close_action
        from ui.close_dialog import CloseBehaviorDialog
        if self._closing:
            return
        existing = self._close_behavior_dialog
        if existing is not None:
            existing.window.lift()
            return
        action = normalize_close_action(self.config.get("window_close_action", "ask"))
        if action == "minimize" and not self._tray_reachable():
            # With no tray and the pet hidden, minimizing again would leave
            # no direct exit even after the user recovers the main window.
            action = "ask"
        if action != "ask":
            self._complete_window_close_choice(action, False)
            return
        self._close_behavior_dialog = CloseBehaviorDialog(
            self.window.root, self._complete_window_close_choice,
            self._cancel_window_close)

    def _cancel_window_close(self) -> None:
        self._close_behavior_dialog = None
        self._close_enter_suppressed_until = time.monotonic() + 0.3

    def _complete_window_close_choice(self, action: str, remember: bool) -> None:
        self._close_behavior_dialog = None
        self._close_enter_suppressed_until = time.monotonic() + 0.3
        if action not in ("minimize", "exit"):
            return
        if remember:
            self.config.set("window_close_action", action)
        if action == "minimize":
            self._minimize_main_to_tray()
        else:
            # Only this branch enters the existing subclass cleanup chain.
            self._on_close()

    def _on_close(self) -> None:
        """关闭入口，支持从托盘线程或主线程调用"""
        if self._closing:
            return
        self._closing = True
        if threading.current_thread() is threading.main_thread():
            self._do_close()
        else:
            self._ui_dispatch(self._do_close)

    def _do_close(self) -> None:
        """实际关闭逻辑，必须在主线程执行；幂等，可重复调用"""
        if getattr(self, "_closed", False):
            return
        self._closed = True
        self.logger.info("应用关闭")
        self.recorder.stop()
        long_session = getattr(self, "_long_recording_session", None)
        if long_session is not None:
            try:
                # The disk writer has already closed every completed block.
                # Mark it recoverable; do not wait for network work on exit.
                long_session.finish_capture()
            except Exception as exc:
                self.logger.warning(f"保存长录音恢复状态失败: {exc}")
        self.hotkey.set_typing_activity_callback(None)
        self.hotkey.set_confirmation_key_callback(None)
        try:
            self.hotkey.shutdown()
        except Exception as e:
            self.logger.warning(f"关闭热键管理器失败: {e}")
        if self._tray_icon:
            try:
                self._tray_icon.stop()
            except Exception as e:
                self.logger.warning(f"停止托盘图标失败: {e}")
        if self._status_popup:
            try:
                self._status_popup.destroy()
            except Exception:
                pass
        if self._hud:
            try:
                self._hud.destroy()
            except Exception:
                pass
        if self._floating_window:
            try:
                self._floating_window.destroy()
            except Exception as e:
                self.logger.warning(f"销毁悬浮窗失败: {e}")
        try:
            self.weather.close()
            self.corrections.close()
            self.snippets.close()
        except Exception as e:
            self.logger.warning(f"关闭本地资料库失败: {e}")
        self.window.quit()

        try:
            if self.recognizer:
                self.recognizer.close()
        except Exception as e:
            self.logger.warning(f"关闭识别器失败: {e}")
        try:
            if self.refiner:
                self.refiner.close()
        except Exception as e:
            self.logger.warning(f"关闭在线整理器失败: {e}")
        try:
            if self._local_text:
                self._local_text.worker.close()
        except Exception as e:
            self.logger.warning(f"关闭本地文本模型失败: {e}")
    def _maybe_onboarding(self) -> None:
        """首次启动配置向导：全新安装弹一次；老用户（任一识别商已配 Key）自动跳过"""
        if self.config.get("onboarding_done", False):
            return

        credential_groups = (
            self.config.get("stt_providers", {}) or {},
            self.config.get("provider_credentials", {}) or {},
        )
        for group in credential_groups:
            for entry in group.values():
                if isinstance(entry, dict) and entry.get("api_key"):
                    self.config.update({"onboarding_done": True})
                    return
        from ui.onboarding import OnboardingWizard
        OnboardingWizard(self.window.root, self.config.get_all(),
                         on_save=lambda cfg: self._apply_settings(cfg))

    def run(self) -> None:
        try:
            self.window.root.after(600, self._maybe_onboarding)
        except Exception:
            pass
        self.window.run()


if __name__ == "__main__":
    app = VoiceInputApp()
    app.run()
