"""Start the single-process Windows desktop service with a 25% CPU hard cap."""
import ctypes
import os
import sys
from ctypes import wintypes as win


class CpuRate(ctypes.Structure):
    _fields_ = [("ControlFlags", win.DWORD), ("CpuRate", win.DWORD)]


def limit_cpu():
    if os.name != "nt":
        raise SystemExit("此限速启动器仅支持 Windows。")
    api = ctypes.WinDLL("kernel32", use_last_error=True)

    def call(name, result, *args):
        fn = getattr(api, name)
        fn.restype = result
        fn.argtypes = args
        return fn

    def check(value):
        if not value:
            raise ctypes.WinError(ctypes.get_last_error())
        return value

    job = check(call("CreateJobObjectW", win.HANDLE, win.LPVOID, win.LPCWSTR)(None, None))
    info_class = 15  # JobObjectCpuRateControlInformation
    flags = 0x1 | 0x4  # ENABLE | HARD_CAP
    size = ctypes.sizeof(CpuRate)
    args = (win.HANDLE, ctypes.c_int, ctypes.POINTER(CpuRate), win.DWORD)
    config = CpuRate(flags, 2500)  # hundredths of one percent
    check(call("SetInformationJobObject", win.BOOL, *args)(job, info_class, ctypes.byref(config), size))
    current = call("GetCurrentProcess", win.HANDLE)()
    check(call("AssignProcessToJobObject", win.BOOL, win.HANDLE, win.HANDLE)(job, current))
    actual = CpuRate()
    check(call("QueryInformationJobObject", win.BOOL, *args, win.LPVOID)(
        job, info_class, ctypes.byref(actual), size, None))
    if actual.ControlFlags != flags or actual.CpuRate != 2500:
        raise SystemExit("无法确认 CPU 上限，已停止启动。")
    # The process retains this handle for its entire lifetime.
    return job


if __name__ == "__main__":
    job_handle = limit_cpu()
    print("ExamDesk CPU hard cap: 25%", flush=True)
    if "--check" not in sys.argv:
        import uvicorn

        uvicorn.run("app.main:app", host="127.0.0.1", port=8000)
