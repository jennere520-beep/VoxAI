"""Compact default-application and search-site editor inside total settings."""
import os
from pathlib import Path
from tkinter import BooleanVar, StringVar
from tkinter import filedialog

import customtkinter as ctk

from core.steward_defaults import PLAYER_LABELS, SITE_LABELS, player_path, validate_template
from core.steward_voice_session import WAKE_EXAMPLES, WAKE_SETTING
from core.steward_online import ENABLED, MODEL, SOURCE, SOURCE_LABELS


class StewardDefaultsPanel:
    def __init__(self, parent, config, *, wake_enabled=False, online_settings=None):
        source = config if isinstance(config, dict) else {}
        self.parent = parent
        self.selected = {}
        self.player_labels = {}
        self.entries = {}
        self.priorities = {}
        audio = ctk.CTkFrame(parent)
        audio.pack(fill="x", padx=5, pady=(6, 4))
        self.voice_wake_var = BooleanVar(master=parent, value=wake_enabled is True)
        self.voice_wake_switch = ctk.CTkSwitch(audio, text="本地语音唤醒（默认关闭）", variable=self.voice_wake_var)
        self.voice_wake_switch.pack(anchor="w", padx=10, pady=(10, 4))
        ctk.CTkLabel(audio, text="开启并保存后，VoxAI 运行时在本机监听唤醒词。\n"
                     + " / ".join(WAKE_EXAMPLES) + "\n唤醒后直接进入连续对话；关闭不影响手动开启连续聊天。",
                     anchor="w", justify="left", wraplength=550).pack(fill="x", padx=10, pady=(0, 9))
        model_box = ctk.CTkFrame(parent)
        model_box.pack(fill="x", padx=5, pady=(4, 5))
        self.online_enabled = BooleanVar(master=parent)
        self.online_source = StringVar(master=parent)
        self.online_model = StringVar(master=parent)
        ctk.CTkSwitch(model_box, text="管家在线理解（本机不能确定时使用）",
                      variable=self.online_enabled).pack(anchor="w", padx=10, pady=(8, 5))
        row = ctk.CTkFrame(model_box, fg_color="transparent")
        row.pack(fill="x", padx=10, pady=2)
        ctk.CTkComboBox(row, values=list(SOURCE_LABELS.values()), state="readonly", width=138,
                        variable=self.online_source).pack(side="left", padx=(0, 6))
        ctk.CTkLabel(row, text="模型 ID").pack(side="left", padx=(0, 5))
        ctk.CTkEntry(row, textvariable=self.online_model).pack(
            side="left", fill="x", expand=True)
        ctk.CTkLabel(model_box, text="所选服务需已配置 HTTPS 和 API Key。模型 ID 留空跟随该服务；填写后独立于 F7。仅发送当前指令文字，"
                     "不发送录音、文件或应用清单；模型建议需在本机确认，断网时仍可执行明确的本机指令。",
                     anchor="w", justify="left", wraplength=540).pack(fill="x", padx=10, pady=(3, 8))
        self.refresh_online(online_settings or {})
        apps = ctk.CTkFrame(parent)
        apps.pack(fill="x", padx=5, pady=(6, 4))
        apps.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(apps, text="默认应用（仅影响 VoxAI）",
                     font=("Microsoft YaHei", 13, "bold")).grid(
                         row=0, column=0, columnspan=4, sticky="w", padx=10, pady=(8, 4))
        for index, (kind, description) in enumerate(PLAYER_LABELS.items(), start=1):
            path = source.get(kind + "_player", "")
            self.selected[kind] = path if isinstance(path, str) else ""
            ctk.CTkLabel(apps, text=description, anchor="w", width=105).grid(row=index, column=0, padx=10, pady=3)
            label = ctk.CTkLabel(apps, text="", anchor="w", justify="left", wraplength=330)
            label.grid(row=index, column=1, sticky="ew", padx=(0, 7))
            self.player_labels[kind] = label
            self._label(kind)
            ctk.CTkButton(apps, text="选择程序…", width=88, height=26,
                          command=lambda k=kind: self.choose_player(k)).grid(row=index, column=2, padx=3)
            ctk.CTkButton(apps, text="跟随系统", width=79, height=26,
                          command=lambda k=kind: self.set_player(k, "")).grid(row=index, column=3, padx=(3, 9))
        ctk.CTkLabel(apps, text="选择已安装的 .exe，不改 Windows 默认应用。爱奇艺/优酷客户端可按片名在线搜索，"
                     "无需本机片源；其他播放器用于本机文件。明确说网站/网页时才直接用浏览器。",
                     anchor="w", justify="left", wraplength=565).grid(
                         row=4, column=0, columnspan=4, sticky="w", padx=10, pady=(5, 8))

        websites = ctk.CTkFrame(parent)
        websites.pack(fill="x", padx=5, pady=(4, 6))
        websites.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(websites, text="默认搜索网站",
                     font=("Microsoft YaHei", 13, "bold")).grid(
                         row=0, column=0, columnspan=4, sticky="w", padx=10, pady=(8, 2))
        ctk.CTkLabel(websites, text="把网站搜索 URL 里的关键词替换成 {query}。例如 https://网站/search?q={query}。\n"
                     "已选视频客户端时优先该应用；下方优先级用于没有默认客户端的情况。\n"
                     "名称可用于语音：「在电影站找星际穿越」「在音乐站找晴天」。"
                     "仅在执行搜索时发送关键词，不填密码、Key 或令牌。",
                     anchor="w", justify="left", wraplength=565).grid(
                         row=1, column=0, columnspan=4, sticky="w", padx=10, pady=(2, 8))
        for row, (kind, description) in enumerate(SITE_LABELS.items()):
            top = row * 2 + 2
            ctk.CTkLabel(websites, text=description, width=83, anchor="w").grid(
                row=top, column=0, rowspan=2, sticky="nw", padx=(10, 4), pady=4)
            url_box = ctk.CTkEntry(websites, placeholder_text="https://…{query}（留空不启用）")
            url_box.grid(row=top, column=1, columnspan=3, sticky="ew", padx=(0, 10), pady=(3, 2))
            name_box = ctk.CTkEntry(websites, width=166, placeholder_text="站点语音名称（可选）")
            name_box.grid(row=top + 1, column=1, sticky="w", pady=(1, 7))
            self.entries[kind] = (url_box, name_box)
            for box, suffix in ((url_box, "_url"), (name_box, "_site_name")):
                value = source.get(kind + suffix)
                if isinstance(value, str) and value:
                    box.insert(0, value)
            if kind != "resource":
                preference = ctk.CTkComboBox(websites, values=["本机优先", "网站优先"],
                                             state="readonly", width=115)
                preference.set("网站优先" if source.get(kind + "_web_first") is True else "本机优先")
                preference.grid(row=top + 1, column=3, padx=(0, 10), pady=(1, 7))
                self.priorities[kind] = preference
        self.status = ctk.CTkLabel(parent, text="", anchor="w", justify="left", wraplength=565)
        self.status.pack(fill="x", padx=12)

    def _label(self, kind):
        value = self.selected[kind]
        text = str(Path(value)) if value else "跟随系统"
        self.player_labels[kind].configure(text=text)

    def set_player(self, kind, value):
        path = player_path(value) if value else None
        if value and path is None:
            self.status.configure(text="请选择已安装在本机固定盘上的播放器或浏览器 .exe，不支持脚本、快捷方式和命令行解释器。")
            return False
        self.selected[kind] = str(path) if path else ""
        self._label(kind)
        self.status.configure(text="更改会在点击总设置的「保存」后生效。")
        return True

    def choose_player(self, kind):
        installed = self.selected[kind]
        initial = str(Path(installed).parent) if installed else os.environ.get("ProgramFiles", "")
        path = filedialog.askopenfilename(parent=self.parent.winfo_toplevel(),
                                          initialdir=initial, title="选择" + PLAYER_LABELS[kind],
                                          filetypes=[("Windows 应用", "*.exe")])
        if path:
            self.set_player(kind, path)

    def collect(self):
        output = {kind + "_player": path for kind, path in self.selected.items()}
        for kind, (url_box, name_box) in self.entries.items():
            try:
                template = validate_template(url_box.get())
            except ValueError as exc:
                raise ValueError(SITE_LABELS[kind] + "网址：" + str(exc)) from exc
            label = name_box.get().strip()
            if len(label) > 32:
                raise ValueError(SITE_LABELS[kind] + "的站点名称最多 32 个字。")
            output.update({kind + "_url": template, kind + "_site_name": label})
            if kind in self.priorities:
                output[kind + "_web_first"] = bool(template and self.priorities[kind].get() == "网站优先")
        return output

    def collect_voice(self):
        return {WAKE_SETTING: self.voice_wake_var.get() is True}

    def collect_online(self):
        source = next((key for key, label in SOURCE_LABELS.items() if label == self.online_source.get()), "ask")
        return {ENABLED: self.online_enabled.get() is True, SOURCE: source, MODEL: self.online_model.get().strip()[:160]}

    def refresh_voice(self, enabled):
        self.voice_wake_var.set(enabled is True)

    def refresh_online(self, config):
        self.online_enabled.set(config.get(ENABLED, False) is True)
        self.online_source.set(SOURCE_LABELS.get(config.get(SOURCE), SOURCE_LABELS["ask"]))
        self.online_model.set(str(config.get(MODEL, "") or ""))
