"""Mouse-wheel selection for every CustomTkinter/native combobox."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

import customtkinter as ctk


_SUPPORTED = (ctk.CTkComboBox, ctk.CTkOptionMenu, ttk.Combobox)


def event_wheel_delta(event) -> int:
    """Normalize Windows/X11 wheel fields, including Tk's ``'??'`` sentinel."""
    try:
        delta = int(getattr(event, "delta", 0) or 0)
    except (TypeError, ValueError):
        delta = 0
    if delta:
        return delta
    try:
        number = int(getattr(event, "num", 0) or 0)
    except (TypeError, ValueError):
        number = 0
    return 120 if number == 4 else -120 if number == 5 else 0


def wheel_target_value(values, current: str, delta: int):
    """Return the adjacent bounded value, or ``None`` when no change is possible."""
    options = tuple(str(value) for value in (values or ()))
    if not options or not delta:
        return None
    clean = str(current or "")
    if clean not in options:
        return options[-1] if delta > 0 else options[0]
    index = options.index(clean) + (-1 if delta > 0 else 1)
    index = max(0, min(len(options) - 1, index))
    return None if options[index] == clean else options[index]


def _dropdown_ancestor(widget):
    current = widget
    while current is not None:
        if isinstance(current, _SUPPORTED):
            return current
        current = getattr(current, "master", None)
    return None


def _values(widget) -> tuple:
    try:
        values = widget.cget("values")
    except (tk.TclError, AttributeError, TypeError):
        return ()
    if isinstance(values, str):
        try:
            return tuple(widget.tk.splitlist(values))
        except (tk.TclError, AttributeError):
            return (values,)
    return tuple(values or ())


def _enabled(widget) -> bool:
    try:
        return str(widget.cget("state") or "normal").lower() != "disabled"
    except (tk.TclError, AttributeError, TypeError):
        return True


def _apply(widget, value: str) -> None:
    widget.set(value)
    if isinstance(widget, ttk.Combobox):
        widget.event_generate("<<ComboboxSelected>>")
        return
    callback = getattr(widget, "_command", None)
    if callable(callback):
        callback(value)


def install_dropdown_mousewheel(root) -> None:
    """Install one dynamic handler that also covers dialogs created later."""
    if getattr(root, "_voxai_dropdown_wheel_installed", False):
        return
    root._voxai_dropdown_wheel_installed = True

    def on_wheel(event):
        widget = _dropdown_ancestor(getattr(event, "widget", None))
        if widget is None or not _enabled(widget):
            return None
        delta = event_wheel_delta(event)
        try:
            current = widget.get()
            value = wheel_target_value(_values(widget), current, delta)
            if value is None:
                return "break"
            _apply(widget, value)
            return "break"
        except (tk.TclError, AttributeError, TypeError, ValueError):
            return None

    root.bind_all("<MouseWheel>", on_wheel, add="+")
    # Also keep the behavior portable for touchpads/X11-style wheel events.
    root.bind_all("<Button-4>", on_wheel, add="+")
    root.bind_all("<Button-5>", on_wheel, add="+")
