"""64-bit safe Win32 ctypes bindings, GUID helpers, and minimal COM vtable callers."""

import ctypes
from ctypes import wintypes

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
advapi32 = ctypes.windll.advapi32
shell32 = ctypes.windll.shell32
ole32 = ctypes.windll.ole32
oleaut32 = ctypes.windll.oleaut32
wtsapi32 = ctypes.windll.wtsapi32
psapi = ctypes.windll.psapi
winhttp = ctypes.windll.winhttp
mfplat = ctypes.windll.mfplat
mf = ctypes.windll.mf
mfreadwrite = ctypes.windll.mfreadwrite

LRESULT = ctypes.c_ssize_t
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t
HRESULT = ctypes.c_long
HANDLE = ctypes.c_void_p
HWND = ctypes.c_void_p
HKEY = ctypes.c_void_p
HMENU = ctypes.c_void_p
HINSTANCE = ctypes.c_void_p
HICON = ctypes.c_void_p
HCURSOR = ctypes.c_void_p
HBRUSH = ctypes.c_void_p
HPOWERNOTIFY = ctypes.c_void_p
HINTERNET = ctypes.c_void_p

WAIT_OBJECT_0 = 0x00000000
WAIT_TIMEOUT = 0x00000102
WAIT_FAILED = 0xFFFFFFFF
INFINITE = 0xFFFFFFFF
QS_ALLINPUT = 0x04FF

ERROR_SUCCESS = 0
ERROR_BROKEN_PIPE = 109
ERROR_PIPE_CONNECTED = 535
ERROR_PIPE_BUSY = 231
ERROR_MORE_DATA = 234
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

COINIT_APARTMENTTHREADED = 0x2
COINIT_MULTITHREADED = 0x0
CLSCTX_INPROC_SERVER = 0x1
CLSCTX_LOCAL_SERVER = 0x4
RPC_E_CHANGED_MODE = -2147417850  # 0x80010106
RPC_E_TOO_LATE = -2147417831  # 0x80010119


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_str(cls, s: str) -> "GUID":
        clean = s.strip().strip("{}").replace("-", "")
        if len(clean) != 32:
            raise ValueError(f"Invalid GUID string: {s!r}")
        d1 = int(clean[0:8], 16)
        d2 = int(clean[8:12], 16)
        d3 = int(clean[12:16], 16)
        d4 = (ctypes.c_ubyte * 8)(*(int(clean[16 + i * 2 : 18 + i * 2], 16) for i in range(8)))
        return cls(d1, d2, d3, d4)

    def to_bytes(self) -> bytes:
        return bytes(self)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, GUID):
            return False
        return bytes(self) == bytes(other)


# Power setting GUIDs
GUID_ACDC_POWER_SOURCE = GUID.from_str("5D3E9A59-E9D5-4B00-A6BD-FF34FF516548")
GUID_BATTERY_PERCENTAGE_REMAINING = GUID.from_str("A7AD8041-B45A-4CAE-87A3-EECBB468A9E1")
GUID_POWER_SAVING_STATUS = GUID.from_str("E00958C0-C213-4444-9960-7FB110BC3B42")
GUID_CONSOLE_DISPLAY_STATE = GUID.from_str("6FE69556-704A-47A0-8F24-C28D936FDA47")

# Media Foundation & DirectShow GUIDs
MF_DEVSOURCE_ATTRIBUTE_SOURCE_TYPE = GUID.from_str("C60AC5FE-252A-478F-A0EF-BC8FA5F7CAD3")
MF_DEVSOURCE_ATTRIBUTE_SOURCE_TYPE_VIDCAP_GUID = GUID.from_str("8AC3587A-4AE7-42D8-99E0-0A6013EEF90F")
MF_DEVSOURCE_ATTRIBUTE_FRIENDLY_NAME = GUID.from_str("60D0E559-52F8-4FA2-BBCE-ACDB34A8EC01")
MF_MT_SUBTYPE = GUID.from_str("F7E34AD6-B88E-48A0-81AB-292A56BE341C")
MF_MT_FRAME_SIZE = GUID.from_str("1652C33D-D6B2-4012-B834-72030849A37D")
MFVideoFormat_NV12 = GUID.from_str("3231564E-0000-0010-8000-00AA00389B71")
MFVideoFormat_YUY2 = GUID.from_str("32595559-0000-0010-8000-00AA00389B71")
MF_SOURCE_READER_DISABLE_DXVA = GUID.from_str("AA456CFD-3943-4A1E-A77D-1838C0EA2E35")
MF_READWRITE_DISABLE_CONVERTERS = GUID.from_str("98D5B065-1374-4847-8D5D-31520FEE7156")
IID_IMFMediaSource = GUID.from_str("279A808D-AEC7-40C8-9C6B-A6B492C78A66")
IID_IMFAttributes = GUID.from_str("2CD2D921-C447-44A7-A13C-4ADABFC247E3")
MFSampleExtension_CaptureMetadata = GUID.from_str("2EBE23A8-FAF5-444A-A6A2-EB810880AB5D")
MF_CAPTURE_METADATA_EXPOSURE_TIME = GUID.from_str("16B9AE99-CD84-4063-879D-A28C7633729E")
MF_CAPTURE_METADATA_ISO_SPEED = GUID.from_str("E528A68F-B2E3-44FE-8B65-07BF4B5A13FF")
IID_IAMCameraControl = GUID.from_str("C6E13370-30AC-11D0-A18C-00A0C9118956")
IID_IAMVideoProcAmp = GUID.from_str("C6E13360-30AC-11D0-A18C-00A0C9118956")

# WMI GUIDs
CLSID_WbemLocator = GUID.from_str("4590F811-1D3A-11D0-891F-00AA004B2E24")
IID_IWbemLocator = GUID.from_str("DC12A687-737F-11CF-884D-00AA004B2E24")
IID_IWbemServices = GUID.from_str("9556DC99-828C-11CF-A37E-00AA003240C7")
IID_IEnumWbemClassObject = GUID.from_str("027947E1-D731-11CE-A357-000000000001")
IID_IWbemClassObject = GUID.from_str("DC12A681-737F-11CF-884D-00AA004B2E24")

# Theme Manager 2 GUIDs
CLSID_ThemeManager2 = GUID.from_str("9324DA94-50EC-4A14-A770-E90CA03E7C8F")
IID_IThemeManager2 = GUID.from_str("C1E8C83E-845D-4D95-81DB-E283FDFFC000")


def com_call(obj_ptr: int, vtbl_index: int, restype, argtypes, *args):
    """Invoke a COM virtual method by vtable slot index on a raw interface pointer."""
    if not obj_ptr:
        raise ValueError("Null COM pointer")
    vtbl_ptr = ctypes.cast(obj_ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    fn_addr = vtbl_ptr[vtbl_index]
    proto = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    return proto(fn_addr)(obj_ptr, *args)


def com_release(obj_ptr: int | None) -> None:
    if obj_ptr:
        com_call(obj_ptr, 2, wintypes.ULONG, [])


def com_qi(obj_ptr: int, iid: GUID) -> int | None:
    out = ctypes.c_void_p()
    hr = com_call(
        obj_ptr,
        0,
        HRESULT,
        [ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)],
        ctypes.byref(iid),
        ctypes.byref(out),
    )
    if hr >= 0 and out.value:
        return out.value
    return None


# Configure Win32 function prototypes (64-bit safe)
kernel32.GetCurrentProcess.argtypes = []
kernel32.GetCurrentProcess.restype = HANDLE

kernel32.GetLastError.argtypes = []
kernel32.GetLastError.restype = wintypes.DWORD

kernel32.CloseHandle.argtypes = [HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL

kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.CreateMutexW.restype = HANDLE

kernel32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.CreateEventW.restype = HANDLE

kernel32.SetEvent.argtypes = [HANDLE]
kernel32.SetEvent.restype = wintypes.BOOL

kernel32.ResetEvent.argtypes = [HANDLE]
kernel32.ResetEvent.restype = wintypes.BOOL

kernel32.CreateWaitableTimerExW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
kernel32.CreateWaitableTimerExW.restype = HANDLE

kernel32.SetWaitableTimerEx.argtypes = [
    HANDLE,
    ctypes.POINTER(ctypes.c_longlong),
    wintypes.LONG,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_void_p,
    wintypes.ULONG,
]
kernel32.SetWaitableTimerEx.restype = wintypes.BOOL

kernel32.CancelWaitableTimer.argtypes = [HANDLE]
kernel32.CancelWaitableTimer.restype = wintypes.BOOL

kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = HINSTANCE

kernel32.GetTickCount64.argtypes = []
kernel32.GetTickCount64.restype = ctypes.c_uint64

kernel32.GetTickCount.argtypes = []
kernel32.GetTickCount.restype = wintypes.DWORD

kernel32.SetProcessWorkingSetSizeEx.argtypes = [HANDLE, ctypes.c_size_t, ctypes.c_size_t, wintypes.DWORD]
kernel32.SetProcessWorkingSetSizeEx.restype = wintypes.BOOL

kernel32.GetSystemPowerStatus.argtypes = [ctypes.c_void_p]
kernel32.GetSystemPowerStatus.restype = wintypes.BOOL

kernel32.CreateNamedPipeW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.c_void_p,
]
kernel32.CreateNamedPipeW.restype = HANDLE

kernel32.ConnectNamedPipe.argtypes = [HANDLE, ctypes.c_void_p]
kernel32.ConnectNamedPipe.restype = wintypes.BOOL

kernel32.DisconnectNamedPipe.argtypes = [HANDLE]
kernel32.DisconnectNamedPipe.restype = wintypes.BOOL

kernel32.CreateFileW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.c_void_p,
    wintypes.DWORD,
    wintypes.DWORD,
    HANDLE,
]
kernel32.CreateFileW.restype = HANDLE

kernel32.WaitNamedPipeW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
kernel32.WaitNamedPipeW.restype = wintypes.BOOL

kernel32.ReadFile.argtypes = [HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
kernel32.ReadFile.restype = wintypes.BOOL

kernel32.WriteFile.argtypes = [HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
kernel32.WriteFile.restype = wintypes.BOOL

kernel32.FlushFileBuffers.argtypes = [HANDLE]
kernel32.FlushFileBuffers.restype = wintypes.BOOL

kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = HANDLE

# ole32 / oleaut32
ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
ole32.CoInitializeEx.restype = HRESULT

ole32.CoUninitialize.argtypes = []
ole32.CoUninitialize.restype = None

ole32.CoCreateInstance.argtypes = [
    ctypes.POINTER(GUID),
    ctypes.c_void_p,
    wintypes.DWORD,
    ctypes.POINTER(GUID),
    ctypes.POINTER(ctypes.c_void_p),
]
ole32.CoCreateInstance.restype = HRESULT

ole32.CoInitializeSecurity.argtypes = [
    ctypes.c_void_p,
    wintypes.LONG,
    ctypes.c_void_p,
    ctypes.c_void_p,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.c_void_p,
    wintypes.DWORD,
    ctypes.c_void_p,
]
ole32.CoInitializeSecurity.restype = HRESULT

ole32.CoSetProxyBlanket.argtypes = [
    ctypes.c_void_p,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.LPCWSTR,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.c_void_p,
    wintypes.DWORD,
]
ole32.CoSetProxyBlanket.restype = HRESULT

ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
ole32.CoTaskMemFree.restype = None

oleaut32.SysAllocString.argtypes = [wintypes.LPCWSTR]
oleaut32.SysAllocString.restype = ctypes.c_void_p

oleaut32.SysFreeString.argtypes = [ctypes.c_void_p]
oleaut32.SysFreeString.restype = None

oleaut32.VariantInit.argtypes = [ctypes.c_void_p]
oleaut32.VariantInit.restype = None

oleaut32.VariantClear.argtypes = [ctypes.c_void_p]
oleaut32.VariantClear.restype = HRESULT

# user32
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, HWND, wintypes.UINT, WPARAM, LPARAM)


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", HINSTANCE),
        ("hIcon", HICON),
        ("hCursor", HCURSOR),
        ("hbrBackground", HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", HICON),
    ]


class MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", HWND),
        ("message", wintypes.UINT),
        ("wParam", WPARAM),
        ("lParam", LPARAM),
        ("time", wintypes.DWORD),
        ("pt", wintypes.POINT),
    ]


user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
user32.RegisterClassExW.restype = wintypes.ATOM

user32.CreateWindowExW.argtypes = [
    wintypes.DWORD,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.DWORD,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    HWND,
    HMENU,
    HINSTANCE,
    ctypes.c_void_p,
]
user32.CreateWindowExW.restype = HWND

user32.DestroyWindow.argtypes = [HWND]
user32.DestroyWindow.restype = wintypes.BOOL

user32.DefWindowProcW.argtypes = [HWND, wintypes.UINT, WPARAM, LPARAM]
user32.DefWindowProcW.restype = LRESULT

user32.PostQuitMessage.argtypes = [ctypes.c_int]
user32.PostQuitMessage.restype = None

user32.PostMessageW.argtypes = [HWND, wintypes.UINT, WPARAM, LPARAM]
user32.PostMessageW.restype = wintypes.BOOL

user32.PeekMessageW.argtypes = [ctypes.POINTER(MSG), HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT]
user32.PeekMessageW.restype = wintypes.BOOL

user32.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
user32.TranslateMessage.restype = wintypes.BOOL

user32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
user32.DispatchMessageW.restype = LRESULT

user32.MsgWaitForMultipleObjectsEx.argtypes = [
    wintypes.DWORD,
    ctypes.POINTER(HANDLE),
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
]
user32.MsgWaitForMultipleObjectsEx.restype = wintypes.DWORD

user32.SendMessageTimeoutW.argtypes = [
    HWND,
    wintypes.UINT,
    WPARAM,
    LPARAM,
    wintypes.UINT,
    wintypes.UINT,
    ctypes.POINTER(ctypes.c_size_t),
]
user32.SendMessageTimeoutW.restype = LRESULT

user32.RegisterPowerSettingNotification.argtypes = [HANDLE, ctypes.POINTER(GUID), wintypes.DWORD]
user32.RegisterPowerSettingNotification.restype = HPOWERNOTIFY

user32.UnregisterPowerSettingNotification.argtypes = [HPOWERNOTIFY]
user32.UnregisterPowerSettingNotification.restype = wintypes.BOOL

user32.RegisterHotKey.argtypes = [HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
user32.RegisterHotKey.restype = wintypes.BOOL

user32.UnregisterHotKey.argtypes = [HWND, ctypes.c_int]
user32.UnregisterHotKey.restype = wintypes.BOOL

user32.GetLastInputInfo.argtypes = [ctypes.c_void_p]
user32.GetLastInputInfo.restype = wintypes.BOOL

user32.GetForegroundWindow.argtypes = []
user32.GetForegroundWindow.restype = HWND

user32.GetWindowRect.argtypes = [HWND, ctypes.POINTER(wintypes.RECT)]
user32.GetWindowRect.restype = wintypes.BOOL

user32.GetClassNameW.argtypes = [HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClassNameW.restype = ctypes.c_int

user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
user32.FindWindowW.restype = HWND

user32.FindWindowExW.argtypes = [HWND, HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
user32.FindWindowExW.restype = HWND

user32.MonitorFromWindow.argtypes = [HWND, wintypes.DWORD]
user32.MonitorFromWindow.restype = HANDLE

user32.GetMonitorInfoW.argtypes = [HANDLE, ctypes.c_void_p]
user32.GetMonitorInfoW.restype = wintypes.BOOL

wtsapi32.WTSRegisterSessionNotification.argtypes = [HWND, wintypes.DWORD]
wtsapi32.WTSRegisterSessionNotification.restype = wintypes.BOOL

wtsapi32.WTSUnRegisterSessionNotification.argtypes = [HWND]
wtsapi32.WTSUnRegisterSessionNotification.restype = wintypes.BOOL

shell32.SHQueryUserNotificationState.argtypes = [ctypes.POINTER(ctypes.c_int)]
shell32.SHQueryUserNotificationState.restype = HRESULT

advapi32.RegOpenKeyExW.argtypes = [HKEY, wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(HKEY)]
advapi32.RegOpenKeyExW.restype = wintypes.LONG

advapi32.RegCloseKey.argtypes = [HKEY]
advapi32.RegCloseKey.restype = wintypes.LONG

advapi32.RegNotifyChangeKeyValue.argtypes = [HKEY, wintypes.BOOL, wintypes.DWORD, HANDLE, wintypes.BOOL]
advapi32.RegNotifyChangeKeyValue.restype = wintypes.LONG

psapi.GetProcessMemoryInfo.argtypes = [HANDLE, ctypes.c_void_p, wintypes.DWORD]
psapi.GetProcessMemoryInfo.restype = wintypes.BOOL

# WinHTTP
winhttp.WinHttpOpen.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
winhttp.WinHttpOpen.restype = HINTERNET

winhttp.WinHttpSetTimeouts.argtypes = [HINTERNET, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
winhttp.WinHttpSetTimeouts.restype = wintypes.BOOL

winhttp.WinHttpConnect.argtypes = [HINTERNET, wintypes.LPCWSTR, wintypes.WORD, wintypes.DWORD]
winhttp.WinHttpConnect.restype = HINTERNET

winhttp.WinHttpOpenRequest.argtypes = [
    HINTERNET,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    ctypes.c_void_p,
    wintypes.DWORD,
]
winhttp.WinHttpOpenRequest.restype = HINTERNET

winhttp.WinHttpSendRequest.argtypes = [HINTERNET, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.c_size_t]
winhttp.WinHttpSendRequest.restype = wintypes.BOOL

winhttp.WinHttpReceiveResponse.argtypes = [HINTERNET, ctypes.c_void_p]
winhttp.WinHttpReceiveResponse.restype = wintypes.BOOL

winhttp.WinHttpQueryHeaders.argtypes = [HINTERNET, wintypes.DWORD, wintypes.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD)]
winhttp.WinHttpQueryHeaders.restype = wintypes.BOOL

winhttp.WinHttpQueryDataAvailable.argtypes = [HINTERNET, ctypes.POINTER(wintypes.DWORD)]
winhttp.WinHttpQueryDataAvailable.restype = wintypes.BOOL

winhttp.WinHttpReadData.argtypes = [HINTERNET, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
winhttp.WinHttpReadData.restype = wintypes.BOOL

winhttp.WinHttpCloseHandle.argtypes = [HINTERNET]
winhttp.WinHttpCloseHandle.restype = wintypes.BOOL

# Media Foundation
mfplat.MFStartup.argtypes = [wintypes.ULONG, wintypes.DWORD]
mfplat.MFStartup.restype = HRESULT

mfplat.MFShutdown.argtypes = []
mfplat.MFShutdown.restype = HRESULT

mfplat.MFCreateAttributes.argtypes = [ctypes.POINTER(ctypes.c_void_p), wintypes.UINT]
mfplat.MFCreateAttributes.restype = HRESULT

mf.MFEnumDeviceSources.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)), ctypes.POINTER(wintypes.UINT)]
mf.MFEnumDeviceSources.restype = HRESULT

mfreadwrite.MFCreateSourceReaderFromMediaSource.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
mfreadwrite.MFCreateSourceReaderFromMediaSource.restype = HRESULT
