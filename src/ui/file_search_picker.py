"""File-search results with stable mouse targets and an untouched microphone choice."""
from datetime import datetime
from pathlib import Path
from tkinter import filedialog

import customtkinter as ctk


class FileSearchPicker:
    def __init__(self, parent, results, choose, locate, close, add_scope, remove_scopes,
                 before_browse=None, on_search=None, query_text="", on_choices_changed=None):
        self._before_search = before_browse
        self._on_search = on_search
        self._on_choices_changed = on_choices_changed
        self.window = ctk.CTkToplevel(parent)
        self.window.title("F7 · 找本机文件")
        self.window.geometry("760x560")
        self.window.minsize(540, 380)
        self.window.protocol("WM_DELETE_WINDOW", close)
        top = ctk.CTkFrame(self.window, fg_color="transparent")
        top.pack(fill="x", padx=14, pady=(12, 6))
        ctk.CTkLabel(top, text="本机文件查找", font=("Microsoft YaHei", 18, "bold")).pack(side="left")
        ctk.CTkButton(top, text="添加搜索目录", width=115,
                      command=lambda: self._browse(add_scope, before_browse)).pack(side="right")
        ctk.CTkButton(top, text="管理范围", width=88,
                      command=remove_scopes).pack(side="right", padx=6)
        search_row = ctk.CTkFrame(self.window, fg_color="transparent")
        search_row.pack(fill="x", padx=14, pady=(2, 6))
        self.entry = ctk.CTkEntry(search_row, placeholder_text="文件名或记忆描述，例如：去年去北京玩的行程文档")
        self.entry.pack(side="left", fill="x", expand=True, padx=(0, 6))
        if query_text:
            self.entry.insert(0, query_text)
        self.entry.bind("<Return>", lambda _event: self._submit())
        self.entry.bind("<FocusIn>", lambda _event: before_browse() if before_browse else None)
        ctk.CTkButton(search_row, text="搜索", width=70, command=self._submit).pack(side="right")
        self.scope = ctk.CTkLabel(self.window, anchor="w", justify="left", wraplength=480)
        self.scope.pack(fill="x", padx=14)
        self.status = ctk.CTkLabel(self.window, anchor="w", justify="left", wraplength=480)
        self.status.pack(fill="x", padx=14, pady=(4, 4))
        self.items = ctk.CTkScrollableFrame(self.window)
        self.items.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        self.render(results, choose, locate)
        self.window.deiconify()
        self.window.lift()

    def render(self, results, choose, locate):
        self.other_visible = False
        self._results, self._choose, self._locate = results, choose, locate
        self._other_frame = None
        self.scope.configure(text=f"{results.engine}｜范围：" + "、".join(str(p) for p in results.roots)
                             + ("｜候选被截断或索引不可用，请收窄条件。" if results.partial else "")
                             + ("\n" + results.note if results.note else ""))
        for widget in self.items.winfo_children():
            widget.destroy()
        for index, candidate in enumerate(results.candidates):
            self._render_candidate(self.items, candidate, index)
        if not results.candidates:
            ctk.CTkLabel(self.items, text="暂无个人资料候选。可调整描述，或展开下方的其他匹配。" if results.other_candidates
                         else "暂无匹配候选。可在上方输入文件名、用途、时间或记忆描述进行搜索。",
                         wraplength=460, justify="left").pack(anchor="w", padx=12, pady=10)
        if results.other_candidates:
            self.other_button = ctk.CTkButton(self.items,
                text=f"展开其他匹配：软件内部/缓存（{len(results.other_candidates)}）", command=self._toggle_other)
            self.other_button.pack(fill="x", padx=8, pady=8)

    def _render_candidate(self, parent, candidate, index):
        row = ctk.CTkFrame(parent)
        row.pack(fill="x", padx=4, pady=4)
        row.grid_columnconfigure(0, weight=1)
        title = f"{index + 1}. " + ("[文件夹] " if candidate.is_dir else "") + candidate.path.name
        label = ctk.CTkLabel(row, text=title, anchor="w", justify="left", wraplength=345,
                            font=("Microsoft YaHei", 12, "bold"))
        label.grid(row=0, column=0, sticky="ew", padx=8, pady=(6, 0))
        if candidate.is_dir:
            label.bind("<Button-1>", lambda _event, i=index: self._choose(i))
        ctk.CTkButton(row, text="打开文件夹" if candidate.is_dir else "选择", width=90 if candidate.is_dir else 57,
            command=lambda i=index: self._choose(i)).grid(row=0, column=1, padx=4, pady=(6, 0))
        ctk.CTkButton(row, text="定位", width=57,
            command=lambda i=index: self._locate(i)).grid(row=0, column=2, padx=(4, 8), pady=(6, 0))
        path = candidate.path if candidate.is_dir else candidate.path.parent
        info = (f"{candidate.category}｜{datetime.fromtimestamp(candidate.modified):%Y-%m-%d %H:%M}｜"
                f"{candidate.reason}\n{path}")
        ctk.CTkLabel(row, text=info, anchor="w", justify="left", wraplength=480).grid(
            row=1, column=0, columnspan=3, sticky="ew", padx=8, pady=(0, 6))

    def _toggle_other(self):
        if self._before_search:
            self._before_search()
        self.other_visible = not self.other_visible
        if self.other_visible:
            if self._other_frame is None:
                self._other_frame = ctk.CTkFrame(self.items, fg_color="transparent")
                for index, candidate in enumerate(self._results.other_candidates, len(self._results.candidates)):
                    self._render_candidate(self._other_frame, candidate, index)
            self._other_frame.pack(fill="x")
        elif self._other_frame is not None:
            self._other_frame.pack_forget()
        self.other_button.configure(text=("收起" if self.other_visible else "展开")
            + f"其他匹配：软件内部/缓存（{len(self._results.other_candidates)}）")
        if self._on_choices_changed:
            self._on_choices_changed()

    def _submit(self):
        value = self.entry.get().strip()
        if not value:
            self.note("请先输入文件名或描述。")
            return "break"
        if self._before_search:
            self._before_search()
        if self._on_search:
            self._on_search(value)
        return "break"

    def searching(self):
        self.other_visible = False
        # Old candidates cannot be clicked while a new request is pending.
        for widget in self.items.winfo_children():
            widget.destroy()
        self.note("正在搜索；首次建立索引可能需要等待。可以继续输入并搜索新的条件。")

    def _browse(self, callback, before=None):
        if before:
            before()
        value = filedialog.askdirectory(parent=self.window, title="添加本机搜索目录（只读）")
        if value:
            callback(Path(value))

    def note(self, text):
        self.status.configure(text=text)

    def close(self):
        self.window.destroy()
