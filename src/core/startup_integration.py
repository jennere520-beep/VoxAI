"""Opt-in logon task for the existing administrator-required portable EXE.

Task Scheduler runs in a separate hidden PowerShell process: no COM apartment
initialization is added to the text-injection or Tk threads.
"""
import json
import os
from pathlib import Path
import subprocess
import sys


CLOSE_ACTION_LABELS = {
    "ask": "每次询问",
    "minimize": "直接最小化到托盘",
    "exit": "直接退出软件",
}


def normalize_close_action(value) -> str:
    return value if isinstance(value, str) and value in CLOSE_ACTION_LABELS else "ask"


def startup_launch_spec(executable=None, *, frozen=None, main_script=None) -> dict:
    executable = Path(executable or sys.executable).resolve()
    if not executable.is_file():
        raise OSError("启动程序不存在，请重新选择有效的安装目录。")
    frozen = getattr(sys, "frozen", False) if frozen is None else frozen
    if frozen:
        launch_exe, args = executable, ["--startup"]
    else:
        pythonw = executable.with_name("pythonw.exe")
        script = Path(main_script or Path(__file__).resolve().parents[1] / "main.py")
        if not script.is_file():
            raise OSError("未找到源码启动入口 main.py。")
        launch_exe = pythonw if pythonw.is_file() else executable
        args = [str(script.resolve()), "--startup"]
    return {"execute": str(launch_exe), "arguments": subprocess.list2cmdline(args),
            "working_directory": str(executable.parent if frozen else script.resolve().parent)}


# Paths and arguments travel via environment variables, never interpolated
# into executable PowerShell source. Each Windows SID owns a distinct task.
_TASK_SCRIPT = r'''
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
try {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $taskName = 'VoxAI-Logon-' + $identity.User.Value
    if ($env:VOXAI_STARTUP_TEST_NAME) {
        if (-not $env:VOXAI_STARTUP_TEST_NAME.StartsWith('VoxAI-StartupTest-')) {
            throw 'Invalid verification task name'
        }
        $taskName = $env:VOXAI_STARTUP_TEST_NAME
    }
    $task = Get-ScheduledTask -TaskPath '\' -ErrorAction Stop |
        Where-Object { $_.TaskName -eq $taskName }
    if ($env:VOXAI_STARTUP_OPERATION -eq 'enable') {
        $needsUpdate = (-not $task) -or ($task.State -eq 'Disabled') -or
            ($task.Actions.Execute -ne $env:VOXAI_STARTUP_EXECUTE) -or
            ($task.Actions.Arguments -ne $env:VOXAI_STARTUP_ARGUMENTS) -or
            ($task.Actions.WorkingDirectory -ne $env:VOXAI_STARTUP_DIRECTORY)
        if ($needsUpdate) {
            $action = New-ScheduledTaskAction -Execute $env:VOXAI_STARTUP_EXECUTE `
                -Argument $env:VOXAI_STARTUP_ARGUMENTS -WorkingDirectory $env:VOXAI_STARTUP_DIRECTORY
            $trigger = New-ScheduledTaskTrigger -AtLogOn -User $identity.Name
            $trigger.Delay = 'PT15S'
            if ($env:VOXAI_STARTUP_TEST_NAME) { $trigger.Enabled = $false }
            $principal = New-ScheduledTaskPrincipal -UserId $identity.Name `
                -LogonType Interactive -RunLevel Highest
            $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries `
                -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) `
                -MultipleInstances IgnoreNew
            Register-ScheduledTask -TaskName $taskName -TaskPath '\' -Action $action `
                -Trigger $trigger -Principal $principal -Settings $settings `
                -Description 'VoxAI 用户主动启用的登录自启动' -Force | Out-Null
        }
    } elseif ($env:VOXAI_STARTUP_OPERATION -eq 'disable') {
        if ($task) { Unregister-ScheduledTask -TaskName $taskName -TaskPath '\' -Confirm:$false }
    }
    $task = Get-ScheduledTask -TaskPath '\' -ErrorAction Stop |
        Where-Object { $_.TaskName -eq $taskName }
    @{ enabled = [bool]($task -and $task.State -ne 'Disabled');
       execute = [string]$task.Actions.Execute;
       arguments = [string]$task.Actions.Arguments;
       working_directory = [string]$task.Actions.WorkingDirectory;
       trigger_enabled = [bool]$task.Triggers.Enabled;
       run_level = [string]$task.Principal.RunLevel;
       task_name = $taskName } | ConvertTo-Json -Compress
} catch {
    @{ error = $_.Exception.Message } | ConvertTo-Json -Compress
    exit 1
}
'''


class StartupRegistration:
    """Own only one current-user VoxAI task; no passwords or services."""

    def _run(self, operation, spec=None):
        env = dict(os.environ)
        env["VOXAI_STARTUP_OPERATION"] = operation
        # A verification name is only accepted by an explicitly constructed
        # test instance, not by the installed application's environment.
        env.pop("VOXAI_STARTUP_TEST_NAME", None)
        if getattr(self, "_test_task_name", None):
            env["VOXAI_STARTUP_TEST_NAME"] = self._test_task_name
        if spec:
            env["VOXAI_STARTUP_EXECUTE"] = spec["execute"]
            env["VOXAI_STARTUP_ARGUMENTS"] = spec["arguments"]
            env["VOXAI_STARTUP_DIRECTORY"] = spec["working_directory"]
        powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / (
            r"System32\WindowsPowerShell\v1.0\powershell.exe")
        try:
            result = subprocess.run(
                [str(powershell), "-NoProfile", "-NonInteractive", "-Command", _TASK_SCRIPT],
                env=env, capture_output=True, timeout=20,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            payload = json.loads(result.stdout.decode("utf-8-sig"))
        except (subprocess.SubprocessError, ValueError) as exc:
            raise OSError("无法访问 Windows 任务计划程序，请检查系统服务或安全软件。") from exc
        if result.returncode or "error" in payload:
            raise OSError(payload.get("error", "Windows 自启动设置失败"))
        return payload

    def is_enabled(self) -> bool:
        return bool(self._run("query")["enabled"])

    def set_enabled(self, enabled: bool, spec=None) -> None:
        spec = (spec or startup_launch_spec()) if enabled else None
        result = self._run("enable" if enabled else "disable", spec)
        if bool(result["enabled"]) != bool(enabled) or (enabled and any(
                result.get(key) != value for key, value in spec.items())):
            raise OSError("自启动设置写入后校验失败，请检查 Windows 权限或安全软件。")
