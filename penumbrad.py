"""penumbrad CLI: status, manual overrides, webcam photometry test/calibration, and install."""

import math
from pathlib import Path
import sys
import time

ROOT_DIR = Path(__file__).resolve().parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from penumbrad.brightness import read_current_brightness
from penumbrad.config import default_config_path, load_config, save_config
from penumbrad.fusion import SignalSnapshot, evaluate_fusion
from penumbrad.ipc import send_command
from penumbrad.power import get_power_status
from penumbrad.scheduler import install_penumbrad, start_daemon, stop_daemon, uninstall_penumbrad
from penumbrad.theme import ThemeStage, apply_theme, read_current_theme, stage_from_flags
from penumbrad.weather import fetch_weather, geocode_city
from penumbrad.webcam import sample_webcam_lux


def _cmd_status() -> int:
    reply = send_command("STATUS")
    if reply is not None:
        print(reply, end="")
        return 0

    cfg = load_config(create_if_missing=False)
    pwr = get_power_status()
    bri = read_current_brightness()
    stage = stage_from_flags(*read_current_theme())
    w = fetch_weather(cfg.location.latitude, cfg.location.longitude) if cfg.weather.enabled else None
    bd = evaluate_fusion(
        SignalSnapshot(
            now_unix=time.time(),
            brightness_pct=bri,
            on_ac=pwr.on_ac,
            battery_pct=pwr.battery_pct,
            energy_saver=pwr.energy_saver,
            weather=w,
            webcam=None,
        ),
        cfg,
        stage,
    )
    print("penumbrad daemon: NOT RUNNING (showing one-shot diagnostics)")
    print(f"Location: {cfg.location.city or 'Unconfigured'} ({cfg.location.latitude:.4f}, {cfg.location.longitude:.4f})")
    print(f"Active Stage: {stage.value.upper()} | Fused Target: {bd.target_stage.value.upper()} ({bd.fused_score:.3f})")
    print(f"Solar: {bd.solar_elev_deg:+.2f} deg ({bd.solar_phase}) | Brightness: {bri}% | Power: {'AC' if pwr.on_ac else 'Battery'} {pwr.battery_pct}%")
    return 0


def _cmd_set(arg: str) -> int:
    reply = send_command(f"SET {arg}")
    if reply is not None:
        print(reply, end="")
        return 0
    cur = stage_from_flags(*read_current_theme())
    if arg == "toggle":
        target = cur.next_cycle()
    elif arg == "auto":
        cfg = load_config(create_if_missing=False)
        pwr = get_power_status()
        bd = evaluate_fusion(
            SignalSnapshot(time.time(), read_current_brightness(), pwr.on_ac, pwr.battery_pct, pwr.energy_saver),
            cfg,
            cur,
        )
        target = bd.target_stage
    else:
        target = ThemeStage(arg)
    apply_theme(target)
    print(f"OK (offline): Applied {target.value}")
    return 0


def _cmd_sample_lux() -> int:
    cfg = load_config(create_if_missing=False)
    bri = read_current_brightness()
    stage = stage_from_flags(*read_current_theme())
    res = sample_webcam_lux(cfg.webcam, bri if bri is not None else 50, stage)
    if res.status != "ok":
        print(f"status={res.status} camera={res.camera_name!r} detail={res.detail}")
        return 1 if res.status == "error" else 0
    exp_s = f"{res.exposure_secs * 1000:.2f}ms" if res.exposure_secs else "n/a"
    iso_s = f"{res.iso:.0f}" if res.iso else "n/a"
    print(
        f"Camera: {res.camera_name} | Tier: {res.tier}\n"
        f"Border Y: {res.border_mean_y:.1f} (stddev {res.border_stddev:.1f})\n"
        f"Exposure: {exp_s} | ISO: {iso_s}\n"
        f"Raw Lux: {res.lux_raw:.1f} | Screen Spill: {res.lux_spill:.1f} | Net Lux: {res.lux_net:.1f} | Score: {res.score:.3f}"
    )
    return 0


def _cmd_calibrate(args: list[str]) -> int:
    target_lux = 150.0
    if "--lux" in args:
        idx = args.index("--lux")
        if idx + 1 >= len(args):
            print("Usage: penumbrad calibrate [--lux <N>]")
            return 2
        target_lux = max(5.0, float(args[idx + 1]))

    cfg = load_config(create_if_missing=True)
    bri = read_current_brightness()
    stage = stage_from_flags(*read_current_theme())
    res = sample_webcam_lux(cfg.webcam, bri if bri is not None else 50, stage)
    if res.status != "ok":
        print(f"Calibration aborted: {res.status} ({res.detail})")
        return 1

    desired_raw = target_lux + res.lux_spill
    if res.lux_raw <= 0.01:
        print("Calibration aborted: measured raw lux too low.")
        return 1
    new_k = max(0.5, min(500.0, cfg.webcam.calibration_k * (desired_raw / res.lux_raw)))
    cfg.webcam.calibration_k = round(new_k, 3)
    save_config(cfg)
    send_command("RELOAD")
    print(f"Calibrated calibration_k = {cfg.webcam.calibration_k:.3f} (target {target_lux:.0f} lux; tier={res.tier})")
    return 0


def _cmd_set_location(args: list[str]) -> int:
    cfg = load_config(create_if_missing=True)
    if "--city" in args:
        idx = args.index("--city")
        if idx + 1 >= len(args):
            print('Usage: penumbrad set-location --city "City Name"')
            return 2
        city_query = args[idx + 1]
        hit = geocode_city(city_query)
        if not hit:
            print(f"Could not geocode city {city_query!r}.")
            return 1
        label, lat, lon = hit
        cfg.location.city = label
        cfg.location.latitude = round(lat, 4)
        cfg.location.longitude = round(lon, 4)
        cfg.location.configured = True
    elif "--lat" in args and "--lon" in args:
        lat = float(args[args.index("--lat") + 1])
        lon = float(args[args.index("--lon") + 1])
        cfg.location.city = f"{lat:.2f}, {lon:.2f}"
        cfg.location.latitude = round(lat, 4)
        cfg.location.longitude = round(lon, 4)
        cfg.location.configured = True
    else:
        print('Usage: penumbrad set-location --city "Hong Kong" OR --lat 22.28 --lon 114.17')
        return 2

    save_config(cfg)
    send_command("RELOAD")
    print(f"Saved location: {cfg.location.city} ({cfg.location.latitude:.4f}, {cfg.location.longitude:.4f})")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help", "help"):
        print(
            "penumbrad CLI\n"
            "  status                 Show live signal breakdown & daemon RAM\n"
            "  toggle | light | twilight | dark | auto\n"
            "  sample-lux             Run one-shot webcam APEX lux diagnostic\n"
            "  calibrate [--lux 150]  Calibrate webcam lux constant to current room\n"
            '  set-location --city "..." | --lat <F> --lon <F>\n'
            "  install                Install to %LOCALAPPDATA%\\penumbrad + autostart\n"
            "  uninstall [--purge]    Remove autostart & installed files (--purge deletes config)\n"
            "  start | stop | reload  Control background daemon"
        )
        return 0

    cmd = args[0].lower()
    if cmd == "status":
        return _cmd_status()
    if cmd in ("toggle", "light", "twilight", "dark", "auto"):
        return _cmd_set(cmd)
    if cmd == "sample-lux":
        return _cmd_sample_lux()
    if cmd == "calibrate":
        return _cmd_calibrate(args[1:])
    if cmd == "set-location":
        return _cmd_set_location(args[1:])
    if cmd == "install":
        info = install_penumbrad(ROOT_DIR)
        print(
            f"Installed penumbrad -> {info['install_dir']}\n"
            f"Config: {info['config_path']}\n"
            f"Autostart: {info['autostart']} (Daemon PID {info['daemon_pid']})"
        )
        return 0
    if cmd == "uninstall":
        uninstall_penumbrad(purge=("--purge" in args[1:]))
        print("Uninstalled penumbrad.")
        return 0
    if cmd == "start":
        pid = start_daemon()
        print(f"Started penumbrad daemon (PID {pid}).")
        return 0
    if cmd == "stop":
        stopped = stop_daemon()
        print("Stopped penumbrad daemon." if stopped else "penumbrad daemon was not running.")
        return 0
    if cmd == "reload":
        print(send_command("RELOAD") or "penumbrad daemon is not running.", end="")
        return 0

    print(f"Unknown command: {cmd!r}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
