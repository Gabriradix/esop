"""Cross-process test of esop_bridge.gpu_share without TouchDesigner.

    python bridge/tools/gpu_share_test.py          # consumer: spawns the producer, imports, checks

The producer (slangpy, D3D12) fills a shared buffer with 0..N-1 and duplicates its handle into
the consumer; the consumer maps it through CUDA and reads it back.
"""
import os
import subprocess
import sys
import tempfile
import time

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from esop_bridge import gpu_share  # noqa: E402

N = 1 << 20
_MSG = os.path.join(tempfile.gettempdir(), "esop_gpu_share_test.txt")


def producer(target_pid: int) -> None:
    import slangpy as spy
    dev = spy.Device(type=spy.DeviceType.d3d12)
    buf = dev.create_buffer(size=N * 4, usage=spy.BufferUsage.shared | spy.BufferUsage.copy_destination
                            | spy.BufferUsage.copy_source | spy.BufferUsage.unordered_access)
    buf.copy_from_numpy(np.arange(N, dtype=np.float32))
    dev.wait_for_idle()
    with open(_MSG + ".tmp", "w") as f:
        f.write(str(gpu_share.duplicate_handle_into(buf.shared_handle.value, target_pid)))
    os.replace(_MSG + ".tmp", _MSG)
    while os.path.exists(_MSG):  # keep the buffer alive until the consumer is done
        time.sleep(0.05)


def consumer() -> None:
    if os.path.exists(_MSG):
        os.remove(_MSG)
    # slangpy's D3D12 device breaks a piped stdout in the child, so the handle comes back in a file.
    p = subprocess.Popen([sys.executable, __file__, "--producer", str(os.getpid())])
    while not os.path.exists(_MSG):
        time.sleep(0.05)
    handle = int(open(_MSG).read())
    imp = gpu_share.CudaImportedBuffer(handle, N * 4)
    head = np.frombuffer(imp.read(0, 64), np.float32)
    tail = np.frombuffer(imp.read(N * 4 - 16, 16), np.float32)
    os.remove(_MSG)
    p.wait()
    print("ptr", hex(imp.ptr), "head", head[:4], "tail", tail)
    assert np.array_equal(head, np.arange(16, dtype=np.float32)) and tail[-1] == N - 1
    imp.close()
    print("OK")


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--producer":
        producer(int(sys.argv[2]))
    else:
        consumer()
