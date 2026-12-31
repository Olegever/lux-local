"""Gives the gateway the usual share of a Windows computer.

Task Scheduler starts its tasks below the normal priority, for the processor and for the disk. On a busy computer the
gateway then waits behind everything else and answers of the dongle look late. A program may set this for itself.
"""
from __future__ import annotations

import logging
import sys

log = logging.getLogger("luxlocal.priority")

BELOW_NORMAL, IDLE, NORMAL = 0x4000, 0x40, 0x20
MEMORY_PRIORITY, MEMORY_NORMAL = 0, 5         # SetProcessInformation: ProcessMemoryPriority
IO_PRIORITY, IO_NORMAL = 33, 2                # NtSetInformationProcess: ProcessIoPriority


def normal() -> bool | None:
    """True: raised to normal. None: nothing to do. A priority above normal was somebody's choice and stays."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.GetCurrentProcess.restype = wintypes.HANDLE
    k.GetPriorityClass.argtypes, k.GetPriorityClass.restype = [wintypes.HANDLE], wintypes.DWORD
    k.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k.SetProcessInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    nt = ctypes.WinDLL("ntdll").NtSetInformationProcess
    nt.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.ULONG]
    me = k.GetCurrentProcess()
    if k.GetPriorityClass(me) not in (BELOW_NORMAL, IDLE):
        return None
    done = bool(k.SetPriorityClass(me, NORMAL))
    memory, io = wintypes.ULONG(MEMORY_NORMAL), wintypes.ULONG(IO_NORMAL)
    memory_ok = bool(k.SetProcessInformation(me, MEMORY_PRIORITY, ctypes.byref(memory), ctypes.sizeof(memory)))
    io_ok = nt(me, IO_PRIORITY, ctypes.byref(io), ctypes.sizeof(io)) == 0
    log.info("priority raised from below normal: processor %s, memory %s, disk %s", *("yes" if x else "no" for x in (done, memory_ok, io_ok)))
    return done and memory_ok and io_ok
