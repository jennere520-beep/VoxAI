"""Explicit, visible lifetime for the opt-in microphone session."""
import tkinter as tk
from tkinter import ttk


class StewardVoicePanel(tk.Toplevel):
    def __init__(self, root, stop, *, dismiss=None):
        super().__init__(root)
        self.title("VoxAI · 本地连续语音")
        self.minsize(395, 134)
        self.protocol("WM_DELETE_WINDOW", dismiss or stop)
        self._status = tk.StringVar(value="正在启动本地语音…")
        self._turn = tk.StringVar(value="说「退下吧」或「停止聊天」结束本轮；唤醒开关开着时可再次唤醒。"
                                        "说「停止收音」则连唤醒监听也暂停。回复沿用设置中的播报音色。")
        wrap = ttk.Frame(self, padding=(14, 12))
        wrap.pack(fill="both", expand=True)
        ttk.Label(wrap, textvariable=self._status, wraplength=420).pack(fill="x")
        ttk.Label(wrap, textvariable=self._turn, wraplength=420, justify="left").pack(fill="both", expand=True, pady=9)
        ttk.Button(wrap, text="停止收音", command=stop).pack(anchor="e")

    def set_status(self, text):
        self._status.set(text)

    def show_turn(self, user, assistant):
        self._turn.set(f"你：{user[:180]}\n管家：{assistant[:180]}")
