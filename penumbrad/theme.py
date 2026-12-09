"""Windows 11 3-stage theme reader/writer, IThemeManager2 switcher, and registry watch."""

from enum import Enum
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import tempfile
import threading
import winreg

from .config import default_install_dir
from .win32_types import (
    CLSID_ThemeManager2,
    CLSCTX_INPROC_SERVER,
    COINIT_APARTMENTTHREADED,
    HRESULT,
    HWND,
    IID_IThemeManager2,
    RPC_E_CHANGED_MODE,
    advapi32,
    com_call,
    com_release,
    ole32,
    user32,
)

PERSONALIZE_SUBKEY = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
THEMES_SUBKEY = r"Software\Microsoft\Windows\CurrentVersion\Themes"
HWND_BROADCAST = ctypes.c_void_p(0xFFFF)
WM_SETTINGCHANGE = 0x001A
WM_THEMECHANGED = 0x031A
SMTO_ABORTIFHUNG = 0x0002
BROADCAST_TIMEOUT_MS = 2000
KEY_NOTIFY = 0x0010
REG_NOTIFY_CHANGE_LAST_SET = 0x00000004
HKEY_CURRENT_USER = ctypes.c_void_p(0x80000001)

# IThemeManager2 COM flags & vtable slots
THEME_INIT_NO_FLAGS = 0x00
THEME_INIT_CURRENT_THEME_ONLY = 0x01

THEME_APPLY_IGNORE_BACKGROUND = 0x0001
THEME_APPLY_IGNORE_CURSOR = 0x0002
THEME_APPLY_IGNORE_DESKTOP_ICONS = 0x0004
THEME_APPLY_IGNORE_COLOR = 0x0008
THEME_APPLY_IGNORE_SOUND = 0x0010
THEME_APPLY_IGNORE_SCREENSAVER = 0x0020
THEME_APPLY_NO_HOURGLASS = 0x0100
THEME_APPLY_FLAGS = (
    THEME_APPLY_IGNORE_BACKGROUND
    | THEME_APPLY_IGNORE_CURSOR
    | THEME_APPLY_IGNORE_DESKTOP_ICONS
    | THEME_APPLY_IGNORE_COLOR
    | THEME_APPLY_IGNORE_SOUND
    | THEME_APPLY_IGNORE_SCREENSAVER
    | THEME_APPLY_NO_HOURGLASS
)
THEME_PACK_FLAGS = 0x0001 | 0x0002 | 0x0004  # silent + suppress hourglass/dialogs

ITHEMEMANAGER2_VTBL_INIT = 3
ITHEMEMANAGER2_VTBL_ADD_AND_SELECT_THEME = 20

_MAX_THEME_BYTES = 512 * 1024
_DEFAULT_AERO_PATH = r"%SystemRoot%\resources\themes\Aero\Aero.msstyles"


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


def _read_theme_text(path: Path) -> str | None:
    """Read a Windows .theme file handling UTF-16 LE/BE, UTF-8, and ANSI/MBCS."""
    try:
        size = path.stat().st_size
        if size <= 0 or size > _MAX_THEME_BYTES:
            return None
        raw = path.read_bytes()
    except OSError:
        return None

    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace")
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig", errors="replace")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("mbcs", errors="replace")


def read_current_theme_path() -> Path | None:
    """Return the active .theme file path from HKCU\\...\\Themes\\CurrentTheme if it exists."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, THEMES_SUBKEY, 0, winreg.KEY_READ) as k:
            raw, _ = winreg.QueryValueEx(k, "CurrentTheme")
    except OSError:
        return None

    if not isinstance(raw, str):
        return None
    expanded = os.path.expandvars(raw.strip())
    if not expanded:
        return None
    candidate = Path(expanded)
    return candidate if candidate.is_file() else None


def _flush_missing_visual_styles(
    out: list[str],
    seen_path: bool,
    seen_color_style: bool,
    seen_size: bool,
    seen_sys_mode: bool,
    seen_app_mode: bool,
    sys_mode: str,
    app_mode: str,
) -> None:
    """Insert missing required keys at the end of [VisualStyles] before trailing blank lines."""
    trailing_blanks: list[str] = []
    while out and out[-1].strip() == "":
        trailing_blanks.append(out.pop())

    if not seen_path:
        out.append(f"Path={_DEFAULT_AERO_PATH}")
    if not seen_color_style:
        out.append("ColorStyle=NormalColor")
    if not seen_size:
        out.append("Size=NormalSize")
    if not seen_sys_mode:
        out.append(f"SystemMode={sys_mode}")
    if not seen_app_mode:
        out.append(f"AppMode={app_mode}")

    while trailing_blanks:
        out.append(trailing_blanks.pop())


def build_stage_theme_content(base_text: str | None, stage: ThemeStage) -> str:
    """Return Windows .theme INI content with SystemMode/AppMode set for `stage`."""
    target_sys, target_apps = stage.flags()
    sys_mode = "Light" if target_sys else "Dark"
    app_mode = "Light" if target_apps else "Dark"

    if base_text:
        lines = base_text.splitlines()
        has_theme_or_vs = any(
            line.strip().lower() in ("[theme]", "[visualstyles]") for line in lines
        )
        if has_theme_or_vs:
            out: list[str] = []
            current_section = ""
            has_visual_styles = False
            has_master_selector = False
            visual_styles_closed = False

            seen_path = False
            seen_color_style = False
            seen_size = False
            seen_sys_mode = False
            seen_app_mode = False

            for line in lines:
                stripped = line.strip()
                if stripped.startswith("[") and stripped.endswith("]"):
                    if current_section == "[visualstyles]" and not visual_styles_closed:
                        _flush_missing_visual_styles(
                            out,
                            seen_path,
                            seen_color_style,
                            seen_size,
                            seen_sys_mode,
                            seen_app_mode,
                            sys_mode,
                            app_mode,
                        )
                        visual_styles_closed = True

                    current_section = stripped.lower()
                    if current_section == "[visualstyles]":
                        has_visual_styles = True
                    elif current_section == "[masterthemeselector]":
                        has_master_selector = True
                    out.append(line)
                    continue

                if current_section == "[visualstyles]" and not visual_styles_closed:
                    if stripped and not stripped.startswith((";", "#")) and "=" in line:
                        key, _ = line.split("=", 1)
                        key_lower = key.strip().lower()
                        if key_lower == "path":
                            seen_path = True
                        elif key_lower == "colorstyle":
                            seen_color_style = True
                        elif key_lower == "size":
                            seen_size = True
                        elif key_lower == "systemmode":
                            if seen_sys_mode:
                                continue
                            seen_sys_mode = True
                            out.append(f"SystemMode={sys_mode}")
                            continue
                        elif key_lower == "appmode":
                            if seen_app_mode:
                                continue
                            seen_app_mode = True
                            out.append(f"AppMode={app_mode}")
                            continue

                out.append(line)

            if current_section == "[visualstyles]" and not visual_styles_closed:
                _flush_missing_visual_styles(
                    out,
                    seen_path,
                    seen_color_style,
                    seen_size,
                    seen_sys_mode,
                    seen_app_mode,
                    sys_mode,
                    app_mode,
                )

            if not has_visual_styles:
                if out and out[-1].strip() != "":
                    out.append("")
                out.extend([
                    "[VisualStyles]",
                    f"Path={_DEFAULT_AERO_PATH}",
                    "ColorStyle=NormalColor",
                    "Size=NormalSize",
                    f"SystemMode={sys_mode}",
                    f"AppMode={app_mode}",
                ])

            if not has_master_selector:
                if out and out[-1].strip() != "":
                    out.append("")
                out.extend([
                    "[MasterThemeSelector]",
                    "MTSM=RJSPBS",
                ])

            return "\r\n".join(out) + "\r\n"

    return "\r\n".join([
        "[Theme]",
        "DisplayName=Penumbrad",
        "",
        r"[Control Panel\Desktop]",
        "Wallpaper=",
        "TileWallpaper=0",
        "WallpaperStyle=10",
        "",
        "[VisualStyles]",
        f"Path={_DEFAULT_AERO_PATH}",
        "ColorStyle=NormalColor",
        "Size=NormalSize",
        "AutoColorization=0",
        f"SystemMode={sys_mode}",
        f"AppMode={app_mode}",
        "",
        "[MasterThemeSelector]",
        "MTSM=RJSPBS",
        "",
    ])


def _write_stage_theme_file(stage: ThemeStage, themes_dir: Path | None = None) -> Path:
    """Write a distinct per-stage .theme file atomically in UTF-16LE with BOM."""
    dest_dir = themes_dir or (default_install_dir() / "themes")
    dest_dir.mkdir(parents=True, exist_ok=True)
    target_path = dest_dir / f"penumbrad_{stage.value}.theme"

    base_text: str | None = None
    try:
        cur_path = read_current_theme_path()
        if cur_path is not None:
            base_text = _read_theme_text(cur_path)
    except Exception:
        base_text = None

    content = build_stage_theme_content(base_text, stage)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            dir=dest_dir,
            prefix=f"penumbrad_{stage.value}_",
            suffix=".tmp",
            encoding="utf-16",
            newline="",
            delete=False,
        ) as tf:
            tf.write(content)
            tmp_path = Path(tf.name)
        os.replace(tmp_path, target_path)
    except Exception:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise
    return target_path


def _run_tm2_com(theme_path: Path, apply_flags: int) -> bool:
    """Invoke IThemeManager2::Init + AddAndSelectTheme on an STA-initialized thread."""
    tm_ptr = ctypes.c_void_p()
    hr = ole32.CoCreateInstance(
        ctypes.byref(CLSID_ThemeManager2),
        None,
        CLSCTX_INPROC_SERVER,
        ctypes.byref(IID_IThemeManager2),
        ctypes.byref(tm_ptr),
    )
    if hr < 0 or not tm_ptr.value:
        return False
    try:
        hr = com_call(
            tm_ptr.value,
            ITHEMEMANAGER2_VTBL_INIT,
            HRESULT,
            [wintypes.DWORD],
            THEME_INIT_CURRENT_THEME_ONLY,
        )
        if hr < 0:
            hr = com_call(
                tm_ptr.value,
                ITHEMEMANAGER2_VTBL_INIT,
                HRESULT,
                [wintypes.DWORD],
                THEME_INIT_NO_FLAGS,
            )
        if hr < 0:
            return False

        hr = com_call(
            tm_ptr.value,
            ITHEMEMANAGER2_VTBL_ADD_AND_SELECT_THEME,
            HRESULT,
            [HWND, wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD],
            None,
            str(theme_path),
            apply_flags,
            THEME_PACK_FLAGS,
        )
        return hr >= 0
    finally:
        com_release(tm_ptr.value)


def _apply_via_theme_manager2_sta(theme_path: Path, apply_flags: int = THEME_APPLY_FLAGS) -> bool:
    """Initialize STA COM on the current thread and apply `theme_path` via IThemeManager2."""
    hr_init = ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED)
    if hr_init < 0:
        return False
    try:
        return _run_tm2_com(theme_path, apply_flags)
    finally:
        ole32.CoUninitialize()


def _apply_via_theme_manager2(theme_path: Path, apply_flags: int = THEME_APPLY_FLAGS) -> bool:
    """Apply `theme_path` through Windows Theme Service (IThemeManager2), marshaling to STA if needed."""
    hr_probe = ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED)
    if hr_probe == RPC_E_CHANGED_MODE:
        outcome = [False]

        def _worker() -> None:
            outcome[0] = _apply_via_theme_manager2_sta(theme_path, apply_flags)

        t = threading.Thread(target=_worker, name="ThemeManager2STA", daemon=True)
        t.start()
        t.join(timeout=8.0)
        return outcome[0]

    if hr_probe < 0:
        return False
    try:
        return _run_tm2_com(theme_path, apply_flags)
    finally:
        ole32.CoUninitialize()


def _write_personalize_flags(target_sys: int, target_apps: int) -> None:
    with winreg.CreateKeyEx(
        winreg.HKEY_CURRENT_USER,
        PERSONALIZE_SUBKEY,
        0,
        winreg.KEY_SET_VALUE | winreg.KEY_READ,
    ) as k:
        winreg.SetValueEx(k, "SystemUsesLightTheme", 0, winreg.REG_DWORD, target_sys)
        winreg.SetValueEx(k, "AppsUseLightTheme", 0, winreg.REG_DWORD, target_apps)


def _iter_tray_hwnds() -> list:
    """Collect primary and secondary taskbar window handles."""
    hwnds = []
    for cls_name in ("Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
        prev = None
        while True:
            hwnd = user32.FindWindowExW(None, prev, cls_name, None)
            if not hwnd or hwnd in hwnds:
                break
            hwnds.append(hwnd)
            prev = hwnd
    return hwnds


def _broadcast_theme_change() -> None:
    """Broadcast theme change notifications globally and directly to taskbar windows."""
    result = ctypes.c_size_t(0)
    for section in ("ImmersiveColorSet", "WindowsThemeElement"):
        param = ctypes.create_unicode_buffer(section)
        user32.SendMessageTimeoutW(
            HWND_BROADCAST,
            WM_SETTINGCHANGE,
            0,
            ctypes.addressof(param),
            SMTO_ABORTIFHUNG,
            BROADCAST_TIMEOUT_MS,
            ctypes.byref(result),
        )

    immersive_param = ctypes.create_unicode_buffer("ImmersiveColorSet")
    for hwnd in _iter_tray_hwnds():
        user32.SendMessageTimeoutW(
            hwnd,
            WM_SETTINGCHANGE,
            0,
            ctypes.addressof(immersive_param),
            SMTO_ABORTIFHUNG,
            BROADCAST_TIMEOUT_MS,
            ctypes.byref(result),
        )
        user32.SendMessageTimeoutW(
            hwnd,
            WM_THEMECHANGED,
            0,
            0,
            SMTO_ABORTIFHUNG,
            BROADCAST_TIMEOUT_MS,
            ctypes.byref(result),
        )


def apply_theme(stage: ThemeStage, force: bool = False) -> bool:
    """Apply theme stage via IThemeManager2 with registry+broadcast fallback; returns True if applied."""
    target_sys, target_apps = stage.flags()
    cur_sys, cur_apps = read_current_theme()
    if not force and (cur_sys, cur_apps) == (target_sys, target_apps):
        return False

    try:
        theme_path = _write_stage_theme_file(stage)
        ok = _apply_via_theme_manager2(theme_path, THEME_APPLY_FLAGS)
        if ok and read_current_theme() != (target_sys, target_apps):
            _apply_via_theme_manager2(
                theme_path,
                THEME_APPLY_FLAGS & ~THEME_APPLY_IGNORE_COLOR,
            )
    except Exception:
        pass

    if read_current_theme() != (target_sys, target_apps):
        _write_personalize_flags(target_sys, target_apps)
        _broadcast_theme_change()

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
