"""Allowlisted Windows display and default sound settings with readback."""
from dataclasses import dataclass
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from core.steward_dialogue import non_action, plain
from utils.paths import get_project_root

_DIGITS = dict(zip("零一二三四五六七八九", range(10)))
_DIGITS.update({"两": 2, "俩": 2})
_NUM = r"一半|满格|\d{1,4}|[零一二两三四五六七八九十百]+"


def _value(token):
    if token == "一半":
        return 50
    if token in {"满格", "一百"}:
        return 100
    if token.isdigit():
        return int(token)
    if token in _DIGITS:
        return _DIGITS[token]
    if "十" in token and token.count("十") == 1 and "百" not in token:
        left, right = token.split("十")
        if (not left or left in _DIGITS) and (not right or right in _DIGITS):
            return (10 if not left else 10 * _DIGITS[left]) + _DIGITS.get(right, 0)
    return None


@dataclass(frozen=True)
class SystemPlan:
    key: str
    operation: str
    amount: int | None = None

    @property
    def needs_confirmation(self):
        return self.operation == "set" and type(self.amount) is int and ((self.key == "volume" and self.amount >= 85)
                                            or (self.key == "brightness" and self.amount < 10))


def system_phrase(text):
    source = plain(text)
    # Never turn an explanation/quotation or a negative sentence into a write.
    if non_action(source) or re.search(r"怎么|如何|只解释|教程|如果|假如|这句|台词|"
                                      r"(?:不要|不用|别|先不|不想)(?:再|立刻|马上|帮我|去)?(?:调|设|操作|打开|提高|降低|静音)|"
                                      r"明天|后天|提醒我|帮别人|把这.*翻译", source):
        return None
    sound = bool(re.search(r"音量|系统声音|电脑(?:的)?声音|扬声器|静音|恢复声音|系统(?:音频|声音)?输出.{0,4}保持|"
                           r"^(?:把|将)?声音(?:调|设|改|降低|提高)", source))
    light = bool(re.search(r"亮度|亮一点|暗一点|内屏.{0,5}亮|屏幕.{0,5}亮", source))
    if sound == light:
        return None
    key = "volume" if sound else "brightness"
    if re.search(r"多少|几格|多少格|百分之几|有多亮|音量值|查询|查看", source):
        return SystemPlan(key, "get")
    silence = r"(?:(?:这台)?(?:电脑|系统|扬声器|喇叭)(?:的)?)?静音(?:模式|状态)?"
    if sound and re.fullmatch(r"(?:(?:请你?|麻烦你?|给我|帮我|先|再|现在|就)[\s，,]*)*"
                              rf"(?:(?:解除|取消|关掉|关闭|退出|去掉){silence}|(?:把|将)?{silence}(?:解除|取消|关掉|关闭|关上|关了)|"
                              r"恢复(?:(?:电脑|系统)(?:的)?)?声音)(?:一下|吧|可以吗|好吗)?", source):
        return SystemPlan(key, "unmute")
    if sound and re.fullmatch(r"(?:给我|开启|打开|设为|暂时|先|让|把|请|给|我|这台|现在|麻烦你?)*"
                              r"(?:(?:电脑|系统|扬声器)(?:的)?)?(?:(?:声音)?(?:先)?静音|声音(?:关掉|关闭))", source):
        return SystemPlan(key, "mute")
    m = re.search(r"(?:调到|调成|调至|调为|设为|设置?(?:成|为|到)|改成|改为|改到|开到|保持在|到|为)\s*(?:百分之)?\s*([-−]?(?:" + _NUM + r"))", source)
    if m:
        if re.match(r"[.点]\d", source[m.end():]):
            return SystemPlan(key, "invalid")
        value = _value(m[1])
        if value is not None and 0 <= value <= 100:
            return SystemPlan(key, "set", value)
        return SystemPlan(key, "invalid")
    direction = re.search(r"调大|调高|提高|调亮|增加|加大|往上|再大|再亮|响一点|亮一点|加(?=\d)|"
                          r"调小|调低|降低|调暗|减少|减小|往下|再小|再暗|小一点|暗一点|减(?=\d)", source)
    if direction:
        amount = re.search(r"(" + _NUM + r")(?:格|个百分点|%|$)", source[direction.start():])
        value = _value(amount[1]) if amount else 10
        sign = -1 if direction[0] in {"调小","调低","降低","调暗","减少","减小","往下","再小","再暗","小一点","暗一点","减"} else 1
        return (SystemPlan(key, "step", value * sign) if value is not None and 1 <= value <= 30
                else SystemPlan(key, "invalid"))
    return None


def volume_invocation(plan):
    if plan.key != "volume" or plan.operation not in {"get", "mute", "unmute", "set", "step"}:
        return None
    if plan.operation == "set" and (type(plan.amount) is not int or not 0 <= plan.amount <= 100):
        return None
    if plan.operation == "step" and (type(plan.amount) is not int or not 1 <= abs(plan.amount) <= 30):
        return None
    if plan.operation in {"get", "mute", "unmute"} and plan.amount is not None:
        return None
    return [plan.operation] if plan.amount is None else [plan.operation, str(plan.amount)]


def _volume(plan):
    args = volume_invocation(plan)
    if args is None:
        return None
    root = (Path(sys._MEIPASS) if getattr(sys, "frozen", False) else get_project_root() / "release") / "steward_system"
    exe = root / "VoxSystem.exe"
    meta = json.loads((root / "runtime_manifest.json").read_text("utf-8"))
    if not exe.is_file() or exe.is_symlink() or hashlib.sha256(exe.read_bytes()).hexdigest() != meta["sha256"]:
        return None
    return _call([str(exe), *args], 2)


def _call(args, limit):
    result = subprocess.run(args, capture_output=True, timeout=limit, check=True, shell=False,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    data = json.loads(result.stdout)
    return data if isinstance(data, dict) and type(data.get("value")) is int and 0 <= data["value"] <= 100 else None


def _brightness(plan):
    if plan.key != "brightness" or plan.operation not in {"get", "set", "step"}:
        return None
    if plan.operation == "set" and (type(plan.amount) is not int or not 0 <= plan.amount <= 100):
        return None
    if plan.operation == "step" and (type(plan.amount) is not int or not 1 <= abs(plan.amount) <= 30):
        return None
    # Fixed WMI calls for one active built-in panel. Never silently select
    # an external screen, a disconnected monitor or an ambiguous endpoint.
    script = ("$ErrorActionPreference='Stop'; "
              "$displaySet=@(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness | Where-Object Active); "
              "if($displaySet.Count -ne 1){exit 3}; $display=$displaySet[0]; ")
    if plan.operation != "get":
        next_level = str(plan.amount) if plan.operation == "set" else (
            f"[Math]::Max(0,[Math]::Min(100,[int]$display.CurrentBrightness+({plan.amount})))")
        script += ("$methods=@(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods "
                   "| Where-Object { $_.InstanceName -eq $display.InstanceName }); if($methods.Count -ne 1){exit 3}; "
                   f"$requested=[byte]({next_level}); "
                   "$result=Invoke-CimMethod -InputObject $methods[0] -MethodName WmiSetBrightness "
                   "-Arguments @{Timeout=[uint32]0;Brightness=$requested}; if($result.ReturnValue -ne 0){exit 4}; "
                   "$display=Get-CimInstance -InputObject $display; ")
    script += "@{value=[int]$display.CurrentBrightness} | ConvertTo-Json -Compress"
    win = Path(os.environ.get("SystemRoot", "C:/Windows"))
    return _call([str(win / "System32/WindowsPowerShell/v1.0/powershell.exe"), "-NoProfile", "-NonInteractive", "-Command", script], 4)


def system_execute(plan, *, confirmed=False):
    if not isinstance(plan, SystemPlan) or plan.key not in {"volume", "brightness"}:
        return "没有可验证的系统操作。"
    if plan.operation == "invalid":
        return "请给出 0 到 100 的数值；每次相对调整不超过 30。设置没有改。"
    if plan.needs_confirmation and not confirmed:
        return "这个数值需确认后才能应用。"
    label = "系统音量" if plan.key == "volume" else "内屏亮度"
    try:
        result = (_volume if plan.key == "volume" else _brightness)(plan) if sys.platform == "win32" else None
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        result = None
    if result is None:
        return f"未能确认{label}。当前设备可能不支持，或没有返回设置结果。"
    actual = result["value"]
    if plan.key == "volume" and plan.operation == "unmute":
        if result.get("muted") is not False:
            return f"未能确认已解除静音，{label}为 {actual}%。"
        return (f"已解除静音，{label} {actual}%。" if actual else
                f"已解除静音，但{label}仍为 0%，所以听不到声音。")
    if plan.key == "volume" and result.get("muted") is True:
        return f"{label} {actual}%，当前已静音。"
    return f"{label}当前为 {actual}%。"


def _desktop_shell(operation):
    if operation not in {"show", "restore", "toggle"}:
        return False
    root = (Path(sys._MEIPASS) if getattr(sys, "frozen", False) else get_project_root() / "release") / "steward_desktop"
    exe = root / "VoxDesktop.exe"
    meta = json.loads((root / "runtime_manifest.json").read_text("utf-8"))
    if meta.get("schema") != 1 or not exe.is_file() or exe.is_symlink() or hashlib.sha256(exe.read_bytes()).hexdigest() != meta.get("sha256"):
        return False
    result = subprocess.run([str(exe), operation], capture_output=True, timeout=3, check=True, shell=False,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return json.loads(result.stdout) == {"accepted": True}


def _launch_windows_tool(tool):
    if tool == "snipping_tool":
        os.startfile(r"shell:AppsFolder\Microsoft.ScreenSketch_8wekyb3d8bbwe!App")
        return True
    component = {"explorer": ("explorer.exe",), "task_manager": ("System32", "Taskmgr.exe")}.get(tool)
    if not component:
        return False
    buffer = ctypes.create_unicode_buffer(32768)
    size = ctypes.windll.kernel32.GetWindowsDirectoryW(buffer, len(buffer))
    if not 0 < size < len(buffer):
        return False
    path = Path(buffer.value).joinpath(*component)
    if not path.is_file() or path.is_symlink():
        return False
    os.startfile(str(path))
    return True


_DESKTOP_ANSWERS = {
    "show": "已请求显示桌面，没有关闭窗口。",
    "restore": "已请求恢复上次批量最小化的窗口。",
    "toggle": "已请求切换桌面显示。",
    "explorer": "已请求打开文件资源管理器。",
    "task_manager": "已请求打开任务管理器，没有结束任何进程。",
    "snipping_tool": "已请求打开 Windows 截图工具。请手动选取范围；没有自动截屏或保存。",
    "minimize_current": "已请求最小化刚才的活动窗口。",
    "maximize_current": "已请求最大化刚才的活动窗口。",
    "restore_current": "已请求还原刚才的活动窗口。",
}


def desktop_execute(operation, cancelled=lambda: False):
    if operation not in _DESKTOP_ANSWERS or cancelled():
        return "没有执行窗口操作。"
    if sys.platform != "win32":
        return "这个窗口操作只在 Windows 上可用。"
    from core.user_activity import WindowsActivityProbe
    try:
        if WindowsActivityProbe.session_locked() or cancelled():
            return "桌面未解锁或任务已取消，没有执行窗口操作。"
        if operation.endswith("_current"):
            from core.steward_windows import request_window_state
            return (_DESKTOP_ANSWERS[operation] if request_window_state(operation, cancelled) else
                    "没有核验到可操作的活动窗口。请先切到目标窗口再说，我没有调整其他窗口。")
        ok = (_desktop_shell(operation) if operation in {"show", "restore", "toggle"} else _launch_windows_tool(operation))
    except (OSError, ValueError, subprocess.SubprocessError):
        ok = False
    return _DESKTOP_ANSWERS[operation] if ok else "Windows 没有接受这个操作，未能确认执行。"
