"""Compact settings window for V4 reminders, pet context and app bindings."""
from __future__ import annotations

import json
import os
import re
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

from core.companion_service import normalized_routines
from utils.monitors import center_child


class V4AssistantDialog:
    def __init__(self, master, config: dict, binding_path: Path,
                 on_save, on_refresh_apps=None, on_close=None):
        self.config = dict(config)
        self.binding_path = Path(binding_path)
        self.on_save = on_save
        self.on_refresh_apps = on_refresh_apps
        self.on_close = on_close
        self.window = ctk.CTkToplevel(master)
        self.window.title("V4 助手与萌宠设置")
        self.window.geometry("650x720")
        self.window.minsize(600, 620)
        center_child(self.window, master, 650, 720)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.window.transient(master)

        body = ctk.CTkScrollableFrame(self.window)
        body.pack(fill="both", expand=True, padx=14, pady=(14, 8))
        body.grid_columnconfigure(1, weight=1)
        row = 0

        ctk.CTkLabel(body, text="萌宠互动", font=("Microsoft YaHei UI", 17, "bold")).grid(
            row=row, column=0, columnspan=2, sticky="w", padx=8, pady=(6, 10))
        row += 1
        ctk.CTkLabel(body, text="互动语气").grid(row=row, column=0, sticky="w", padx=8, pady=6)
        mode_map = {"normal": "正常模式", "comfort": "安抚模式", "roast": "吐槽模式"}
        self.mode_var = ctk.StringVar(value=mode_map.get(
            str(config.get("companion_mode", "normal")), "正常模式"))
        ctk.CTkOptionMenu(body, variable=self.mode_var,
                          values=list(mode_map.values())).grid(
            row=row, column=1, sticky="ew", padx=8, pady=6)
        row += 1
        self.work_location_var = ctk.StringVar(
            value=str(config.get("companion_work_location", "") or ""))
        self.home_location_var = ctk.StringVar(
            value=str(config.get("companion_home_location", "") or ""))
        for label, variable, hint in (
                ("工作位置", self.work_location_var, "例如：公司、合肥办公室"),
                ("生活位置", self.home_location_var, "例如：家、宿舍")):
            ctk.CTkLabel(body, text=label).grid(row=row, column=0, sticky="w", padx=8, pady=6)
            ctk.CTkEntry(body, textvariable=variable, placeholder_text=hint).grid(
                row=row, column=1, sticky="ew", padx=8, pady=6)
            row += 1
        ctk.CTkLabel(
            body, text="位置仅由你手动填写并保存在本机，用于调整提醒文案；V4 不会后台上传定位。",
            text_color="#7f8ba8", wraplength=550, justify="left").grid(
            row=row, column=0, columnspan=2, sticky="w", padx=8, pady=(2, 12))
        row += 1

        ctk.CTkLabel(body, text="生活作息", font=("Microsoft YaHei UI", 17, "bold")).grid(
            row=row, column=0, columnspan=2, sticky="w", padx=8, pady=(10, 8))
        row += 1
        self.routine_vars = {}
        for routine in normalized_routines(config.get("companion_routines", [])):
            enabled = ctk.BooleanVar(value=routine["enabled"])
            clock = ctk.StringVar(value=routine["time"])
            line = ctk.CTkFrame(body, fg_color="transparent")
            line.grid(row=row, column=0, columnspan=2, sticky="ew", padx=4, pady=3)
            line.grid_columnconfigure(1, weight=1)
            ctk.CTkSwitch(line, text=routine["label"], variable=enabled).grid(
                row=0, column=0, sticky="w", padx=4)
            ctk.CTkEntry(line, width=90, textvariable=clock,
                         placeholder_text="HH:MM").grid(row=0, column=2, padx=4)
            self.routine_vars[routine["id"]] = (routine, enabled, clock)
            row += 1

        ctk.CTkLabel(body, text="工作 / 休息循环",
                     font=("Microsoft YaHei UI", 17, "bold")).grid(
            row=row, column=0, columnspan=2, sticky="w", padx=8, pady=(14, 8))
        row += 1
        self.work_break_var = ctk.BooleanVar(
            value=bool(config.get("work_break_enabled", False)))
        ctk.CTkSwitch(body, text="启用循环提醒", variable=self.work_break_var).grid(
            row=row, column=0, columnspan=2, sticky="w", padx=8, pady=6)
        row += 1
        self.work_minutes_var = ctk.StringVar(value=str(config.get("work_minutes", 45)))
        self.rest_minutes_var = ctk.StringVar(value=str(config.get("rest_minutes", 10)))
        for label, variable, suffix in (
                ("连续工作", self.work_minutes_var, "分钟（5–240）"),
                ("休息时间", self.rest_minutes_var, "分钟（1–60）")):
            line = ctk.CTkFrame(body, fg_color="transparent")
            line.grid(row=row, column=0, columnspan=2, sticky="ew", padx=4, pady=3)
            ctk.CTkLabel(line, text=label, width=100, anchor="w").pack(side="left", padx=4)
            ctk.CTkEntry(line, width=90, textvariable=variable).pack(side="left", padx=4)
            ctk.CTkLabel(line, text=suffix, text_color="#7f8ba8").pack(side="left", padx=4)
            row += 1

        ctk.CTkLabel(body, text="热点与离线", font=("Microsoft YaHei UI", 17, "bold")).grid(
            row=row, column=0, columnspan=2, sticky="w", padx=8, pady=(14, 8))
        row += 1
        self.hotspot_var = ctk.BooleanVar(
            value=bool(config.get("hotspot_digest_enabled", False)))
        self.hotspot_time_var = ctk.StringVar(
            value=str(config.get("hotspot_digest_time", "09:30") or "09:30"))
        ctk.CTkSwitch(body, text="每日热点提示", variable=self.hotspot_var).grid(
            row=row, column=0, sticky="w", padx=8, pady=6)
        ctk.CTkEntry(body, width=100, textvariable=self.hotspot_time_var).grid(
            row=row, column=1, sticky="e", padx=8, pady=6)
        row += 1
        self.offline_var = ctk.BooleanVar(
            value=bool(config.get("offline_experience_enabled", True)))
        ctk.CTkSwitch(
            body, text="启用离线本地指令（计时、作息、软件启动、快捷资料）",
            variable=self.offline_var).grid(
            row=row, column=0, columnspan=2, sticky="w", padx=8, pady=6)
        row += 1

        ctk.CTkLabel(body, text="软件别名 / 手动绑定",
                     font=("Microsoft YaHei UI", 17, "bold")).grid(
            row=row, column=0, columnspan=2, sticky="w", padx=8, pady=(14, 8))
        row += 1
        binding_line = ctk.CTkFrame(body, fg_color="transparent")
        binding_line.grid(row=row, column=0, columnspan=2, sticky="ew", padx=4, pady=4)
        binding_line.grid_columnconfigure(0, weight=1)
        self.binding_name_var = ctk.StringVar()
        self.binding_target_var = ctk.StringVar()
        ctk.CTkEntry(binding_line, textvariable=self.binding_name_var,
                     placeholder_text="你习惯说的软件名").grid(row=0, column=0, sticky="ew", padx=4)
        ctk.CTkButton(binding_line, text="选择 EXE/LNK", width=110,
                      command=self._choose_binding).grid(row=0, column=1, padx=4)
        row += 1
        self.binding_hint = ctk.CTkLabel(
            body, text=self._binding_summary(), text_color="#7f8ba8",
            wraplength=550, justify="left")
        self.binding_hint.grid(row=row, column=0, columnspan=2, sticky="w", padx=8, pady=(0, 8))

        footer = ctk.CTkFrame(self.window, fg_color="transparent")
        footer.pack(fill="x", padx=14, pady=(4, 12))
        ctk.CTkButton(footer, text="取消", fg_color="#536078",
                      command=self.close).pack(side="right", padx=5)
        ctk.CTkButton(footer, text="保存", command=self.save).pack(side="right", padx=5)

    def _load_bindings(self) -> list:
        if not self.binding_path.is_file():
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
        return "已有绑定：" + "、".join(str(item.get("name") or "") for item in bindings[:8])

    def _choose_binding(self) -> None:
        path = filedialog.askopenfilename(
            parent=self.window, title="选择软件",
            filetypes=[("应用或快捷方式", "*.exe *.lnk"), ("EXE", "*.exe"), ("快捷方式", "*.lnk")])
        if not path:
            return
        self.binding_target_var.set(path)
        if not self.binding_name_var.get().strip():
            self.binding_name_var.set(Path(path).stem)
        self.binding_hint.configure(text=f"待保存：{self.binding_name_var.get()} → {path}")

    @staticmethod
    def _clock(value: str, label: str) -> str:
        value = value.strip()
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value):
            raise ValueError(f"{label}应使用 HH:MM 格式，例如 18:00")
        return value

    def save(self) -> None:
        try:
            routines = []
            for _routine_id, (routine, enabled, clock) in self.routine_vars.items():
                item = dict(routine)
                item["enabled"] = bool(enabled.get())
                item["time"] = self._clock(clock.get(), item["label"])
                routines.append(item)
            work_minutes = int(self.work_minutes_var.get())
            rest_minutes = int(self.rest_minutes_var.get())
            if not 5 <= work_minutes <= 240 or not 1 <= rest_minutes <= 60:
                raise ValueError("工作时长应为5–240分钟，休息时长应为1–60分钟。")
            hotspot_time = self._clock(self.hotspot_time_var.get(), "热点提示时间")
            mode = {"正常模式": "normal", "安抚模式": "comfort", "吐槽模式": "roast"}[
                self.mode_var.get()]
            updates = {
                "companion_mode": mode,
                "companion_work_location": self.work_location_var.get().strip()[:40],
                "companion_home_location": self.home_location_var.get().strip()[:40],
                "companion_routines": routines,
                "work_break_enabled": bool(self.work_break_var.get()),
                "work_minutes": work_minutes,
                "rest_minutes": rest_minutes,
                "hotspot_digest_enabled": bool(self.hotspot_var.get()),
                "hotspot_digest_time": hotspot_time,
                "offline_experience_enabled": bool(self.offline_var.get()),
            }
            alias = self.binding_name_var.get().strip()[:80]
            target = self.binding_target_var.get().strip()
            if alias or target:
                if not alias or Path(target).suffix.casefold() not in {".exe", ".lnk"}:
                    raise ValueError("软件绑定必须填写名称，并选择 EXE 或 LNK 文件。")
                bindings = self._load_bindings()
                bindings = [item for item in bindings
                            if str(item.get("name") or "").casefold() != alias.casefold()]
                bindings.append({"name": alias, "target": target})
                self.binding_path.parent.mkdir(parents=True, exist_ok=True)
                temporary = self.binding_path.with_name(self.binding_path.name + ".tmp")
                with temporary.open("w", encoding="utf-8") as stream:
                    json.dump(bindings, stream, ensure_ascii=False, indent=2)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, self.binding_path)
            self.on_save(updates)
            if self.on_refresh_apps and (alias or target):
                self.on_refresh_apps()
            self.close()
        except (ValueError, OSError) as exc:
            messagebox.showerror("无法保存", str(exc), parent=self.window)

    def show(self) -> None:
        self.window.deiconify()
        self.window.lift()
        self.window.after_idle(self.window.focus_force)

    def close(self) -> None:
        try:
            self.window.withdraw()
        finally:
            if self.on_close:
                self.on_close()
