"""Local controls for the optional, non-network RemoteDesk connection."""

import customtkinter as ctk


class RemoteDeskPanel:
    TEXT = {
        "off": "关闭（每次启动 VoxAI 都默认关闭）",
        "starting": "正在启动本机连接…",
        "ready": "已开启 · 仅接受同一 Windows 用户和登录会话",
        "error": "无法启动本机连接，请确认没有另一个 VoxAI 再试。",
    }

    def __init__(self, parent, receiver, on_disable):
        self.receiver = receiver
        self.on_disable = on_disable
        self.box = ctk.CTkFrame(parent)
        self.box.pack(fill="x", padx=5, pady=(6, 4))
        ctk.CTkLabel(self.box, text="RemoteDesk 手机语音", font=("Microsoft YaHei", 13, "bold")).pack(
            anchor="w", padx=10, pady=(8, 2))
        ctk.CTkLabel(self.box, text="接收同机 RemoteDesk 转来的语音文字，交给电脑管家。不监听网络，不接收录音。"
                     "明确且低风险的指令直接处理；目标不清楚或可能影响工作的操作在电脑上确认。",
                     anchor="w", justify="left", wraplength=540).pack(fill="x", padx=10, pady=(2, 5))
        self.status = ctk.CTkLabel(self.box, text="")
        self.status.pack(anchor="w", padx=10)
        self.button = ctk.CTkButton(self.box, text="", command=self._toggle, width=132)
        self.button.pack(anchor="w", padx=10, pady=(3, 9))
        self._after = None
        self.box.bind("<Destroy>", self._destroy, add="+")
        self._refresh()

    def _toggle(self):
        if self.receiver.state in {"ready", "starting"}:
            self.receiver.stop()
            self.on_disable()
        else:
            self.receiver.start()
        self._refresh()

    def _refresh(self):
        if self._after is not None:
            self.box.after_cancel(self._after)
        state = self.receiver.state
        self.status.configure(text=self.TEXT[state])
        self.button.configure(text="关闭本机接收" if state in {"ready", "starting"} else "开启本机接收")
        self._after = self.box.after(400, self._refresh)

    def _destroy(self, event):
        if event.widget is self.box and self._after is not None:
            self.box.after_cancel(self._after)
            self._after = None
