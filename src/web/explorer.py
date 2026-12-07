"""在 Windows 上打开目录，并按目录路径定位资源管理器窗口。"""
import os
from pathlib import Path
import subprocess


FOCUS_EXPLORER = r"""
$ErrorActionPreference = 'Stop'
$target = $env:HARMONICA_EXPLORER_PATH.TrimEnd('\')
Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class ExplorerFocus {
    [DllImport("user32.dll")] static extern bool IsIconic(IntPtr window);
    [DllImport("user32.dll")] static extern bool ShowWindowAsync(IntPtr window, int command);
    [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr window, IntPtr process);
    [DllImport("kernel32.dll")] static extern uint GetCurrentThreadId();
    [DllImport("user32.dll")] static extern bool AttachThreadInput(uint thread, uint other, bool attach);
    [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr window);
    [DllImport("user32.dll")] static extern bool BringWindowToTop(IntPtr window);
    [DllImport("user32.dll")] static extern bool SetWindowPos(IntPtr window, IntPtr insertAfter,
                                                              int x, int y, int w, int h, uint flags);
    public static void Raise(IntPtr window) {
        if (IsIconic(window)) ShowWindowAsync(window, 9);
        if (SetForegroundWindow(window)) return;
        uint active = GetWindowThreadProcessId(GetForegroundWindow(), IntPtr.Zero);
        uint current = GetCurrentThreadId();
        bool linked = active != 0 && active != current && AttachThreadInput(current, active, true);
        try {
            BringWindowToTop(window);
            if (SetForegroundWindow(window)) return;
        }
        finally {
            if (linked) AttachThreadInput(current, active, false);
        }
        // Windows 可限制后台进程抢焦点。此时把窗口提到前面，再恢复普通层级。
        const uint noMoveResizeActivate = 0x13;
        SetWindowPos(window, new IntPtr(-1), 0, 0, 0, 0, noMoveResizeActivate);
        SetWindowPos(window, new IntPtr(-2), 0, 0, 0, 0, noMoveResizeActivate);
        SetWindowPos(window, IntPtr.Zero, 0, 0, 0, 0, noMoveResizeActivate);
    }
}
'@
$shell = New-Object -ComObject Shell.Application
for ($attempt = 0; $attempt -lt 40; $attempt++) {
    foreach ($window in $shell.Windows()) {
        try {
            if ($window.FullName -notlike '*\explorer.exe') { continue }
            $folder = $window.Document.Folder.Self.Path
            if ($folder -and $folder.TrimEnd('\') -eq $target) {
                [ExplorerFocus]::Raise([IntPtr][long]$window.HWND)
                exit
            }
        } catch { continue }
    }
    Start-Sleep -Milliseconds 100
}
"""


def show_in_explorer(path):
    os.startfile(str(path))
    windows = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    powershell = windows / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    if powershell.is_file():
        subprocess.Popen([str(powershell), "-NoProfile", "-NonInteractive", "-Command", FOCUS_EXPLORER],
                         env={**os.environ, "HARMONICA_EXPLORER_PATH": str(path)},
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=subprocess.CREATE_NO_WINDOW)
