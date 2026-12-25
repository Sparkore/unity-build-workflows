#!/usr/bin/env python3
"""Let the programs of a Unity build use the performance cores (Windows).

On a hybrid CPU, Windows in a power-saving mode keeps programs without a window
on the efficiency cores. A build started by a runner service is such a program:
24 compilers shared 8 slow cores while the 8 fast ones were idle. Windows lets a
process opt out of this power throttling, but a child does not inherit it, and
`powercfg /powerthrottling` has no effect on a service account. So this script
runs beside the editor and opts out every program of that editor as it starts.

    use_fast_cores.py --editor <.../Editor/Unity.exe>

It runs until it is stopped (run_unity_player.sh does that) or --max-hours is
over. Programs of other accounts, such as an Editor somebody has open, refuse
the change and stay as they are. On other systems it does nothing.
"""
import argparse
import os
import sys
import time

POLL_SECONDS = 0.25


def is_editor_program(path, editor_dir):
    """True for a program inside the editor's folder (Unity, clang, dotnet, java...)."""
    def norm(p):
        return p.replace("/", "\\").rstrip("\\").lower()
    return norm(path).startswith(norm(editor_dir) + "\\")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--editor", required=True, help="the Unity executable")
    parser.add_argument("--max-hours", type=float, default=6)
    args = parser.parse_args()
    if os.name != "nt":
        return 0
    editor_dir = os.path.dirname(os.path.abspath(args.editor))

    import ctypes
    from ctypes import wintypes as w
    k = ctypes.WinDLL("kernel32", use_last_error=True)

    class ProcessEntry(ctypes.Structure):
        _fields_ = [("size", w.DWORD), ("usage", w.DWORD), ("pid", w.DWORD), ("heap", ctypes.c_size_t),
                    ("module", w.DWORD), ("threads", w.DWORD), ("parent", w.DWORD), ("priority", w.LONG),
                    ("flags", w.DWORD), ("name", w.WCHAR * 260)]

    class PowerThrottling(ctypes.Structure):
        _fields_ = [("version", w.ULONG), ("control", w.ULONG), ("state", w.ULONG)]

    k.CreateToolhelp32Snapshot.restype = w.HANDLE
    k.CreateToolhelp32Snapshot.argtypes = [w.DWORD, w.DWORD]
    k.Process32FirstW.argtypes = k.Process32NextW.argtypes = [w.HANDLE, ctypes.POINTER(ProcessEntry)]
    k.OpenProcess.restype = w.HANDLE
    k.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    k.CloseHandle.argtypes = [w.HANDLE]
    k.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)]
    k.SetProcessInformation.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD]

    snap_process, set_information, query_limited = 0x2, 0x0200, 0x1000
    power_throttling_class, execution_speed = 4, 0x1
    invalid_handle = ctypes.c_void_p(-1).value

    def pids():
        snapshot = k.CreateToolhelp32Snapshot(snap_process, 0)
        if snapshot in (None, invalid_handle):
            return None
        entry, found = ProcessEntry(), set()
        entry.size = ctypes.sizeof(ProcessEntry)
        more = k.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            found.add(entry.pid)
            more = k.Process32NextW(snapshot, ctypes.byref(entry))
        k.CloseHandle(snapshot)
        return found

    def opt_out(pid):
        """The program's path when it was one of the editor's and Windows accepted the change."""
        handle = k.OpenProcess(set_information | query_limited, False, pid)
        if not handle:
            return None   # ended already, or another account's
        try:
            path, length = ctypes.create_unicode_buffer(32768), w.DWORD(32768)
            if not k.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(length)):
                return None
            if not is_editor_program(path.value, editor_dir):
                return None
            # control = the setting is ours, state 0 = not throttled
            off = PowerThrottling(1, execution_speed, 0)
            if k.SetProcessInformation(handle, power_throttling_class, ctypes.byref(off), ctypes.sizeof(off)):
                return path.value
            print(f"Fast cores: Windows refused {path.value} (error {ctypes.get_last_error()})", flush=True)
            return None
        finally:
            k.CloseHandle(handle)

    end, seen, names = time.monotonic() + args.max_hours * 3600, set(), set()
    while time.monotonic() < end:
        now = pids()
        if now is not None:
            for pid in now - seen:
                path = opt_out(pid)
                name = os.path.basename(path) if path else None
                if name and name not in names:
                    names.add(name)
                    print(f"Fast cores: on for {name}", flush=True)
            seen = now   # forget ended ones: Windows uses their numbers again
        time.sleep(POLL_SECONDS)
    return 0


if __name__ == "__main__":
    sys.exit(main())
