"""F7 controls mounted in the existing pet bubble."""
import tkinter as tk
from tkinter import ttk

import customtkinter as ctk


class StewardPanel:
    def __init__(self, surface, reply, choose, submit, close, add_folder=None, listen_again=None, key_parent=None):
        self.surface = surface
        self.window = surface.content_host
        self._close = close
        self._pressed_digits = set()
        self._layout_job = None
        self._closed = False
        # Tk on Windows reports Num Lock as Mod1 (0x08), and Alt as
        # Mod2/ALT_MASK. In X11 Mod1 is Alt. Never treat lock bits as chords.
        self._shortcut_mask = 0x20015 if self.window.tk.call("tk", "windowingsystem") == "win32" else 0x004D
        self._card = ctk.CTkFrame(self.window, corner_radius=14, border_width=1)
        tk.Frame.configure(self._card, takefocus=1)
        surface.mount_controls(self._card, close)
        self._header = header = ctk.CTkFrame(self._card, fg_color="transparent")
        header.pack(fill="x", padx=12, pady=(8, 0))
        ctk.CTkLabel(header, text="F7 · 智能管家", anchor="w", font=("Microsoft YaHei UI", 13, "bold")).pack(side="left")
        self._listening_indicator = ctk.CTkLabel(header, text="")
        self._listening_indicator.pack(side="left", padx=(8, 0))
        ctk.CTkButton(header, text="×", width=28, height=26, command=close).pack(side="right")
        self._bindings = tuple((host, key, host.bind(key, handler, add="+"))
                               for host in (self.window, key_parent) if host is not None
                               for key, handler in (("<KeyPress>", self._key_press),
                                                    ("<KeyRelease>", self._key_release),
                                                    ("<FocusOut>", self._focus_out)))
        if key_parent is not None:
            # Give the app main window a non-editor focus target too. On
            # Windows activating the owner can otherwise restore no Tk focus
            # or an editor from a previous interaction, silently losing digits.
            key_parent.focus_set()
        self.render(reply, choose=choose, submit=submit, add_folder=add_folder, listen_again=listen_again)
        self._focus_job = self.window.after(35, self._focus)

    def _focus(self):
        self._focus_job = None
        if not self._closed and self.window.winfo_viewable():
            # A focusable child is a reliable key target even while the Toplevel
            # uses overrideredirect to avoid a separate title bar/taskbar entry.
            self._card.focus_force()

    def _focus_out(self, _event):
        def clear_if_left():
            if not self._closed and self.window.winfo_exists():
                focus = self.window.focus_get()
                if focus is None or focus.winfo_toplevel() is not self.window:
                    self._pressed_digits.clear()
        self.window.after_idle(clear_if_left)

    @staticmethod
    def _digit(event):
        key = str(event.keysym).removeprefix("KP_")
        if len(key) == 1 and key in "123456789":
            return int(key)
        code = getattr(event, "keycode", 0)
        return code - 0x60 if str(event.keysym).startswith("KP_") and 0x61 <= code <= 0x69 else 0

    def _key_press(self, event):
        if event.keysym == "Escape":
            self._close()
            return "break"
        digit = self._digit(event)
        if not digit or event.state & self._shortcut_mask or isinstance(event.widget, (tk.Entry, ttk.Entry, tk.Text, ctk.CTkEntry)):
            return None  # Preserve normal number entry and keyboard shortcuts.
        if digit in self._pressed_digits:
            return "break"
        if digit <= self._option_count:
            self._pressed_digits.add(digit)
            self._choose(digit - 1)
            return "break"

    def _key_release(self, event):
        self._pressed_digits.discard(self._digit(event))

    def _layout(self):
        self._layout_job = None
        if self._closed:
            return
        footer, body = self._layout_items
        scale = max(.5, float(body._get_widget_scaling()))
        # Reserve all requested content plus padding before capping long lists.
        wanted = sum(w.winfo_reqheight() for w in (self._header, footer, body)) + round(58 * scale)
        self.surface.size_controls(round(500 * scale), min(wanted, round(450 * scale)))

    def render(self, reply, *, choose, submit, add_folder=None, listen_again=None):
        focused = self.window.focus_get()
        had_focus = focused is not None and focused.winfo_toplevel() is self.window
        self._choose, self._option_count = choose, len(reply.options)
        old = getattr(self, "_content", None)
        if old is not None:
            old.destroy()
        self._content = content = ctk.CTkFrame(self._card, fg_color="transparent")
        content.pack(fill="both", expand=True, padx=10, pady=(2, 8))
        # Reserve the footer first so tall lists scroll instead of hiding controls.
        footer = ctk.CTkFrame(content, fg_color="transparent")
        footer.pack(side="bottom", fill="x", pady=(4, 0))
        self.status = ctk.CTkLabel(footer, text="", anchor="w", wraplength=425, justify="left")
        self.status.pack(fill="x", padx=4)
        if listen_again is not None or add_folder is not None:
            buttons = ctk.CTkFrame(footer, fg_color="transparent")
            buttons.pack(fill="x")
            if listen_again is not None:
                ctk.CTkButton(buttons, text="继续说", width=72, command=listen_again).pack(side="right", padx=(6, 1))
            if add_folder is not None:
                ctk.CTkButton(buttons, text="添加曲库" if reply.kind == "music_media" else "添加片库",
                              width=84, command=add_folder).pack(side="right")
        body = ctk.CTkScrollableFrame(content, height=35, corner_radius=8)
        body.pack(fill="both", expand=True)
        ctk.CTkLabel(body, text=reply.text, justify="left", anchor="w", wraplength=436,
                     font=("Microsoft YaHei UI", 14)).pack(fill="x", padx=8, pady=(4, 6))
        if reply.allow_entry:
            line = ctk.CTkFrame(body, fg_color="transparent")
            line.pack(fill="x", padx=8, pady=(0, 5))
            entry = ctk.CTkEntry(line, placeholder_text={
                "music_title": "输入歌名、歌手、风格，或说随便放一首",
                "media_domain": "补充作品类型，或更正作品名",
                "sequence_volume": "例如：30% 或调小一点",
            }.get(reply.kind, "输入片名、类型，或让管家推荐"))
            entry.pack(side="left", fill="x", expand=True, padx=(0, 6))
            entry.bind("<Return>", lambda _event: submit(entry.get()))
            ctk.CTkButton(line, text="提交", width=62, command=lambda: submit(entry.get())).pack(side="right")
        for index, option in enumerate(reply.options):
            label = option.label[:52] + ("…" if len(option.label) > 52 else "")
            ctk.CTkButton(body, text=f"{index + 1}. {label}", anchor="w", height=29,
                          command=lambda i=index: choose(i)).pack(fill="x", padx=8, pady=2)
            if option.command in {"local", "music_local"}:
                item = getattr(option.value, "candidate", option.value)
                ctk.CTkLabel(body, text=str(item.path.parent), anchor="w", justify="left",
                             wraplength=422).pack(fill="x", padx=10)
        digits = min(self._option_count, 9)
        self._keys_hint = (f"按 1–{digits} 或点击选择 · Esc 关闭" if digits > 1 else
                           "按 1 或点击选择 · Esc 关闭" if digits else "Esc 关闭")
        self._layout_items = footer, body
        self.note("")
        if had_focus and old is not None:
            if not isinstance(focused, (tk.Entry, ttk.Entry, tk.Text, ctk.CTkEntry)) or not focused.winfo_exists():
                self._card.focus_set()

    def note(self, text):
        self.status.configure(text=(text + "\n" if text else "") + self._keys_hint)
        if self._layout_job is None and not self._closed:
            self._layout_job = self.window.after_idle(self._layout)

    def set_listening(self, text):
        if not self._closed:
            self._listening_indicator.configure(text=text)

    def close(self):
        self._closed = True
        if self._layout_job is not None:
            self.window.after_cancel(self._layout_job)
            self._layout_job = None
        if self._focus_job is not None:
            self.window.after_cancel(self._focus_job)
            self._focus_job = None
        for host, key, binding in self._bindings:
            host.unbind(key, binding)
        self.surface.unmount_controls(self._card)
