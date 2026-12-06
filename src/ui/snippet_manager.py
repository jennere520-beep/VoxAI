"""Local personal snippet editor."""
from __future__ import annotations

import tkinter as tk
from tkinter import messagebox

import customtkinter as ctk

from core.personal_snippets import PRESET_LABELS, PersonalSnippetStore
from ui import theme
from utils.monitors import center_child


class SnippetManagerWindow:
    def __init__(self, parent, store: PersonalSnippetStore, on_close=None):
        self.store = store
        self.on_close = on_close
        self.window = ctk.CTkToplevel(parent)
        self.window.title("快捷资料")
        self.window.geometry("650x560")
        self.window.transient(parent)
        theme.restyle(self.window)
        self.window.protocol("WM_DELETE_WINDOW", self._close)
        ctk.CTkLabel(self.window,
                     text="F7 可直接说“输入邮箱地址”“填写我的手机号”。\n"
                          "文书署名优先使用这里的本人姓名；留空时可使用专门标注“本人姓名：…”或“文书署名：…”的备忘。"
                          "资料在本机回填，不随提示词发送。",
                     wraplength=600, justify="left").pack(anchor="w", padx=16, pady=14)
        self.list_frame = ctk.CTkScrollableFrame(self.window)
        self.list_frame.pack(fill=tk.BOTH, expand=True, padx=16, pady=(0, 10))
        self._entries = {}
        self._reload()
        footer = ctk.CTkFrame(self.window, fg_color="transparent")
        footer.pack(fill=tk.X, padx=16, pady=(0, 14))
        ctk.CTkButton(footer, text="新增自定义资料", command=self._add_custom).pack(side=tk.LEFT)
        ctk.CTkButton(footer, text="保存", command=self._save).pack(side=tk.RIGHT)
        center_child(self.window, parent, 650, 560)

    def _reload(self):
        for child in self.list_frame.winfo_children():
            child.destroy()
        existing = {item.label: item for item in self.store.list_all()}
        self._entries = {}
        self._initial = {}
        labels = list(PRESET_LABELS) + [x for x in existing if x not in PRESET_LABELS]
        for row, label in enumerate(labels):
            ctk.CTkLabel(self.list_frame, text="文书署名\n（本人姓名）" if label == "姓名" else label,
                         width=95, anchor="w", justify="left").grid(
                row=row, column=0, padx=6, pady=5, sticky="w")
            entry = ctk.CTkEntry(self.list_frame, width=190, placeholder_text="本人姓名（可不填）" if label == "姓名" else "")
            entry.grid(row=row, column=1, padx=6, pady=5, sticky="ew")
            if label in existing:
                entry.insert(0, existing[label].value)
            alias_entry = ctk.CTkEntry(
                self.list_frame, width=135, placeholder_text="语音别名，用 / 分隔")
            alias_entry.grid(row=row, column=2, padx=6, pady=5, sticky="ew")
            if label in existing and existing[label].aliases:
                alias_entry.insert(0, " / ".join(existing[label].aliases))
            # 已存在的条目给删除按钮（预设空行不给；删除只影响本机存储）
            if label in existing:
                ctk.CTkButton(
                    self.list_frame, text="删除", width=54,
                    fg_color=theme.current("DANGER"),
                    command=lambda l=label: self._delete(l)).grid(
                        row=row, column=3, padx=4, pady=5)
            self._entries[label] = (entry, alias_entry)
            self._initial[label] = (entry.get(), alias_entry.get(), existing[label].id if label in existing else None)
        self.list_frame.grid_columnconfigure(1, weight=3)
        self.list_frame.grid_columnconfigure(2, weight=1)

    def _delete(self, label: str) -> None:
        if not messagebox.askyesno(
                "VoxAI", f"删除快捷资料「{label}」？删除后 F7 将无法再调用它。",
                parent=self.window):
            return
        item = next((x for x in self.store.list_all() if x.label == label), None)
        if item is not None:
            self.store.delete(item.id)
        self._reload()

    def _save(self):
        try:
            edits, clear_name = [], None
            for label, (entry, alias_entry) in self._entries.items():
                value = entry.get().strip()
                previous, previous_aliases, row_id = self._initial[label]
                if value == previous and alias_entry.get() == previous_aliases:
                    continue
                if label == "姓名" and not value and row_id is not None:
                    clear_name = row_id
                elif value:
                    if label == "姓名" and (len(value) > 80 or not value.isprintable()):
                        raise ValueError("本人姓名应为不超过 80 个字符的单行文字。")
                    self.store._validate(label, value)
                    aliases = tuple(item.strip() for item in
                                    alias_entry.get().replace("，", "/").split("/")
                                    if item.strip())
                    edits.append((label, value, aliases))
            if clear_name is not None and not messagebox.askyesno(
                    "清空本人姓名", "清除快捷资料中已保存的姓名？文书仍可使用明确标注的署名备忘。\n"
                    "选“否”将返回编辑，不保存本次修改。", parent=self.window):
                return
            for label, value, aliases in edits:
                self.store.set(label, value, aliases=aliases)
            if clear_name is not None:
                self.store.delete(clear_name)
            self._reload()
            messagebox.showinfo("VoxAI", "快捷资料已保存。", parent=self.window)
        except ValueError as exc:
            messagebox.showwarning("VoxAI", str(exc), parent=self.window)

    def _add_custom(self):
        dialog = ctk.CTkInputDialog(text="输入资料标签（例如：项目编号）", title="新增快捷资料")
        label = (dialog.get_input() or "").strip()
        if not label:
            return
        if label in self._entries:
            messagebox.showinfo("VoxAI", "该标签已存在。", parent=self.window)
            return
        try:
            self.store._validate(label, "占位")
        except ValueError as exc:
            messagebox.showwarning("VoxAI", str(exc), parent=self.window)
            return
        self.store.set(label, "待填写")
        self._reload()

    def _close(self):
        if self.on_close:
            self.on_close()
        else:
            self.window.destroy()

