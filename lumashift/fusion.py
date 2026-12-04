"""5-signal fusion engine, OLED battery guard, and 3-stage Schmitt-trigger hysteresis."""

from dataclasses import dataclass
from enum import Enum

from .config import Config
from .solar import solar_elevation_deg, solar_phase_name, solar_score
from .theme import ThemeStage
from .weather import WeatherReading, overcast_factor
from .webcam import WebcamReading


class OverrideReason(str, Enum):
    NONE = "none"
    MANUAL_CLI = "manual_cli"
    MANUAL_HOTKEY = "manual_hotkey"
    EXTERNAL_SETTINGS = "external_settings"


@dataclass
class SignalSnapshot:
    now_unix: float
    brightness_pct: int | None
    on_ac: bool
    battery_pct: int
    energy_saver: bool
    weather: WeatherReading | None = None
    webcam: WebcamReading | None = None


@dataclass
class FusionBreakdown:
    target_stage: ThemeStage
    fused_score: float
    solar_elev_deg: float
    solar_phase: str
    solar_score: float
    overcast_factor: float
    sky_score: float
    sky_weight: float
    ambient_score: float | None
    ambient_weight: float
    brightness_score: float | None
    brightness_weight: float
    battery_guard_active: bool
    override_reason: OverrideReason
    override_stage: ThemeStage | None


def _brightness_signal(bri: int | None, dim_th: int, bright_th: int) -> tuple[float | None, float]:
    """Map display brightness to (score, weight); neutral mid-range returns (None, 0.0)."""
    if bri is None:
        return None, 0.0
    if bri <= dim_th:
        return 0.0, 0.35
    if bri < dim_th + 5:
        t = (bri - dim_th) / 5.0
        return 0.25 * t, 0.35 * (1.0 - t)
    if bri >= bright_th:
        return 1.0, 0.30
    if bri > bright_th - 5:
        t = (bri - (bright_th - 5)) / 5.0
        return 0.75 + 0.25 * t, 0.30 * t
    return None, 0.0


def _webcam_weight(reading: WebcamReading | None, cfg: Config, now_unix: float) -> float:
    if not cfg.webcam.enabled or reading is None or reading.status != "ok":
        return 0.0
    age = max(0.0, now_unix - reading.timestamp)
    fresh_max = max(300.0, cfg.webcam.ac_interval_minutes * 60.0 * 1.5)
    stale_max = fresh_max * 2.0
    if age <= fresh_max:
        return 0.45
    if age >= stale_max:
        return 0.0
    return 0.45 * (1.0 - (age - fresh_max) / (stale_max - fresh_max))


def _apply_hysteresis(current: ThemeStage, score: float, cfg: Config) -> ThemeStage:
    t = cfg.transitions
    if current is ThemeStage.LIGHT:
        if score < t.twilight_to_dark:
            return ThemeStage.DARK
        if score < t.light_to_twilight:
            return ThemeStage.TWILIGHT
        return ThemeStage.LIGHT
    if current is ThemeStage.TWILIGHT:
        if score < t.twilight_to_dark:
            return ThemeStage.DARK
        if score > t.twilight_to_light:
            return ThemeStage.LIGHT
        return ThemeStage.TWILIGHT
    # current is DARK
    if score > t.twilight_to_light:
        return ThemeStage.LIGHT
    if score > t.dark_to_twilight:
        return ThemeStage.TWILIGHT
    return ThemeStage.DARK


def evaluate_fusion(
    snap: SignalSnapshot,
    cfg: Config,
    current_stage: ThemeStage,
    override_reason: OverrideReason = OverrideReason.NONE,
    override_stage: ThemeStage | None = None,
) -> FusionBreakdown:
    elev = solar_elevation_deg(snap.now_unix, cfg.location.latitude, cfg.location.longitude)
    phase = solar_phase_name(elev, cfg.solar.night_elevation_deg, cfg.solar.day_elevation_deg)
    s_score = solar_score(elev, cfg.solar.night_elevation_deg, cfg.solar.day_elevation_deg)

    ov_factor = 1.0
    if cfg.weather.enabled and snap.weather is not None:
        max_age = max(900.0, cfg.weather.refresh_minutes * 60.0 * 2.5)
        if (snap.now_unix - snap.weather.fetched_unix) <= max_age:
            ov_factor = overcast_factor(
                elev,
                snap.weather.cloud_cover_pct,
                snap.weather.shortwave_w_m2,
                cfg.weather.max_overcast_attenuation,
            )

    sky_score = s_score * ov_factor
    sky_weight = 0.40

    amb_weight = _webcam_weight(snap.webcam, cfg, snap.now_unix)
    amb_score = snap.webcam.score if (snap.webcam and amb_weight > 0.0) else None

    if cfg.brightness.enabled:
        bri_score, bri_weight = _brightness_signal(
            snap.brightness_pct,
            cfg.brightness.dim_threshold,
            cfg.brightness.bright_threshold,
        )
    else:
        bri_score, bri_weight = None, 0.0

    total_w = sky_weight + amb_weight + bri_weight
    weighted_sum = sky_weight * sky_score
    if amb_score is not None and amb_weight > 0.0:
        weighted_sum += amb_weight * amb_score
    if bri_score is not None and bri_weight > 0.0:
        weighted_sum += bri_weight * bri_score

    fused = weighted_sum / total_w if total_w > 0.0 else sky_score

    bat_guard = False
    if cfg.battery.oled_dark_guard and not snap.on_ac:
        if (cfg.battery.force_dark_on_energy_saver and snap.energy_saver) or (
            snap.battery_pct <= cfg.battery.force_dark_below_percent
        ):
            bat_guard = True

    if override_reason is not OverrideReason.NONE and override_stage is not None:
        target = override_stage
    elif bat_guard:
        target = ThemeStage.DARK
    else:
        target = _apply_hysteresis(current_stage, fused, cfg)

    return FusionBreakdown(
        target_stage=target,
        fused_score=fused,
        solar_elev_deg=elev,
        solar_phase=phase,
        solar_score=s_score,
        overcast_factor=ov_factor,
        sky_score=sky_score,
        sky_weight=sky_weight,
        ambient_score=amb_score,
        ambient_weight=amb_weight,
        brightness_score=bri_score,
        brightness_weight=bri_weight,
        battery_guard_active=bat_guard,
        override_reason=override_reason,
        override_stage=override_stage,
    )
