"""Offline NOAA astronomical solar elevation and next-boundary solver."""

import math

DEFAULT_TARGETS_DEG = (-4.0, 0.0, 4.0, 8.0, 12.0)


def solar_elevation_deg(utc_unix: float, lat_deg: float, lon_deg: float) -> float:
    """Compute apparent solar elevation in degrees using NOAA solar equations."""
    jd = (utc_unix / 86400.0) + 2440587.5
    t = (jd - 2451545.0) / 36525.0

    l0 = (280.46646 + t * (36000.76983 + t * 0.0003032)) % 360.0
    m = 357.52911 + t * (35999.05029 - 0.0001537 * t)
    e = 0.016708634 - t * (0.000042037 + 0.0000001267 * t)

    m_rad = math.radians(m)
    c = (
        math.sin(m_rad) * (1.914602 - t * (0.004817 + 0.000014 * t))
        + math.sin(2.0 * m_rad) * (0.019993 - 0.000101 * t)
        + math.sin(3.0 * m_rad) * 0.000289
    )

    true_long = l0 + c
    omega = 125.04 - 1934.136 * t
    app_long = true_long - 0.00569 - 0.00478 * math.sin(math.radians(omega))

    mean_obliq = 23.0 + (26.0 + (21.448 - t * (46.815 + t * (0.00059 - t * 0.001813))) / 60.0) / 60.0
    obliq_corr = mean_obliq + 0.00256 * math.cos(math.radians(omega))

    decl_rad = math.asin(math.sin(math.radians(obliq_corr)) * math.sin(math.radians(app_long)))

    y = math.tan(math.radians(obliq_corr / 2.0)) ** 2
    l0_rad = math.radians(l0)
    eq_of_time = 4.0 * math.degrees(
        y * math.sin(2.0 * l0_rad)
        - 2.0 * e * math.sin(m_rad)
        + 4.0 * e * y * math.sin(m_rad) * math.cos(2.0 * l0_rad)
        - 0.5 * y * y * math.sin(4.0 * l0_rad)
        - 1.25 * e * e * math.sin(2.0 * m_rad)
    )

    utc_minutes = ((utc_unix % 86400.0) / 60.0)
    true_solar_min = (utc_minutes + eq_of_time + 4.0 * lon_deg) % 1440.0
    hour_angle = (true_solar_min / 4.0) - 180.0
    if hour_angle < -180.0:
        hour_angle += 360.0

    lat_rad = math.radians(lat_deg)
    ha_rad = math.radians(hour_angle)
    cos_zenith = max(
        -1.0,
        min(1.0, math.sin(lat_rad) * math.sin(decl_rad) + math.cos(lat_rad) * math.cos(decl_rad) * math.cos(ha_rad)),
    )
    zenith_deg = math.degrees(math.acos(cos_zenith))
    elev = 90.0 - zenith_deg

    # Approximate atmospheric refraction correction
    if elev > 85.0:
        refrac = 0.0
    elif elev > 5.0:
        te = math.tan(math.radians(elev))
        refrac = 58.1 / te - 0.07 / (te ** 3) + 0.000086 / (te ** 5)
    elif elev > -0.575:
        refrac = 1735.0 + elev * (-518.2 + elev * (103.4 + elev * (-12.79 + elev * 0.711)))
    else:
        refrac = -20.774 / math.tan(math.radians(elev))
    return elev + refrac / 3600.0


def solar_score(elev_deg: float, night_deg: float, day_deg: float) -> float:
    """Map solar elevation to [0.0, 1.0]."""
    if day_deg <= night_deg:
        return 1.0 if elev_deg >= day_deg else 0.0
    raw = (elev_deg - night_deg) / (day_deg - night_deg)
    return max(0.0, min(1.0, raw))


def solar_phase_name(elev_deg: float, night_deg: float, day_deg: float) -> str:
    if elev_deg >= day_deg:
        return "Day"
    if elev_deg >= 0.0:
        return "Civil/Golden Twilight"
    if elev_deg >= night_deg:
        return "Dusk/Dawn Twilight"
    return "Night"


def next_solar_transition_secs(
    now_unix: float,
    lat_deg: float,
    lon_deg: float,
    target_elevs: tuple[float, ...] = DEFAULT_TARGETS_DEG,
) -> float:
    """Return seconds until next solar elevation boundary crossing (min 60s, max 12h)."""
    step = 300.0  # 5 minutes
    prev_t = now_unix
    prev_e = solar_elevation_deg(prev_t, lat_deg, lon_deg)

    for i in range(1, 289):  # up to 24h
        cur_t = now_unix + i * step
        cur_e = solar_elevation_deg(cur_t, lat_deg, lon_deg)
        for target in target_elevs:
            crossed_up = prev_e < target <= cur_e
            crossed_down = prev_e > target >= cur_e
            if crossed_up or crossed_down:
                lo, hi = prev_t, cur_t
                lo_e = prev_e
                for _ in range(5):  # ~10s resolution
                    mid = 0.5 * (lo + hi)
                    mid_e = solar_elevation_deg(mid, lat_deg, lon_deg)
                    if (lo_e < target <= mid_e) or (lo_e > target >= mid_e):
                        hi = mid
                    else:
                        lo = mid
                        lo_e = mid_e
                delta = max(30.0, hi - now_unix)
                return min(43200.0, delta)
        prev_t, prev_e = cur_t, cur_e

    return 43200.0
