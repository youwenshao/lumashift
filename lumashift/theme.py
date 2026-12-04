"""Windows 11 3-stage theme reader/writer, ImmersiveColorSet broadcast, and registry watch."""

from enum import Enum
import ctypes
from ctypes import wintypes
import winreg

from .win32_types import advapi32, user32

PERSONALIZE_SUBKEY = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
HWND_BROADCAST = ctypes.c_void_p(0xFFFF)
WM_SETTINGCHANGE = 0x001A
SMTO_ABORTIFHUNG = 0x0002
KEY_NOTIFY = 0x0010
REG_NOTIFY_CHANGE_LAST_SET = 0x00000004
HKEY_CURRENT_USER = ctypes.c_void_p(0x80000001)


class ThemeStage(str, Enum):
    LIGHT = "light"
    TWILIGHT = "twilight"
    DARK = "dark"

    def flags(self) -> tuple[int, int]:
        """Return (SystemUsesLightTheme, AppsUseLightTheme)."""
        if self is ThemeStage.LIGHT:
            return 1, 1
        if self is ThemeStage.TWILIGHT:
            return 0, 1
        return 0, 0

    def next_cycle(self) -> "ThemeStage":
        if self is ThemeStage.LIGHT:
            return ThemeStage.TWILIGHT
        if self is ThemeStage.TWILIGHT:
            return ThemeStage.DARK
        return ThemeStage.LIGHT


def stage_from_flags(sys_light: int, apps_light: int) -> ThemeStage:
    if sys_light and apps_light:
        return ThemeStage.LIGHT
    if (not sys_light) and apps_light:
        return ThemeStage.TWILIGHT
    return ThemeStage.DARK


def read_current_theme() -> tuple[int, int]:
    """Return (SystemUsesLightTheme, AppsUseLightTheme) as (0|1, 0|1)."""
    sys_val, apps_val = 1, 1
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, PERSONALIZE_SUBKEY, 0, winreg.KEY_READ) as k:
            try:
                sys_val = 1 if winreg.QueryValueEx(k, "SystemUsesLightTheme")[0] else 0
            except OSError:
                pass
            try:
                apps_val = 1 if winreg.QueryValueEx(k, "AppsUseLightTheme")[0] else 0
            except OSError:
                pass
    except OSError:
        pass
    return sys_val, apps_val


def apply_theme(stage: ThemeStage) -> bool:
    """Apply theme stage if different from current; returns True if a broadcast occurred."""
    target_sys, target_apps = stage.flags()
    cur_sys, cur_apps = read_current_theme()
    if (cur_sys, cur_apps) == (target_sys, target_apps):
        return False

    with winreg.CreateKeyEx(
        winreg.HKEY_CURRENT_USER,
        PERSONALIZE_SUBKEY,
        0,
        winreg.KEY_SET_VALUE | winreg.KEY_READ,
    ) as k:
        winreg.SetValueEx(k, "SystemUsesLightTheme", 0, winreg.REG_DWORD, target_sys)
        winreg.SetValueEx(k, "AppsUseLightTheme", 0, winreg.REG_DWORD, target_apps)

    param = ctypes.create_unicode_buffer("ImmersiveColorSet")
    result = ctypes.c_size_t(0)
    user32.SendMessageTimeoutW(
        HWND_BROADCAST,
        WM_SETTINGCHANGE,
        0,
        ctypes.addressof(param),
        SMTO_ABORTIFHUNG,
        100,
        ctypes.byref(result),
    )
    return True


def open_personalize_watch_key():
    hkey = ctypes.c_void_p()
    rc = advapi32.RegOpenKeyExW(
        HKEY_CURRENT_USER,
        PERSONALIZE_SUBKEY,
        0,
        KEY_NOTIFY,
        ctypes.byref(hkey),
    )
    if rc != 0:
        return None
    return hkey


def arm_personalize_watch(hkey, h_event) -> bool:
    if not hkey or not h_event:
        return False
    rc = advapi32.RegNotifyChangeKeyValue(
        hkey,
        False,
        REG_NOTIFY_CHANGE_LAST_SET,
        h_event,
        True,
    )
    return rc == 0
