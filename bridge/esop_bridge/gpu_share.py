"""ESOP GPU sharing: a D3D12 buffer made in the trainer, read by TouchDesigner through CUDA.

Stdlib-only (ctypes), so it imports both in the trainer venv and inside TouchDesigner.

Trainer side
    The trainer allocates a slangpy buffer with ``BufferUsage.shared`` (D3D12 committed resource
    with an NT shared handle). NT handles are per process, so :func:`duplicate_handle_into` copies
    the handle into the TouchDesigner process (TD passes its pid on the command line) and the
    resulting value travels to TD in the status mailbox.

TouchDesigner side
    :class:`CudaImportedBuffer` imports that handle with the CUDA driver API (nvcuda.dll, which
    ships with the NVIDIA driver: no CUDA toolkit needed) and maps it as a device pointer in the
    device's primary context, the one TouchDesigner's CUDA interop uses. ``scriptTOP.copyCUDAMemory``
    then copies it straight into a TOP: the snapshot never touches the CPU.
"""
from __future__ import annotations

import ctypes
import sys

AVAILABLE = sys.platform == "win32"  # D3D12 shared handles + nvcuda.dll: Windows + NVIDIA only
if AVAILABLE:
    from ctypes import wintypes

# --------------------------------------------------------------------------------------------
# Trainer side
# --------------------------------------------------------------------------------------------
_PROCESS_DUP_HANDLE = 0x0040
_DUPLICATE_SAME_ACCESS = 0x0002


def duplicate_handle_into(handle: int, target_pid: int) -> int:
    """Duplicate an NT handle of this process into ``target_pid``; returns its value there."""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.DuplicateHandle.argtypes = [wintypes.HANDLE, wintypes.HANDLE, wintypes.HANDLE,
                                    ctypes.POINTER(wintypes.HANDLE), wintypes.DWORD,
                                    wintypes.BOOL, wintypes.DWORD]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    target = k32.OpenProcess(_PROCESS_DUP_HANDLE, False, target_pid)
    if not target:
        raise OSError(ctypes.get_last_error(), f"OpenProcess({target_pid}) failed")
    try:
        out = wintypes.HANDLE()
        if not k32.DuplicateHandle(k32.GetCurrentProcess(), wintypes.HANDLE(handle), target,
                                   ctypes.byref(out), 0, False, _DUPLICATE_SAME_ACCESS):
            raise OSError(ctypes.get_last_error(), "DuplicateHandle failed")
        return int(out.value)
    finally:
        k32.CloseHandle(target)


def close_handle(handle: int) -> None:
    ctypes.WinDLL("kernel32").CloseHandle(ctypes.c_void_p(handle))


# --------------------------------------------------------------------------------------------
# TouchDesigner side: CUDA driver API through ctypes
# --------------------------------------------------------------------------------------------
CU_EXTERNAL_MEMORY_HANDLE_TYPE_D3D12_RESOURCE = 5
CUDA_EXTERNAL_MEMORY_DEDICATED = 0x1
ALLOC_GRANULARITY = 64 * 1024  # D3D12 committed resources are 64 KB aligned


class _Win32Handle(ctypes.Structure):
    _fields_ = [("handle", ctypes.c_void_p), ("name", ctypes.c_void_p)]


class _HandleUnion(ctypes.Union):
    _fields_ = [("fd", ctypes.c_int), ("win32", _Win32Handle), ("nvSciBufObject", ctypes.c_void_p)]


class _ExtMemHandleDesc(ctypes.Structure):
    _fields_ = [("type", ctypes.c_uint), ("handle", _HandleUnion), ("size", ctypes.c_ulonglong),
                ("flags", ctypes.c_uint), ("reserved", ctypes.c_uint * 16)]


class _ExtMemBufferDesc(ctypes.Structure):
    _fields_ = [("offset", ctypes.c_ulonglong), ("size", ctypes.c_ulonglong),
                ("flags", ctypes.c_uint), ("reserved", ctypes.c_uint * 16)]


class CudaError(RuntimeError):
    pass


def cuda_available() -> bool:
    """True if this process can import trainer buffers (Windows, NVIDIA driver with nvcuda.dll)."""
    if not AVAILABLE:
        return False
    try:
        _driver()
        return True
    except (OSError, CudaError):
        return False


_cu = None


def _driver():
    global _cu
    if _cu is None:
        cu = ctypes.WinDLL("nvcuda.dll")
        P, U, ULL = ctypes.c_void_p, ctypes.c_uint, ctypes.c_ulonglong
        sig = {
            "cuInit": [U],
            "cuDeviceGet": [ctypes.POINTER(ctypes.c_int), ctypes.c_int],
            "cuDevicePrimaryCtxRetain": [ctypes.POINTER(P), ctypes.c_int],
            "cuCtxPushCurrent_v2": [P],
            "cuCtxPopCurrent_v2": [ctypes.POINTER(P)],
            "cuImportExternalMemory": [ctypes.POINTER(P), ctypes.POINTER(_ExtMemHandleDesc)],
            "cuExternalMemoryGetMappedBuffer": [ctypes.POINTER(ULL), P,
                                                ctypes.POINTER(_ExtMemBufferDesc)],
            "cuDestroyExternalMemory": [P],
            "cuMemFree_v2": [ULL],
            "cuMemcpyDtoH_v2": [P, ULL, ctypes.c_size_t],
            "cuGetErrorName": [ctypes.c_int, ctypes.POINTER(ctypes.c_char_p)],
        }
        for name, args in sig.items():
            fn = getattr(cu, name)
            fn.argtypes, fn.restype = args, ctypes.c_int
        _check(cu, cu.cuInit(0), "cuInit")
        _cu = cu
    return _cu


def _check(cu, rc: int, what: str) -> None:
    if rc != 0:
        name = ctypes.c_char_p()
        cu.cuGetErrorName(rc, ctypes.byref(name))
        raise CudaError(f"{what} failed: {rc} {name.value.decode() if name.value else ''}")


class _PrimaryContext:
    """Push the device's primary context (shared with the CUDA runtime) for a block of calls."""

    def __init__(self, device: int = 0) -> None:
        cu = _driver()
        dev = ctypes.c_int()
        _check(cu, cu.cuDeviceGet(ctypes.byref(dev), device), "cuDeviceGet")
        self.ctx = ctypes.c_void_p()
        _check(cu, cu.cuDevicePrimaryCtxRetain(ctypes.byref(self.ctx), dev), "cuDevicePrimaryCtxRetain")

    def __enter__(self):
        _check(_driver(), _driver().cuCtxPushCurrent_v2(self.ctx), "cuCtxPushCurrent")
        return self

    def __exit__(self, *exc):
        _driver().cuCtxPopCurrent_v2(ctypes.byref(ctypes.c_void_p()))


class CudaImportedBuffer:
    """A D3D12 shared buffer (NT handle valid in *this* process) mapped as a CUDA device pointer."""

    def __init__(self, handle: int, size: int, device: int = 0) -> None:
        cu = _driver()
        self._ctx = _PrimaryContext(device)
        self.size = size
        alloc = -(-size // ALLOC_GRANULARITY) * ALLOC_GRANULARITY
        desc = _ExtMemHandleDesc()
        desc.type = CU_EXTERNAL_MEMORY_HANDLE_TYPE_D3D12_RESOURCE
        desc.handle.win32.handle = handle
        desc.size = alloc
        desc.flags = CUDA_EXTERNAL_MEMORY_DEDICATED
        self._ext = ctypes.c_void_p()
        with self._ctx:
            _check(cu, cu.cuImportExternalMemory(ctypes.byref(self._ext), ctypes.byref(desc)),
                   "cuImportExternalMemory")
            bdesc = _ExtMemBufferDesc(offset=0, size=size, flags=0)
            ptr = ctypes.c_ulonglong()
            _check(cu, cu.cuExternalMemoryGetMappedBuffer(ctypes.byref(ptr), self._ext,
                                                          ctypes.byref(bdesc)),
                   "cuExternalMemoryGetMappedBuffer")
        self.ptr = int(ptr.value)
        # The import holds its own reference to the memory, so the NT handle can go now.
        close_handle(handle)

    def read(self, offset: int, nbytes: int) -> bytes:
        """Device -> host copy (diagnostics / tests only)."""
        buf = ctypes.create_string_buffer(nbytes)
        with self._ctx:
            _check(_driver(), _driver().cuMemcpyDtoH_v2(buf, self.ptr + offset, nbytes), "cuMemcpyDtoH")
        return buf.raw

    def close(self) -> None:
        if self._ext:
            cu = _driver()
            with self._ctx:
                cu.cuMemFree_v2(self.ptr)
                cu.cuDestroyExternalMemory(self._ext)
            self._ext = ctypes.c_void_p()
            self.ptr = 0

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass
