"""AI 语音输入法 - 程序入口"""
import os
import sys
from pathlib import Path
def _enable_per_monitor_dpi() -> None:
    """在创建任何 Tk 窗口前启用 Per-Monitor-V2，跨缩放屏保持尺寸稳定。"""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        if ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except Exception:
        pass
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass


_enable_per_monitor_dpi()

# 国内直连 HuggingFace 经常失败，模型下载默认走镜像（识别模块里也有兜底）
os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

# 确保能找到 src 下的模块
project_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(project_root / "src"))


def _acquire_single_instance_mutex() -> bool:
    """Windows 命名互斥锁：已存在实例时返回 False"""
    import ctypes

    ERROR_ALREADY_EXISTS = 183
    mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "VOXAI_SINGLE_INSTANCE")
    if not mutex:
        return True  # 创建失败不阻断启动
    if ctypes.windll.kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
        ctypes.windll.kernel32.CloseHandle(mutex)
        return False
    # 句柄保持到进程结束，由 OS 自动释放
    _acquire_single_instance_mutex._handle = mutex
    return True


def _activate_existing_instance() -> bool:
    """已有实例时把它主窗口唤到前台（标题以 "VoxAI v" 开头的就是主窗口）"""
    try:
        import win32con
        import win32gui
        import win32process
    except Exception:
        return False
    found = []
    my_pid = os.getpid()

    def cb(hwnd, _):
        try:
            title = win32gui.GetWindowText(hwnd)
            if not title.startswith("VoxAI v"):
                return
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if pid != my_pid:
                found.append(hwnd)
        except Exception:
            pass

    try:
        win32gui.EnumWindows(cb, None)
    except Exception:
        return False
    if not found:
        return False
    hwnd = found[0]
    try:
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)  # 最小化/撤下状态一并恢复
        # 先借置顶位抬到最前，再取消置顶，规避前台权限限制
        win32gui.SetWindowPos(hwnd, win32con.HWND_TOPMOST, 0, 0, 0, 0,
                              win32con.SWP_NOMOVE | win32con.SWP_NOSIZE)
        win32gui.SetWindowPos(hwnd, win32con.HWND_NOTOPMOST, 0, 0, 0, 0,
                              win32con.SWP_NOMOVE | win32con.SWP_NOSIZE)
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        pass
    return True


def main():
    startup_launch = "--startup" in sys.argv[1:]
    if startup_launch and getattr(sys, "frozen", False):
        # Run entries start with a Windows-selected working directory.
        os.chdir(Path(sys.executable).resolve().parent)
    if not _acquire_single_instance_mutex():
        if startup_launch:
            return  # login launch must not raise an already running window
        # 已在运行：直接唤起已有实例的主窗口，而不是只弹提示
        if not _activate_existing_instance():
            import ctypes
            ctypes.windll.user32.MessageBoxW(
                0, "VoxAI 已在运行中，请从系统托盘图标操作。", "提示", 0x40
            )
        sys.exit(0)

    # 测试版授权门（正式构建 beta_config.BETA=False，零开销跳过）
    beta_payload = None
    from utils import beta_config
    if beta_config.BETA:
        from utils.license_guard import (LicenseState, load_public_key,
                                         self_destruct)
        state = LicenseState()
        pub = load_public_key(beta_config.PUBLIC_KEY_B64)
        beta_payload, reason = state.current(pub)
        if beta_payload is None:
            if reason in ("expired", "clock"):
                from ui.activation_dialog import notify_expired
                notify_expired(reason)
                self_destruct(state=state)
                sys.exit(0)
            from ui.activation_dialog import run_activation
            beta_payload = run_activation(beta_config.PUBLIC_KEY_B64)
            if beta_payload is None:
                sys.exit(0)

    from app import VoiceInputApp
    app = VoiceInputApp()
    if beta_payload:
        app.set_beta_info(beta_payload)
    if startup_launch:
        app.window.root.after(500, app._minimize_main_to_tray)
    app.run()


if __name__ == "__main__":
    main()
