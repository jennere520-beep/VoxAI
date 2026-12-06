"""Small, explicit main-window close decision; no application cleanup here."""
import tkinter as tk
import customtkinter as ctk

from ui import theme
from utils.monitors import center_child


class CloseBehaviorDialog:
    def __init__(self, parent, on_choice, on_cancel):
        self._on_choice = on_choice
        self._on_cancel = on_cancel
        self.window = ctk.CTkToplevel(parent)
        self.window.title("关闭 VoxAI")
        self.window.resizable(False, False)
        center_child(self.window, parent, 450, 205)
        theme.set_window_icon(self.window)
        ctk.CTkLabel(self.window, text="要最小化还是退出软件？",
                     font=("Microsoft YaHei", 17, "bold")).pack(pady=(18, 8))
        ctk.CTkLabel(
            self.window, text="最小化：录音、提醒和萌宠继续运行。\n退出：停止录音及提醒，关闭整个软件。",
            justify=tk.LEFT).pack(padx=18)
        self.remember = tk.BooleanVar(master=self.window, value=False)
        ctk.CTkCheckBox(self.window, text="记住选择，不再询问（可在通用设置修改）",
                        variable=self.remember).pack(padx=18, pady=12)
        buttons = ctk.CTkFrame(self.window, fg_color="transparent")
        buttons.pack(padx=16, fill=tk.X)
        self.minimize_button = ctk.CTkButton(
            buttons, text="最小化到托盘", width=160,
            command=lambda: self.choose("minimize"))
        self.minimize_button.pack(side=tk.LEFT)
        self.exit_button = ctk.CTkButton(
            buttons, text="退出软件", width=112,
            command=lambda: self.choose("exit"))
        self.exit_button.pack(side=tk.LEFT, padx=8)
        self.cancel_button = ctk.CTkButton(
            buttons, text="取消", width=100, command=self.cancel)
        self.cancel_button.pack(side=tk.LEFT)
        self.window.protocol("WM_DELETE_WINDOW", self.cancel)
        self.window.bind("<Escape>", lambda _event: self.cancel())
        # Enter chooses the non-destructive option; exit requires its button.
        self.window.bind("<Return>", lambda _event: self.choose("minimize"))
        theme.apply_titlebar_mode(self.window)
        self.window.grab_set()

    def choose(self, action):
        remember = bool(self.remember.get())
        self.destroy()
        self._on_choice(action, remember)

    def cancel(self):
        self.destroy()
        self._on_cancel()

    def destroy(self):
        try:
            self.window.grab_release()
            self.window.destroy()
        except tk.TclError:
            pass
