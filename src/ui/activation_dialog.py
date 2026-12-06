"""测试版激活窗：首启阻断式激活（仅测试包使用，正式构建不加载）

流程：展示本机唯一码（一键复制）→ 粘贴作者签发的密钥 → 四关验证 → 写入注册表。
"""
import tkinter as tk
from tkinter import messagebox
from typing import Optional

import customtkinter as ctk

from ui.theme import branded_root
from utils.license_guard import (REASON_TEXT, LicenseState, load_public_key,
                                 machine_code)


def run_activation(pub_b64: str) -> Optional[dict]:
    """阻断式激活；成功返回证书 payload，用户取消/关闭返回 None"""
    pub = load_public_key(pub_b64)
    state = LicenseState()
    result = {"payload": None}

    root = branded_root()
    root.title("VoxAI 测试版激活")
    w, h = 480, 350
    sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
    root.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 2}")
    root.attributes("-topmost", True)
    root.resizable(False, False)

    ctk.CTkLabel(root, text="VoxAI 测试版",
                 font=("Microsoft YaHei", 16, "bold")).pack(pady=(18, 2))
    ctk.CTkLabel(
        root,
        text="本副本受测试授权保护：把本机唯一码发给作者，换取专属测试密钥后激活使用。",
        font=("Microsoft YaHei", 10), wraplength=430, justify=tk.LEFT,
    ).pack(padx=24, pady=(0, 8))

    code_row = ctk.CTkFrame(root, fg_color="transparent")
    code_row.pack(fill=tk.X, padx=24, pady=4)
    ctk.CTkLabel(code_row, text="本机唯一码:",
                 font=("Microsoft YaHei", 10, "bold")).pack(side=tk.LEFT)
    code_entry = ctk.CTkEntry(code_row, width=200, justify="center")
    code_entry.pack(side=tk.LEFT, padx=8)
    code_entry.insert(0, machine_code())
    code_entry.configure(state="readonly")

    def copy_code():
        root.clipboard_clear()
        root.clipboard_append(machine_code())
        status.configure(text="唯一码已复制，发给作者即可", text_color="#5AC8FA")

    ctk.CTkButton(code_row, text="复制", width=56, height=24,
                  command=copy_code).pack(side=tk.LEFT)

    ctk.CTkLabel(root, text="测试密钥:", font=("Microsoft YaHei", 10, "bold"),
                 anchor="w").pack(fill=tk.X, padx=24, pady=(8, 0))
    key_box = ctk.CTkTextbox(root, height=92, font=("Consolas", 10), wrap="char")
    key_box.pack(fill=tk.X, padx=24, pady=4)

    status = ctk.CTkLabel(root, text="", font=("Microsoft YaHei", 10))
    status.pack(pady=2)

    def do_activate():
        payload, reason = state.activate(pub, key_box.get("1.0", "end").strip())
        if payload is None:
            status.configure(text=REASON_TEXT.get(reason, reason),
                             text_color="#E06C75")
            return
        result["payload"] = payload
        root.quit()

    btn_row = ctk.CTkFrame(root, fg_color="transparent")
    btn_row.pack(pady=8)
    ctk.CTkButton(btn_row, text="激活", width=110,
                  command=do_activate).pack(side=tk.LEFT, padx=6)
    ctk.CTkButton(btn_row, text="退出测试", width=110, fg_color="#555555",
                  hover_color="#444444", command=root.quit).pack(side=tk.LEFT, padx=6)

    root.protocol("WM_DELETE_WINDOW", root.quit)
    root.mainloop()
    try:
        root.destroy()
    except Exception:
        pass
    return result["payload"]


def notify_expired(reason: str) -> None:
    """到期/时钟异常阻断提示（用户确认后由调用方执行自毁）"""
    root = branded_root()
    root.withdraw()
    root.attributes("-topmost", True)
    messagebox.showwarning(
        "VoxAI 测试版",
        REASON_TEXT.get(reason, reason) + "\n\n本测试副本及配置将被清除。",
        parent=root)
    try:
        root.destroy()
    except Exception:
        pass
