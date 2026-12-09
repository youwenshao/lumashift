"""Power, battery, Energy Saver, fullscreen/busy, idle, and memory-trim helpers."""

import ctypes
from ctypes import wintypes
from dataclasses import dataclass

from .win32_types import kernel32, psapi, shell32, user32

MONITOR_DEFAULTTONEAREST = 2
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
QUNS_BUSY = 2
QUNS_RUNNING_D3D_FULL_SCREEN = 3
QUNS_PRESENTATION_MODE = 4


class SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", ctypes.c_ubyte),
        ("BatteryFlag", ctypes.c_ubyte),
        ("BatteryLifePercent", ctypes.c_ubyte),
        ("SystemStatusFlag", ctypes.c_ubyte),
        ("BatteryLifeTime", wintypes.DWORD),
        ("BatteryFullLifeTime", wintypes.DWORD),
    ]


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("dwTime", wintypes.DWORD),
    ]


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


@dataclass
class PowerState:
    on_ac: bool
    battery_pct: int
    energy_saver: bool


def get_power_status() -> PowerState:
    sps = SYSTEM_POWER_STATUS()
    if not kernel32.GetSystemPowerStatus(ctypes.byref(sps)):
        return PowerState(on_ac=True, battery_pct=100, energy_saver=False)
    on_ac = sps.ACLineStatus != 0
    pct = 100 if sps.BatteryLifePercent == 255 else min(100, int(sps.BatteryLifePercent))
    energy_saver = bool(sps.SystemStatusFlag & 1)
    return PowerState(on_ac=on_ac, battery_pct=pct, energy_saver=energy_saver)


def is_fullscreen_or_busy() -> bool:
    state = ctypes.c_int(0)
    if shell32.SHQueryUserNotificationState(ctypes.byref(state)) >= 0:
        if state.value in (QUNS_RUNNING_D3D_FULL_SCREEN, QUNS_PRESENTATION_MODE):
            return True

    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return False
    cls_buf = ctypes.create_unicode_buffer(64)
    user32.GetClassNameW(hwnd, cls_buf, 64)
    if cls_buf.value in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
        return False

    wr = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(wr)):
        return False
    if wr.right <= wr.left or wr.bottom <= wr.top:
        return False
    hmon = user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
    if not hmon:
        return False
    mi = MONITORINFO()
    mi.cbSize = ctypes.sizeof(MONITORINFO)
    if not user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
        return False
    mr = mi.rcMonitor
    # True borderless fullscreen sits flush on monitor bounds (whereas maximized windows overhang by DWM border)
    return (
        wr.left == mr.left
        and wr.top == mr.top
        and wr.right == mr.right
        and wr.bottom == mr.bottom
    )


def idle_seconds() -> float:
    lii = LASTINPUTINFO()
    lii.cbSize = ctypes.sizeof(LASTINPUTINFO)
    if not user32.GetLastInputInfo(ctypes.byref(lii)):
        return 0.0
    now_tick = kernel32.GetTickCount()
    delta_ms = (now_tick - lii.dwTime) & 0xFFFFFFFF
    return delta_ms / 1000.0


def trim_working_set() -> None:
    """Release cold OS pages back to Windows so resident working set stays minimal (~1-3 MB)."""
    h_proc = kernel32.GetCurrentProcess()
    kernel32.SetProcessWorkingSetSizeEx(h_proc, ctypes.c_size_t(-1), ctypes.c_size_t(-1), 0)


def get_process_memory_mb(pid: int | None = None) -> tuple[float, float] | None:
    """Return (working_set_mb, private_commit_mb) for self or target PID."""
    close_after = False
    if pid is None:
        h_proc = kernel32.GetCurrentProcess()
    else:
        h_proc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not h_proc:
            return None
        close_after = True
    try:
        pmc = PROCESS_MEMORY_COUNTERS()
        pmc.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
        if not psapi.GetProcessMemoryInfo(h_proc, ctypes.byref(pmc), pmc.cb):
            return None
        return pmc.WorkingSetSize / 1048576.0, pmc.PagefileUsage / 1048576.0
    finally:
        if close_after:
            kernel32.CloseHandle(h_proc)
