"""Current-user Windows Task Scheduler integration for the optional 12-hour sync."""

import os
import subprocess
import sys
from pathlib import Path


def _command() -> tuple[str, str, str]:
    exe = Path(sys.executable)
    if getattr(sys, "frozen", False):
        return str(exe), "--sync", str(exe.parent)
    main = Path(__file__).resolve().with_name("main.py")
    return (str(exe.with_name("pythonw.exe")), subprocess.list2cmdline([str(main), "--sync"]),
            str(main.parent))


# Use the system's COM client so the frozen application doesn't require
# win32com or a writable COM wrapper cache. Paths are data, never script text.
_POWERSHELL = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32",
                           "WindowsPowerShell", "v1.0", "powershell.exe")
_CONNECT = r"""
$ErrorActionPreference = 'Stop'
$identity = [System.Security.Principal.WindowsIdentity]::GetCurrent()
$name = 'JinjuDesignSearch_Sync_' + $identity.User.Value
$service = New-Object -ComObject Schedule.Service
$service.Connect()
$root = $service.GetFolder('\')
$source = 'JinjuDesignSearch'
$description = '桔子搜索 · 每 12 小时增量更新本机文件库'
"""

_DEFINITION = r"""
$task = $service.NewTask(0)
$task.RegistrationInfo.Source = $source
$task.RegistrationInfo.Description = $description
$task.Principal.UserId = $identity.Name
$task.Principal.LogonType = 3  # TASK_LOGON_INTERACTIVE_TOKEN
$task.Principal.RunLevel = 0   # TASK_RUNLEVEL_LUA
$task.Settings.MultipleInstances = 2  # TASK_INSTANCES_IGNORE_NEW
$task.Settings.StartWhenAvailable = $true
$task.Settings.WakeToRun = $false
$task.Settings.DisallowStartIfOnBatteries = $false
$task.Settings.StopIfGoingOnBatteries = $false
$task.Settings.Hidden = $false
$when = $task.Triggers.Create(1) # TASK_TRIGGER_TIME
$when.StartBoundary = $start
$when.Repetition.Interval = 'PT12H'  # no duration means indefinite
$run = $task.Actions.Create(0) # TASK_ACTION_EXEC
$run.Path = $env:JINJU_SYNC_EXE
$run.Arguments = $env:JINJU_SYNC_ARGS
$run.WorkingDirectory = $env:JINJU_SYNC_DIR
"""

# Reuse the old task's cadence on a rename or a move. Its ID and source still
# identify the same per-user task, even when the executable's path has changed.
_CHECK_EXISTING = r"""
        $start = [DateTime]::Now.AddHours(12).ToString('s')
        if ($old) {
            $d = $old.Definition
            if ($d.Triggers.Count -eq 1 -and $d.Triggers.Item(1).Type -eq 1) {
                $t = $d.Triggers.Item(1)
                if ($t.StartBoundary) { $start = $t.StartBoundary }
                if ($old.Enabled -and $t.Enabled -and !$t.EndBoundary -and
                    $d.RegistrationInfo.Description -eq $description -and
                    $t.Repetition.Interval -eq 'PT12H' -and !$t.Repetition.Duration -and
                    $d.Principal.RunLevel -eq 0 -and $d.Principal.LogonType -eq 3 -and
                    $d.Settings.StartWhenAvailable -and !$d.Settings.WakeToRun -and
                    !$d.Settings.Hidden -and $d.Settings.MultipleInstances -eq 2 -and
                    $d.Actions.Count -eq 1 -and $d.Actions.Item(1).Type -eq 0 -and
                    $d.Actions.Item(1).Path -eq $env:JINJU_SYNC_EXE -and
                    $d.Actions.Item(1).Arguments -eq $env:JINJU_SYNC_ARGS -and
                    $d.Actions.Item(1).WorkingDirectory -eq $env:JINJU_SYNC_DIR) {
                    Write-Output 'OK'
                    exit 0
                }
            }
        }
"""

_SCRIPT = _CONNECT + r"""
try {
    $old = $null
    try {
        $old = $root.GetTask($name)
    } catch {
        if ($_.Exception.GetBaseException().HResult.ToString('X8') -ne '80070002') { throw }
    }
    if ($old -and $old.Definition.RegistrationInfo.Source -ne $source) {
        Write-Output 'CONFLICT'
        exit 1
    }
    if ($env:JINJU_SYNC_MODE -eq 'remove') {
        if ($old) { $root.DeleteTask($name, 0) }
    } else {
""" + _CHECK_EXISTING + _DEFINITION + r"""
        $flags = if ($old) { 4 } else { 2 } # update only our own existing task
        $null = $root.RegisterTaskDefinition($name, $task, $flags, $identity.Name, $null, 3)
    }
    Write-Output 'OK'
} catch {
    Write-Output $_.Exception.GetBaseException().HResult.ToString('X8')
    exit 1
}
"""


def _apply(mode: str) -> str:
    if os.name != "nt":
        return "自动同步计划仅适用于 Windows"
    action = "启用" if mode == "ensure" else "取消"
    error = f"无法{action}自动同步计划"
    env = dict(os.environ, JINJU_SYNC_MODE=mode)
    if mode == "ensure":
        exe, args, directory = _command()
        if not os.path.isfile(exe):
            return f"{error}，找不到后台程序 {exe}"
        env.update(JINJU_SYNC_EXE=exe, JINJU_SYNC_ARGS=args, JINJU_SYNC_DIR=directory)
    try:
        result = subprocess.run(
            [_POWERSHELL, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", _SCRIPT],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=env, creationflags=subprocess.CREATE_NO_WINDOW, timeout=20,
        )
    except subprocess.TimeoutExpired:
        return f"{error}，Windows 任务计划程序响应超时"
    except OSError:
        return f"{error}，无法启动系统 PowerShell"
    code = result.stdout.strip()
    if result.returncode == 0 and code == b"OK":
        return ""
    if code == b"CONFLICT":
        return f"{error}，发现其他程序创建的同名任务"
    if code == b"80070005":
        return f"{error}，当前账号没有计划任务权限"
    return f"{error}，请检查 Windows 任务计划程序服务和系统策略"


def ensure_schedule() -> str:
    """Install or repair the current user's task without moving its first start."""
    return _apply("ensure")


def remove_schedule() -> str:
    """Remove only this app's task for the current user. Missing is success."""
    return _apply("remove")
