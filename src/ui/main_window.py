"""主界面模块 - 基于 CustomTkinter"""
import tkinter as tk
from tkinter import messagebox
from typing import Callable, List, Optional

import customtkinter as ctk

from core.professions import PROFESSIONS, display_name, internal_name
from core.stt_presets import ENGINE_OPTIONS
from ui import theme
from utils.i18n import t
from utils.version import APP_DISPLAY_VERSION, APP_WEBSITE_URL


class MainWindow:
    """应用主窗口"""

    SCENES = PROFESSIONS
    RECOGNIZERS = ENGINE_OPTIONS
    # 翻译目标语言（显示名, 语言代码）
    LANG_OPTIONS = [
        ("英语", "en"), ("中文", "zh"), ("日语", "ja"), ("韩语", "ko"),
        ("法语", "fr"), ("德语", "de"), ("西班牙语", "es"), ("俄语", "ru"),
    ]

    def __init__(self,
                 on_toggle_recording: Callable[[], None],
                 on_scene_changed: Callable[[str], None],
                 on_recognizer_changed: Callable[[str], None],
                 on_device_changed: Callable[[str], None],
                 on_auto_input_changed: Callable[[bool], None],
                 on_edit_before_input_changed: Callable[[bool], None],
                 on_open_settings: Callable[[], None],
                 on_open_memory: Callable[[], None],
                 on_manual_input: Callable[[], None],
                 on_remember_correction: Callable[[], None],
                 on_toggle_floating: Callable[[], None],
                 on_translate_target_changed: Callable[[str], None],
                 on_open_history: Optional[Callable[[], None]] = None,
                 on_open_snippets: Optional[Callable[[], None]] = None,
                 on_open_memos: Optional[Callable[[], None]] = None,
                 on_open_disk_manager: Optional[Callable[[], None]] = None,
                 on_open_steward: Optional[Callable[[], None]] = None,
                 on_open_file_search: Optional[Callable[[], None]] = None,
                 on_text_recording: Optional[Callable[[str], None]] = None):

        self.on_toggle_recording = on_toggle_recording
        self.on_scene_changed = on_scene_changed
        self.on_recognizer_changed = on_recognizer_changed
        self.on_device_changed = on_device_changed
        self.on_auto_input_changed = on_auto_input_changed
        self.on_edit_before_input_changed = on_edit_before_input_changed
        self.on_open_settings = on_open_settings
        self.on_open_memory = on_open_memory
        self.on_manual_input = on_manual_input
        self.on_remember_correction = on_remember_correction
        self.on_toggle_floating = on_toggle_floating
        self.on_translate_target_changed = on_translate_target_changed
        self.on_open_history = on_open_history or (lambda: None)
        self.on_open_snippets = on_open_snippets or (lambda: None)
        self.on_open_memos = on_open_memos or (lambda: None)
        self.on_open_disk_manager = on_open_disk_manager
        self.on_open_steward = on_open_steward
        self.on_open_file_search = on_open_file_search
        self.on_text_recording = on_text_recording
        self._text_record_buttons = {}
        self._help_dialog = None
        # CustomTkinter records maximized physical dimensions as normal logical
        # dimensions. A later DPI callback scales them again, so the restore
        # rectangle grows on every tray/minimize cycle. Keep an independent
        # normal-size snapshot and never overwrite it while zoomed/hidden.
        self._stable_normal_size = (520, 440)
        self._window_restore_pending = False
        self._restore_to_zoomed = False
        self._normal_size_capture_after = None

        theme.apply_theme()

        # 模式显示状态（app 启动后通过 set_professions 注入配置）
        self._prof_visible = list(PROFESSIONS)
        self._prof_names = {}
        self._scene_internal = "通用"  # 当前选中模式的内置名（显示名可能已被改名）

        self.root = theme.branded_root()
        self.root.title(f"VoxAI {APP_DISPLAY_VERSION}")
        self.root.geometry("520x440")
        self.root.minsize(500, 400)
        self.root.bind("<Configure>", self._guard_normal_window_size, add="+")
        self.root.bind("<Unmap>", self._mark_window_hidden, add="+")
        self.root.bind("<Map>", self._schedule_window_stabilize, add="+")
        self._install_dpi_resize_guard()

        self._build_ui()
        self.restyle()
        theme.apply_titlebar_mode(self.root)

    def _install_dpi_resize_guard(self) -> None:
        """Wrap CTk's window callback before it can scale a maximized size."""
        self._ctk_original_set_scaling = self.root._set_scaling
        self.root._set_scaling = self._safe_root_scaling
        try:
            callbacks = ctk.ScalingTracker.window_widgets_dict.get(self.root, [])
            for index, callback in enumerate(tuple(callbacks)):
                if (getattr(callback, "__self__", None) is self.root
                        and getattr(callback, "__name__", "") == "_set_scaling"):
                    callbacks[index] = self._safe_root_scaling
                    break
        except Exception:
            pass

    def _safe_root_scaling(self, new_widget_scaling, new_window_scaling) -> None:
        # CTk._set_scaling reads _current_width/_current_height. While maximized,
        # those fields contain the monitor size; restore our independent normal
        # baseline both before and after CTk applies the new DPI.
        self._sync_ctk_normal_size()
        self._ctk_original_set_scaling(new_widget_scaling, new_window_scaling)
        self._sync_ctk_normal_size()

    def _native_is_zoomed(self) -> bool:
        try:
            import ctypes
            try:
                hwnd = int(self.root.wm_frame(), 16)
            except (TypeError, ValueError, tk.TclError):
                hwnd = int(self.root.winfo_id())
            return bool(ctypes.windll.user32.IsZoomed(hwnd))
        except Exception:
            try:
                return self.root.state() == "zoomed"
            except Exception:
                return False

    def _sync_ctk_normal_size(self) -> None:
        """Keep CTk's private DPI baseline on the last real normal size."""
        width, height = self._stable_normal_size
        try:
            self.root._current_width = int(width)
            self.root._current_height = int(height)
        except Exception:
            pass

    def _cancel_normal_size_capture(self) -> None:
        job, self._normal_size_capture_after = self._normal_size_capture_after, None
        if job:
            try:
                self.root.after_cancel(job)
            except Exception:
                pass

    def _capture_normal_window_size(self) -> None:
        self._normal_size_capture_after = None
        try:
            state = self.root.state()
        except Exception:
            return
        if (state != "normal" or self._native_is_zoomed()
                or self._window_restore_pending):
            self._sync_ctk_normal_size()
            return
        try:
            width = max(500, int(self.root._current_width))
            height = max(400, int(self.root._current_height))
        except (AttributeError, TypeError, ValueError):
            return
        self._stable_normal_size = (width, height)
        self._restore_to_zoomed = False

    def _guard_normal_window_size(self, event=None) -> None:
        if event is not None and getattr(event, "widget", None) is not self.root:
            return
        try:
            state = self.root.state()
        except Exception:
            return
        zoomed = state == "zoomed" or self._native_is_zoomed()
        if zoomed:
            self._cancel_normal_size_capture()
            self._restore_to_zoomed = True
            self._sync_ctk_normal_size()
            return
        if state != "normal" or self._window_restore_pending:
            self._cancel_normal_size_capture()
            self._sync_ctk_normal_size()
            return
        # A maximize transition first emits a Configure event while Tk still
        # reports "normal". Clear only the restore-state flag now; capture the
        # size after idle, when the native state is authoritative.
        self._restore_to_zoomed = False
        self._cancel_normal_size_capture()
        try:
            self._normal_size_capture_after = self.root.after_idle(
                self._capture_normal_window_size)
        except Exception:
            self._normal_size_capture_after = None

    def _mark_window_hidden(self, event=None) -> None:
        if event is not None and getattr(event, "widget", None) is not self.root:
            return
        try:
            if self.root.state() == "zoomed" or self._native_is_zoomed():
                self._restore_to_zoomed = True
        except Exception:
            pass
        self._cancel_normal_size_capture()
        self._window_restore_pending = True
        self._sync_ctk_normal_size()

    def _schedule_window_stabilize(self, event=None) -> None:
        if event is not None and getattr(event, "widget", None) is not self.root:
            return
        # Map is also emitted by some maximize/unmaximize transitions. Only a
        # preceding real Unmap/withdraw marks a tray restore as pending.
        if not self._window_restore_pending:
            return
        try:
            self.root.after_idle(self._stabilize_mapped_window)
        except Exception:
            self._window_restore_pending = False

    def _stabilize_mapped_window(self) -> None:
        try:
            if self.root.state() in {"withdrawn", "iconic"}:
                return
            width, height = self._stable_normal_size
            self._sync_ctk_normal_size()
            # CTk geometry accepts logical units and applies the active DPI once.
            # Supplying only WxH preserves the user's monitor and position.
            self.root.geometry(f"{width}x{height}")
            if self._restore_to_zoomed:
                self.root.state("zoomed")
                self._sync_ctk_normal_size()
        finally:
            self._window_restore_pending = False

    def restore_from_tray(self) -> None:
        self._window_restore_pending = True
        self._sync_ctk_normal_size()
        self.root.deiconify()
        self.root.after_idle(self._stabilize_mapped_window)

    def _build_ui(self) -> None:
        # 主容器
        main_frame = ctk.CTkFrame(self.root)
        main_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        # ─── 状态栏 ─────────────────────────────────
        status_frame = ctk.CTkFrame(main_frame)
        status_frame.pack(fill=tk.X, pady=(0, 8))

        # 状态呼吸灯（随状态变色）
        self._status_dot = tk.Canvas(status_frame, width=14, height=14,
                                     highlightthickness=0, bd=0)
        self._status_dot.pack(side=tk.LEFT, padx=(10, 0), pady=5)
        self._set_status_dot(theme.ACCENT_INDIGO)

        self.status_label = ctk.CTkLabel(status_frame, text=t("status.ready"), font=("Microsoft YaHei", 13, "bold"))
        self.status_label.pack(side=tk.LEFT, padx=10, pady=5)

        self.engine_label = ctk.CTkLabel(status_frame, text="引擎: -", font=("Microsoft YaHei", 10))
        self.engine_label.pack(side=tk.RIGHT, padx=10, pady=5)

        # 热键提示放在状态栏，底部按钮区不再被它挤占
        self.hint_label = ctk.CTkLabel(status_frame, text="", font=("Microsoft YaHei", 10))
        self.hint_label.pack(side=tk.RIGHT, padx=10, pady=5)

        # ─── 控制按钮 ───────────────────────────────
        control_frame = ctk.CTkFrame(main_frame)
        control_frame.pack(fill=tk.X, pady=(0, 8))

        self.record_button = ctk.CTkButton(
            control_frame,
            text=t("btn.record_start"),
            font=("Microsoft YaHei", 13),
            height=40,
            command=self.on_toggle_recording
        )
        self.record_button.pack(side=tk.LEFT, padx=5, pady=5, fill=tk.X, expand=True)

        ctk.CTkButton(
            control_frame,
            text=t("btn.settings"),
            width=80,
            height=40,
            command=self.on_open_settings
        ).pack(side=tk.LEFT, padx=5, pady=5)

        ctk.CTkButton(
            control_frame,
            text=t("btn.memory"),
            width=80,
            height=40,
            command=self.on_open_memory
        ).pack(side=tk.LEFT, padx=5, pady=5)

        ctk.CTkButton(
            control_frame,
            text=t("btn.help"),
            width=80,
            height=40,
            command=self._show_help
        ).pack(side=tk.LEFT, padx=5, pady=5)

        # ─── 设置面板 ───────────────────────────────
        settings_frame = ctk.CTkFrame(main_frame)
        settings_frame.pack(fill=tk.X, pady=(0, 8))

        # 模式
        ctk.CTkLabel(settings_frame, text=t("label.profession")).grid(row=0, column=0, padx=5, pady=5, sticky="w")
        self.scene_var = ctk.StringVar(value="通用")
        self.scene_combo = ctk.CTkComboBox(
            settings_frame,
            values=self.SCENES,
            variable=self.scene_var,
            width=110,
            command=self._on_scene_change
        )
        self.scene_combo.grid(row=0, column=1, padx=5, pady=5, sticky="w")

        # 识别引擎
        ctk.CTkLabel(settings_frame, text=t("label.engine")).grid(row=0, column=2, padx=5, pady=5, sticky="w")
        self.engine_var = ctk.StringVar(value="whisper")
        self.engine_combo = ctk.CTkComboBox(
            settings_frame,
            values=[r[1] for r in self.RECOGNIZERS],
            width=110,
            command=self._on_recognizer_change
        )
        self.engine_combo.grid(row=0, column=3, padx=5, pady=5, sticky="w")

        # 音频设备
        ctk.CTkLabel(settings_frame, text=t("label.mic")).grid(row=1, column=0, padx=5, pady=5, sticky="w")
        self.device_var = ctk.StringVar(value="默认")
        self.device_combo = ctk.CTkComboBox(
            settings_frame,
            values=["默认"],
            variable=self.device_var,
            width=150,
            command=self._on_device_change
        )
        self.device_combo.grid(row=1, column=1, columnspan=2, padx=5, pady=5, sticky="w")

        # 复选框
        self.auto_input_var = ctk.BooleanVar(value=True)
        self.auto_input_checkbox = ctk.CTkCheckBox(
            settings_frame,
            text=t("check.auto_input"),
            variable=self.auto_input_var,
            command=self._on_auto_input_change
        )
        self.auto_input_checkbox.grid(row=1, column=3, padx=5, pady=5, sticky="w")

        self.edit_before_input_var = ctk.BooleanVar(value=False)
        self.edit_before_input_checkbox = ctk.CTkCheckBox(
            settings_frame,
            text=t("check.edit_first"),
            variable=self.edit_before_input_var,
            command=self._on_edit_before_input_change
        )
        self.edit_before_input_checkbox.grid(row=2, column=3, padx=5, pady=5, sticky="w")

        # 翻译目标语言
        ctk.CTkLabel(settings_frame, text=t("label.translate_target")).grid(row=2, column=0, padx=5, pady=5, sticky="w")
        self.translate_target_var = ctk.StringVar(value="en")
        self.translate_target_combo = ctk.CTkComboBox(
            settings_frame,
            values=[name for name, _ in self.LANG_OPTIONS],
            width=100,
            command=self._on_translate_target_change
        )
        self.translate_target_combo.grid(row=2, column=1, padx=5, pady=5, sticky="w")
        self.translate_target_combo.set("英语")

        # ─── 底部操作（先 pack 并放在底部，缩小窗口时优先保证可见）───
        bottom_frame = ctk.CTkFrame(main_frame)
        bottom_frame.pack(side=tk.BOTTOM, fill=tk.X)

        for key, cmd in (("btn.copy", self._copy_result),
                          ("btn.clear", self._clear_result),
                          ("备忘与日程", self.on_open_memos),
                          ("btn.history", self._open_history),
                          ("快捷资料", self.on_open_snippets),
                          ("btn.floating", self.on_toggle_floating)):
            ctk.CTkButton(bottom_frame, text=t(key) if key.startswith("btn.") else key, command=cmd,
                          width=64, height=30).pack(
                side=tk.LEFT, padx=2, pady=5, fill=tk.X, expand=True
            )

        # ─── 识别结果 ───────────────────────────────
        result_frame = ctk.CTkFrame(main_frame)
        result_frame.pack(fill=tk.BOTH, expand=True, pady=(0, 8))

        result_header = ctk.CTkFrame(result_frame, fg_color="transparent")
        result_header.pack(fill=tk.X, padx=8, pady=(6, 0))
        ctk.CTkLabel(result_header, text=t("label.result"),
                     font=("Microsoft YaHei", 12, "bold")).pack(side=tk.LEFT)
        if self.on_text_recording is not None:
            for action, label in (("refine", "录音整理"), ("translate", "录音翻译")):
                button = ctk.CTkButton(result_header, text=label, width=74, height=27,
                                      command=lambda mode=action: self.on_text_recording(mode))
                button.pack(side=tk.LEFT, padx=(5, 0))
                self._text_record_buttons[action] = (button, label)
        if self.on_open_disk_manager is not None:
            self.disk_manager_button = ctk.CTkButton(
                result_header, text="磁盘管理", width=88, height=27,
                command=self.on_open_disk_manager)
            self.disk_manager_button.pack(side=tk.RIGHT)
        if self.on_open_steward is not None:
            self.steward_button = ctk.CTkButton(
                result_header, text="智能管家", width=85, height=27,
                command=self.on_open_steward)
            self.steward_button.pack(side=tk.RIGHT, padx=(0, 5))
        if self.on_open_file_search is not None:
            self.file_search_button = ctk.CTkButton(
                result_header, text="找文件", width=70, height=27,
                command=self.on_open_file_search)
            self.file_search_button.pack(side=tk.RIGHT, padx=(0, 5))

        self.result_text = ctk.CTkTextbox(result_frame, font=("Microsoft YaHei", 12), wrap="word")
        self.result_text.pack(fill=tk.BOTH, expand=True, padx=8, pady=8)
        # Enter = 确认并输入到目标窗口；Shift+Enter = 换行（编辑长文本保留）
        self.result_text.bind("<Return>", self._on_result_enter)
        self.result_text.bind("<Shift-Return>", lambda e: None)

    # ─── 回调 ─────────────────────────────────────

    def _on_scene_change(self, choice: str) -> None:
        # 下拉显示的是显示名，回调前换算回内置名
        internal = internal_name(choice, self._prof_names)
        self._scene_internal = internal
        self.on_scene_changed(internal)

    def _on_recognizer_change(self, choice: str) -> None:
        for key, label in self.RECOGNIZERS:
            if label == choice:
                self.engine_var.set(key)
                self.on_recognizer_changed(key)
                break

    def _on_device_change(self, choice: str) -> None:
        self.on_device_changed(choice)

    def _on_translate_target_change(self, choice: str) -> None:
        for name, code in self.LANG_OPTIONS:
            if name == choice:
                self.translate_target_var.set(code)
                self.on_translate_target_changed(code)
                break

    def set_translate_target(self, code: str) -> None:
        """从配置恢复翻译目标语言"""
        self.translate_target_var.set(code)
        for name, c in self.LANG_OPTIONS:
            if c == code:
                self.translate_target_combo.set(name)
                return
        # 未知代码时显示原始值
        self.translate_target_combo.set(code)

    def _on_auto_input_change(self) -> None:
        self.on_auto_input_changed(self.auto_input_var.get())

    def _on_edit_before_input_change(self) -> None:
        self.on_edit_before_input_changed(self.edit_before_input_var.get())

    def _copy_result(self) -> None:
        text = self.result_text.get("0.0", "end").strip()
        if text:
            try:
                import pyperclip
                pyperclip.copy(text)
                self.set_status(t("msg.copied"))
            except Exception as e:
                self.set_status(f"复制失败: {e}")

    def _clear_result(self) -> None:
        self.result_text.delete("0.0", "end")

    def _manual_input(self) -> None:
        self.on_manual_input()

    def _on_result_enter(self, _event) -> str:
        """结果框 Enter：确认并输入到目标窗口（Shift+Enter 仍换行）"""
        self.on_manual_input()
        return "break"

    def _open_history(self) -> None:
        """历史按钮：由 app 侧弹出最近结果列表（数据在 app 的历史队列里）"""
        self.on_open_history()

    def _remember_correction(self) -> None:
        """Edit the last recognition source, never the model-rewritten result."""
        current_text = self.get_result()
        if not current_text:
            messagebox.showwarning("VoxAI", t("msg.no_result"), parent=self.root)
            return
        self.on_remember_correction()

    def _show_help(self) -> None:
        """帮助弹窗：各功能需要配置哪些设置 + 官网入口"""
        import webbrowser
        existing = self._help_dialog
        if existing is not None:
            try:
                if existing.winfo_exists():
                    existing.deiconify()
                    existing.lift()
                    existing.after_idle(existing.focus_force)
                    return
            except Exception:
                pass
            self._help_dialog = None

        dialog = ctk.CTkToplevel(self.root)
        self._help_dialog = dialog
        dialog.title("VoxAI 帮助")
        dialog.transient(self.root)
        from utils.monitors import center_child
        center_child(dialog, self.root, 480, 520)
        theme.apply_titlebar_mode(dialog)

        def close_help() -> None:
            """Hide and reuse the immutable help window."""
            try:
                dialog.withdraw()
            except Exception:
                pass

        dialog.protocol("WM_DELETE_WINDOW", close_help)

        guide = (
            "【基础：语音识别】\n"
            "主界面「引擎」二选一：\n"
            "· 在线识别：识别准、速度快，需到 设置 → 语音识别 填对应厂商的 API Key；\n"
            "· 本地识别：无需 API Key，可在设置中查看和选择本地模型。\n"
            "\n"
            "【录音整理／录音翻译】\n"
            "按主界面对应按钮开始，按同一个按钮停止；也能用设置里的专用快捷键。\n"
            "这两条路径只处理文字，不执行电脑指令。翻译使用主界面选好的目标语言。\n"
            "需要离线时，到「设置 → AI 模型 → 整理 / 翻译」选本地快速模型（支持中英互译）；\n"
            "在线模式和原 API 设置可以继续用。\n"
            "\n"
            "【智能管家】\n"
            "按管家快捷键（默认 F7）说「你能做什么」，查看电脑操作、观影和日常安排。\n"
            "本机工具优先，一般问答仍可在设置里选择本地或独立 AI 接口。\n"
            "\n"
            "【一体化模型（推荐）】\n"
            "设置 → 一体化：开启后 识别+整理+翻译+指令 全部共用这一个接口，\n"
            "少一次网络往返，响应更快；支持阿里 Omni、豆包（火山引擎）。\n"
            "\n"
            "【官网】\n"
            "下载地址、使用说明书、激活流程都在官网，点下方「打开官网」直达。"
        )
        text = ctk.CTkTextbox(dialog, font=("Microsoft YaHei", 12), wrap="word")
        text.pack(fill=tk.BOTH, expand=True, padx=15, pady=(15, 5))
        text.insert("1.0", guide)
        text.configure(state="disabled")

        btn_frame = ctk.CTkFrame(dialog, fg_color="transparent")
        btn_frame.pack(fill=tk.X, padx=15, pady=15)
        ctk.CTkButton(
            btn_frame, text="打开官网 ↗",
            command=lambda: webbrowser.open(APP_WEBSITE_URL)).pack(side=tk.LEFT, padx=5)
        ctk.CTkButton(
            btn_frame, text="关闭",
            command=close_help).pack(side=tk.RIGHT, padx=5)

    # ─── 公共方法 ─────────────────────────────────

    def _set_status_dot(self, color: str) -> None:
        """状态呼吸灯变色"""
        try:
            self._status_dot.configure(bg=theme.BG_CARD)
            self._status_dot.delete("all")
            self._status_dot.create_oval(2, 2, 12, 12, fill=color, outline="")
        except Exception:
            pass

    def set_status(self, text: str) -> None:
        self.status_label.configure(text=text)
        # 呼吸灯按状态语义变色
        if any(k in text for k in ("失败", "错误", "异常", "冲突", "未配置", "超时")):
            self._set_status_dot(theme.DANGER)
        elif any(k in text for k in ("正在", "等待", "下载", "加载")):
            self._set_status_dot(theme.ACCENT_PURPLE)
        elif any(k in text for k in ("完成", "已输入", "就绪")):
            self._set_status_dot(theme.SUCCESS)
        elif "录音" in text:
            self._set_status_dot(theme.DANGER)
        else:
            self._set_status_dot(theme.ACCENT_INDIGO)

    def set_engine_status(self, text: str) -> None:
        self.engine_label.configure(text=text)

    def set_recording(self, recording: bool, action: str = "normal") -> None:
        if recording:
            self.record_button.configure(text=t("btn.record_stop"), fg_color=theme.DANGER, hover_color="#D94060")
        else:
            self.record_button.configure(text=t("btn.record_start"), fg_color=theme.ACCENT_INDIGO, hover_color=theme.ACCENT_PURPLE)
        callback = self.on_toggle_recording
        if recording and action in self._text_record_buttons:
            callback = lambda: self.on_text_recording(action)
        self.record_button.configure(command=callback)
        for mode, (button, label) in self._text_record_buttons.items():
            active = recording and action == mode
            button.configure(text="停止并" + label[2:] if active else label,
                             fg_color=theme.DANGER if active else theme.ACCENT_INDIGO,
                             state="normal" if active or not recording else "disabled")

    def set_result(self, text: str, ambiguities: Optional[List[tuple]] = None) -> None:
        self.result_text.delete("0.0", "end")
        self.result_text.insert("0.0", text)
        self._clear_ambiguity_tags()
        if ambiguities:
            self.highlight_ambiguities(ambiguities)

    def _clear_ambiguity_tags(self) -> None:
        try:
            self.result_text._textbox.tag_remove("ambig", "1.0", "end")
        except Exception:
            pass

    def highlight_ambiguities(self, ambiguities: List[tuple]) -> None:
        """用橙色下划线标出歧义词位置"""
        try:
            tb = self.result_text._textbox
            tb.tag_config("ambig", foreground="#e67e22", underline=True)
            for start, end, _explanation in ambiguities:
                tb.tag_add("ambig", f"1.0+{start}c", f"1.0+{end}c")
        except Exception:
            pass

    def set_hotkey_hint(self, hint: str) -> None:
        """显示热键提示文本（由 App 组合好传入）"""
        self.hint_label.configure(text=hint)

    def append_result(self, text: str) -> None:
        self.result_text.insert("end", text)

    def get_result(self) -> str:
        return self.result_text.get("0.0", "end").strip()

    def update_devices(self, devices: List[str], current: str = "默认") -> None:
        self.device_combo.configure(values=devices)
        if current in devices:
            self.device_var.set(current)
        elif devices:
            self.device_var.set(devices[0])

    def set_professions(self, visible, names_map, custom_names=()) -> None:
        """刷新模式下拉：visible 为内置名子集（空=全部），names_map 改名映射，
        custom_names 为自定义模式名（原名直显，不走改名映射）"""
        self._prof_visible = list(visible) if visible else list(PROFESSIONS)
        self._prof_names = dict(names_map or {})
        self._prof_custom = [n for n in (custom_names or []) if n]
        # 当前选中的模式（含自定义）即使被隐藏也保留在下拉里，避免选择丢失
        current = self._scene_internal
        names = list(self._prof_visible) + self._prof_custom
        if current not in names:
            names.append(current)
        labels = [display_name(n, self._prof_names) if n in PROFESSIONS else n
                  for n in names]
        self.scene_combo.configure(values=labels)
        self.scene_var.set(
            display_name(current, self._prof_names) if current in PROFESSIONS else current)

    def set_scene(self, scene: str) -> None:
        if scene in PROFESSIONS:
            self._scene_internal = scene
            self.scene_var.set(display_name(scene, self._prof_names))

    def set_recognizer(self, recognizer: str) -> None:
        for key, label in self.RECOGNIZERS:
            if key == recognizer:
                self.engine_var.set(key)
                self.engine_combo.set(label)
                break

    def restyle(self) -> None:
        """主题切换时整体重着色（补上 theme.restyle 覆盖不到的细节）"""
        theme.restyle(self.root)
        theme.style_button(self.record_button, primary=True)
        # restyle 会把所有 Label 刷成主色， muted 标签需重设；状态灯是裸 Canvas 也要重设背景
        self.hint_label.configure(text_color=theme.TEXT_MUTED)
        self.engine_label.configure(text_color=theme.TEXT_MUTED)
        try:
            self._status_dot.configure(bg=theme.current("BG_CARD"))
        except Exception:
            pass

    def run(self) -> None:
        self.root.mainloop()

    def quit(self) -> None:
        self.root.quit()
        self.root.destroy()
