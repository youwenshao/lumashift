"""Per-user installation, Task Scheduler XML registration, and clean uninstall (no admin needed)."""

import ctypes
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import winreg

from .config import Config, default_install_dir, load_config, save_config
from .ipc import send_command
from .win32_types import user32

TASK_NAME = "penumbrad"
RUN_SUBKEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
HWND_BROADCAST = ctypes.c_void_p(0xFFFF)
WM_SETTINGCHANGE = 0x001A
SMTO_ABORTIFHUNG = 0x0002
CREATE_NO_WINDOW = 0x08000000
DETACHED_PROCESS = 0x00000008
CREATE_BREAKAWAY_FROM_JOB = 0x01000000


def _set_run_key(pythonw: Path, daemon_script: Path, remove: bool = False) -> None:
    with winreg.CreateKeyEx(
        winreg.HKEY_CURRENT_USER,
        RUN_SUBKEY,
        0,
        winreg.KEY_READ | winreg.KEY_SET_VALUE,
    ) as key:
        if remove:
            try:
                winreg.DeleteValue(key, TASK_NAME)
            except FileNotFoundError:
                pass
        else:
            winreg.SetValueEx(key, TASK_NAME, 0, winreg.REG_SZ, f'"{pythonw}" -S "{daemon_script}"')


def python_exe_paths() -> tuple[Path, Path]:
    py = Path(sys.executable).resolve()
    if py.name.lower() == "pythonw.exe":
        pyw = py
        py = py.with_name("python.exe")
    else:
        pyw = py.with_name("pythonw.exe")
    if not pyw.exists():
        pyw = py
    return py, pyw


def _broadcast_env_change() -> None:
    param = ctypes.create_unicode_buffer("Environment")
    res = ctypes.c_size_t(0)
    user32.SendMessageTimeoutW(
        HWND_BROADCAST,
        WM_SETTINGCHANGE,
        0,
        ctypes.addressof(param),
        SMTO_ABORTIFHUNG,
        500,
        ctypes.byref(res),
    )


def ensure_user_path(entry: Path, remove: bool = False) -> bool:
    target = str(entry).rstrip("\\")
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
        try:
            cur_val, val_type = winreg.QueryValueEx(key, "Path")
        except OSError:
            cur_val, val_type = "", winreg.REG_EXPAND_SZ
        parts = [p for p in cur_val.split(";") if p.strip()]
        norm = [p.rstrip("\\").lower() for p in parts]
        if remove:
            new_parts = [p for p in parts if p.rstrip("\\").lower() != target.lower()]
            if len(new_parts) == len(parts):
                return False
        else:
            if target.lower() in norm:
                return False
            new_parts = parts + [target]
        winreg.SetValueEx(key, "Path", 0, val_type, ";".join(new_parts))
    _broadcast_env_change()
    return True


def build_task_xml(pythonw: Path, daemon_script: Path) -> str:
    cmd = str(pythonw).replace("&", "&amp;")
    args = f'-S "{daemon_script}"'.replace("&", "&amp;")
    workdir = str(daemon_script.parent).replace("&", "&amp;")
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>penumbrad adaptive Light / Twilight / Dark daemon</Description>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
    </LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>true</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{cmd}</Command>
      <Arguments>{args}</Arguments>
      <WorkingDirectory>{workdir}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def stop_daemon(wait_secs: float = 3.0) -> bool:
    resp = send_command("SHUTDOWN", timeout_ms=1500)
    if resp is None:
        return False
    deadline = time.monotonic() + wait_secs
    while time.monotonic() < deadline:
        if send_command("PING", timeout_ms=250) is None:
            return True
        time.sleep(0.1)
    return True


def start_daemon(install_dir: Path | None = None) -> int:
    dest = install_dir or default_install_dir()
    _, pyw = python_exe_paths()
    daemon_pyw = dest / "penumbrad_daemon.pyw"
    try:
        proc = subprocess.Popen(
            [str(pyw), "-S", str(daemon_pyw)],
            cwd=str(dest),
            creationflags=DETACHED_PROCESS | CREATE_NO_WINDOW | CREATE_BREAKAWAY_FROM_JOB,
            close_fds=True,
        )
    except OSError:
        proc = subprocess.Popen(
            [str(pyw), "-S", str(daemon_pyw)],
            cwd=str(dest),
            creationflags=DETACHED_PROCESS | CREATE_NO_WINDOW,
            close_fds=True,
        )
    return proc.pid


def install_penumbrad(source_root: Path) -> dict[str, str]:
    dest = default_install_dir()
    dest.mkdir(parents=True, exist_ok=True)
    stop_daemon()

    pkg_dst = dest / "penumbrad"
    if pkg_dst.exists():
        shutil.rmtree(pkg_dst)
    shutil.copytree(
        source_root / "penumbrad",
        pkg_dst,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    shutil.copy2(source_root / "penumbrad_daemon.pyw", dest / "penumbrad_daemon.pyw")
    shutil.copy2(source_root / "penumbrad.py", dest / "penumbrad.py")

    py, pyw = python_exe_paths()
    cmd_path = dest / "penumbrad.cmd"
    cmd_path.write_text(
        f'@echo off\r\n"{py}" -S "{dest / "penumbrad.py"}" %*\r\n',
        encoding="utf-8",
    )

    cfg_path = dest / "config.toml"
    if not cfg_path.exists():
        save_config(Config(), cfg_path)
    else:
        load_config(cfg_path, create_if_missing=False)

    path_added = ensure_user_path(dest, remove=False)

    daemon_pyw = dest / "penumbrad_daemon.pyw"
    xml_text = build_task_xml(pyw, daemon_pyw)
    with tempfile.NamedTemporaryFile("w", suffix=".xml", encoding="utf-16", delete=False) as tf:
        tf.write(xml_text)
        xml_path = Path(tf.name)
    try:
        res = subprocess.run(
            ["schtasks.exe", "/Create", "/TN", TASK_NAME, "/XML", str(xml_path), "/F"],
            capture_output=True,
            text=True,
            creationflags=CREATE_NO_WINDOW,
        )
        if res.returncode == 0:
            autostart = f"Task Scheduler \\{TASK_NAME}"
            _set_run_key(pyw, daemon_pyw, remove=True)
        else:
            _set_run_key(pyw, daemon_pyw, remove=False)
            autostart = rf"HKCU\{RUN_SUBKEY}\{TASK_NAME}"
    finally:
        xml_path.unlink(missing_ok=True)

    pid = start_daemon(dest)
    return {
        "install_dir": str(dest),
        "config_path": str(cfg_path),
        "task_name": TASK_NAME,
        "autostart": autostart,
        "path_added": str(path_added),
        "daemon_pid": str(pid),
    }


def uninstall_penumbrad(purge: bool = False) -> None:
    dest = default_install_dir()
    stop_daemon()
    subprocess.run(
        ["schtasks.exe", "/Delete", "/TN", TASK_NAME, "/F"],
        capture_output=True,
        text=True,
        creationflags=CREATE_NO_WINDOW,
    )
    _, pyw = python_exe_paths()
    _set_run_key(pyw, dest / "penumbrad_daemon.pyw", remove=True)
    ensure_user_path(dest, remove=True)
    if purge and dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    elif dest.exists():
        for name in ("penumbrad", "penumbrad_daemon.pyw", "penumbrad.py", "penumbrad.cmd", "themes"):
            p = dest / name
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
            elif p.exists():
                p.unlink(missing_ok=True)
