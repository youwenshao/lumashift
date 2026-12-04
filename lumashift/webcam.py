"""Smart webcam APEX photometry, screen-glow suppression, and ThinkShutter guard."""

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import math
import time
import winreg

from .config import WebcamConfig
from .theme import ThemeStage
from .win32_types import (
    COINIT_MULTITHREADED,
    GUID,
    HRESULT,
    RPC_E_CHANGED_MODE,
    IID_IAMCameraControl,
    IID_IAMVideoProcAmp,
    IID_IMFAttributes,
    IID_IMFMediaSource,
    MF_CAPTURE_METADATA_EXPOSURE_TIME,
    MF_CAPTURE_METADATA_ISO_SPEED,
    MF_DEVSOURCE_ATTRIBUTE_FRIENDLY_NAME,
    MF_DEVSOURCE_ATTRIBUTE_SOURCE_TYPE,
    MF_DEVSOURCE_ATTRIBUTE_SOURCE_TYPE_VIDCAP_GUID,
    MF_MT_FRAME_SIZE,
    MF_MT_SUBTYPE,
    MF_READWRITE_DISABLE_CONVERTERS,
    MF_SOURCE_READER_DISABLE_DXVA,
    MFVideoFormat_NV12,
    MFVideoFormat_YUY2,
    MFSampleExtension_CaptureMetadata,
    com_call,
    com_qi,
    com_release,
    mf,
    mfplat,
    mfreadwrite,
    ole32,
)

MF_VERSION = 0x00020070
MFSTARTUP_LITE = 1
MF_SOURCE_READER_FIRST_VIDEO_STREAM = 0xFFFFFFFC
MF_SOURCE_READERF_ERROR = 0x00000001
MF_SOURCE_READERF_ENDOFSTREAM = 0x00000002

CAMERA_CONTROL_EXPOSURE = 4
CAMERA_CONTROL_PRIVACY = 8
VIDEO_PROC_AMP_GAIN = 9


@dataclass
class WebcamReading:
    status: str  # "ok", "busy", "shutter_closed", "no_camera", "error"
    camera_name: str = ""
    tier: str = ""  # "Metadata", "CameraControl", "LumaOnly"
    border_mean_y: float = 0.0
    border_stddev: float = 0.0
    exposure_secs: float | None = None
    iso: float | None = None
    lux_raw: float = 0.0
    lux_spill: float = 0.0
    lux_net: float = 0.0
    score: float = 0.5
    timestamp: float = 0.0
    detail: str = ""


def is_webcam_in_use() -> bool:
    """Check CapabilityAccessManager ConsentStore to avoid touching an active webcam."""
    base_paths = (
        r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\webcam",
        r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\webcam\NonPackaged",
    )
    for path in base_paths:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_READ) as root:
                idx = 0
                while True:
                    try:
                        sub_name = winreg.EnumKey(root, idx)
                        idx += 1
                    except OSError:
                        break
                    if sub_name == "NonPackaged":
                        continue
                    try:
                        with winreg.OpenKey(root, sub_name, 0, winreg.KEY_READ) as sub:
                            start_t = int(winreg.QueryValueEx(sub, "LastUsedTimeStart")[0])
                            stop_t = int(winreg.QueryValueEx(sub, "LastUsedTimeStop")[0])
                            if start_t > 0 and stop_t == 0:
                                return True
                    except OSError:
                        continue
        except OSError:
            continue
    return False


def analyze_y_plane(
    buf: bytes | bytearray | memoryview,
    width: int,
    height: int,
    stride: int,
    pixel_step: int,
) -> tuple[float, float, float, float]:
    """Compute (mean, stddev, p05, p95) on a coarse peripheral border grid (masking center face)."""
    if width <= 0 or height <= 0 or stride <= 0:
        return 0.0, 0.0, 0.0, 0.0

    row_end_top = max(1, int(height * 0.25))
    col_end_left = max(1, int(width * 0.20))
    col_start_right = min(width - 1, int(width * 0.80))

    samples: list[int] = []
    mv = memoryview(buf)
    buf_len = len(mv)
    row_step = 4
    col_step = 4

    for r in range(0, height, row_step):
        row_off = r * stride
        if row_off >= buf_len:
            break
        in_top = r < row_end_top
        c_range = range(0, width, col_step) if in_top else (
            list(range(0, col_end_left, col_step)) + list(range(col_start_right, width, col_step))
        )
        for c in c_range:
            idx = row_off + c * pixel_step
            if idx < buf_len:
                samples.append(mv[idx])

    if not samples:
        return 0.0, 0.0, 0.0, 0.0

    n = len(samples)
    mean = sum(samples) / n
    var = sum((x - mean) ** 2 for x in samples) / n
    stddev = math.sqrt(var)
    sorted_s = sorted(samples)
    p05 = float(sorted_s[max(0, int(0.05 * (n - 1)))])
    p95 = float(sorted_s[min(n - 1, int(0.95 * (n - 1)))])
    return mean, stddev, p05, p95


def compute_apex_lux(
    border_mean_y: float,
    border_stddev: float,
    p05: float,
    p95: float,
    exposure_secs: float | None,
    iso: float | None,
    cfg: WebcamConfig,
    brightness_pct: int,
    theme_stage: ThemeStage,
    camera_name: str = "",
    timestamp: float | None = None,
) -> WebcamReading:
    """Compute screen-spill-compensated APEX lux & normalized [0, 1] score."""
    ts = time.time() if timestamp is None else timestamp
    # Physical ThinkShutter / lens cap occlusion check
    if border_stddev < 2.5 and (border_mean_y < 10.0 or (p95 - p05) < 8.0):
        return WebcamReading(
            status="shutter_closed",
            camera_name=camera_name,
            border_mean_y=border_mean_y,
            border_stddev=border_stddev,
            exposure_secs=exposure_secs,
            iso=iso,
            timestamp=ts,
            detail="Privacy shutter or uniform occlusion detected",
        )

    y_lin = max(0.002, min(1.0, border_mean_y / 255.0)) ** 2.2
    if exposure_secs is not None and exposure_secs > 1e-6:
        eff_iso = iso if (iso is not None and iso > 0.0) else 100.0
        tier = "Metadata" if iso is not None else "CameraControl"
        lux_raw = cfg.calibration_k * y_lin / (exposure_secs * (eff_iso / 100.0))
    else:
        tier = "LumaOnly"
        lux_raw = cfg.calibration_k * 25.0 * y_lin

    if theme_stage is ThemeStage.LIGHT:
        theme_factor = 1.0
    elif theme_stage is ThemeStage.TWILIGHT:
        theme_factor = 0.85
    else:
        theme_factor = 0.15

    lux_spill = cfg.screen_spill_lux * ((max(0, min(100, brightness_pct)) / 100.0) ** 1.8) * theme_factor
    lux_net = max(0.1, lux_raw - lux_spill)

    lo = math.log10(max(0.1, cfg.lux_dark))
    hi = math.log10(max(cfg.lux_dark + 1.0, cfg.lux_bright))
    score = max(0.0, min(1.0, (math.log10(lux_net) - lo) / (hi - lo)))

    return WebcamReading(
        status="ok",
        camera_name=camera_name,
        tier=tier,
        border_mean_y=border_mean_y,
        border_stddev=border_stddev,
        exposure_secs=exposure_secs,
        iso=iso,
        lux_raw=lux_raw,
        lux_spill=lux_spill,
        lux_net=lux_net,
        score=score,
        timestamp=ts,
    )


def _attr_get_friendly_name(attr_ptr: int) -> str:
    length = wintypes.UINT(0)
    # IMFAttributes::GetStringLength is vtable 11
    hr = com_call(
        attr_ptr,
        11,
        HRESULT,
        [ctypes.POINTER(GUID), ctypes.POINTER(wintypes.UINT)],
        ctypes.byref(MF_DEVSOURCE_ATTRIBUTE_FRIENDLY_NAME),
        ctypes.byref(length),
    )
    if hr < 0 or length.value == 0:
        return ""
    buf = ctypes.create_unicode_buffer(length.value + 1)
    # IMFAttributes::GetString is vtable 12
    hr = com_call(
        attr_ptr,
        12,
        HRESULT,
        [ctypes.POINTER(GUID), wintypes.LPWSTR, wintypes.UINT, ctypes.POINTER(wintypes.UINT)],
        ctypes.byref(MF_DEVSOURCE_ATTRIBUTE_FRIENDLY_NAME),
        buf,
        length.value + 1,
        None,
    )
    return buf.value if hr >= 0 else ""


def _read_sample_metadata(sample_ptr: int) -> tuple[float | None, float | None]:
    unk = ctypes.c_void_p()
    # IMFSample inherits IMFAttributes -> GetUnknown is vtable 17
    hr = com_call(
        sample_ptr,
        17,
        HRESULT,
        [ctypes.POINTER(GUID), ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)],
        ctypes.byref(MFSampleExtension_CaptureMetadata),
        ctypes.byref(IID_IMFAttributes),
        ctypes.byref(unk),
    )
    if hr < 0 or not unk.value:
        return None, None
    meta_ptr = unk.value
    try:
        exp_secs = None
        iso_val = None
        exp_100ns = ctypes.c_uint64(0)
        # GetUINT64 is vtable 8
        hr_e = com_call(
            meta_ptr,
            8,
            HRESULT,
            [ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_uint64)],
            ctypes.byref(MF_CAPTURE_METADATA_EXPOSURE_TIME),
            ctypes.byref(exp_100ns),
        )
        if hr_e >= 0 and exp_100ns.value > 0:
            exp_secs = exp_100ns.value * 1e-7

        iso_u32 = wintypes.UINT(0)
        # GetUINT32 is vtable 7
        hr_i = com_call(
            meta_ptr,
            7,
            HRESULT,
            [ctypes.POINTER(GUID), ctypes.POINTER(wintypes.UINT)],
            ctypes.byref(MF_CAPTURE_METADATA_ISO_SPEED),
            ctypes.byref(iso_u32),
        )
        if hr_i >= 0 and iso_u32.value > 0:
            iso_val = float(iso_u32.value)
        return exp_secs, iso_val
    finally:
        com_release(meta_ptr)


def _select_smallest_yuv_type(reader_ptr: int) -> tuple[int, int, int]:
    """Select smallest native NV12 or YUY2 format (or convert to NV12); return (w, h, pixel_step)."""
    best_nv12 = None  # (pixels, w, h, mt_ptr)
    best_yuy2 = None
    best_other = None  # (pixels, w, h)
    idx = 0
    while True:
        mt_out = ctypes.c_void_p()
        # IMFSourceReader::GetNativeMediaType is vtable 5
        hr = com_call(
            reader_ptr,
            5,
            HRESULT,
            [wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p)],
            MF_SOURCE_READER_FIRST_VIDEO_STREAM,
            idx,
            ctypes.byref(mt_out),
        )
        if hr < 0 or not mt_out.value:
            break
        idx += 1
        mt_ptr = mt_out.value
        subtype = GUID()
        frame_sz = ctypes.c_uint64(0)
        # GetGUID is vtable 10, GetUINT64 is vtable 8
        hr_sub = com_call(
            mt_ptr,
            10,
            HRESULT,
            [ctypes.POINTER(GUID), ctypes.POINTER(GUID)],
            ctypes.byref(MF_MT_SUBTYPE),
            ctypes.byref(subtype),
        )
        hr_sz = com_call(
            mt_ptr,
            8,
            HRESULT,
            [ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_uint64)],
            ctypes.byref(MF_MT_FRAME_SIZE),
            ctypes.byref(frame_sz),
        )
        if hr_sub >= 0 and hr_sz >= 0:
            w = (frame_sz.value >> 32) & 0xFFFFFFFF
            h = frame_sz.value & 0xFFFFFFFF
            pixels = w * h
            if pixels > 0:
                if subtype == MFVideoFormat_NV12:
                    if best_nv12 is None or pixels < best_nv12[0]:
                        if best_nv12:
                            com_release(best_nv12[3])
                        best_nv12 = (pixels, w, h, mt_ptr)
                        continue
                elif subtype == MFVideoFormat_YUY2:
                    if best_yuy2 is None or pixels < best_yuy2[0]:
                        if best_yuy2:
                            com_release(best_yuy2[3])
                        best_yuy2 = (pixels, w, h, mt_ptr)
                        continue
                else:
                    if best_other is None or pixels < best_other[0]:
                        best_other = (pixels, w, h)
        com_release(mt_ptr)

    chosen = best_nv12 or best_yuy2
    if chosen is not None:
        other_to_free = best_yuy2 if chosen is best_nv12 else best_nv12
        if other_to_free:
            com_release(other_to_free[3])
        _, w, h, mt_ptr = chosen
        pixel_step = 1 if chosen is best_nv12 else 2
        try:
            # IMFSourceReader::SetCurrentMediaType is vtable 7
            com_call(
                reader_ptr,
                7,
                HRESULT,
                [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p],
                MF_SOURCE_READER_FIRST_VIDEO_STREAM,
                None,
                mt_ptr,
            )
        finally:
            com_release(mt_ptr)
        return int(w), int(h), pixel_step

    # Fallback: read current media type size
    cur_mt = ctypes.c_void_p()
    hr = com_call(
        reader_ptr,
        6,
        HRESULT,
        [wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p)],
        MF_SOURCE_READER_FIRST_VIDEO_STREAM,
        ctypes.byref(cur_mt),
    )
    if hr >= 0 and cur_mt.value:
        try:
            frame_sz = ctypes.c_uint64(0)
            if (
                com_call(
                    cur_mt.value,
                    8,
                    HRESULT,
                    [ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_uint64)],
                    ctypes.byref(MF_MT_FRAME_SIZE),
                    ctypes.byref(frame_sz),
                )
                >= 0
            ):
                w = (frame_sz.value >> 32) & 0xFFFFFFFF
                h = frame_sz.value & 0xFFFFFFFF
                return int(w), int(h), 1
        finally:
            com_release(cur_mt.value)

    if best_other:
        return int(best_other[1]), int(best_other[2]), 1
    return 640, 480, 1


def sample_webcam_lux(
    cfg: WebcamConfig,
    brightness_pct: int,
    theme_stage: ThemeStage,
    skip_busy_check: bool = False,
) -> WebcamReading:
    """Burst-capture low-res frames via Media Foundation and estimate room lux."""
    now = time.time()
    if not skip_busy_check and is_webcam_in_use():
        return WebcamReading(status="busy", timestamp=now, detail="Webcam in use by another app")

    hr_co = ole32.CoInitializeEx(None, COINIT_MULTITHREADED)
    need_uninit = hr_co in (0, 1)
    if hr_co < 0 and hr_co != RPC_E_CHANGED_MODE:
        return WebcamReading(status="error", timestamp=now, detail=f"CoInitializeEx failed: {hr_co:#x}")

    mf_started = False
    enum_attr = None
    devices_ptr = ctypes.POINTER(ctypes.c_void_p)()
    device_count = wintypes.UINT(0)
    chosen_activate = None
    media_source = None
    reader_attr = None
    reader_ptr = None
    cam_ctrl = None
    proc_amp = None

    try:
        hr = mfplat.MFStartup(MF_VERSION, MFSTARTUP_LITE)
        if hr < 0:
            return WebcamReading(status="error", timestamp=now, detail=f"MFStartup failed: {hr:#x}")
        mf_started = True

        attr_out = ctypes.c_void_p()
        hr = mfplat.MFCreateAttributes(ctypes.byref(attr_out), 1)
        if hr < 0 or not attr_out.value:
            return WebcamReading(status="error", timestamp=now, detail="MFCreateAttributes failed")
        enum_attr = attr_out.value

        # IMFAttributes::SetGUID is vtable 24
        com_call(
            enum_attr,
            24,
            HRESULT,
            [ctypes.POINTER(GUID), ctypes.POINTER(GUID)],
            ctypes.byref(MF_DEVSOURCE_ATTRIBUTE_SOURCE_TYPE),
            ctypes.byref(MF_DEVSOURCE_ATTRIBUTE_SOURCE_TYPE_VIDCAP_GUID),
        )

        hr = mf.MFEnumDeviceSources(enum_attr, ctypes.byref(devices_ptr), ctypes.byref(device_count))
        if hr < 0 or device_count.value == 0:
            return WebcamReading(status="no_camera", timestamp=now, detail="No video capture devices")

        camera_name = ""
        fallback_idx = None
        chosen_idx = None
        for i in range(device_count.value):
            dev_ptr = devices_ptr[i]
            name = _attr_get_friendly_name(dev_ptr)
            low = name.lower()
            is_ir = ("ir" in low.split()) or ("infrared" in low) or ("depth" in low) or ("ir camera" in low)
            if fallback_idx is None:
                fallback_idx = (i, name)
            if not is_ir:
                chosen_idx = (i, name)
                break

        if chosen_idx is None:
            chosen_idx = fallback_idx
        if chosen_idx is None:
            return WebcamReading(status="no_camera", timestamp=now, detail="No suitable RGB camera")

        idx_sel, camera_name = chosen_idx
        chosen_activate = devices_ptr[idx_sel]
        # Release other device activations immediately
        for i in range(device_count.value):
            if i != idx_sel:
                com_release(devices_ptr[i])
                devices_ptr[i] = None

        src_out = ctypes.c_void_p()
        # IMFActivate::ActivateObject is vtable 33
        hr = com_call(
            chosen_activate,
            33,
            HRESULT,
            [ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)],
            ctypes.byref(IID_IMFMediaSource),
            ctypes.byref(src_out),
        )
        if hr < 0 or not src_out.value:
            return WebcamReading(status="error", camera_name=camera_name, timestamp=now, detail=f"ActivateObject failed: {hr:#x}")
        media_source = src_out.value

        # Check hardware privacy shutter & fallback camera controls
        cam_ctrl = com_qi(media_source, IID_IAMCameraControl)
        if cam_ctrl:
            val = wintypes.LONG(0)
            flags = wintypes.LONG(0)
            # IAMCameraControl::Get is vtable 5
            hr_p = com_call(
                cam_ctrl,
                5,
                HRESULT,
                [wintypes.LONG, ctypes.POINTER(wintypes.LONG), ctypes.POINTER(wintypes.LONG)],
                CAMERA_CONTROL_PRIVACY,
                ctypes.byref(val),
                ctypes.byref(flags),
            )
            if hr_p >= 0 and val.value != 0:
                return WebcamReading(
                    status="shutter_closed",
                    camera_name=camera_name,
                    timestamp=now,
                    detail="Hardware privacy shutter is closed",
                )

        proc_amp = com_qi(media_source, IID_IAMVideoProcAmp)

        rattr_out = ctypes.c_void_p()
        if mfplat.MFCreateAttributes(ctypes.byref(rattr_out), 2) >= 0 and rattr_out.value:
            reader_attr = rattr_out.value
            # SetUINT32 is vtable 21
            com_call(reader_attr, 21, HRESULT, [ctypes.POINTER(GUID), wintypes.UINT], ctypes.byref(MF_SOURCE_READER_DISABLE_DXVA), 1)
            com_call(reader_attr, 21, HRESULT, [ctypes.POINTER(GUID), wintypes.UINT], ctypes.byref(MF_READWRITE_DISABLE_CONVERTERS), 0)

        rdr_out = ctypes.c_void_p()
        hr = mfreadwrite.MFCreateSourceReaderFromMediaSource(media_source, reader_attr, ctypes.byref(rdr_out))
        if hr < 0 or not rdr_out.value:
            return WebcamReading(status="error", camera_name=camera_name, timestamp=now, detail=f"MFCreateSourceReader failed: {hr:#x}")
        reader_ptr = rdr_out.value

        w, h, pixel_step = _select_smallest_yuv_type(reader_ptr)

        deadline = time.monotonic() + 1.5
        prev_mean = None
        last_stats = None
        last_meta = (None, None)

        for frame_idx in range(10):
            if time.monotonic() > deadline:
                break
            actual_idx = wintypes.DWORD(0)
            flags = wintypes.DWORD(0)
            ts_100ns = ctypes.c_longlong(0)
            sample_out = ctypes.c_void_p()
            # IMFSourceReader::ReadSample is vtable 9
            hr = com_call(
                reader_ptr,
                9,
                HRESULT,
                [
                    wintypes.DWORD,
                    wintypes.DWORD,
                    ctypes.POINTER(wintypes.DWORD),
                    ctypes.POINTER(wintypes.DWORD),
                    ctypes.POINTER(ctypes.c_longlong),
                    ctypes.POINTER(ctypes.c_void_p),
                ],
                MF_SOURCE_READER_FIRST_VIDEO_STREAM,
                0,
                ctypes.byref(actual_idx),
                ctypes.byref(flags),
                ctypes.byref(ts_100ns),
                ctypes.byref(sample_out),
            )
            if hr < 0 or (flags.value & (MF_SOURCE_READERF_ERROR | MF_SOURCE_READERF_ENDOFSTREAM)):
                if sample_out.value:
                    com_release(sample_out.value)
                break
            if not sample_out.value:
                continue

            sample_ptr = sample_out.value
            try:
                if frame_idx < 3:
                    continue
                meta_exp, meta_iso = _read_sample_metadata(sample_ptr)
                buf_out = ctypes.c_void_p()
                # ConvertToContiguousBuffer is vtable 41
                hr_b = com_call(sample_ptr, 41, HRESULT, [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(buf_out))
                if hr_b < 0 or not buf_out.value:
                    continue
                buf_ptr = buf_out.value
                try:
                    raw_ptr = ctypes.c_void_p()
                    max_len = wintypes.DWORD(0)
                    cur_len = wintypes.DWORD(0)
                    # IMFMediaBuffer::Lock is vtable 3
                    hr_l = com_call(
                        buf_ptr,
                        3,
                        HRESULT,
                        [ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD)],
                        ctypes.byref(raw_ptr),
                        ctypes.byref(max_len),
                        ctypes.byref(cur_len),
                    )
                    if hr_l >= 0 and raw_ptr.value and cur_len.value > 0:
                        try:
                            stride = w * pixel_step
                            # Estimate stride from buffer size if padded
                            if pixel_step == 1 and cur_len.value >= w * h:
                                stride = max(w, (cur_len.value * 2 // 3) // h) if cur_len.value >= (w * h * 3 // 2) else w
                            elif pixel_step == 2 and cur_len.value >= w * h * 2:
                                stride = cur_len.value // h
                            raw_bytes = ctypes.string_at(raw_ptr.value, cur_len.value)
                            stats = analyze_y_plane(raw_bytes, w, h, stride, pixel_step)
                            last_stats = stats
                            last_meta = (meta_exp, meta_iso)
                            if prev_mean is not None and abs(stats[0] - prev_mean) < 3.0:
                                break
                            prev_mean = stats[0]
                        finally:
                            # IMFMediaBuffer::Unlock is vtable 4
                            com_call(buf_ptr, 4, HRESULT, [])
                finally:
                    com_release(buf_ptr)
            finally:
                com_release(sample_ptr)

        if last_stats is None:
            return WebcamReading(status="error", camera_name=camera_name, timestamp=now, detail="No frames captured")

        exp_secs, iso_val = last_meta
        if exp_secs is None and cam_ctrl:
            ev = wintypes.LONG(0)
            ef = wintypes.LONG(0)
            if com_call(
                cam_ctrl,
                5,
                HRESULT,
                [wintypes.LONG, ctypes.POINTER(wintypes.LONG), ctypes.POINTER(wintypes.LONG)],
                CAMERA_CONTROL_EXPOSURE,
                ctypes.byref(ev),
                ctypes.byref(ef),
            ) >= 0:
                exp_secs = 2.0 ** float(ev.value)
        if iso_val is None and exp_secs is not None and proc_amp:
            gv = wintypes.LONG(0)
            gf = wintypes.LONG(0)
            if com_call(
                proc_amp,
                5,
                HRESULT,
                [wintypes.LONG, ctypes.POINTER(wintypes.LONG), ctypes.POINTER(wintypes.LONG)],
                VIDEO_PROC_AMP_GAIN,
                ctypes.byref(gv),
                ctypes.byref(gf),
            ) >= 0 and gv.value > 0:
                iso_val = float(max(50, min(3200, gv.value * 10)))

        mean_y, stddev_y, p05, p95 = last_stats
        return compute_apex_lux(
            border_mean_y=mean_y,
            border_stddev=stddev_y,
            p05=p05,
            p95=p95,
            exposure_secs=exp_secs,
            iso=iso_val,
            cfg=cfg,
            brightness_pct=brightness_pct,
            theme_stage=theme_stage,
            camera_name=camera_name,
            timestamp=now,
        )
    except Exception as exc:
        return WebcamReading(status="error", timestamp=now, detail=str(exc))
    finally:
        com_release(reader_ptr)
        com_release(reader_attr)
        com_release(proc_amp)
        com_release(cam_ctrl)
        if media_source:
            try:
                # IMFMediaSource::Shutdown is vtable 12
                com_call(media_source, 12, HRESULT, [])
            except Exception:
                pass
            com_release(media_source)
        com_release(chosen_activate)
        if devices_ptr:
            ole32.CoTaskMemFree(devices_ptr)
        com_release(enum_attr)
        if mf_started:
            mfplat.MFShutdown()
        if need_uninit:
            ole32.CoUninitialize()
