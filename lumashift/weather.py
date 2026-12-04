"""Native WinHTTP Open-Meteo weather/irradiance client and geocoding."""

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import json
import math
import time
from urllib.parse import quote

from .win32_types import winhttp

WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY = 4
WINHTTP_ACCESS_TYPE_DEFAULT_PROXY = 0
WINHTTP_FLAG_SECURE = 0x00800000
WINHTTP_QUERY_STATUS_CODE = 19
WINHTTP_QUERY_FLAG_NUMBER = 0x20000000


@dataclass
class WeatherReading:
    cloud_cover_pct: float
    shortwave_w_m2: float
    is_day: bool
    fetched_unix: float


def winhttp_get(host: str, path: str, timeout_ms: int = 3000) -> bytes:
    """Perform an HTTPS GET using native Windows winhttp.dll (zero external deps)."""
    h_session = None
    h_connect = None
    h_request = None
    try:
        h_session = winhttp.WinHttpOpen(
            "LumaShift/1.0",
            WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY,
            None,
            None,
            0,
        )
        if not h_session:
            h_session = winhttp.WinHttpOpen(
                "LumaShift/1.0",
                WINHTTP_ACCESS_TYPE_DEFAULT_PROXY,
                None,
                None,
                0,
            )
        if not h_session:
            raise OSError("WinHttpOpen failed")

        winhttp.WinHttpSetTimeouts(h_session, timeout_ms, timeout_ms, timeout_ms, timeout_ms)

        h_connect = winhttp.WinHttpConnect(h_session, host, 443, 0)
        if not h_connect:
            raise OSError("WinHttpConnect failed")

        h_request = winhttp.WinHttpOpenRequest(
            h_connect,
            "GET",
            path,
            None,
            None,
            None,
            WINHTTP_FLAG_SECURE,
        )
        if not h_request:
            raise OSError("WinHttpOpenRequest failed")

        if not winhttp.WinHttpSendRequest(h_request, None, 0, None, 0, 0, 0):
            raise OSError("WinHttpSendRequest failed")
        if not winhttp.WinHttpReceiveResponse(h_request, None):
            raise OSError("WinHttpReceiveResponse failed")

        status = wintypes.DWORD(0)
        status_size = wintypes.DWORD(ctypes.sizeof(status))
        if winhttp.WinHttpQueryHeaders(
            h_request,
            WINHTTP_QUERY_STATUS_CODE | WINHTTP_QUERY_FLAG_NUMBER,
            None,
            ctypes.byref(status),
            ctypes.byref(status_size),
            None,
        ):
            if status.value < 200 or status.value >= 300:
                raise OSError(f"HTTP status {status.value}")

        chunks = []
        while True:
            avail = wintypes.DWORD(0)
            if not winhttp.WinHttpQueryDataAvailable(h_request, ctypes.byref(avail)):
                break
            if avail.value == 0:
                break
            buf = (ctypes.c_char * avail.value)()
            read = wintypes.DWORD(0)
            if not winhttp.WinHttpReadData(h_request, buf, avail.value, ctypes.byref(read)):
                break
            if read.value == 0:
                break
            chunks.append(bytes(buf[: read.value]))
        return b"".join(chunks)
    finally:
        if h_request:
            winhttp.WinHttpCloseHandle(h_request)
        if h_connect:
            winhttp.WinHttpCloseHandle(h_connect)
        if h_session:
            winhttp.WinHttpCloseHandle(h_session)


def parse_open_meteo_current(payload: bytes, now_unix: float | None = None) -> WeatherReading | None:
    """Parse Open-Meteo JSON strictly from the `current` object (never `current_units`)."""
    try:
        data = json.loads(payload.decode("utf-8"))
        cur = data.get("current")
        if not isinstance(cur, dict):
            return None
        cloud = float(cur["cloud_cover"])
        sw = float(cur["shortwave_radiation"])
        is_day = bool(int(cur.get("is_day", 1)))
        return WeatherReading(
            cloud_cover_pct=max(0.0, min(100.0, cloud)),
            shortwave_w_m2=max(0.0, sw),
            is_day=is_day,
            fetched_unix=time.time() if now_unix is None else now_unix,
        )
    except Exception:
        return None


def fetch_weather(lat: float, lon: float) -> WeatherReading | None:
    path = (
        f"/v1/forecast?latitude={lat:.4f}&longitude={lon:.4f}"
        "&current=cloud_cover,shortwave_radiation,is_day"
    )
    try:
        raw = winhttp_get("api.open-meteo.com", path, timeout_ms=3000)
        return parse_open_meteo_current(raw)
    except Exception:
        return None


def geocode_city(city: str) -> tuple[str, float, float] | None:
    encoded = quote(city.strip())
    path = f"/v1/search?name={encoded}&count=1&language=en&format=json"
    try:
        raw = winhttp_get("geocoding-api.open-meteo.com", path, timeout_ms=4000)
        data = json.loads(raw.decode("utf-8"))
        results = data.get("results") or []
        if not results:
            return None
        first = results[0]
        name = str(first.get("name", city)).strip()
        country = str(first.get("country", "")).strip()
        label = f"{name}, {country}" if country else name
        return label, float(first["latitude"]), float(first["longitude"])
    except Exception:
        return None


def overcast_factor(
    elev_deg: float,
    cloud_cover_pct: float,
    shortwave_w_m2: float,
    max_atten: float,
) -> float:
    """Compute daylight attenuation factor in [1 - max_atten, 1.0]."""
    max_atten = max(0.0, min(0.8, max_atten))
    if elev_deg <= 0.5:
        # Near/below horizon: rely on cloud cover percentage smoothly
        cloud_frac = max(0.0, min(1.0, cloud_cover_pct / 100.0))
        return 1.0 - max_atten * (cloud_frac ** 1.3)

    clear_sky_w = max(60.0, 950.0 * math.sin(math.radians(elev_deg)))
    rad_ratio = max(0.0, min(1.0, shortwave_w_m2 / clear_sky_w))
    cloud_clear = 1.0 - max(0.0, min(1.0, cloud_cover_pct / 100.0))
    sky_clearness = 0.65 * rad_ratio + 0.35 * cloud_clear
    overcast_amt = max(0.0, min(1.0, 1.0 - sky_clearness))
    return 1.0 - max_atten * overcast_amt
