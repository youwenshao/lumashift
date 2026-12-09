"""Pure ctypes WMI COM reader & kernel-blocked WmiMonitorBrightnessEvent watcher."""

import ctypes
from ctypes import wintypes
import threading

from .win32_types import (
    CLSCTX_INPROC_SERVER,
    COINIT_MULTITHREADED,
    HRESULT,
    RPC_E_CHANGED_MODE,
    RPC_E_TOO_LATE,
    CLSID_WbemLocator,
    IID_IWbemLocator,
    com_call,
    com_release,
    ole32,
    oleaut32,
    user32,
)

RPC_C_AUTHN_WINNT = 10
RPC_C_AUTHZ_NONE = 0
RPC_C_AUTHN_LEVEL_CALL = 3
RPC_C_IMP_LEVEL_IMPERSONATE = 3
EOAC_NONE = 0

WBEM_FLAG_FORWARD_ONLY = 0x20
WBEM_FLAG_RETURN_IMMEDIATELY = 0x10
WBEM_INFINITE = -1


class VARIANT(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [
            ("llVal", ctypes.c_longlong),
            ("lVal", ctypes.c_long),
            ("bVal", ctypes.c_ubyte),
            ("iVal", ctypes.c_short),
            ("uiVal", ctypes.c_ushort),
            ("ulVal", ctypes.c_ulong),
            ("ullVal", ctypes.c_ulonglong),
            ("bstrVal", ctypes.c_void_p),
            ("punkVal", ctypes.c_void_p),
        ]

    _fields_ = [
        ("vt", ctypes.c_ushort),
        ("wReserved1", ctypes.c_ushort),
        ("wReserved2", ctypes.c_ushort),
        ("wReserved3", ctypes.c_ushort),
        ("u", _U),
    ]


def _variant_to_int(v: VARIANT) -> int | None:
    vt = v.vt
    if vt == 17:  # VT_UI1
        return int(v.u.bVal)
    if vt in (2,):  # VT_I2
        return int(v.u.iVal)
    if vt in (3, 22):  # VT_I4 / VT_INT
        return int(v.u.lVal)
    if vt in (18,):  # VT_UI2
        return int(v.u.uiVal)
    if vt in (19, 23):  # VT_UI4 / VT_UINT
        return int(v.u.ulVal)
    if vt == 20:  # VT_I8
        return int(v.u.llVal)
    if vt == 21:  # VT_UI8
        return int(v.u.ullVal)
    return None


def _connect_wmi_root_wmi() -> int:
    hr_sec = ole32.CoInitializeSecurity(None, -1, None, None, 0, 3, None, 0, None)
    if hr_sec < 0 and hr_sec != RPC_E_TOO_LATE:
        pass

    locator = ctypes.c_void_p()
    hr = ole32.CoCreateInstance(
        ctypes.byref(CLSID_WbemLocator),
        None,
        CLSCTX_INPROC_SERVER,
        ctypes.byref(IID_IWbemLocator),
        ctypes.byref(locator),
    )
    if hr < 0 or not locator.value:
        raise OSError(f"CoCreateInstance(WbemLocator) failed: {hr:#x}")

    services = ctypes.c_void_p()
    bstr_ns = oleaut32.SysAllocString("ROOT\\WMI")
    try:
        # IWbemLocator::ConnectServer is vtable index 3 (8 params)
        hr = com_call(
            locator.value,
            3,
            HRESULT,
            [
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_void_p,
                wintypes.LONG,
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
            ],
            bstr_ns,
            None,
            None,
            None,
            0,
            None,
            None,
            ctypes.byref(services),
        )
        if hr < 0 or not services.value:
            raise OSError(f"IWbemLocator::ConnectServer failed: {hr:#x}")
    finally:
        oleaut32.SysFreeString(bstr_ns)
        com_release(locator.value)

    ole32.CoSetProxyBlanket(
        services.value,
        RPC_C_AUTHN_WINNT,
        RPC_C_AUTHZ_NONE,
        None,
        RPC_C_AUTHN_LEVEL_CALL,
        RPC_C_IMP_LEVEL_IMPERSONATE,
        None,
        EOAC_NONE,
    )
    return services.value


def _extract_brightness_from_obj(obj_ptr: int, prop_name: str) -> int | None:
    var = VARIANT()
    oleaut32.VariantInit(ctypes.byref(var))
    try:
        # IWbemClassObject::Get is vtable index 4
        hr = com_call(
            obj_ptr,
            4,
            HRESULT,
            [
                wintypes.LPCWSTR,
                wintypes.LONG,
                ctypes.POINTER(VARIANT),
                ctypes.c_void_p,
                ctypes.c_void_p,
            ],
            prop_name,
            0,
            ctypes.byref(var),
            None,
            None,
        )
        if hr < 0:
            return None
        val = _variant_to_int(var)
        if val is None:
            return None
        return max(0, min(100, val))
    finally:
        oleaut32.VariantClear(ctypes.byref(var))


def read_current_brightness() -> int | None:
    """Query current internal display brightness (0-100) via ROOT\\WMI."""
    hr_co = ole32.CoInitializeEx(None, COINIT_MULTITHREADED)
    need_uninit = hr_co in (0, 1)
    if hr_co < 0 and hr_co != RPC_E_CHANGED_MODE:
        return None
    services = None
    enum_ptr = None
    try:
        services = _connect_wmi_root_wmi()
        b_lang = oleaut32.SysAllocString("WQL")
        b_query = oleaut32.SysAllocString("SELECT CurrentBrightness FROM WmiMonitorBrightness")
        enum_out = ctypes.c_void_p()
        try:
            # IWbemServices::ExecQuery is vtable index 20
            hr = com_call(
                services,
                20,
                HRESULT,
                [
                    ctypes.c_void_p,
                    ctypes.c_void_p,
                    wintypes.LONG,
                    ctypes.c_void_p,
                    ctypes.POINTER(ctypes.c_void_p),
                ],
                b_lang,
                b_query,
                WBEM_FLAG_FORWARD_ONLY | WBEM_FLAG_RETURN_IMMEDIATELY,
                None,
                ctypes.byref(enum_out),
            )
            if hr < 0 or not enum_out.value:
                return None
            enum_ptr = enum_out.value
        finally:
            oleaut32.SysFreeString(b_lang)
            oleaut32.SysFreeString(b_query)

        obj = ctypes.c_void_p()
        returned = wintypes.ULONG(0)
        # IEnumWbemClassObject::Next is vtable index 4
        hr = com_call(
            enum_ptr,
            4,
            HRESULT,
            [
                wintypes.LONG,
                wintypes.ULONG,
                ctypes.POINTER(ctypes.c_void_p),
                ctypes.POINTER(wintypes.ULONG),
            ],
            5000,
            1,
            ctypes.byref(obj),
            ctypes.byref(returned),
        )
        if hr >= 0 and returned.value >= 1 and obj.value:
            try:
                return _extract_brightness_from_obj(obj.value, "CurrentBrightness")
            finally:
                com_release(obj.value)
        return None
    except Exception:
        return None
    finally:
        com_release(enum_ptr)
        com_release(services)
        if need_uninit:
            ole32.CoUninitialize()


class BrightnessWatcher:
    """Dedicated MTA thread blocked at 0% CPU on WmiMonitorBrightnessEvent."""

    def __init__(self, hwnd: int, msg_id: int) -> None:
        self._hwnd = hwnd
        self._msg_id = msg_id
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="WmiBrightnessWatcher", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        hr_co = ole32.CoInitializeEx(None, COINIT_MULTITHREADED)
        need_uninit = hr_co in (0, 1)
        services = None
        enum_ptr = None
        try:
            services = _connect_wmi_root_wmi()
            b_lang = oleaut32.SysAllocString("WQL")
            b_query = oleaut32.SysAllocString("SELECT * FROM WmiMonitorBrightnessEvent")
            enum_out = ctypes.c_void_p()
            try:
                # IWbemServices::ExecNotificationQuery is vtable index 22
                hr = com_call(
                    services,
                    22,
                    HRESULT,
                    [
                        ctypes.c_void_p,
                        ctypes.c_void_p,
                        wintypes.LONG,
                        ctypes.c_void_p,
                        ctypes.POINTER(ctypes.c_void_p),
                    ],
                    b_lang,
                    b_query,
                    WBEM_FLAG_RETURN_IMMEDIATELY | WBEM_FLAG_FORWARD_ONLY,
                    None,
                    ctypes.byref(enum_out),
                )
                if hr < 0 or not enum_out.value:
                    return
                enum_ptr = enum_out.value
            finally:
                oleaut32.SysFreeString(b_lang)
                oleaut32.SysFreeString(b_query)

            while not self._stop.is_set():
                obj = ctypes.c_void_p()
                returned = wintypes.ULONG(0)
                hr = com_call(
                    enum_ptr,
                    4,
                    HRESULT,
                    [
                        wintypes.LONG,
                        wintypes.ULONG,
                        ctypes.POINTER(ctypes.c_void_p),
                        ctypes.POINTER(wintypes.ULONG),
                    ],
                    WBEM_INFINITE,
                    1,
                    ctypes.byref(obj),
                    ctypes.byref(returned),
                )
                if self._stop.is_set():
                    if obj.value:
                        com_release(obj.value)
                    break
                if hr < 0:
                    break
                if returned.value >= 1 and obj.value:
                    try:
                        bri = _extract_brightness_from_obj(obj.value, "Brightness")
                        if bri is not None and self._hwnd:
                            user32.PostMessageW(self._hwnd, self._msg_id, bri, 0)
                    finally:
                        com_release(obj.value)
        except Exception:
            pass
        finally:
            com_release(enum_ptr)
            com_release(services)
            if need_uninit:
                ole32.CoUninitialize()
