"""LumaShift headless Windows 11 daemon (0% idle CPU, ~0.7-2 MB trimmed RAM)."""

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import sys
import threading
import time

# Ensure local package import works even under `pythonw.exe -S`
ROOT_DIR = Path(__file__).resolve().parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from lumashift.brightness import BrightnessWatcher, read_current_brightness
from lumashift.config import Config, default_config_path, load_config
from lumashift.fusion import OverrideReason, SignalSnapshot, evaluate_fusion
from lumashift.ipc import PipeServer
from lumashift.power import get_power_status, get_process_memory_mb, idle_seconds, is_fullscreen_or_busy, trim_working_set
from lumashift.solar import next_solar_transition_secs, solar_elevation_deg, solar_phase_name
from lumashift.theme import (
    ThemeStage,
    apply_theme,
    arm_personalize_watch,
    open_personalize_watch_key,
    read_current_theme,
    stage_from_flags,
)
from lumashift.weather import WeatherReading, fetch_weather
from lumashift.webcam import WebcamReading, sample_webcam_lux
from lumashift.win32_types import (
    GUID,
    GUID_ACDC_POWER_SOURCE,
    GUID_BATTERY_PERCENTAGE_REMAINING,
    GUID_CONSOLE_DISPLAY_STATE,
    GUID_POWER_SAVING_STATUS,
    HANDLE,
    HWND,
    LPARAM,
    LRESULT,
    MSG,
    QS_ALLINPUT,
    WAIT_FAILED,
    WAIT_OBJECT_0,
    WNDCLASSEXW,
    WNDPROC,
    WPARAM,
    advapi32,
    kernel32,
    user32,
    wtsapi32,
)

HWND_MESSAGE = HWND(-3)
ERROR_ALREADY_EXISTS = 183
WM_DESTROY = 0x0002
WM_POWERBROADCAST = 0x0218
WM_WTSSESSION_CHANGE = 0x02B1
WM_HOTKEY = 0x0312
WM_APP = 0x8000

WM_APP_BRIGHTNESS = WM_APP + 1
WM_APP_WEATHER = WM_APP + 2
WM_APP_WEBCAM = WM_APP + 3
WM_APP_IPC = WM_APP + 4

PBT_APMSUSPEND = 0x0004
PBT_APMRESUMEAUTOMATIC = 0x0012
PBT_POWERSETTINGCHANGE = 0x8013
WTS_SESSION_LOCK = 0x7
WTS_SESSION_UNLOCK = 0x8
NOTIFY_FOR_THIS_SESSION = 0

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
PM_REMOVE = 0x0001
MWMO_INPUTAVAILABLE = 0x0004
TIMER_MODIFY_STATE = 0x0002
SYNCHRONIZE = 0x00100000


class POWERBROADCAST_SETTING(ctypes.Structure):
    _fields_ = [
        ("PowerSetting", GUID),
        ("DataLength", wintypes.DWORD),
        ("Data", ctypes.c_ubyte * 4),
    ]


def _parse_hotkey_mods(mods_str: str) -> int:
    mods = MOD_NOREPEAT
    for part in mods_str.lower().replace("+", " ").split():
        if part in ("win", "super"):
            mods |= MOD_WIN
        elif part == "alt":
            mods |= MOD_ALT
        elif part in ("ctrl", "control"):
            mods |= MOD_CONTROL
        elif part == "shift":
            mods |= MOD_SHIFT
    return mods


def _arm_timer(h_timer, seconds: float) -> None:
    if not h_timer:
        return
    delay_100ns = ctypes.c_longlong(-int(max(0.2, seconds) * 10_000_000))
    kernel32.SetWaitableTimerEx(h_timer, ctypes.byref(delay_100ns), 0, None, None, None, 0)


def _cancel_timer(h_timer) -> None:
    if h_timer:
        kernel32.CancelWaitableTimer(h_timer)


class DaemonState:
    def __init__(self, cfg_path: Path) -> None:
        self.cfg_path = cfg_path
        self.cfg: Config = load_config(cfg_path, create_if_missing=True)
        self.hwnd: int = 0
        self.h_mutex = None
        self.reg_key = None
        self.reg_event = None
        self.solar_timer = None
        self.webcam_timer = None
        self.dwell_timer = None
        self.defer_timer = None
        self.power_handles: list = []

        self.start_unix: float = time.time()
        self.locked: bool = False
        self.display_on: bool = True

        pwr = get_power_status()
        self.on_ac: bool = pwr.on_ac
        self.battery_pct: int = pwr.battery_pct
        self.energy_saver: bool = pwr.energy_saver
        self.brightness_pct: int | None = read_current_brightness()

        self.current_stage: ThemeStage = stage_from_flags(*read_current_theme())
        self.override_reason: OverrideReason = OverrideReason.NONE
        self.override_stage: ThemeStage | None = None
        self.override_phase: str | None = None

        self.weather: WeatherReading | None = None
        self.webcam: WebcamReading | None = None
        self.weather_inflight: bool = False
        self.webcam_inflight: bool = False

        self.pending_stage: ThemeStage | None = None
        self.pending_since_mono: float | None = None
        self.defer_since_mono: float | None = None
        self.self_write_until_mono: float = 0.0
        self.last_written_flags: tuple[int, int] = read_current_theme()

        self.ipc_lock = threading.Lock()
        self.ipc_pending_cmd: str | None = None
        self.ipc_reply: str = ""
        self.ipc_done_event = threading.Event()
        self.brightness_watcher: BrightnessWatcher | None = None
        self.pipe_server: PipeServer | None = None
        self.last_breakdown = None

    def snapshot(self, now_unix: float | None = None) -> SignalSnapshot:
        return SignalSnapshot(
            now_unix=time.time() if now_unix is None else now_unix,
            brightness_pct=self.brightness_pct,
            on_ac=self.on_ac,
            battery_pct=self.battery_pct,
            energy_saver=self.energy_saver,
            weather=self.weather,
            webcam=self.webcam,
        )

    def _apply_now(self, stage: ThemeStage) -> bool:
        target_flags = stage.flags()
        self.last_written_flags = target_flags
        self.self_write_until_mono = time.monotonic() + 5.0
        changed = apply_theme(stage)
        self.self_write_until_mono = time.monotonic() + 2.0
        self.current_stage = stage
        self.pending_stage = None
        self.pending_since_mono = None
        self.defer_since_mono = None
        _cancel_timer(self.dwell_timer)
        _cancel_timer(self.defer_timer)
        return changed

    def evaluate(self, immediate: bool = False) -> None:
        now = time.time()
        elev = solar_elevation_deg(now, self.cfg.location.latitude, self.cfg.location.longitude)
        phase = solar_phase_name(elev, self.cfg.solar.night_elevation_deg, self.cfg.solar.day_elevation_deg)

        if self.override_reason is not OverrideReason.NONE and self.override_phase and phase != self.override_phase:
            self.override_reason = OverrideReason.NONE
            self.override_stage = None
            self.override_phase = None

        bd = evaluate_fusion(
            self.snapshot(now),
            self.cfg,
            self.current_stage,
            self.override_reason,
            self.override_stage,
        )
        self.last_breakdown = bd

        target = bd.target_stage
        if target == self.current_stage:
            self.pending_stage = None
            self.pending_since_mono = None
            self.defer_since_mono = None
            _cancel_timer(self.dwell_timer)
            _cancel_timer(self.defer_timer)
            return

        if immediate or bd.battery_guard_active or self.override_reason is not OverrideReason.NONE:
            self._apply_now(target)
            return

        mono = time.monotonic()
        if self.pending_stage != target:
            self.pending_stage = target
            self.pending_since_mono = mono
            self.defer_since_mono = None
            _cancel_timer(self.defer_timer)
            _arm_timer(self.dwell_timer, max(1, self.cfg.transitions.dwell_seconds))
            return

        elapsed_dwell = mono - (self.pending_since_mono or mono)
        if elapsed_dwell + 0.25 < self.cfg.transitions.dwell_seconds:
            return

        # Natural-break deferral
        fullscreen = self.cfg.transitions.defer_fullscreen and is_fullscreen_or_busy()
        idle_s = idle_seconds()
        need_idle = self.cfg.transitions.idle_defer_seconds
        if self.defer_since_mono is None:
            self.defer_since_mono = mono
        defer_elapsed = mono - self.defer_since_mono

        if fullscreen:
            _arm_timer(self.defer_timer, 15.0)
            return
        if idle_s < need_idle and defer_elapsed < self.cfg.transitions.max_defer_seconds:
            wait_s = max(2.0, min(15.0, need_idle - idle_s + 0.5))
            _arm_timer(self.defer_timer, wait_s)
            return

        self._apply_now(target)

    def schedule_solar_timer(self) -> None:
        secs = next_solar_transition_secs(time.time(), self.cfg.location.latitude, self.cfg.location.longitude)
        _arm_timer(self.solar_timer, secs)

    def schedule_webcam_timer(self) -> None:
        if not self._webcam_allowed_by_power(on_event=False):
            _cancel_timer(self.webcam_timer)
            return
        mins = self.cfg.webcam.ac_interval_minutes if self.on_ac else self.cfg.webcam.battery_interval_minutes
        _arm_timer(self.webcam_timer, max(1, mins) * 60.0)

    def _webcam_allowed_by_power(self, on_event: bool) -> bool:
        if not self.cfg.webcam.enabled:
            return False
        if self.locked or not self.display_on:
            return False
        if not self.on_ac:
            if self.energy_saver or self.battery_pct < self.cfg.webcam.min_battery_percent:
                return False
        if self.cfg.transitions.defer_fullscreen and is_fullscreen_or_busy():
            return False
        if not on_event:
            elev = solar_elevation_deg(time.time(), self.cfg.location.latitude, self.cfg.location.longitude)
            # Skip periodic blinks at deep night unless user cranked brightness up
            if elev < self.cfg.solar.night_elevation_deg and (self.brightness_pct or 0) < self.cfg.brightness.bright_threshold:
                return False
        return True

    def trigger_weather_async(self, force: bool = False) -> None:
        if not self.cfg.weather.enabled or self.weather_inflight:
            return
        now = time.time()
        elev = solar_elevation_deg(now, self.cfg.location.latitude, self.cfg.location.longitude)
        if elev < self.cfg.solar.night_elevation_deg and not force:
            return
        if not force and self.weather is not None:
            if (now - self.weather.fetched_unix) < self.cfg.weather.refresh_minutes * 60.0:
                return
        self.weather_inflight = True
        lat, lon = self.cfg.location.latitude, self.cfg.location.longitude
        hwnd = self.hwnd

        def _worker():
            res = fetch_weather(lat, lon)
            self._pending_weather_result = res
            if hwnd:
                user32.PostMessageW(hwnd, WM_APP_WEATHER, 0, 0)

        threading.Thread(target=_worker, name="WeatherWorker", daemon=True).start()

    def trigger_webcam_async(self, on_event: bool = False, force: bool = False) -> None:
        if self.webcam_inflight:
            return
        if not force and not self._webcam_allowed_by_power(on_event=on_event):
            return
        self.webcam_inflight = True
        cfg_cam = self.cfg.webcam
        bri = self.brightness_pct if self.brightness_pct is not None else 50
        stage = self.current_stage
        hwnd = self.hwnd

        def _worker():
            res = sample_webcam_lux(cfg_cam, bri, stage)
            self._pending_webcam_result = res
            if hwnd:
                user32.PostMessageW(hwnd, WM_APP_WEBCAM, 0, 0)

        threading.Thread(target=_worker, name="WebcamWorker", daemon=True).start()

    def handle_ipc(self, cmd: str) -> str:
        with self.ipc_lock:
            self.ipc_pending_cmd = cmd
            self.ipc_done_event.clear()
            if not user32.PostMessageW(self.hwnd, WM_APP_IPC, 0, 0):
                return "ERROR: Daemon window unavailable\n"
            if not self.ipc_done_event.wait(timeout=12.0):
                return "ERROR: Daemon timed out\n"
            return self.ipc_reply

    def _process_ipc_on_main(self) -> str:
        cmd = (self.ipc_pending_cmd or "").strip()
        parts = cmd.split()
        verb = parts[0].upper() if parts else "STATUS"

        if verb == "STATUS":
            return self._format_status()
        if verb == "RELOAD":
            self.cfg = load_config(self.cfg_path, create_if_missing=True)
            self.schedule_solar_timer()
            self.schedule_webcam_timer()
            self.trigger_weather_async(force=True)
            self.evaluate(immediate=True)
            trim_working_set()
            return "OK: Reloaded configuration\n"
        if verb == "SAMPLE_LUX":
            bri = self.brightness_pct if self.brightness_pct is not None else 50
            res = sample_webcam_lux(self.cfg.webcam, bri, self.current_stage)
            self.webcam = res
            self.evaluate(immediate=False)
            trim_working_set()
            return self._format_webcam(res)
        if verb == "SHUTDOWN":
            user32.PostQuitMessage(0)
            return "OK: Shutting down\n"
        if verb == "SET" and len(parts) >= 2:
            arg = parts[1].lower()
            now = time.time()
            elev = solar_elevation_deg(now, self.cfg.location.latitude, self.cfg.location.longitude)
            phase = solar_phase_name(elev, self.cfg.solar.night_elevation_deg, self.cfg.solar.day_elevation_deg)
            if arg == "auto":
                self.override_reason = OverrideReason.NONE
                self.override_stage = None
                self.override_phase = None
                self.evaluate(immediate=True)
                return f"OK: Auto mode active -> {self.current_stage.value}\n"
            if arg == "toggle":
                nxt = self.current_stage.next_cycle()
            elif arg in ("light", "twilight", "dark"):
                nxt = ThemeStage(arg)
            else:
                return f"ERROR: Unknown stage {arg!r}\n"
            self.override_reason = OverrideReason.MANUAL_CLI
            self.override_stage = nxt
            self.override_phase = phase
            self.evaluate(immediate=True)
            return f"OK: Set manual stage -> {self.current_stage.value}\n"
        return f"ERROR: Unknown command {cmd!r}\n"

    def _format_webcam(self, r: WebcamReading) -> str:
        if r.status != "ok":
            return f"status={r.status} camera={r.camera_name!r} detail={r.detail}\n"
        exp_s = f"{r.exposure_secs * 1000:.2f}ms" if r.exposure_secs else "n/a"
        iso_s = f"{r.iso:.0f}" if r.iso else "n/a"
        return (
            f"status=ok camera={r.camera_name!r} tier={r.tier} "
            f"border_y={r.border_mean_y:.1f} stddev={r.border_stddev:.1f} "
            f"exp={exp_s} iso={iso_s} raw_lux={r.lux_raw:.1f} spill={r.lux_spill:.1f} "
            f"net_lux={r.lux_net:.1f} score={r.score:.3f}\n"
        )

    def _format_status(self) -> str:
        self.evaluate(immediate=False)
        bd = self.last_breakdown
        mem = get_process_memory_mb()
        mem_str = f"{mem[0]:.2f} MB WS / {mem[1]:.2f} MB Private" if mem else "n/a"
        loc_label = self.cfg.location.city or "Unconfigured (timezone estimate)"
        lines = [
            f"LumaShift Daemon (PID {os.getpid()}) | RAM: {mem_str} | Uptime: {int(time.time() - self.start_unix)}s",
            f"Location: {loc_label} ({self.cfg.location.latitude:.4f}, {self.cfg.location.longitude:.4f}) [configured={self.cfg.location.configured}]",
            f"Active Stage: {self.current_stage.value.upper()} (System={self.current_stage.flags()[0]}, Apps={self.current_stage.flags()[1]})"
            + (f" | Pending: {self.pending_stage.value.upper()}" if self.pending_stage else ""),
            f"Override: {self.override_reason.value}" + (f" -> {self.override_stage.value}" if self.override_stage else ""),
            f"Power: {'AC' if self.on_ac else 'Battery'} {self.battery_pct}% | EnergySaver={self.energy_saver} | BatteryGuard={bd.battery_guard_active}",
            "Signals:",
            f"  [1] Solar:    elev={bd.solar_elev_deg:+.2f} deg ({bd.solar_phase}) | score={bd.solar_score:.3f}",
        ]
        if self.weather:
            age_m = (time.time() - self.weather.fetched_unix) / 60.0
            lines.append(
                f"  [2] Weather:  cloud={self.weather.cloud_cover_pct:.0f}% shortwave={self.weather.shortwave_w_m2:.0f}W/m2 "
                f"atten={bd.overcast_factor:.2f} (age {age_m:.0f}m) -> sky={bd.sky_score:.3f} (w={bd.sky_weight:.2f})"
            )
        else:
            lines.append(f"  [2] Weather:  unavailable/night -> sky={bd.sky_score:.3f} (w={bd.sky_weight:.2f})")

        if self.webcam:
            if self.webcam.status == "ok":
                age_m = (time.time() - self.webcam.timestamp) / 60.0
                lines.append(
                    f"  [3] Webcam:   {self.webcam.lux_net:.1f} net lux ({self.webcam.tier}, age {age_m:.0f}m) -> "
                    f"score={self.webcam.score:.3f} (w={bd.ambient_weight:.2f})"
                )
            else:
                lines.append(f"  [3] Webcam:   {self.webcam.status} ({self.webcam.detail}) (w=0.00)")
        else:
            lines.append("  [3] Webcam:   not yet sampled / disabled on low battery (w=0.00)")

        bri_s = f"{self.brightness_pct}%" if self.brightness_pct is not None else "n/a"
        bri_sc = f"{bd.brightness_score:.2f}" if bd.brightness_score is not None else "neutral"
        lines.append(f"  [4] Bright:   {bri_s} -> {bri_sc} (w={bd.brightness_weight:.2f})")
        lines.append(f"  [5] Fused:    {bd.fused_score:.3f} -> target={bd.target_stage.value.upper()}")
        return "\n".join(lines) + "\n"


def run_daemon() -> None:
    cfg_path = default_config_path()
    state = DaemonState(cfg_path)

    # Single-instance mutex
    state.h_mutex = kernel32.CreateMutexW(None, True, "Local\\LumaShiftDaemonMutex")
    if not state.h_mutex or kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
        return

    state.reg_event = kernel32.CreateEventW(None, False, False, None)
    state.reg_key = open_personalize_watch_key()
    if state.reg_key and state.reg_event:
        arm_personalize_watch(state.reg_key, state.reg_event)

    state.solar_timer = kernel32.CreateWaitableTimerExW(None, None, 0, TIMER_MODIFY_STATE | SYNCHRONIZE)
    state.webcam_timer = kernel32.CreateWaitableTimerExW(None, None, 0, TIMER_MODIFY_STATE | SYNCHRONIZE)
    state.dwell_timer = kernel32.CreateWaitableTimerExW(None, None, 0, TIMER_MODIFY_STATE | SYNCHRONIZE)
    state.defer_timer = kernel32.CreateWaitableTimerExW(None, None, 0, TIMER_MODIFY_STATE | SYNCHRONIZE)

    def _wnd_proc(hwnd, msg, wp, lp):
        if msg == WM_POWERBROADCAST:
            if wp == PBT_POWERSETTINGCHANGE and lp:
                pbs = ctypes.cast(lp, ctypes.POINTER(POWERBROADCAST_SETTING)).contents
                val = int.from_bytes(bytes(pbs.Data[: min(4, pbs.DataLength)]), "little")
                if pbs.PowerSetting == GUID_ACDC_POWER_SOURCE:
                    state.on_ac = (val == 0)
                    state.schedule_webcam_timer()
                    state.evaluate(immediate=False)
                elif pbs.PowerSetting == GUID_BATTERY_PERCENTAGE_REMAINING:
                    state.battery_pct = min(100, val)
                    state.schedule_webcam_timer()
                    state.evaluate(immediate=False)
                elif pbs.PowerSetting == GUID_POWER_SAVING_STATUS:
                    state.energy_saver = bool(val)
                    state.schedule_webcam_timer()
                    state.evaluate(immediate=True)
                elif pbs.PowerSetting == GUID_CONSOLE_DISPLAY_STATE:
                    was_off = not state.display_on
                    state.display_on = (val != 0)
                    if state.display_on and was_off:
                        state.schedule_solar_timer()
                        state.schedule_webcam_timer()
                        state.trigger_weather_async()
                        state.trigger_webcam_async(on_event=True)
                        state.evaluate(immediate=True)
                    elif not state.display_on:
                        kernel32.CancelWaitableTimer(state.webcam_timer)
            elif wp == PBT_APMSUSPEND:
                kernel32.CancelWaitableTimer(state.webcam_timer)
            elif wp == PBT_APMRESUMEAUTOMATIC:
                pwr = get_power_status()
                state.on_ac, state.battery_pct, state.energy_saver = pwr.on_ac, pwr.battery_pct, pwr.energy_saver
                state.schedule_solar_timer()
                state.schedule_webcam_timer()
                state.trigger_weather_async()
                state.trigger_webcam_async(on_event=True)
                state.evaluate(immediate=True)
            return 1

        if msg == WM_WTSSESSION_CHANGE:
            if wp == WTS_SESSION_LOCK:
                state.locked = True
                kernel32.CancelWaitableTimer(state.webcam_timer)
                # Apply any pending deferred theme invisibly while locked!
                if state.pending_stage is not None:
                    state._apply_now(state.pending_stage)
            elif wp == WTS_SESSION_UNLOCK:
                state.locked = False
                state.schedule_solar_timer()
                state.schedule_webcam_timer()
                state.trigger_weather_async()
                state.trigger_webcam_async(on_event=True)
                state.evaluate(immediate=True)
            return 0

        if msg == WM_HOTKEY and wp == 1:
            nxt = state.current_stage.next_cycle()
            now = time.time()
            elev = solar_elevation_deg(now, state.cfg.location.latitude, state.cfg.location.longitude)
            phase = solar_phase_name(elev, state.cfg.solar.night_elevation_deg, state.cfg.solar.day_elevation_deg)
            if state.override_reason is OverrideReason.MANUAL_HOTKEY and state.current_stage is ThemeStage.DARK:
                # Cycle Dark -> Auto -> Light
                state.override_reason = OverrideReason.NONE
                state.override_stage = None
                state.override_phase = None
            else:
                state.override_reason = OverrideReason.MANUAL_HOTKEY
                state.override_stage = nxt
                state.override_phase = phase
            state.evaluate(immediate=True)
            return 0

        if msg == WM_APP_BRIGHTNESS:
            new_bri = int(wp)
            old_bri = state.brightness_pct
            state.brightness_pct = new_bri
            crossed = (
                old_bri is None
                or (new_bri <= state.cfg.brightness.dim_threshold < old_bri)
                or (new_bri >= state.cfg.brightness.bright_threshold > old_bri)
            )
            if crossed and state.cfg.brightness.confirm_with_webcam:
                state.trigger_webcam_async(on_event=True)
            state.evaluate(immediate=False)
            return 0

        if msg == WM_APP_WEATHER:
            state.weather_inflight = False
            res = getattr(state, "_pending_weather_result", None)
            if res is not None:
                state.weather = res
                state.evaluate(immediate=False)
            trim_working_set()
            return 0

        if msg == WM_APP_WEBCAM:
            state.webcam_inflight = False
            res = getattr(state, "_pending_webcam_result", None)
            if res is not None:
                state.webcam = res
                state.evaluate(immediate=False)
            state.schedule_webcam_timer()
            trim_working_set()
            return 0

        if msg == WM_APP_IPC:
            state.ipc_reply = state._process_ipc_on_main()
            state.ipc_done_event.set()
            return 0

        if msg == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0

        return user32.DefWindowProcW(hwnd, msg, wp, lp)

    wndproc_ref = WNDPROC(_wnd_proc)
    hinst = kernel32.GetModuleHandleW(None)
    cls_name = "LumaShiftMessageWindow"
    wc = WNDCLASSEXW()
    wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
    wc.lpfnWndProc = wndproc_ref
    wc.hInstance = hinst
    wc.lpszClassName = cls_name
    user32.RegisterClassExW(ctypes.byref(wc))

    state.hwnd = user32.CreateWindowExW(0, cls_name, "LumaShift", 0, 0, 0, 0, 0, HWND_MESSAGE, None, hinst, None)
    if not state.hwnd:
        return

    wtsapi32.WTSRegisterSessionNotification(state.hwnd, NOTIFY_FOR_THIS_SESSION)
    for g in (
        GUID_ACDC_POWER_SOURCE,
        GUID_BATTERY_PERCENTAGE_REMAINING,
        GUID_POWER_SAVING_STATUS,
        GUID_CONSOLE_DISPLAY_STATE,
    ):
        hn = user32.RegisterPowerSettingNotification(state.hwnd, ctypes.byref(g), 0)
        if hn:
            state.power_handles.append(hn)

    if state.cfg.hotkey.enabled:
        user32.RegisterHotKey(state.hwnd, 1, _parse_hotkey_mods(state.cfg.hotkey.modifiers), state.cfg.hotkey.vk)

    state.brightness_watcher = BrightnessWatcher(state.hwnd, WM_APP_BRIGHTNESS)
    state.brightness_watcher.start()

    state.pipe_server = PipeServer(state.handle_ipc)
    state.pipe_server.start()

    # Initial bootstrap
    state.schedule_solar_timer()
    state.schedule_webcam_timer()
    state.trigger_weather_async(force=True)
    state.trigger_webcam_async(on_event=True)
    state.evaluate(immediate=True)
    trim_working_set()

    handles = (HANDLE * 5)(
        state.reg_event,
        state.solar_timer,
        state.webcam_timer,
        state.dwell_timer,
        state.defer_timer,
    )
    msg = MSG()
    running = True

    try:
        while running:
            while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
                if msg.message == 0x0012:  # WM_QUIT
                    running = False
                    break
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))

            if not running:
                break

            wait_rc = user32.MsgWaitForMultipleObjectsEx(5, handles, 0xFFFFFFFF, QS_ALLINPUT, MWMO_INPUTAVAILABLE)
            if wait_rc == WAIT_FAILED:
                break
            if wait_rc == WAIT_OBJECT_0:
                if state.reg_key and state.reg_event:
                    arm_personalize_watch(state.reg_key, state.reg_event)
                cur_flags = read_current_theme()
                if not (time.monotonic() < state.self_write_until_mono and cur_flags == state.last_written_flags):
                    new_stage = stage_from_flags(*cur_flags)
                    state.current_stage = new_stage
                    now = time.time()
                    elev = solar_elevation_deg(now, state.cfg.location.latitude, state.cfg.location.longitude)
                    phase = solar_phase_name(elev, state.cfg.solar.night_elevation_deg, state.cfg.solar.day_elevation_deg)
                    state.override_reason = OverrideReason.EXTERNAL_SETTINGS
                    state.override_stage = new_stage
                    state.override_phase = phase
            elif wait_rc == WAIT_OBJECT_0 + 1:
                state.schedule_solar_timer()
                state.trigger_weather_async()
                state.trigger_webcam_async(on_event=True)
                state.evaluate(immediate=False)
            elif wait_rc == WAIT_OBJECT_0 + 2:
                state.trigger_webcam_async(on_event=False)
                state.schedule_webcam_timer()
            elif wait_rc in (WAIT_OBJECT_0 + 3, WAIT_OBJECT_0 + 4):
                state.evaluate(immediate=False)
    finally:
        if state.pipe_server:
            state.pipe_server.stop()
        if state.brightness_watcher:
            state.brightness_watcher.stop()
        if state.cfg.hotkey.enabled and state.hwnd:
            user32.UnregisterHotKey(state.hwnd, 1)
        for hn in state.power_handles:
            user32.UnregisterPowerSettingNotification(hn)
        if state.hwnd:
            wtsapi32.WTSUnRegisterSessionNotification(state.hwnd)
            user32.DestroyWindow(state.hwnd)
        if state.reg_key:
            advapi32.RegCloseKey(state.reg_key)
        for h in (state.reg_event, state.solar_timer, state.webcam_timer, state.dwell_timer, state.defer_timer, state.h_mutex):
            if h:
                kernel32.CloseHandle(h)


if __name__ == "__main__":
    run_daemon()
