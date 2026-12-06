"""热键捕获输入框：点击进入捕获态，按下快捷键松开后自动写入"""
import tkinter as tk
from typing import Optional

import customtkinter as ctk


class HotkeyEntry(ctk.CTkEntry):
    """点击输入框 → 按下快捷键 → 全部松开 → 自动写入 'ctrl+alt+x' 格式。

    - Esc：取消并还原旧值
    - 退格：清空
    - 只有修饰键没有普通键：不生效并还原
    - F1-F12 允许单独使用
    """

    MODIFIERS = {
        "Control_L": "ctrl", "Control_R": "ctrl",
        "Alt_L": "alt", "Alt_R": "alt",
        "Shift_L": "shift", "Shift_R": "shift",
        "Super_L": "win", "Super_R": "win",
    }
    HINT = "请按下快捷键…（Esc 取消）"

    def __init__(self, master, **kwargs):
        super().__init__(master, **kwargs)
        self._capturing = False
        self._held_mods = set()          # 当前按住的修饰键
        self._combo_mods = set()         # 按下普通键那一刻的修饰键快照
        self._main_key: Optional[str] = None
        self._old_value = ""

        self.bind("<Button-1>", self._begin_capture, add="+")
        self.bind("<FocusOut>", self._on_focus_out)
        self.bind("<KeyPress>", self._on_key_press)
        self.bind("<KeyRelease>", self._on_key_release)

    # ─── 值读写 ───────────────────────────────────

    def _var(self):
        return self.cget("textvariable")

    def _get_value(self) -> str:
        var = self._var()
        return var.get() if var else self.get()

    def _set_value(self, value: str) -> None:
        var = self._var()
        if var:
            var.set(value)
        else:
            self.delete(0, tk.END)
            self.insert(0, value)

    # ─── 捕获流程 ─────────────────────────────────

    def _begin_capture(self, event=None) -> None:
        self._old_value = self._get_value()
        self._capturing = True
        self._held_mods.clear()
        self._combo_mods.clear()
        self._main_key = None
        self._set_value(self.HINT)

    def _on_focus_out(self, event=None) -> None:
        if self._capturing:
            self._capturing = False
            self._set_value(self._old_value)

    def _on_key_press(self, event) -> str:
        if not self._capturing:
            return "break"
        keysym = event.keysym
        if keysym == "Escape":
            self._capturing = False
            self._set_value(self._old_value)
            return "break"
        if keysym == "BackSpace":
            self._capturing = False
            self._set_value("")
            return "break"
        if keysym in self.MODIFIERS:
            self._held_mods.add(self.MODIFIERS[keysym])
        else:
            self._main_key = keysym.lower()
            self._combo_mods = set(self._held_mods)
            combo = "+".join(sorted(self._combo_mods) + [self._main_key])
            self._set_value(combo)
        return "break"

    def _on_key_release(self, event) -> str:
        if not self._capturing:
            return "break"
        keysym = event.keysym
        if keysym in self.MODIFIERS:
            self._held_mods.discard(self.MODIFIERS[keysym])
        # 所有键都松开（修饰键清空）时定稿
        if not self._held_mods and self._main_key:
            self._finalize()
        return "break"

    def _finalize(self) -> None:
        combo = "+".join(sorted(self._combo_mods) + [self._main_key])
        # 有效条件：含修饰键的组合，或单独的 F1-F12
        if self._combo_mods or self._main_key.startswith("f"):
            self._capturing = False
            self._set_value(combo)
        else:
            self._capturing = False
            self._set_value(self._old_value)
