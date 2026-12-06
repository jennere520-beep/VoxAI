"""Visible F7 conversation and confirmed-memory manager."""
from __future__ import annotations

import time
import tkinter as tk
from tkinter import messagebox, simpledialog
from typing import Callable, Optional
import webbrowser

import customtkinter as ctk

from core.conversation import ConversationStore
from ui import theme
from utils.monitors import center_child
from utils.version import APP_DISPLAY_VERSION


_CATEGORY_LABELS = {
    "name": "姓名", "address": "称呼", "location": "城市",
    "preference": "偏好", "response_style": "回答风格",
    "requirement": "长期需求", "terminology": "术语", "project": "项目",
}


class ConversationWindow:
    def __init__(self, parent, store: ConversationStore,
                 on_close: Optional[Callable[[], None]] = None,
                 on_changed: Optional[Callable[[], None]] = None):
        self.store = store
        self.on_close = on_close
        self.on_changed = on_changed or (lambda: None)
        self.window = ctk.CTkToplevel(parent)
        self.window.title(f"AI 对话 · {APP_DISPLAY_VERSION}")
        center_child(self.window, parent, 720, 620)
        self.window.minsize(560, 440)
        self.window.transient(parent)
        theme.set_window_icon(self.window)
        theme.apply_titlebar_mode(self.window)
        self.window.protocol("WM_DELETE_WINDOW", self.close)

        top = ctk.CTkFrame(self.window, fg_color="transparent")
        top.pack(fill=tk.X, padx=10, pady=(10, 4))
        ctk.CTkLabel(top, text="F7 指令会自动延续当前对话",
                     font=("Microsoft YaHei", 12, "bold")).pack(side=tk.LEFT)
        ctk.CTkButton(top, text="刷新", width=62, height=26,
                      command=self.refresh).pack(side=tk.RIGHT, padx=(5, 0))
        ctk.CTkButton(top, text="清空当前对话", width=112, height=26,
                      fg_color=theme.current("DANGER"), command=self._clear_conversation
                      ).pack(side=tk.RIGHT)

        self.tabs = ctk.CTkTabview(self.window)
        self.tabs.pack(fill=tk.BOTH, expand=True, padx=8, pady=(0, 8))
        self.chat_tab = self.tabs.add("对话")
        self.candidate_tab = self.tabs.add("待确认记忆")
        self.memory_tab = self.tabs.add("长期记忆")
        self.refresh()

    @staticmethod
    def _clear_children(widget) -> None:
        for child in widget.winfo_children():
            child.destroy()

    def refresh(self) -> None:
        try:
            self._render_chat()
            self._render_candidates()
            self._render_memories()
        except tk.TclError:
            pass

    def _render_chat(self) -> None:
        self._clear_children(self.chat_tab)
        scroll = ctk.CTkScrollableFrame(self.chat_tab, fg_color="transparent")
        scroll.pack(fill=tk.BOTH, expand=True, padx=2, pady=2)
        turns = self.store.list_turns()
        if not turns:
            ctk.CTkLabel(scroll, text="还没有 F7 对话。\n按 F7 说出第一个问题吧。",
                         text_color=theme.current("TEXT_MUTED")).pack(pady=50)
            return
        for turn in turns:
            self._message_card(scroll, "你", turn["user"], turn["created_at"], user=True)
            self._message_card(scroll, "VoxAI", turn["assistant"], turn["created_at"],
                               sources=turn.get("sources") or ())

    def _message_card(self, parent, author: str, text: str, created_at: float,
                      user: bool = False, sources=()) -> None:
        card = ctk.CTkFrame(parent,
                            fg_color=theme.current("BG_CARD_LIGHT") if user else theme.current("BG_CARD"))
        card.pack(fill=tk.X, padx=(72, 6) if user else (6, 72), pady=4)
        header = ctk.CTkFrame(card, fg_color="transparent")
        header.pack(fill=tk.X, padx=10, pady=(7, 0))
        stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(created_at))
        ctk.CTkLabel(header, text=f"{author}  {stamp}",
                     font=("Microsoft YaHei", 10, "bold")).pack(side=tk.LEFT)
        ctk.CTkButton(header, text="复制", width=44, height=20,
                      command=lambda value=text: self._copy(value)).pack(side=tk.RIGHT)
        ctk.CTkLabel(card, text=text, justify=tk.LEFT, anchor="w", wraplength=530,
                     font=("Microsoft YaHei", 12)).pack(fill=tk.X, padx=10, pady=(4, 8))
        if sources:
            source_box = ctk.CTkFrame(card, fg_color="transparent")
            source_box.pack(fill=tk.X, padx=10, pady=(0, 8))
            ctk.CTkLabel(source_box, text="来源：", font=("Microsoft YaHei", 10),
                         text_color=theme.current("TEXT_MUTED")).pack(side=tk.LEFT)
            for source in tuple(sources)[:5]:
                label = ctk.CTkLabel(source_box, text=(source.title or source.url)[:24],
                                     cursor="hand2", font=("Microsoft YaHei", 10, "underline"),
                                     text_color=theme.current("ACCENT_INDIGO"))
                label.pack(side=tk.LEFT, padx=(0, 8))
                label.bind("<Button-1>", lambda _e, url=source.url: self._open_source(url))

    def _render_candidates(self) -> None:
        self._clear_children(self.candidate_tab)
        scroll = ctk.CTkScrollableFrame(self.candidate_tab, fg_color="transparent")
        scroll.pack(fill=tk.BOTH, expand=True, padx=2, pady=2)
        candidates = self.store.list_candidates()
        if not candidates:
            ctk.CTkLabel(scroll, text="暂无待确认记忆",
                         text_color=theme.current("TEXT_MUTED")).pack(pady=45)
            return
        for candidate in candidates:
            card = ctk.CTkFrame(scroll)
            card.pack(fill=tk.X, padx=5, pady=4)
            ctk.CTkLabel(card, text=_CATEGORY_LABELS.get(candidate.category, candidate.category),
                         width=80, anchor="w", font=("Microsoft YaHei", 11, "bold")
                         ).pack(side=tk.LEFT, padx=(10, 4), pady=10)
            entry = ctk.CTkEntry(card)
            entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=4, pady=8)
            entry.insert(0, candidate.content)
            ctk.CTkButton(card, text="忽略", width=52, height=25,
                          command=lambda cid=candidate.id: self._reject(cid)
                          ).pack(side=tk.RIGHT, padx=(3, 8))
            ctk.CTkButton(card, text="记住", width=52, height=25,
                          command=lambda cid=candidate.id, field=entry: self._accept(cid, field.get())
                          ).pack(side=tk.RIGHT, padx=3)

    def _render_memories(self) -> None:
        self._clear_children(self.memory_tab)
        header = ctk.CTkFrame(self.memory_tab, fg_color="transparent")
        header.pack(fill=tk.X, padx=5, pady=4)
        ctk.CTkLabel(header, text="只有已确认内容才会进入 F7 上下文",
                     text_color=theme.current("TEXT_MUTED")).pack(side=tk.LEFT)
        ctk.CTkButton(header, text="清空长期记忆", width=105, height=24,
                      fg_color=theme.current("DANGER"), command=self._clear_memories
                      ).pack(side=tk.RIGHT)
        scroll = ctk.CTkScrollableFrame(self.memory_tab, fg_color="transparent")
        scroll.pack(fill=tk.BOTH, expand=True, padx=2, pady=2)
        memories = self.store.list_memories()
        if not memories:
            ctk.CTkLabel(scroll, text="暂无已确认的长期记忆",
                         text_color=theme.current("TEXT_MUTED")).pack(pady=45)
            return
        for memory in memories:
            card = ctk.CTkFrame(scroll)
            card.pack(fill=tk.X, padx=5, pady=4)
            ctk.CTkLabel(card, text=_CATEGORY_LABELS.get(memory.category, memory.category),
                         width=80, anchor="w").pack(side=tk.LEFT, padx=(10, 4), pady=9)
            ctk.CTkLabel(card, text=memory.content, justify=tk.LEFT, anchor="w", wraplength=430
                         ).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=4, pady=9)
            ctk.CTkButton(card, text="删除", width=50, height=24,
                          fg_color=theme.current("DANGER"),
                          command=lambda mid=memory.id: self._delete_memory(mid)
                          ).pack(side=tk.RIGHT, padx=(3, 8))
            ctk.CTkButton(card, text="编辑", width=50, height=24,
                          command=lambda mid=memory.id, value=memory.content:
                          self._edit_memory(mid, value)
                          ).pack(side=tk.RIGHT, padx=3)

    def _accept(self, candidate_id: int, content: str) -> None:
        if self.store.accept_candidate(candidate_id, content):
            self.on_changed()
            self.refresh()
        else:
            messagebox.showwarning("AI 对话", "该内容无法保存，请检查是否为空或包含敏感密钥。",
                                   parent=self.window)

    def _reject(self, candidate_id: int) -> None:
        self.store.reject_candidate(candidate_id)
        self.on_changed()
        self.refresh()

    def _edit_memory(self, memory_id: int, current: str) -> None:
        value = simpledialog.askstring(
            "编辑长期记忆", "修改已确认的记忆：", initialvalue=current,
            parent=self.window)
        if value is None:
            return
        if self.store.update_memory(memory_id, value):
            self.on_changed()
            self.refresh()
        else:
            messagebox.showwarning(
                "AI 对话", "该内容无法保存，请检查是否为空、重复或包含敏感密钥。",
                parent=self.window)

    def _delete_memory(self, memory_id: int) -> None:
        if self.store.delete_memory(memory_id):
            self.on_changed()
            self.refresh()

    def _clear_conversation(self) -> None:
        if not messagebox.askyesno(
                "清空当前对话",
                "确定删除当前 F7 对话和摘要吗？\n已确认的长期记忆不会被删除。",
                parent=self.window):
            return
        self.store.clear_current_conversation()
        self.on_changed()
        self.refresh()

    def _clear_memories(self) -> None:
        if not messagebox.askyesno(
                "清空长期记忆", "确定删除所有长期记忆和待确认候选吗？",
                parent=self.window):
            return
        self.store.clear_memories()
        self.on_changed()
        self.refresh()

    def _copy(self, text: str) -> None:
        try:
            self.window.clipboard_clear()
            self.window.clipboard_append(text)
        except tk.TclError:
            pass

    @staticmethod
    def _open_source(url: str) -> None:
        if isinstance(url, str) and url.startswith("https://"):
            webbrowser.open(url)

    def close(self) -> None:
        try:
            self.window.destroy()
        finally:
            if self.on_close:
                self.on_close()
