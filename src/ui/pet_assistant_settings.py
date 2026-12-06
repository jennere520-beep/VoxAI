"""Reusable content for the main Settings > Pet Assistant page."""
from __future__ import annotations

import json
import os
import re
import tkinter as tk
from pathlib import Path
from tkinter import filedialog
from typing import Callable, Optional

import customtkinter as ctk

from core.companion_service import normalized_routines
from core.speech_notifier import SPEECH_STYLE_OPTIONS, SpeechNotifier


class PetAssistantSettingsPanel:
    def __init__(self, parent, config: dict, binding_path: Optional[Path] = None,
                 on_refresh_apps: Optional[Callable[[], None]] = None,
                 on_capture_location: Optional[Callable] = None,
                 on_preview_timer_voice: Optional[Callable[[str], bool]] = None,
                 on_open_memo_manager: Optional[Callable[[], None]] = None):
        self.parent = parent
        self.config = dict(config)
        self.binding_path = Path(binding_path) if binding_path else None
        self.on_refresh_apps = on_refresh_apps
        self.on_capture_location = on_capture_location
        self.on_preview_timer_voice = on_preview_timer_voice
        self.on_open_memo_manager = on_open_memo_manager
        self._pending_binding: Optional[dict] = None
        self._pending_bindings: Optional[list] = None
        self._binding_rows = []
        self._build()

    @staticmethod
    def _title(parent, text: str):
        ctk.CTkLabel(parent, text=text, font=("Microsoft YaHei UI", 15, "bold")).pack(
            anchor="w", padx=10, pady=(14, 5))

    @staticmethod
    def _switch(parent, text: str, variable):
        ctk.CTkSwitch(parent, text=text, variable=variable).pack(
            anchor="w", padx=12, pady=4)

    @staticmethod
    def _entry_row(parent, label: str, variable, hint: str = "", suffix: str = ""):
        line = ctk.CTkFrame(parent, fg_color="transparent")
        line.pack(fill="x", padx=8, pady=3)
        ctk.CTkLabel(line, text=label, width=108, anchor="w").pack(side="left", padx=4)
        ctk.CTkEntry(line, textvariable=variable, placeholder_text=hint, width=170).pack(
            side="left", padx=4)
        if suffix:
            ctk.CTkLabel(line, text=suffix, text_color="#7f8ba8").pack(side="left", padx=4)

    def _build(self) -> None:
        body = self.parent
        self._title(body, "互动与场景")
        row = ctk.CTkFrame(body, fg_color="transparent")
        row.pack(fill="x", padx=8, pady=3)
        ctk.CTkLabel(row, text="互动语气", width=108, anchor="w").pack(side="left", padx=4)
        mode_map = {"normal": "正常模式", "comfort": "安抚模式", "roast": "吐槽模式"}
        self._mode_label_to_key = {value: key for key, value in mode_map.items()}
        self.mode_var = ctk.StringVar(value=mode_map.get(
            str(self.config.get("companion_mode", "normal")), "正常模式"))
        ctk.CTkOptionMenu(row, variable=self.mode_var, values=list(mode_map.values()),
                          width=170).pack(side="left", padx=4)

        self.work_location_var = ctk.StringVar(
            value=str(self.config.get("companion_work_location", "") or ""))
        self.home_location_var = ctk.StringVar(
            value=str(self.config.get("companion_home_location", "") or ""))
        self._entry_row(body, "工作位置", self.work_location_var, "例如：合肥办公室")
        self._entry_row(body, "生活位置", self.home_location_var, "例如：合肥、家")

        self.auto_location_var = ctk.BooleanVar(
            value=bool(self.config.get("automatic_location_enabled", True)))
        self.network_location_var = ctk.BooleanVar(
            value=bool(self.config.get("network_location_fallback_enabled", False)))
        self.location_refresh_var = ctk.StringVar(
            value=str(self.config.get("location_refresh_minutes", 10)))
        self.location_radius_var = ctk.StringVar(
            value=str(self.config.get("location_match_radius_meters", 1000)))
        self._switch(body, "使用 Windows 系统位置（遵循系统定位权限）", self.auto_location_var)
        self._switch(body, "系统定位失败时允许公网 IP 粗略定位", self.network_location_var)
        self._entry_row(body, "位置更新", self.location_refresh_var, suffix="分钟（5–120）")
        self._entry_row(body, "地点匹配半径", self.location_radius_var, suffix="米（300–3000）")
        capture = ctk.CTkFrame(body, fg_color="transparent")
        capture.pack(fill="x", padx=8, pady=3)
        enabled = "normal" if self.on_capture_location is not None else "disabled"
        ctk.CTkButton(
            capture, text="将当前位置设为公司", width=156, state=enabled,
            command=lambda: self._capture_current_location("work")).pack(
                side="left", padx=4)
        ctk.CTkButton(
            capture, text="将当前位置设为家", width=156, state=enabled,
            command=lambda: self._capture_current_location("home")).pack(
                side="left", padx=4)
        self.location_capture_status = ctk.CTkLabel(
            capture, text="", text_color="#7f8ba8")
        self.location_capture_status.pack(side="left", padx=6)
        ctk.CTkLabel(
            body,
            text=("自动定位周期更新且不保存轨迹；仅保留最新低精度位置和用户填写的工作/生活两个"
                  "本地校准点。不会把公司或家庭地址发送给第三方；匹配成功才使用‘公司/家’语境。"),
            text_color="#7f8ba8", wraplength=540, justify="left").pack(
            anchor="w", padx=12, pady=(1, 7))

        self._title(body, "生活作息问候")
        ctk.CTkButton(
            body, text="打开备忘录与日程管理",
            state="normal" if self.on_open_memo_manager else "disabled",
            command=self.on_open_memo_manager).pack(
            anchor="w", padx=12, pady=(0, 7))
        self.auto_greetings_var = ctk.BooleanVar(
            value=bool(self.config.get("automatic_greetings_enabled", True)))
        self._switch(
            body, "自动问候总开关（上班、吃饭、午睡、下班、睡觉）",
            self.auto_greetings_var)
        ctk.CTkLabel(
            body, text="以下六项可独立开关；关闭总开关会保留时间与单项选择。",
            text_color="#7f8ba8", wraplength=540, justify="left").pack(
            anchor="w", padx=12, pady=(0, 5))
        self.routine_vars = {}
        for routine in normalized_routines(self.config.get("companion_routines", [])):
            enabled = ctk.BooleanVar(value=routine["enabled"])
            clock = ctk.StringVar(value=routine["time"])
            line = ctk.CTkFrame(body, fg_color="transparent")
            line.pack(fill="x", padx=8, pady=2)
            ctk.CTkSwitch(
                line, text=f"{routine['label']}问候", variable=enabled, width=170).pack(
                side="left", padx=4)
            ctk.CTkEntry(line, width=90, textvariable=clock,
                         placeholder_text="HH:MM").pack(side="left", padx=4)
            self.routine_vars[routine["id"]] = (routine, enabled, clock)

        self._title(body, "连续使用与休息")
        self.work_break_var = ctk.BooleanVar(
            value=bool(self.config.get("work_break_enabled", False)))
        self.video_activity_var = ctk.BooleanVar(
            value=bool(self.config.get("video_activity_detection_enabled", True)))
        self._switch(body, "根据实际键鼠活动提醒休息", self.work_break_var)
        self._switch(body, "持续播放视频也计入电脑使用时间", self.video_activity_var)
        self.work_minutes_var = ctk.StringVar(value=str(self.config.get("work_minutes", 45)))
        self.rest_minutes_var = ctk.StringVar(value=str(self.config.get("rest_minutes", 10)))
        self.repeat_minutes_var = ctk.StringVar(
            value=str(self.config.get("work_break_repeat_minutes", 15)))
        self._entry_row(body, "连续使用", self.work_minutes_var, suffix="分钟（5–240）")
        self._entry_row(body, "有效休息", self.rest_minutes_var, suffix="分钟（1–60，无键鼠/视频）")
        self._entry_row(body, "再次提醒", self.repeat_minutes_var, suffix="分钟（5–120）")
        ctk.CTkLabel(
            body, text="只读取最后输入时间和视频进程活动，不记录按键内容、鼠标轨迹或窗口标题。",
            text_color="#7f8ba8", wraplength=540, justify="left").pack(
            anchor="w", padx=12, pady=(1, 7))

        self._title(body, "语音播报与天气互动")
        self.input_status_voice_var = ctk.BooleanVar(value=bool(
            self.config.get("voice_input_status_announcement_enabled", False)))
        self.followup_voice_var = ctk.BooleanVar(value=bool(
            self.config.get("followup_voice_announcement_enabled", True)))
        self.operation_voice_var = ctk.BooleanVar(value=bool(
            self.config.get("operation_result_voice_announcement_enabled", False)))
        self.schedule_operation_voice_var = ctk.BooleanVar(value=bool(
            self.config.get("schedule_operation_voice_announcement_enabled", False)))
        self.timer_voice_var = ctk.BooleanVar(
            value=bool(self.config.get("timer_voice_announcement_enabled", True)))
        self.companion_voice_var = ctk.BooleanVar(
            value=bool(self.config.get("companion_voice_announcement_enabled", True)))
        self.extreme_weather_var = ctk.BooleanVar(
            value=bool(self.config.get("extreme_weather_alerts_enabled", True)))
        self.weekend_advice_var = ctk.BooleanVar(
            value=bool(self.config.get("weekend_advice_enabled", True)))
        self.weekend_time_var = ctk.StringVar(
            value=str(self.config.get("weekend_advice_time", "09:00") or "09:00"))
        speech_switches = ctk.CTkFrame(body, fg_color="transparent")
        speech_switches.pack(fill="x", padx=8, pady=1)
        speech_switches.grid_columnconfigure((0, 1), weight=1, uniform="speech_switch")
        # Keep the original three broad categories on the left and place the
        # three finer controls beside them, avoiding six tall stacked rows.
        speech_rows = (
            (("普通操作结果语音", self.operation_voice_var),
             ("语音输入状态语音", self.input_status_voice_var)),
            (("到时提醒语音（日程/备忘/计时/专注）", self.timer_voice_var),
             ("自动追问与选择语音", self.followup_voice_var)),
            (("天气休息、热点与萌宠语音", self.companion_voice_var),
             ("日程与备忘操作确认语音", self.schedule_operation_voice_var)),
        )
        for row_index, pair in enumerate(speech_rows):
            for column_index, (label, variable) in enumerate(pair):
                ctk.CTkSwitch(
                    speech_switches, text=label, variable=variable).grid(
                        row=row_index, column=column_index, sticky="w",
                        padx=4, pady=4)
        ctk.CTkLabel(
            body, text="自动追问开启时会先播完问题，再自动开始15秒拾音。",
            text_color="#7f8ba8", wraplength=540, justify="left").pack(
                anchor="w", padx=12, pady=(0, 3))
        voice_row = ctk.CTkFrame(body, fg_color="transparent")
        voice_row.pack(fill="x", padx=8, pady=3)
        ctk.CTkLabel(voice_row, text="播报音色", width=108, anchor="w").pack(
            side="left", padx=4)
        self._voice_label_to_key = {
            label: key for key, label in SPEECH_STYLE_OPTIONS}
        configured_style = SpeechNotifier.normalize_style(
            self.config.get("timer_voice_style", "natural"))
        style_to_label = {key: label for key, label in SPEECH_STYLE_OPTIONS}
        self.timer_voice_style_var = ctk.StringVar(
            value=style_to_label[configured_style])
        ctk.CTkOptionMenu(
            voice_row, variable=self.timer_voice_style_var,
            values=list(self._voice_label_to_key), width=250).pack(side="left", padx=4)
        preview_state = "normal" if self.on_preview_timer_voice else "disabled"
        ctk.CTkButton(
            voice_row, text="试听", width=62, state=preview_state,
            command=self._preview_timer_voice).pack(side="left", padx=4)
        self.timer_voice_status = ctk.CTkLabel(
            voice_row, text="", text_color="#7f8ba8")
        self.timer_voice_status.pack(side="left", padx=4)
        ctk.CTkLabel(
            body, text=("提醒和连续对话共用音色。联网音色会把要朗读的回复文字发给微软语音服务，不发送麦克风音频；"
                    "失败时回退本地音色。选「慧慧」可让播报始终离线。"),
            text_color="#7f8ba8", wraplength=540, justify="left").pack(
            anchor="w", padx=12, pady=(0, 5))
        self._switch(body, "极端天气主动提示与应对建议", self.extreme_weather_var)
        line = ctk.CTkFrame(body, fg_color="transparent")
        line.pack(fill="x", padx=8, pady=3)
        ctk.CTkSwitch(line, text="周末天气出行建议", variable=self.weekend_advice_var,
                      width=210).pack(side="left", padx=4)
        ctk.CTkEntry(line, width=90, textvariable=self.weekend_time_var).pack(side="left", padx=4)
        ctk.CTkLabel(line, text="HH:MM", text_color="#7f8ba8").pack(side="left", padx=4)

        self._title(body, "热点新闻、离线与软件指令")
        self.hotspot_var = ctk.BooleanVar(
            value=bool(self.config.get("hotspot_digest_enabled", False)))
        self.hotspot_time_var = ctk.StringVar(
            value=str(self.config.get("hotspot_digest_time", "09:30") or "09:30"))
        line = ctk.CTkFrame(body, fg_color="transparent")
        line.pack(fill="x", padx=8, pady=3)
        ctk.CTkSwitch(
            line, text="热点新闻自动推送", variable=self.hotspot_var,
            width=210).pack(side="left", padx=4)
        ctk.CTkEntry(line, width=90, textvariable=self.hotspot_time_var).pack(
            side="left", padx=4)
        ctk.CTkLabel(line, text="HH:MM", text_color="#7f8ba8").pack(
            side="left", padx=4)
        ctk.CTkLabel(
            body, text=("关闭后仍可手动询问‘今日热点’；结果可查看摘要、复制链接或在浏览器打开原文。"
                        "自动问候、连续使用、天气、周末建议和热点均为独立开关。"),
            text_color="#7f8ba8", wraplength=540, justify="left").pack(
            anchor="w", padx=12, pady=(0, 5))
        self.offline_var = ctk.BooleanVar(
            value=bool(self.config.get("offline_experience_enabled", True)))
        self._switch(body, "启用离线本地指令（计时、作息、软件启动、快捷资料）", self.offline_var)
        self.app_ai_correction_var = ctk.BooleanVar(
            value=bool(self.config.get("app_ai_correction_enabled", True)))
        self._switch(
            body, "本地匹配失败时允许 AI 校正应用名称",
            self.app_ai_correction_var)
        ctk.CTkLabel(
            body,
            text=("AI 仅接收识别文字和本机候选的名称、别名、分类，不接收程序路径；"
                  "只能返回候选编号，并且必须由你确认后才会打开。关闭后仍保留离线同音、"
                  "拼写、简称和缩写匹配。"),
            text_color="#7f8ba8", wraplength=540, justify="left").pack(
                anchor="w", padx=12, pady=(0, 5))

        if self.binding_path is not None:
            self._title(body, "应用别名与对应关系")
            ctk.CTkLabel(
                body, text=("把容易识别错的叫法映射到本机软件；例如“爱迪艾姆”→ IDM。"
                            "同一软件可添加多条别名，保存后立即用于语音打开应用。"),
                text_color="#7f8ba8", wraplength=540, justify="left").pack(
                anchor="w", padx=12, pady=(0, 5))
            heading = ctk.CTkFrame(body, fg_color="transparent")
            heading.pack(fill="x", padx=8)
            ctk.CTkLabel(heading, text="语音别名", width=155, anchor="w").pack(
                side="left", padx=4)
            ctk.CTkLabel(heading, text="对应应用", anchor="w").pack(
                side="left", padx=4, fill="x", expand=True)
            self.binding_list = ctk.CTkFrame(body, fg_color="transparent")
            self.binding_list.pack(fill="x", padx=8, pady=(1, 3))
            for item in self._load_bindings():
                self._add_binding_row(
                    str(item.get("name") or ""), str(item.get("target") or ""))
            controls = ctk.CTkFrame(body, fg_color="transparent")
            controls.pack(fill="x", padx=8, pady=(2, 2))
            ctk.CTkButton(
                controls, text="＋ 添加别名", width=110,
                command=self._add_binding_row).pack(side="left", padx=4)
            ctk.CTkButton(
                controls, text="刷新本机软件列表", width=135,
                state="normal" if self.on_refresh_apps else "disabled",
                command=self.on_refresh_apps).pack(side="left", padx=4)
            self.binding_hint = ctk.CTkLabel(
                body, text=self._binding_summary(), text_color="#7f8ba8",
                wraplength=540, justify="left")
            self.binding_hint.pack(anchor="w", padx=12, pady=(0, 12))

    @staticmethod
    def _clock(value: str, label: str) -> str:
        clean = str(value or "").strip()
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", clean):
            raise ValueError(f"{label}应使用 HH:MM 格式，例如 18:00")
        return clean

    @staticmethod
    def _bounded_int(value, label: str, minimum: int, maximum: int) -> int:
        try:
            number = int(str(value).strip())
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{label}必须是整数。") from exc
        if not minimum <= number <= maximum:
            raise ValueError(f"{label}应在 {minimum}–{maximum} 之间。")
        return number

    def _load_bindings(self) -> list:
        if self.binding_path is None or not self.binding_path.is_file():
            return []
        try:
            payload = json.loads(self.binding_path.read_text(encoding="utf-8"))
            return payload if isinstance(payload, list) else []
        except (OSError, ValueError):
            return []

    def _binding_summary(self) -> str:
        bindings = self._load_bindings()
        if not bindings:
            return "未添加手动绑定；软件列表会自动扫描开始菜单与 Windows 注册项。"
        return f"已保存 {len(bindings)} 条别名；删除行后点击设置窗口底部“保存”才会生效。"

    def _add_binding_row(self, alias: str = "", target: str = "") -> None:
        frame = ctk.CTkFrame(self.binding_list, fg_color="transparent")
        frame.pack(fill="x", pady=2)
        alias_var = ctk.StringVar(value=alias)
        target_var = ctk.StringVar(value=target)
        ctk.CTkEntry(
            frame, textvariable=alias_var, width=155,
            placeholder_text="例如：爱迪艾姆").pack(side="left", padx=4)
        ctk.CTkEntry(
            frame, textvariable=target_var,
            placeholder_text="请选择 EXE 或 LNK").pack(
                side="left", padx=4, fill="x", expand=True)
        row = {"frame": frame, "alias": alias_var, "target": target_var}
        ctk.CTkButton(
            frame, text="选择", width=58,
            command=lambda item=row: self._choose_binding(item)).pack(
                side="left", padx=3)
        ctk.CTkButton(
            frame, text="删除", width=58, fg_color="#6b7280",
            command=lambda item=row: self._remove_binding_row(item)).pack(
                side="left", padx=3)
        self._binding_rows.append(row)

    def _remove_binding_row(self, row: dict) -> None:
        if row in self._binding_rows:
            self._binding_rows.remove(row)
        row["frame"].destroy()

    def _choose_binding(self, row=None) -> None:
        path = filedialog.askopenfilename(
            parent=self.parent.winfo_toplevel(), title="选择软件",
            filetypes=[("应用或快捷方式", "*.exe *.lnk"), ("EXE", "*.exe"), ("快捷方式", "*.lnk")])
        if not path:
            return
        if row is None:
            if not self._binding_rows:
                self._add_binding_row()
            row = self._binding_rows[-1]
        row["target"].set(path)
        if not row["alias"].get().strip():
            row["alias"].set(Path(path).stem)
        self.binding_hint.configure(text=f"待保存：{row['alias'].get()} → {path}")

    def _capture_current_location(self, kind: str) -> None:
        callback = self.on_capture_location
        if callback is None:
            self.location_capture_status.configure(text="当前版本不支持校准")
            return
        label = (self.work_location_var.get() if kind == "work"
                 else self.home_location_var.get()).strip()[:40]
        self.location_capture_status.configure(text="正在读取 Windows 位置…")

        def completed(ok: bool, message: str) -> None:
            try:
                self.location_capture_status.configure(
                    text=message,
                    text_color="#2e9d61" if ok else "#d05b5b")
            except tk.TclError:
                pass

        try:
            callback(kind, label, completed)
        except Exception as exc:
            completed(False, f"校准失败：{exc}")

    def _preview_timer_voice(self) -> None:
        callback = self.on_preview_timer_voice
        if callback is None:
            self.timer_voice_status.configure(text="暂时无法试听", text_color="#d05b5b")
            return
        style = self._voice_label_to_key.get(
            self.timer_voice_style_var.get(), "natural")
        try:
            accepted = bool(callback(style))
        except Exception:
            accepted = False
        self.timer_voice_status.configure(
            text="正在试听…" if accepted else "试听暂不可用",
            text_color="#2e9d61" if accepted else "#d05b5b")
        if accepted:
            try:
                self.parent.after(3500, lambda: self.timer_voice_status.configure(text=""))
            except tk.TclError:
                pass

    def collect(self) -> dict:
        routines = []
        for _routine_id, (routine, enabled, clock) in self.routine_vars.items():
            item = dict(routine)
            item["enabled"] = bool(enabled.get())
            item["time"] = self._clock(clock.get(), item["label"])
            routines.append(item)
        work = self._bounded_int(self.work_minutes_var.get(), "连续使用时长", 5, 240)
        rest = self._bounded_int(self.rest_minutes_var.get(), "有效休息时长", 1, 60)
        repeat = self._bounded_int(self.repeat_minutes_var.get(), "再次提醒间隔", 5, 120)
        location_refresh = self._bounded_int(
            self.location_refresh_var.get(), "位置更新间隔", 5, 120)
        location_radius = self._bounded_int(
            self.location_radius_var.get(), "地点匹配半径", 300, 3000)
        pending = []
        seen = set()
        for row in self._binding_rows:
            alias = row["alias"].get().strip()[:80]
            target = row["target"].get().strip()
            if not alias and not target:
                continue
            if (not alias or "://" in target
                    or Path(target).suffix.casefold() not in {".exe", ".lnk"}):
                raise ValueError("每条软件别名都必须填写名称，并选择 EXE 或 LNK 文件。")
            normalized = re.sub(r"[^0-9a-z\u3400-\u9fff]+", "", alias.casefold())
            if not normalized or normalized in seen:
                raise ValueError(f"软件别名“{alias}”重复或无效。")
            seen.add(normalized)
            pending.append({"name": alias, "target": target})
        self._pending_bindings = pending
        self._pending_binding = pending[0] if pending else None
        return {
            "companion_mode": self._mode_label_to_key[self.mode_var.get()],
            "companion_work_location": self.work_location_var.get().strip()[:40],
            "companion_home_location": self.home_location_var.get().strip()[:40],
            "companion_routines": routines,
            "automatic_greetings_enabled": bool(self.auto_greetings_var.get()),
            "work_break_enabled": bool(self.work_break_var.get()),
            "work_minutes": work,
            "rest_minutes": rest,
            "work_break_repeat_minutes": repeat,
            "video_activity_detection_enabled": bool(self.video_activity_var.get()),
            "voice_input_status_announcement_enabled": bool(
                self.input_status_voice_var.get()),
            "followup_voice_announcement_enabled": bool(
                self.followup_voice_var.get()),
            "operation_result_voice_announcement_enabled": bool(
                self.operation_voice_var.get()),
            "schedule_operation_voice_announcement_enabled": bool(
                self.schedule_operation_voice_var.get()),
            "timer_voice_announcement_enabled": bool(self.timer_voice_var.get()),
            "companion_voice_announcement_enabled": bool(self.companion_voice_var.get()),
            "timer_voice_style": self._voice_label_to_key.get(
                self.timer_voice_style_var.get(), "natural"),
            "automatic_location_enabled": bool(self.auto_location_var.get()),
            "network_location_fallback_enabled": bool(self.network_location_var.get()),
            "location_refresh_minutes": location_refresh,
            "location_match_radius_meters": location_radius,
            "extreme_weather_alerts_enabled": bool(self.extreme_weather_var.get()),
            "weekend_advice_enabled": bool(self.weekend_advice_var.get()),
            "weekend_advice_time": self._clock(self.weekend_time_var.get(), "周末建议时间"),
            "hotspot_digest_enabled": bool(self.hotspot_var.get()),
            "hotspot_digest_time": self._clock(self.hotspot_time_var.get(), "热点提示时间"),
            "offline_experience_enabled": bool(self.offline_var.get()),
            "app_ai_correction_enabled": bool(self.app_ai_correction_var.get()),
        }

    def commit_binding(self) -> None:
        bindings = self._pending_bindings
        if bindings is None or self.binding_path is None:
            return
        self.binding_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.binding_path.with_name(self.binding_path.name + ".tmp")
        with temporary.open("w", encoding="utf-8") as stream:
            json.dump(bindings, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, self.binding_path)
        self._pending_binding = None
        self._pending_bindings = None
        self.binding_hint.configure(
            text=f"已保存 {len(bindings)} 条别名映射。")
        if self.on_refresh_apps:
            self.on_refresh_apps()
