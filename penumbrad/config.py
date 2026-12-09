"""Configuration loader and TOML writer for penumbrad."""

from dataclasses import dataclass, field
from datetime import datetime
import os
from pathlib import Path
import tomllib


def default_install_dir() -> Path:
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / "penumbrad"
    return Path.home() / "AppData" / "Local" / "penumbrad"


def default_config_path() -> Path:
    return default_install_dir() / "config.toml"


def _infer_timezone_lon() -> float:
    try:
        offset = datetime.now().astimezone().utcoffset()
        if offset is not None:
            hours = offset.total_seconds() / 3600.0
            return round(max(-180.0, min(180.0, hours * 15.0)), 4)
    except Exception:
        pass
    return 120.0


@dataclass
class LocationConfig:
    city: str = ""
    latitude: float = 31.2304
    longitude: float = field(default_factory=_infer_timezone_lon)
    configured: bool = False


@dataclass
class SolarConfig:
    day_elevation_deg: float = 12.0
    night_elevation_deg: float = -4.0


@dataclass
class WeatherConfig:
    enabled: bool = True
    refresh_minutes: int = 45
    max_overcast_attenuation: float = 0.38


@dataclass
class WebcamConfig:
    enabled: bool = True
    ac_interval_minutes: int = 12
    battery_interval_minutes: int = 30
    min_battery_percent: int = 50
    calibration_k: float = 18.0
    screen_spill_lux: float = 6.0
    lux_dark: float = 15.0
    lux_bright: float = 250.0


@dataclass
class BrightnessConfig:
    enabled: bool = True
    dim_threshold: int = 25
    bright_threshold: int = 75
    confirm_with_webcam: bool = True


@dataclass
class BatteryConfig:
    oled_dark_guard: bool = True
    force_dark_below_percent: int = 30
    force_dark_on_energy_saver: bool = True


@dataclass
class TransitionsConfig:
    light_to_twilight: float = 0.62
    twilight_to_light: float = 0.72
    twilight_to_dark: float = 0.34
    dark_to_twilight: float = 0.44
    dwell_seconds: int = 60
    idle_defer_seconds: int = 15
    max_defer_seconds: int = 900
    defer_fullscreen: bool = True


@dataclass
class HotkeyConfig:
    enabled: bool = True
    vk: int = 0x44  # 'D'
    modifiers: str = "win+alt"


@dataclass
class Config:
    location: LocationConfig = field(default_factory=LocationConfig)
    solar: SolarConfig = field(default_factory=SolarConfig)
    weather: WeatherConfig = field(default_factory=WeatherConfig)
    webcam: WebcamConfig = field(default_factory=WebcamConfig)
    brightness: BrightnessConfig = field(default_factory=BrightnessConfig)
    battery: BatteryConfig = field(default_factory=BatteryConfig)
    transitions: TransitionsConfig = field(default_factory=TransitionsConfig)
    hotkey: HotkeyConfig = field(default_factory=HotkeyConfig)


def _merge(obj, section: dict) -> None:
    if not isinstance(section, dict):
        return
    for key, val in section.items():
        if hasattr(obj, key):
            cur = getattr(obj, key)
            try:
                if isinstance(cur, bool):
                    setattr(obj, key, bool(val))
                elif isinstance(cur, int):
                    setattr(obj, key, int(val))
                elif isinstance(cur, float):
                    setattr(obj, key, float(val))
                elif isinstance(cur, str):
                    setattr(obj, key, str(val))
            except (TypeError, ValueError):
                pass


def load_config(path: Path | None = None, create_if_missing: bool = True) -> Config:
    target = path or default_config_path()
    cfg = Config()
    if not target.exists():
        if create_if_missing:
            save_config(cfg, target)
        return cfg
    data = tomllib.loads(target.read_text(encoding="utf-8-sig"))
    _merge(cfg.location, data.get("location", {}))
    _merge(cfg.solar, data.get("solar", {}))
    _merge(cfg.weather, data.get("weather", {}))
    _merge(cfg.webcam, data.get("webcam", {}))
    _merge(cfg.brightness, data.get("brightness", {}))
    _merge(cfg.battery, data.get("battery", {}))
    _merge(cfg.transitions, data.get("transitions", {}))
    _merge(cfg.hotkey, data.get("hotkey", {}))
    return cfg


def _q(s: str) -> str:
    escaped = s.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def serialize_config(cfg: Config) -> str:
    b = lambda v: "true" if v else "false"
    return "\n".join([
        "# penumbrad configuration (pure stdlib TOML)",
        "# Edit and run `penumbrad reload` (or use `penumbrad set-location` / `penumbrad calibrate`).",
        "",
        "[location]",
        f"city = {_q(cfg.location.city)}",
        f"latitude = {cfg.location.latitude:.4f}",
        f"longitude = {cfg.location.longitude:.4f}",
        f"configured = {b(cfg.location.configured)}",
        "",
        "[solar]",
        "# Solar elevation thresholds (degrees above/below horizon)",
        f"day_elevation_deg = {cfg.solar.day_elevation_deg:.2f}",
        f"night_elevation_deg = {cfg.solar.night_elevation_deg:.2f}",
        "",
        "[weather]",
        "# Open-Meteo daytime irradiance/cloud-cover modulation (0 requests at night)",
        f"enabled = {b(cfg.weather.enabled)}",
        f"refresh_minutes = {cfg.weather.refresh_minutes}",
        f"max_overcast_attenuation = {cfg.weather.max_overcast_attenuation:.2f}",
        "",
        "[webcam]",
        "# APEX photometry with screen-spill suppression & ThinkShutter guard",
        "# Automatically disabled when battery < min_battery_percent or Energy Saver is active",
        f"enabled = {b(cfg.webcam.enabled)}",
        f"ac_interval_minutes = {cfg.webcam.ac_interval_minutes}",
        f"battery_interval_minutes = {cfg.webcam.battery_interval_minutes}",
        f"min_battery_percent = {cfg.webcam.min_battery_percent}",
        f"calibration_k = {cfg.webcam.calibration_k:.3f}",
        f"screen_spill_lux = {cfg.webcam.screen_spill_lux:.2f}",
        f"lux_dark = {cfg.webcam.lux_dark:.2f}",
        f"lux_bright = {cfg.webcam.lux_bright:.2f}",
        "",
        "[brightness]",
        "# Manual display brightness keys as an ambient-light proxy",
        f"enabled = {b(cfg.brightness.enabled)}",
        f"dim_threshold = {cfg.brightness.dim_threshold}",
        f"bright_threshold = {cfg.brightness.bright_threshold}",
        f"confirm_with_webcam = {b(cfg.brightness.confirm_with_webcam)}",
        "",
        "[battery]",
        "# OLED battery & Energy Saver protection",
        f"oled_dark_guard = {b(cfg.battery.oled_dark_guard)}",
        f"force_dark_below_percent = {cfg.battery.force_dark_below_percent}",
        f"force_dark_on_energy_saver = {b(cfg.battery.force_dark_on_energy_saver)}",
        "",
        "[transitions]",
        "# 3-stage Schmitt-trigger deadbands (Light <-> Twilight <-> Dark) + natural-break deferral",
        f"light_to_twilight = {cfg.transitions.light_to_twilight:.2f}",
        f"twilight_to_light = {cfg.transitions.twilight_to_light:.2f}",
        f"twilight_to_dark = {cfg.transitions.twilight_to_dark:.2f}",
        f"dark_to_twilight = {cfg.transitions.dark_to_twilight:.2f}",
        f"dwell_seconds = {cfg.transitions.dwell_seconds}",
        f"idle_defer_seconds = {cfg.transitions.idle_defer_seconds}",
        f"max_defer_seconds = {cfg.transitions.max_defer_seconds}",
        f"defer_fullscreen = {b(cfg.transitions.defer_fullscreen)}",
        "",
        "[hotkey]",
        "# Global hotkey: Win+Alt+D cycles Light -> Twilight -> Dark -> Auto",
        f"enabled = {b(cfg.hotkey.enabled)}",
        f"vk = {cfg.hotkey.vk}",
        f"modifiers = {_q(cfg.hotkey.modifiers)}",
        "",
    ])


def save_config(cfg: Config, path: Path | None = None) -> Path:
    target = path or default_config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(serialize_config(cfg), encoding="utf-8")
    return target
