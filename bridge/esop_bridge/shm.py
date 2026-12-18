"""ESOP trainer <-> TouchDesigner protocol v3.

Pure stdlib + numpy so the same file imports in the trainer venv and in TouchDesigner.

Shared blocks are opened with :func:`open_block`: named shared memory on Windows, a memory-mapped
file under the temp folder elsewhere (macOS/Linux; both processes map the same page cache).

Control block ``ESOP_<name>_ctl`` (CTL_SIZE bytes):
    [0:CTL_HALF)            TD -> trainer commands  {"seq": n, "cmd": "pause"|"resume"|"stop"|...}
    [CTL_HALF:ACK_OFFSET)   trainer -> TD status    {"phase", "step", ..., "snap": {...}}
    [ACK_OFFSET:CTL_SIZE)   u64: the last snapshot seq TouchDesigner has consumed
    Each mailbox: u32 seq | u32 length | utf-8 JSON bytes (latest message wins).

Snapshots carry the trainer's RAW parameter buffers, unconverted (activations happen on the GPU
in TouchDesigner's decoder). The payload is an RGBA32F image WIDTH texels wide; every section
starts on a new row so the decoder addresses it with small row numbers:

    rows [0, r_sh) ...   section "values": n records of perf-gs Gaussian3D, `stride` floats each,
                         fields at float offsets mean(3) log_scale(3) rot_quat(4, w-first)
                         opacity(1, logit) sh0(3, f_dc)
    rows [r_filter, ..)  filter3d: 1 float per splat (Mip-Splatting), only if r_filter >= 0
    rows [r_sh, ..)      higher-order SH: sh_words uint32 per splat, two fp16 per word (low half
                         first), coefficient-major rgb interleaved (half 3k+c = coeff k, channel c)

The `snap` descriptor in the status says where the payload of snapshot `seq` is:
    transport "gpu": a D3D12 shared buffer (slot 0/1, NT handles duplicated into TD's process,
                     see gpu_share.py), re-sent whenever `gen` changes.
    transport "shm": the named block ``ESOP_<name>_data``: HEADER_BYTES header then the image.
The trainer never overwrites a payload TouchDesigner has not acknowledged (ACK), so a reader
never sees a torn snapshot; the gpu transport double-buffers so TD's CUDA copy of the previous
slot can still be in flight while the next one is written.
"""
from __future__ import annotations

import json
import mmap
import os
import struct
import sys
import tempfile
import threading

import numpy as np

MAGIC = b"ESOP"
VERSION = 3
HEADER_BYTES = 64
HEADER_FMT = "<4sIQ"  # magic, version, seq (shm transport payload header)
CTL_SIZE = 8192
CTL_HALF = CTL_SIZE // 2
ACK_OFFSET = CTL_SIZE - 8
WIDTH = 4096
ROW_BYTES = WIDTH * 16
SH_C0 = 0.28209479177387814


def ctl_tag(name: str) -> str:
    return f"ESOP_{name}_ctl"


def data_tag(name: str) -> str:
    return f"ESOP_{name}_data"


def block_dir() -> str:
    """Where the non-Windows blocks live (one file per block)."""
    d = os.path.join(tempfile.gettempdir(), "esop_shm")
    os.makedirs(d, exist_ok=True)
    return d


def _named_blocks() -> bool:
    # ESOP_SHM_FILES=1 forces the file-backed blocks on Windows too (tests the macOS path).
    return sys.platform == "win32" and not os.environ.get("ESOP_SHM_FILES")


def open_block(tag: str, size: int) -> mmap.mmap:
    """Create or open the shared block ``tag`` of ``size`` bytes (both sides call this)."""
    if _named_blocks():
        return mmap.mmap(-1, size, tagname=tag)
    path = os.path.join(block_dir(), tag)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if os.fstat(fd).st_size < size:
            os.ftruncate(fd, size)
        return mmap.mmap(fd, size)
    finally:
        os.close(fd)


def remove_block(tag: str) -> None:
    """Delete a file-backed block (open mappings stay valid). No-op for named blocks."""
    if not _named_blocks():
        try:
            os.remove(os.path.join(block_dir(), tag))
        except OSError:
            pass


def rows_for(nbytes: int) -> int:
    return -(-nbytes // ROW_BYTES)


class Layout:
    """Where each raw section of a snapshot of `count` splats lives (rows of the payload image)."""

    def __init__(self, count: int, stride_bytes: int, mip: bool, sh_words: int) -> None:
        self.count = count
        self.stride_bytes = stride_bytes
        self.sh_words = sh_words
        self.values_bytes = count * stride_bytes
        self.filter_bytes = count * 4 if mip else 0
        self.sh_bytes = count * sh_words * 4
        self.r_filter = rows_for(self.values_bytes) if mip else -1
        self.r_sh = rows_for(self.values_bytes) + rows_for(self.filter_bytes) if sh_words else -1
        self.rows = max(1, rows_for(self.values_bytes) + rows_for(self.filter_bytes)
                        + rows_for(self.sh_bytes))

    @property
    def nbytes(self) -> int:
        return self.rows * ROW_BYTES

    def offset(self, section: str) -> int:
        return {"values": 0, "filter": self.r_filter * ROW_BYTES, "sh": self.r_sh * ROW_BYTES}[section]


def record_fields(dtype: np.dtype) -> dict:
    """Float offsets of the Gaussian3D fields the decoder reads."""
    return {name: dtype.fields[name][1] // 4
            for name in ("mean", "log_scale", "rot_quat", "opacity", "sh0")}


class Mailbox:
    """One JSON slot inside the control block."""

    def __init__(self, buf: mmap.mmap, offset: int, limit: int) -> None:
        self._buf, self._off, self._limit = buf, offset, limit
        self._lock = threading.Lock()

    def write(self, payload: dict) -> int:
        with self._lock:
            seq = self.seq() + 1
            body = json.dumps(dict(payload, seq=seq)).encode()
            if len(body) > self._limit - 8:
                raise ValueError(f"mailbox message too long ({len(body)} bytes)")
            self._buf[self._off + 8 : self._off + 8 + len(body)] = body
            self._buf[self._off : self._off + 8] = struct.pack("<II", seq, len(body))
            return seq

    def seq(self) -> int:
        return struct.unpack_from("<I", self._buf, self._off)[0]

    def read(self) -> dict | None:
        seq, length = struct.unpack_from("<II", self._buf, self._off)
        if seq == 0 or length == 0:
            return None
        try:
            return json.loads(bytes(self._buf[self._off + 8 : self._off + 8 + length]))
        except ValueError:
            return None


class Control:
    def __init__(self, name: str) -> None:
        self.mm = open_block(ctl_tag(name), CTL_SIZE)
        self.commands = Mailbox(self.mm, 0, CTL_HALF)
        self.status = Mailbox(self.mm, CTL_HALF, ACK_OFFSET - CTL_HALF)

    def ack(self) -> int:
        return struct.unpack_from("<Q", self.mm, ACK_OFFSET)[0]

    def set_ack(self, seq: int) -> None:
        struct.pack_into("<Q", self.mm, ACK_OFFSET, seq)

    def close(self) -> None:
        self.mm.close()


class ShmPayload:
    """shm transport: one named block holding the latest payload image (header + rows)."""

    def __init__(self, name: str, nbytes: int) -> None:
        self.size = HEADER_BYTES + nbytes
        self.mm = open_block(data_tag(name), self.size)

    def write(self, seq: int, sections: list[tuple[int, np.ndarray]]) -> None:
        """sections: (byte offset in the image, raw bytes as a numpy array)."""
        for off, arr in sections:
            raw = np.ascontiguousarray(arr).view(np.uint8).reshape(-1)
            dst = np.frombuffer(self.mm, np.uint8, count=raw.size, offset=HEADER_BYTES + off)
            dst[:] = raw
            del dst
        struct.pack_into(HEADER_FMT, self.mm, 0, MAGIC, VERSION, seq)

    def read(self, seq: int, rows: int) -> np.ndarray | None:
        magic, version, have = struct.unpack_from(HEADER_FMT, self.mm, 0)
        if magic != MAGIC or version != VERSION or have != seq:
            return None
        img = np.frombuffer(self.mm, np.float32, count=rows * WIDTH * 4, offset=HEADER_BYTES)
        return img.reshape(rows, WIDTH, 4).copy()

    def close(self) -> None:
        self.mm.close()
