"""提示音反馈：录音开始/结束/成功/失败（winsound 蜂鸣，零依赖，可在设置关闭）

盲操作场景（眼睛盯着目标窗口、不看主界面）时给出听觉确认。
winsound.Beep 是同步阻塞调用，统一放守护线程，绝不阻塞录音/识别链路。
"""
import threading
import winsound

_enabled = True


def set_enabled(flag: bool) -> None:
    global _enabled
    _enabled = bool(flag)


# 各事件的音调序列 (频率Hz, 时长ms)：开始=高短音，结束=低短音，
# 成功=上行双音，失败=下行双音
_TONES = {
    "start": [(880, 70)],
    "stop": [(660, 70)],
    "success": [(880, 60), (1175, 90)],
    "fail": [(330, 120), (220, 160)],
}


def play(kind: str) -> None:
    """播放事件提示音；未启用或未知事件直接返回"""
    if not _enabled:
        return
    tones = _TONES.get(kind)
    if not tones:
        return

    def _run():
        try:
            for freq, dur in tones:
                winsound.Beep(freq, dur)
        except Exception:
            pass

    threading.Thread(target=_run, daemon=True).start()
