"""Stand-in for TouchDesigner: watch an ESOP training session, pause/resume it, verify snapshots.

    python bridge/tools/smoke_client.py SESSION [--seconds 300]

Start the trainer with --td-pid <this process's pid> for the gpu transport; this client prints
its pid first and waits for the trainer's control block. Every snapshot is read the way TD reads
it (CUDA import for gpu, named block for shm), checked, then acknowledged.
"""
import argparse
import os
import sys
import time

import numpy as np

sys.path.insert(0, __file__.rsplit("tools", 1)[0])
from esop_bridge import gpu_share, shm  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("session")
ap.add_argument("--seconds", type=float, default=300)
ap.add_argument("--no-pause", action="store_true")
a = ap.parse_args()
print("pid", os.getpid(), flush=True)

ctl = shm.Control(a.session)
imports: dict = {}   # gen -> [CudaImportedBuffer, CudaImportedBuffer]
payloads: dict = {}  # shm name -> ShmPayload
t0 = time.time()
paused_once = a.no_pause
last_status = None
acked = 0
snaps = 0
copy_ms = []


def payload_bytes(snap) -> bytes | None:
    nbytes = snap["rows"] * shm.ROW_BYTES
    if snap["transport"] == "gpu":
        if snap["gen"] not in imports:
            imports[snap["gen"]] = [gpu_share.CudaImportedBuffer(h, snap["slot_bytes"])
                                    for h in snap["handles"]]
        return imports[snap["gen"]][snap["slot"]].read(0, nbytes)
    name = snap["shm_name"]
    if name not in payloads:
        payloads[name] = shm.ShmPayload(name, snap["shm_bytes"] - shm.HEADER_BYTES)
    img = payloads[name].read(snap["seq"], snap["rows"])
    return None if img is None else img.tobytes()


def check(snap, raw: bytes) -> str:
    f = np.frombuffer(raw, np.float32)
    n, s, fl = snap["n"], snap["stride"], snap["fields"]
    rec = f[: n * s].reshape(n, s)
    mean = rec[:, fl["mean"]: fl["mean"] + 3]
    q = rec[:, fl["rot_quat"]: fl["rot_quat"] + 4]
    op = 1 / (1 + np.exp(-rec[:, fl["opacity"]]))
    msg = (f"n={n:,} mean[{mean.min():.2f},{mean.max():.2f}] opac[{op.min():.3f},{op.max():.3f}] "
           f"|q|[{np.linalg.norm(q, axis=1).min():.2f},{np.linalg.norm(q, axis=1).max():.2f}]")
    assert np.isfinite(mean).all(), "non-finite means"
    if snap["r_filter"] >= 0:
        f3 = f[snap["r_filter"] * shm.WIDTH * 4:][:n]
        msg += f" f3d[{f3.min():.4f},{f3.max():.4f}]"
    if snap["r_sh"] >= 0:
        words = np.frombuffer(raw, np.uint32)[snap["r_sh"] * shm.WIDTH * 4:][: n * snap["sh_words"]]
        halves = words.view(np.float16).reshape(n, -1)[:, : 3 * snap["sh_coeffs"]].astype(np.float32)
        msg += f" sh[{halves.min():.2f},{halves.max():.2f}]"
    return msg


while time.time() - t0 < a.seconds:
    st = ctl.status.read()
    if st:
        last_status = st
        snap = st.get("snap")
        if snap and snap["seq"] > acked:
            tc = time.perf_counter()
            raw = payload_bytes(snap)
            if raw is not None:
                copy_ms.append((time.perf_counter() - tc) * 1e3)
                ctl.set_ack(snap["seq"])
                acked = snap["seq"]
                snaps += 1
                if snaps % 10 == 1:
                    print(f"snap {snap['transport']} seq={snap['seq']} {check(snap, raw)} | step="
                          f"{st.get('step')} it/s={st.get('it_per_s') or 0:.1f} phase={st.get('phase')}",
                          flush=True)
    if last_status and not paused_once and last_status.get("step", 0) > 500:
        ctl.commands.write({"cmd": "pause"})
        time.sleep(2.0)
        s1 = ctl.status.read()["step"]
        time.sleep(1.0)
        s2 = ctl.status.read()["step"]
        print(f"paused: step {s1} -> {s2} phase={ctl.status.read()['phase']}", flush=True)
        ctl.commands.write({"cmd": "resume"})
        paused_once = True
    if last_status and last_status.get("phase") in ("done", "stopped"):
        break
    time.sleep(0.01)
print("final status:", {k: v for k, v in (last_status or {}).items() if k != "snap"})
print(f"snapshots: {snaps}  read ms median {np.median(copy_ms) if copy_ms else 0:.1f}")
if last_status and last_status.get("phase") == "done":
    ctl.commands.write({"cmd": "stop"})
