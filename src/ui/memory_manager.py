"""记忆管理弹窗"""
import tkinter as tk
from tkinter import messagebox
from typing import Callable, Dict

import customtkinter as ctk

from ui import theme
from utils.i18n import t
from utils.monitors import center_child


class MemoryManagerWindow:
    """管理用户记忆的弹窗"""

    def __init__(self, parent: ctk.CTk, memory: Dict[str, str],
                 on_add: Callable[[str, str], None],
                 on_delete: Callable[[str], None],
                 on_clear: Callable[[], None]):
        self.on_add = on_add
        self.on_delete = on_delete
        self.on_clear = on_clear
        self.memory = dict(memory)

        self.window = ctk.CTkToplevel(parent)
        self.window.title(t("memory.title"))
        center_child(self.window, parent, 500, 450)
        theme.set_window_icon(self.window)

        self._build_ui()
        theme.restyle(self.window)
        theme.apply_titlebar_mode(self.window)
        self._refresh_list()

    def _build_ui(self) -> None:
        # 说明文字
        ctk.CTkLabel(
            self.window,
            text=t("memory.hint"),
            font=("Microsoft YaHei", 10)
        ).pack(padx=15, pady=(10, 5), anchor="w")

        # 列表框
        list_frame = ctk.CTkFrame(self.window)
        list_frame.pack(fill=tk.BOTH, expand=True, padx=15, pady=5)

        self.listbox = tk.Listbox(
            list_frame,
            font=("Microsoft YaHei", 11),
            selectmode=tk.SINGLE,
            bd=0,
            highlightthickness=0,
        )
        self.listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=5, pady=5)

        scrollbar = ctk.CTkScrollbar(list_frame, command=self.listbox.yview)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y, padx=(0, 5), pady=5)
        self.listbox.configure(yscrollcommand=scrollbar.set)

        # 操作按钮
        btn_frame = ctk.CTkFrame(self.window)
        btn_frame.pack(fill=tk.X, padx=15, pady=5)

        ctk.CTkButton(btn_frame, text=t("btn.delete"), width=90, command=self._delete_selected).pack(side=tk.LEFT, padx=5)
        ctk.CTkButton(btn_frame, text=t("btn.clear_all"), width=90, fg_color="#e74c3c", hover_color="#c0392b",
                      command=self._clear_all).pack(side=tk.LEFT, padx=5)

        # 添加新记忆
        add_frame = ctk.CTkFrame(self.window)
        add_frame.pack(fill=tk.X, padx=15, pady=(10, 5))

        ctk.CTkLabel(add_frame, text=t("memory.original")).grid(row=0, column=0, padx=5, pady=5, sticky="w")
        self.original_entry = ctk.CTkEntry(add_frame, width=200)
        self.original_entry.grid(row=0, column=1, padx=5, pady=5)

        ctk.CTkLabel(add_frame, text=t("memory.corrected")).grid(row=1, column=0, padx=5, pady=5, sticky="w")
        self.corrected_entry = ctk.CTkEntry(add_frame, width=200)
        self.corrected_entry.grid(row=1, column=1, padx=5, pady=5)

        ctk.CTkButton(add_frame, text=t("btn.add"), width=90, command=self._add_memory).grid(row=0, column=2, rowspan=2, padx=10, pady=5)

    def _refresh_list(self) -> None:
        self.listbox.delete(0, tk.END)
        for original, corrected in sorted(self.memory.items(), key=lambda x: x[0]):
            self.listbox.insert(tk.END, f"{original}  →  {corrected}")

    def _add_memory(self) -> None:
        original = self.original_entry.get().strip()
        corrected = self.corrected_entry.get().strip()
        if not original or not corrected:
            messagebox.showwarning("VoxAI", t("memory.empty_warn"), parent=self.window)
            return
        if original == corrected:
            messagebox.showwarning("VoxAI", t("memory.same_warn"), parent=self.window)
            return
        self.on_add(original, corrected)
        self.memory[original] = corrected
        self._refresh_list()
        self.original_entry.delete(0, tk.END)
        self.corrected_entry.delete(0, tk.END)

    def _delete_selected(self) -> None:
        selected = self.listbox.curselection()
        if not selected:
            return
        item = self.listbox.get(selected[0])
        original = item.split("  →  ")[0].strip()
        self.on_delete(original)
        if original in self.memory:
            del self.memory[original]
        self._refresh_list()

    def _clear_all(self) -> None:
        if messagebox.askyesno("VoxAI", t("memory.confirm_clear"), parent=self.window):
            self.on_clear()
            self.memory.clear()
            self._refresh_list()
