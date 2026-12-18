"""ESOP training bridge: runs perf-gs headless and streams it to TouchDesigner.

Usage (from the ESOP venv):
    python -m esop_bridge.train --session NAME [--snapshot-hz 10] [--stream-sh 0..3]
                                [--transport gpu --td-pid PID | --transport shm] -- <perf-gs args>
e.g.
    python -m esop_bridge.train --session demo --transport shm -- --scene datasets/tandt/train --save-ply

perf-gs's live viewer is replaced by :class:`TDViewerSession`, which implements the same
``ViewerSession`` surface the training loop calls (checkpoint / push_snapshot / pause / stop) and
talks to TouchDesigner over the protocol in :mod:`esop_bridge.shm` (v3).
"""
from __future__ import annotations

import argparse
import sys
import threading
import time

import numpy as np

from esop_bridge import shm


def pid_alive(pid: int) -> bool:
    """True while process `pid` runs (Windows: exit code still STILL_ACTIVE)."""
    if pid <= 0:
        return True
    if sys.platform == "win32":
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            code = ctypes.c_ulong()
            return bool(k32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259
        finally:
            k32.CloseHandle(h)
    import os
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _import_trainer():
    from trainer.frontend import app as app_mod
    from trainer.frontend.run_control import RunStopped
    from trainer.frontend.viewer.viewer_control import ViewerSession
    return app_mod, RunStopped, ViewerSession


app_mod, RunStopped, ViewerSession = _import_trainer()


class TDViewerSession(ViewerSession):
    """Headless ViewerSession that streams snapshots + status to TouchDesigner.

    transport "gpu": the raw parameter buffers are copied GPU->GPU into two D3D12 shared buffers
    (double-buffered) that TouchDesigner maps through CUDA: no CPU round trip at all.
    transport "shm": the same raw sections go through a readback heap into named shared memory.
    """

    def __init__(self, session: str, snapshot_hz: float, stream_sh: int, transport: str = "gpu",
                 td_pid: int = 0) -> None:
        super().__init__(None)
        self.ctl = shm.Control(session)
        self.ctl.set_ack(0)
        self.session = session
        self.min_interval = 1.0 / max(snapshot_hz, 0.1)
        self.stream_sh = stream_sh
        self.transport = transport if (transport != "gpu" or td_pid) else "shm"
        self.td_pid = td_pid
        self._last_push = 0.0
        self._busy = threading.Event()
        self._idle = threading.Event()
        self._idle.set()
        self._rb: dict = {}
        self._device = None
        self._guess = 0
        self._timing_logs = 0
        self._seq = 0  # last published snapshot
        self._snap: dict | None = None
        self._slots: list = []  # gpu: two shared buffers
        self._handles: list[int] = []
        self._gen = 0
        self._reshare = False
        self._slot_lock = threading.Lock()  # training thread and status thread both (re)share
        self._payload: shm.ShmPayload | None = None
        self.last_count = 0
        self._paused = False
        self._stop = False
        self._last_cmd = self.ctl.commands.seq()
        self._phase = "starting"
        self._status_stop = threading.Event()
        threading.Thread(target=self._status_loop, daemon=True, name="esop-status").start()

    # -- control ---------------------------------------------------------------------------------
    def _poll_commands(self) -> None:
        if self.ctl.commands.seq() == self._last_cmd:
            return
        msg = self.ctl.commands.read() or {}
        self._last_cmd = msg.get("seq", self.ctl.commands.seq())
        cmd = msg.get("cmd")
        if cmd == "pause":
            self._paused = True
        elif cmd == "resume":
            self._paused = False
        elif cmd == "stop":
            self._stop, self._paused = True, False
        elif cmd == "snapshot":
            self._last_push = 0.0  # force the next push
        elif cmd == "reshare":
            # TD lost its CUDA imports (extension reinit): duplicate the handles again, new gen.
            self._reshare = True
            self._last_push = 0.0
        if "snapshot_hz" in msg:
            self.min_interval = 1.0 / max(float(msg["snapshot_hz"]), 0.1)
        if "stream_sh" in msg:
            self.stream_sh = int(msg["stream_sh"])

    def _write_status(self) -> None:
        s = self.state.snapshot().stats
        phase = "paused" if self._paused else self._phase
        self.ctl.status.write(dict(
            phase=phase, step=s.step, total=s.total, gaussians=self.last_count or s.gaussians,
            it_per_s=s.it_per_s, loss=s.loss, psnr=s.psnr, elapsed_s=s.elapsed_s,
            sh_degree=s.sh_degree, transport=self.transport,
            # Repeated in every status: the mailbox keeps only the latest message.
            snap=self._snap, time=time.time()))

    def _status_loop(self) -> None:
        ticks = 0
        while not self._status_stop.wait(0.1):
            ticks += 1
            if ticks % 20 == 0 and not pid_alive(self.td_pid):
                # TouchDesigner is gone: stop instead of holding GPU memory forever.
                print(f"[esop] TouchDesigner (pid {self.td_pid}) exited; stopping", flush=True)
                self._stop, self._paused = True, False
            self._poll_commands()
            if self._reshare and self._slots and not self._busy.is_set():
                self._ensure_slots(self._slots[0].size)
                if self._snap is not None:
                    self._snap = dict(self._snap, handles=self._handles, gen=self._gen)
            self._write_status()

    def is_paused(self) -> bool:
        return self._paused

    def stop_requested(self) -> bool:
        return self._stop

    def clear_stop_request(self) -> None:
        self._stop = False

    def wait_while_paused(self) -> None:
        while self._paused and not self._stop:
            time.sleep(0.02)

    def wait_for_start(self) -> None:
        pass

    def set_training_active(self, active: bool = True) -> None:
        self._phase = "training" if active else "finishing"
        super().set_training_active(active)

    # -- buffers ---------------------------------------------------------------------------------
    def _readback_buffer(self, key: str, size: int):
        """Host-visible buffer reused across snapshots (grown when needed)."""
        import slangpy as spy
        buf = self._rb.get(key)
        if buf is None or buf.size < size or buf.size > 2 * size + (1 << 20):
            size = (int(size * 1.25) + 4096 + 255) // 256 * 256
            buf = self._device.create_buffer(size=size, usage=spy.BufferUsage.copy_destination,
                                             memory_type=spy.MemoryType.read_back)
            self._rb[key] = buf
        return buf

    def _ensure_slots(self, nbytes: int) -> None:
        """Two D3D12 shared buffers of at least ``nbytes``, their handles duplicated into TD."""
        import slangpy as spy
        from esop_bridge import gpu_share
        with self._slot_lock:
            self._ensure_slots_locked(nbytes, spy, gpu_share)

    def _ensure_slots_locked(self, nbytes: int, spy, gpu_share) -> None:
        grow = not self._slots or self._slots[0].size < nbytes
        if grow:
            usage = (spy.BufferUsage.shared | spy.BufferUsage.copy_destination
                     | spy.BufferUsage.copy_source)
            self._slots = [self._device.create_buffer(size=nbytes, usage=usage) for _ in range(2)]
        if grow or self._reshare:
            self._handles = [gpu_share.duplicate_handle_into(b.shared_handle.value, self.td_pid)
                             for b in self._slots]
            self._gen += 1
            self._reshare = False

    def _ensure_payload(self, nbytes: int) -> None:
        if self._payload is None or self._payload.size - shm.HEADER_BYTES < nbytes:
            if self._payload is not None:
                self._payload.close()
            self._gen += 1
            self._payload = shm.ShmPayload(f"{self.session}_{self._gen}", nbytes)

    # -- snapshots -------------------------------------------------------------------------------
    def push_snapshot(self, pipeline, force: bool = False) -> None:
        """Called on the training thread; never waits on the GPU.

        Records copies of the live raw buffers (sized from the last known count; the exact count
        is read back alongside) and submits them on perf-gs's queue. A worker thread waits for
        that submission, then publishes. Nothing is written before TD acknowledged the previous
        snapshot. ``force`` (start / end of run) waits for the worker and, briefly, for TD.
        """
        now = time.perf_counter()
        if not force and (now - self._last_push < self.min_interval or self._busy.is_set()
                          or self.ctl.ack() < self._seq):
            return
        if force:
            self._idle.wait()
            t_end = time.perf_counter() + 2.0
            while self.ctl.ack() < self._seq and time.perf_counter() < t_end:
                time.sleep(0.01)
        self._last_push = now
        self._device = pipeline.runtime.device
        buffers = pipeline.buffers
        cap = pipeline.max_splats
        guess = cap if force else min(cap, max(self._guess, 4096))
        values = buffers.primitive.values.storage
        stride = values.size // cap
        dtype = pipeline.primitives.dtype
        assert stride == dtype.itemsize, (stride, dtype.itemsize)
        sh_deg = min(self.stream_sh, pipeline.active_sh_degree) if buffers.sh_enabled else 0
        sh_coeffs = (sh_deg + 1) ** 2 - 1
        sh_store = buffers.sh.features_rest.storage if buffers.sh_enabled else None
        full_words = sh_store.size // cap // 4 if sh_store is not None else 0
        sh_words = full_words if sh_coeffs else 0
        mip = pipeline.rasterizer.config.mip_enabled
        layout = shm.Layout(guess, stride, mip, sh_words)
        # Size the payload for full capacity so it never moves while the model grows.
        cap_bytes = shm.Layout(cap, stride, mip, full_words if self.stream_sh > 0 else 0).nbytes

        batch = pipeline.runtime.command_batch("esop_snapshot")
        enc = batch.encoder
        rb_count = self._readback_buffer("count", 16)
        enc.copy_buffer(rb_count, 0, buffers.primitive.active_count.storage, 0, 4)
        sections = [("values", values, layout.values_bytes)]
        if mip:
            sections.append(("filter", buffers.primitive.filter_3d.storage, layout.filter_bytes))
        if sh_coeffs:
            sections.append(("sh", sh_store, layout.sh_bytes))
        slot = (self._seq + 1) % 2
        if self.transport == "gpu":
            self._ensure_slots(cap_bytes)
            for name, src, nbytes in sections:
                enc.copy_buffer(self._slots[slot], layout.offset(name), src, 0, nbytes)
        else:
            self._ensure_payload(cap_bytes)
            for name, src, nbytes in sections:
                enc.copy_buffer(self._readback_buffer(name, nbytes), 0, src, 0, nbytes)
        handle = pipeline.runtime.submit(batch)
        job = dict(handle=handle, guess=guess, layout=layout, sections=sections, slot=slot,
                   desc=dict(transport=self.transport, rows=layout.rows, stride=stride // 4,
                             fields=shm.record_fields(dtype), r_filter=layout.r_filter,
                             r_sh=layout.r_sh, sh_words=sh_words, sh_coeffs=sh_coeffs,
                             width=shm.WIDTH),
                   t0=now)
        self._busy.set()
        self._idle.clear()
        if force:
            self._finish(job, pipeline.runtime)
        else:
            threading.Thread(target=self._finish, args=(job, pipeline.runtime), daemon=True).start()

    def _finish(self, job, runtime) -> None:
        try:
            runtime.wait_for_submit(job["handle"])
            t_gpu = time.perf_counter()
            n = int(self._rb["count"].to_numpy().view(np.uint32)[0])
            # Next time copy a bit more than now, so growth between snapshots stays covered.
            self._guess = int(n * 1.25) + 4096
            n_ok = min(n, job["guess"])
            if n_ok == 0:
                return
            desc = dict(job["desc"], n=n_ok, total=n, gen=self._gen)
            layout = job["layout"]
            if self.transport == "gpu":
                desc.update(slot=job["slot"], handles=self._handles, slot_bytes=self._slots[0].size)
            else:
                parts = []
                for name, _src, _nbytes in job["sections"]:
                    per = {"values": layout.stride_bytes, "filter": 4, "sh": layout.sh_words * 4}[name]
                    raw = self._rb[name].to_numpy().view(np.uint8)[: n_ok * per]
                    parts.append((layout.offset(name), raw))
                self._payload.write(self._seq + 1, parts)
                desc.update(shm_name=f"{self.session}_{self._gen}", shm_bytes=self._payload.size)
            self._seq += 1
            self._snap = dict(desc, seq=self._seq)
            self.last_count = n
            self._write_status()
            if self._timing_logs < 4:
                self._timing_logs += 1
                print(f"[esop] snapshot {self.transport} n={n_ok:,}/{n:,} rows={layout.rows} "
                      f"gpu-wait {(t_gpu - job['t0']) * 1e3:.1f} ms, publish "
                      f"{(time.perf_counter() - t_gpu) * 1e3:.1f} ms", flush=True)
        finally:
            self._busy.clear()
            self._idle.set()

    def finish_training(self, pipeline) -> None:
        self._phase = "finishing"
        self.push_snapshot(pipeline, force=True)

    def hold_after_training(self, pipeline) -> None:
        self.finish_training(pipeline)
        self._phase = "done"
        # Keep the shared buffers alive until TD asks us to stop (TD may still be reading).
        while not self._stop:
            time.sleep(0.1)

    def close(self) -> None:
        self._status_stop.set()


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    own, trainer_args = (argv[: argv.index("--")], argv[argv.index("--") + 1 :]) if "--" in argv else (argv, [])
    p = argparse.ArgumentParser(prog="esop_bridge.train")
    p.add_argument("--session", required=True)
    p.add_argument("--snapshot-hz", type=float, default=10.0)
    p.add_argument("--stream-sh", type=int, default=0, help="SH degree streamed live (0..3)")
    p.add_argument("--hold", action="store_true", help="keep the final snapshot published until TD sends stop")
    p.add_argument("--transport", choices=("gpu", "shm"), default="gpu",
                   help="gpu: D3D12 shared buffers TD maps through CUDA; shm: CPU shared memory")
    p.add_argument("--td-pid", type=int, default=0, help="TouchDesigner's pid (gpu transport)")
    a = p.parse_args(own)

    if "--log-every" not in trainer_args:
        trainer_args += ["--log-every", "100"]  # loss/PSNR for TD's CHOP (one extra render per 100 it)
    if a.transport == "gpu" and sys.platform != "win32":
        a.transport = "shm"  # D3D12 -> CUDA sharing exists on Windows only
    if "--backend" not in trainer_args:
        # Windows: D3D12 (slangpy readback ~10x faster than Vulkan, and its shared buffers are what
        # CUDA, and so TouchDesigner, can import). macOS/Linux: Vulkan (MoltenVK on Apple GPUs).
        trainer_args += ["--backend", "d3d12" if sys.platform == "win32" else "vulkan"]
    if "--no-viewer" not in trainer_args:
        trainer_args.append("--no-viewer")
    args = app_mod.parse_args(trainer_args)
    app = app_mod.TrainingApplication(args)
    viewer = TDViewerSession(a.session, a.snapshot_hz, a.stream_sh, a.transport, a.td_pid)
    app.viewer = viewer  # prepare_run() keeps an existing viewer
    try:
        app.prepare_training_context()
        viewer.push_snapshot(app.pipeline, force=True)  # initial COLMAP points
        app.run_training_and_post(hold_viewer=a.hold)
        viewer._phase = "done"
        time.sleep(0.3)  # let the status thread publish "done"
    except RunStopped:
        viewer._phase = "stopped"
        time.sleep(0.3)
    finally:
        viewer.close()
        shm.remove_block(shm.ctl_tag(a.session))
        if viewer._payload is not None:
            shm.remove_block(shm.data_tag(f"{a.session}_{viewer._gen}"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
