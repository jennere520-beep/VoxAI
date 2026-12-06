"""Readable hotspot details window with safe original-article actions."""
from __future__ import annotations

import time
import webbrowser

import customtkinter as ctk

from core.hotspot_service import HotspotResult, HotspotService


class HotspotViewer:
    """One reusable, scrollable window for RSS article details."""

    def __init__(self, master, result: HotspotResult, opener=None):
        self.master = master
        self._opener = opener or webbrowser.open_new_tab
        self.window = ctk.CTkToplevel(master)
        self.window.title("热点新闻详情")
        self.window.geometry("760x620")
        self.window.minsize(620, 480)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.window.grid_columnconfigure(0, weight=1)
        self.window.grid_rowconfigure(1, weight=1)

        self.header = ctk.CTkLabel(
            self.window, text="", anchor="w", justify="left",
            font=("Microsoft YaHei UI", 14, "bold"))
        self.header.grid(row=0, column=0, sticky="ew", padx=18, pady=(16, 8))
        self.content = ctk.CTkScrollableFrame(self.window, corner_radius=10)
        self.content.grid(row=1, column=0, sticky="nsew", padx=16, pady=(0, 10))
        self.content.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            self.window,
            text="标题与摘要来自新闻 RSS；完整内容以原新闻网站为准。",
            text_color="#7f8ba8", anchor="w").grid(
                row=2, column=0, sticky="ew", padx=20, pady=(0, 14))
        self.set_result(result)

    @staticmethod
    def _copy(master, text: str) -> None:
        master.clipboard_clear()
        master.clipboard_append(text)

    @classmethod
    def open_url(cls, value: str, opener=None) -> bool:
        url = HotspotService.safe_url(value)
        if not url:
            return False
        try:
            return bool((opener or webbrowser.open_new_tab)(url))
        except Exception:
            return False

    def exists(self) -> bool:
        try:
            return bool(self.window.winfo_exists())
        except Exception:
            return False

    def show(self) -> None:
        if not self.exists():
            return
        self.window.deiconify()
        self.window.lift()
        self.window.focus_force()

    def close(self) -> None:
        try:
            self.window.destroy()
        except Exception:
            pass

    def set_result(self, result: HotspotResult) -> None:
        for child in self.content.winfo_children():
            child.destroy()
        stamp = time.strftime(
            "%Y-%m-%d %H:%M", time.localtime(float(result.fetched_at or time.time())))
        state = "离线缓存" if result.cached else "刚刚更新"
        self.header.configure(text=f"热点新闻  ·  {state}  ·  {stamp}")
        articles = tuple(result.articles or ())
        if not articles:
            ctk.CTkLabel(
                self.content, text="暂无可显示的新闻内容。",
                text_color="#7f8ba8").grid(row=0, column=0, padx=12, pady=18)
            return
        for index, article in enumerate(articles):
            card = ctk.CTkFrame(self.content, corner_radius=10)
            card.grid(row=index, column=0, sticky="ew", padx=4, pady=6)
            card.grid_columnconfigure(0, weight=1)
            ctk.CTkLabel(
                card, text=f"{index + 1}. {article.title}", anchor="w",
                justify="left", wraplength=660,
                font=("Microsoft YaHei UI", 14, "bold")).grid(
                    row=0, column=0, columnspan=2, sticky="ew", padx=14, pady=(12, 4))
            meta = "  ·  ".join(
                part for part in (article.source or "来源未标注", article.published) if part)
            ctk.CTkLabel(
                card, text=meta, anchor="w", text_color="#7f8ba8").grid(
                    row=1, column=0, columnspan=2, sticky="ew", padx=14, pady=(0, 5))
            summary = article.summary or "RSS 未提供摘要，请打开原文查看完整内容。"
            ctk.CTkLabel(
                card, text=summary, anchor="w", justify="left", wraplength=660).grid(
                    row=2, column=0, columnspan=2, sticky="ew", padx=14, pady=(0, 7))
            safe = HotspotService.safe_url(article.url)
            link_text = safe or "此条 RSS 没有提供可用的网页链接"
            ctk.CTkLabel(
                card, text=link_text, anchor="w", justify="left", wraplength=540,
                text_color="#4f80ff" if safe else "#7f8ba8").grid(
                    row=3, column=0, sticky="ew", padx=14, pady=(0, 12))
            buttons = ctk.CTkFrame(card, fg_color="transparent")
            buttons.grid(row=3, column=1, sticky="e", padx=(4, 12), pady=(0, 10))
            state = "normal" if safe else "disabled"
            ctk.CTkButton(
                buttons, text="打开原文", width=86, state=state,
                command=lambda url=safe: self.open_url(url, self._opener)).pack(
                    side="left", padx=3)
            ctk.CTkButton(
                buttons, text="复制链接", width=78, state=state,
                fg_color="transparent", border_width=1,
                command=lambda url=safe: self._copy(self.window, url)).pack(
                    side="left", padx=3)
