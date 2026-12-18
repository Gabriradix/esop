"""ESOP alignment bridge: photos -> a COLMAP dataset that esop_train (perf-gs) can train on.

    python -m esop_bridge.align --images DIR --out DATASET [--engine spirula|colmap]
                                [--quality low|medium|high|extreme] [--session NAME] ...
    python -m esop_bridge.align --video FILE --out DATASET [--sample-fps 2] [--max-frames 300] ...

Steps
  0. video input only: sample the frames into DATASET/_video_frames (replaced on every run).
     They are ordered, so SfM runs with sequential matching (--sequence).
  1. structure from motion with an external engine, into DATASET/_sfm:
       spirula  `spirula sfm auto` (harry7557558/spirula-studio, GPL-3.0, run as a separate binary)
       colmap   feature_extractor + matcher + mapper (fallback)
  2. pick the largest model, then UNDISTORT: perf-gs reads PINHOLE cameras only, so every
     distorted camera (OPENCV, RADIAL, fisheye, ...) is remapped to a pinhole one with OpenCV
     (like `colmap image_undistorter`: all output pixels valid, 2D observations moved too).
  3. RE-GAUGE: Spirula writes its models upright with Z up. ESOP's convention for COLMAP data is
     COLMAP/INRIA's Y-down, so the world is rotated +90 deg about X; everything downstream
     (esop_train's live view, esop_splat_in's "auto" up axis for the trained PLY) then stands up.
  4. write DATASET/images, DATASET/sparse/0, DATASET/esop_align.json and two preview PLYs in
     TouchDesigner's Y-up frame (preview_points.ply: sparse cloud with colour;
     preview_cameras.ply: camera centres, normal = viewing direction).

With --session the progress goes to TouchDesigner through the ESOP control block (shm.py):
status {phase, stage, progress, message, registered, images, points, reproj_px, videoprogress,
frames}; command "stop". During video extraction phase is "video" and progress follows
videoprogress; progress restarts from 0 when SfM begins.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from esop_bridge import colmap_io as cio

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".exr", ".webp"}
STAGES = {"extract": (0.0, 0.15), "match": (0.15, 0.35), "map": (0.35, 0.85),
          "undistort": (0.85, 0.98), "done": (1.0, 1.0)}
# world rotation applied to Z-up models so they follow COLMAP's Y-down convention
_ZUP_TO_COLMAP = np.array([[1.0, 0, 0], [0, 0, -1], [0, 1, 0]])
# COLMAP/INRIA Y-down -> TouchDesigner Y-up (180 deg about X), same as ESOP's "flipyz"
_COLMAP_TO_TD = np.diag([1.0, -1.0, -1.0])
VIDEO_FRAMES_DIR = "_video_frames"  # inside the dataset
VIDEO_SOURCE_FILE = "video_source.json"  # inside _sfm: what a video model was built from


class Reporter:
    """Status to TouchDesigner (control block) and to stdout (the log file)."""

    def __init__(self, session: str | None) -> None:
        self.ctl = None
        if session:
            from esop_bridge import shm
            self.ctl = shm.Control(session)
            self._last_cmd = self.ctl.commands.seq()
        self.state = dict(phase="starting", stage="", progress=0.0, message="", registered=0,
                          images=0, points=0, reproj_px=0.0, dataset="", videoprogress=0.0,
                          frames=0)
        self._t = 0.0
        self._stopped = False

    def update(self, force: bool = False, **kw) -> None:
        self.state.update(kw)
        now = time.time()
        if self.ctl is not None and (force or now - self._t > 0.1):
            self._t = now
            self.ctl.status.write(dict(self.state, time=now))

    def stage(self, name: str, frac: float = 0.0, **kw) -> None:
        a, b = STAGES[name]
        self.update(stage=name, progress=round(a + (b - a) * min(max(frac, 0.0), 1.0), 4), **kw)

    def stop_requested(self) -> bool:
        """Latched: once "stop" was seen every later check is True."""
        if self._stopped:
            return True
        if self.ctl is None or self.ctl.commands.seq() == self._last_cmd:
            return False
        msg = self.ctl.commands.read() or {}
        self._last_cmd = msg.get("seq", self._last_cmd)
        self._stopped = msg.get("cmd") == "stop"
        return self._stopped

    def check_stop(self) -> None:
        if self.stop_requested():
            raise Stopped()


class Stopped(Exception):
    pass


# cv2.imread / cv2.imwrite fail silently on non-ASCII paths on Windows: use Python's file I/O.
def _imread(path: Path):
    import cv2
    data = np.fromfile(str(path), np.uint8)
    return cv2.imdecode(data, cv2.IMREAD_UNCHANGED) if data.size else None


def _imwrite(path: Path, image) -> None:
    import cv2
    ok, data = cv2.imencode(path.suffix, image, [cv2.IMWRITE_JPEG_QUALITY, 95])
    if not ok:
        raise IOError(f"cannot encode {path}")
    path.write_bytes(data.tobytes())


def extract_video(video: Path, out: Path, sample_fps: float, max_frames: int,
                  rep: Reporter) -> Path:
    """Sample a video into out/_video_frames, replacing the frames of any earlier run."""
    import cv2

    if not math.isfinite(sample_fps) or sample_fps <= 0:
        raise ValueError("sample FPS must be a positive finite number")
    if max_frames < 0:
        raise ValueError("max frames must be zero (unlimited) or positive")
    if not video.is_file():
        raise FileNotFoundError(f"video not found: {video}")
    capture = cv2.VideoCapture(str(video))
    try:
        if not capture.isOpened():
            raise ValueError(f"cannot open video: {video}")
        fps = float(capture.get(cv2.CAP_PROP_FPS))
        if not math.isfinite(fps) or fps <= 0:
            raise ValueError("video does not report a valid frame rate")
        total = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
        # Never duplicate frames when requested sampling exceeds the source FPS.
        stride = max(1.0, fps / sample_fps)
        expected = max(1, math.ceil(total / stride)) if total > 0 else 0
        if max_frames:
            expected = min(expected, max_frames) if expected else max_frames
        frames = out / VIDEO_FRAMES_DIR
        frames.mkdir(parents=True, exist_ok=True)
        for old in frames.glob("frame_*.jpg"):  # only files this function writes
            old.unlink()
        rep.update(phase="video", stage="video_extract", progress=0.0,
                   videoprogress=0.0, frames=0, message="Extracting video frames", force=True)
        index, saved, next_index = 0, 0, 0.0
        truncated = False
        while True:
            rep.check_stop()
            ok, frame = capture.read()
            if not ok:
                break
            if index >= round(next_index):
                _imwrite(frames / f"frame_{saved:06d}.jpg", frame)
                saved += 1
                fraction = min(saved / expected, 1.0) if expected else 0.0
                rep.update(progress=fraction, videoprogress=fraction, frames=saved,
                           images=saved, message=f"Extracted {saved} video frames")
                next_index += stride
                if max_frames and saved >= max_frames:
                    # would a later frame have been sampled?
                    truncated = total > 0 and round(next_index) < total
                    break
            index += 1
        if saved < 2:
            raise ValueError("video sampling produced fewer than two images; increase sample FPS or video length")
        message = f"Extracted {saved} video frames"
        if truncated:
            message += f" (max frames reached: only the first {(index + 1) / fps:.0f} s used)"
        rep.update(progress=1.0, videoprogress=1.0, frames=saved, images=saved,
                   message=message, force=True)
        print(f"[video] {message} -> {frames}", flush=True)
        return frames
    finally:
        capture.release()


def video_signature(video: Path, sample_fps: float, max_frames: int) -> dict:
    """Identifies the frames a video run produces (decides whether --reuse-sfm still applies)."""
    st = video.stat()
    return dict(video=str(video.resolve()), size=st.st_size, mtime_ns=st.st_mtime_ns,
                sample_fps=sample_fps, max_frames=max_frames)


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


# ------------------------------------------------------------------------------- engines
def _stream(cmd: list[str], rep: Reporter, on_line) -> int:
    print("[align] $", " ".join(f'"{c}"' if " " in c else c for c in cmd), flush=True)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            bufsize=1, errors="replace", stdin=subprocess.DEVNULL,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    stop = threading.Event()

    def watch():
        while proc.poll() is None and not stop.wait(0.2):
            if rep.stop_requested():
                proc.terminate()
                stop.set()

    threading.Thread(target=watch, daemon=True).start()
    assert proc.stdout is not None
    for line in proc.stdout:
        line = line.rstrip()
        print(line, flush=True)
        if line:
            on_line(line)
    rc = proc.wait()
    if stop.is_set():
        raise Stopped()
    stop.set()
    return rc


_RX = {
    "extract": re.compile(r"^\[extract\]\s+(\d+)/(\d+)\s"),
    "match": re.compile(r"^\[match\]\s+(\d+)/(\d+) pairs matched"),
    "map": re.compile(r"images in the model: (\d+)"),
    "models": re.compile(r"covering (\d+)/(\d+) distinct images"),
    "reproj": re.compile(r"Reprojection error: mean ([\d.]+) px"),
    "points": re.compile(r"Points: (\d+)"),
}


def run_spirula(exe: str, images: Path, ws: Path, a, rep: Reporter) -> int:
    total = [0]

    def on_line(line: str) -> None:
        m = _RX["extract"].search(line)
        if m:
            total[0] = int(m.group(2))
            rep.stage("extract", int(m.group(1)) / total[0], images=total[0], message=line[10:].strip())
            return
        m = _RX["match"].search(line)
        if m:
            rep.stage("match", int(m.group(1)) / max(int(m.group(2)), 1), message=line[10:].strip())
            return
        m = _RX["map"].search(line)
        if m:
            k = int(m.group(1))
            rep.stage("map", k / max(total[0], 1), registered=k, message=line[10:].strip())
            return
        m = _RX["models"].search(line)
        if m:
            rep.update(registered=int(m.group(1)), images=int(m.group(2)))
        m = _RX["reproj"].search(line)
        if m:
            rep.update(reproj_px=float(m.group(1)))
        if line.startswith("[run]") and "RESULT" in line:
            rep.update(message=line[5:].strip(), force=True)

    # ESOP's own build is the standalone tool (`spirula-sfm auto`); a Spirula Studio release
    # bundles it as a subcommand (`spirula sfm auto`).
    sub = ["auto"] if Path(exe).stem.lower() == "spirula-sfm" else ["sfm", "auto"]
    cmd = [exe, *sub, str(images), "-o", str(ws), "--quality", a.quality]
    if a.camera_model != "auto":
        cmd += ["--camera-model", a.camera_model]
    if a.sequence:
        cmd += ["--sequence", "."]
    cmd += a.extra
    rep.stage("extract", 0.0, message="spirula sfm auto")
    return _stream(cmd, rep, on_line)


def run_colmap(exe: str, images: Path, ws: Path, a, rep: Reporter) -> int:
    db = ws / "database.db"
    if db.exists():
        db.unlink()
    model = {"auto": "OPENCV", "pinhole": "PINHOLE", "opencv": "OPENCV",
             "opencv-fisheye": "OPENCV_FISHEYE", "radial": "RADIAL"}.get(a.camera_model, "OPENCV")
    count = sum(1 for p in images.iterdir() if p.suffix.lower() in IMAGE_EXTS)
    rep.update(images=count)
    steps = [
        ("extract", [exe, "feature_extractor", "--database_path", str(db), "--image_path", str(images),
                     "--ImageReader.single_camera", "1", "--ImageReader.camera_model", model]),
        ("match", [exe, "sequential_matcher" if a.sequence else "exhaustive_matcher",
                   "--database_path", str(db)]),
        ("map", [exe, "mapper", "--database_path", str(db), "--image_path", str(images),
                 "--output_path", str(ws / "sparse")]),
    ]
    (ws / "sparse").mkdir(parents=True, exist_ok=True)
    rx_reg = re.compile(r"Registering image #\d+ \((\d+)\)")
    for stage, cmd in steps:
        rep.stage(stage, 0.0, message=f"colmap {cmd[1]}")

        def on_line(line: str, stage=stage) -> None:
            m = rx_reg.search(line)
            if m:
                rep.stage("map", int(m.group(1)) / max(count, 1), registered=int(m.group(1)))
            elif stage != "map":
                m2 = re.search(r"Processed file \[(\d+)/(\d+)\]|Matching block \[(\d+)/(\d+)", line)
                if m2:
                    i, n = [int(g) for g in m2.groups() if g is not None]
                    rep.stage(stage, i / max(n, 1), message=line.strip()[-80:])
        rc = _stream(cmd + a.extra if stage == "map" else cmd, rep, on_line)
        if rc != 0:
            return rc
    return 0


def platform_tag() -> str:
    import platform
    mach = platform.machine().lower()
    arch = {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(mach, mach)
    return {"win32": "windows", "darwin": "macos"}.get(sys.platform, sys.platform) + "-" + arch


def find_engine(name: str, path: str) -> str:
    """Explicit path, then ESOP's own build (bin/<platform>/), then PATH, then a release copy."""
    if path and Path(path).is_file():
        return path
    root = Path(__file__).resolve().parents[2]
    ext = ".exe" if sys.platform == "win32" else ""
    if name == "spirula":
        own = root / "bin" / platform_tag() / f"spirula-sfm{ext}"
        if own.is_file():
            return str(own)
    found = shutil.which(path or name) or shutil.which(name)
    if not found and name == "spirula":
        bundled = sorted(root.glob(f"third_party/spirula/*/spirula{ext}"))
        found = str(bundled[-1]) if bundled else None
    if not found:
        hint = " (build it: python bridge/tools/build_spirula_sfm.py)" if name == "spirula" else ""
        raise FileNotFoundError(f"{name} executable not found{hint}")
    return found


def largest_model(sparse: Path) -> Path:
    best, best_n = None, -1
    for d in sorted(p for p in sparse.iterdir() if (p / "images.bin").exists()):
        with open(d / "images.bin", "rb") as f:
            n = int.from_bytes(f.read(8), "little")
        if n > best_n:
            best, best_n = d, n
    if best is None:
        raise RuntimeError(f"no reconstruction in {sparse}")
    return best


def read_gauge(model_dir: Path, ws: Path) -> dict:
    for p in (model_dir / "gauge.txt", ws / "gauge.txt"):
        if p.exists():
            g = {}
            for line in p.read_text().splitlines():
                if line.strip() and not line.startswith("#"):
                    k, _, v = line.partition(" ")
                    g[k] = v.strip()
            return g
    return {}


# ------------------------------------------------------------------------------ undistort
def _cv_camera(cam: cio.Camera):
    """(K, D, fisheye) for OpenCV, or None if already pinhole."""
    p = cam.params
    m = cam.model
    if m == "SIMPLE_PINHOLE" or m == "PINHOLE":
        return None
    if m in ("SIMPLE_RADIAL", "RADIAL"):
        f, cx, cy = p[0], p[1], p[2]
        k = [p[3], p[4] if m == "RADIAL" else 0.0, 0.0, 0.0]
        return np.array([[f, 0, cx], [0, f, cy], [0, 0, 1]]), np.array(k), False
    if m == "OPENCV":
        return np.array([[p[0], 0, p[2]], [0, p[1], p[3]], [0, 0, 1]]), np.array(p[4:8]), False
    if m == "FULL_OPENCV":
        return np.array([[p[0], 0, p[2]], [0, p[1], p[3]], [0, 0, 1]]), np.array(p[4:12]), False
    if m == "OPENCV_FISHEYE":
        return np.array([[p[0], 0, p[2]], [0, p[1], p[3]], [0, 0, 1]]), np.array(p[4:8]), True
    if m in ("SIMPLE_RADIAL_FISHEYE", "RADIAL_FISHEYE"):
        f, cx, cy = p[0], p[1], p[2]
        k = [p[3], p[4] if m == "RADIAL_FISHEYE" else 0.0, 0.0, 0.0]
        return np.array([[f, 0, cx], [0, f, cy], [0, 0, 1]]), np.array(k), True
    raise ValueError(f"camera model {m} cannot be undistorted by ESOP (use pinhole/opencv/fisheye)")


def undistort(model: cio.Model, src_images: Path, dst_images: Path, rep: Reporter,
              threads: int) -> None:
    import cv2
    dst_images.mkdir(parents=True, exist_ok=True)
    maps = {}
    for cam in model.cameras.values():
        cv = _cv_camera(cam)
        size = (int(cam.width), int(cam.height))
        if cv is None:
            if cam.model == "SIMPLE_PINHOLE":
                f, cx, cy = cam.params
                cam.model, cam.params = "PINHOLE", np.array([f, f, cx, cy])
            maps[cam.id] = None
            continue
        K, D, fish = cv
        if fish:
            newK = cv2.fisheye.estimateNewCameraMatrixForUndistortRectify(K, D, size, np.eye(3), balance=0.0)
            m1, m2 = cv2.fisheye.initUndistortRectifyMap(K, D, np.eye(3), newK, size, cv2.CV_32FC1)
        else:
            newK, _roi = cv2.getOptimalNewCameraMatrix(K, D, size, 0.0, size)
            m1, m2 = cv2.initUndistortRectifyMap(K, D, None, newK, size, cv2.CV_32FC1)
        maps[cam.id] = (m1, m2, K, D, fish, newK)
        cam.model = "PINHOLE"
        cam.params = np.array([newK[0, 0], newK[1, 1], newK[0, 2], newK[1, 2]])

    images = list(model.images.values())
    done = [0]
    lock = threading.Lock()

    def one(im: cio.Image) -> None:
        src, dst = src_images / im.name, dst_images / im.name
        dst.parent.mkdir(parents=True, exist_ok=True)
        mp = maps[im.camera_id]
        if mp is None:
            shutil.copy2(src, dst)  # always: an earlier run may have left the same name
        else:
            m1, m2, K, D, fish, newK = mp
            img = _imread(src)
            if img is None:
                raise IOError(f"cannot read {src}")
            out = cv2.remap(img, m1, m2, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT)
            _imwrite(dst, out)
            if len(im.points2d):
                pts = im.points2d["xy"].reshape(-1, 1, 2).astype(np.float64)
                if fish:
                    und = cv2.fisheye.undistortPoints(pts, K, D, P=newK)
                else:
                    und = cv2.undistortPoints(pts, K, D, P=newK)
                im.points2d["xy"] = und.reshape(-1, 2)
        with lock:
            done[0] += 1
            rep.stage("undistort", done[0] / len(images), message=f"{done[0]}/{len(images)} {im.name}")

    with ThreadPoolExecutor(max_workers=threads) as pool:
        for fut in [pool.submit(one, im) for im in images]:
            fut.result()
            if rep.stop_requested():
                pool.shutdown(cancel_futures=True)
                raise Stopped()


def regauge(model: cio.Model, rot: np.ndarray) -> None:
    """World rotation X' = rot X applied to cameras and points."""
    for im in model.images.values():
        R = im.rotation() @ rot.T
        im.qvec = cio.rotmat_to_qvec(R)
    model.points.xyz = model.points.xyz @ rot.T


def write_previews(model: cio.Model, out: Path) -> None:
    to_td = _COLMAP_TO_TD
    pts = model.points
    keep = pts.error < np.percentile(pts.error, 98) if len(pts.error) > 100 else slice(None)
    cio.write_ply_points(out / "preview_points.ply", pts.xyz[keep] @ to_td.T, pts.rgb[keep])
    centers, dirs = [], []
    for im in model.images.values():
        R = im.rotation()
        centers.append(-R.T @ im.tvec)
        dirs.append(R.T @ np.array([0.0, 0.0, 1.0]))
    cio.write_ply_points(out / "preview_cameras.ply", np.array(centers) @ to_td.T,
                         normals=np.array(dirs) @ to_td.T)


# ----------------------------------------------------------------------------------- main
def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    own, extra = (argv[: argv.index("--")], argv[argv.index("--") + 1 :]) if "--" in argv else (argv, [])
    p = argparse.ArgumentParser(prog="esop_bridge.align")
    p.add_argument("--images", default="", help="folder of photos (or a dataset with images/)")
    p.add_argument("--out", required=True, help="dataset folder to write")
    p.add_argument("--video", default="", help="video file to sample instead of --images")
    p.add_argument("--sample-fps", type=float, default=2.0, help="frames per second to sample from a video")
    p.add_argument("--max-frames", type=int, default=300, help="maximum video frames; 0 means unlimited")
    p.add_argument("--engine", choices=("spirula", "colmap"), default="spirula")
    p.add_argument("--spirula", default="", help="path to spirula.exe")
    p.add_argument("--colmap", default="", help="path to colmap.exe")
    p.add_argument("--quality", choices=("low", "medium", "high", "extreme"), default="high")
    p.add_argument("--camera-model", default="auto",
                   help="auto (engine default, opencv) | pinhole | opencv | opencv-fisheye | radial")
    p.add_argument("--sequence", action="store_true", help="photos are video frames in file order")
    p.add_argument("--up", choices=("auto", "z", "none"), default="auto",
                   help="auto: re-gauge models the engine wrote Z-up (Spirula) to COLMAP's Y-down")
    p.add_argument("--reuse-sfm", action="store_true", help="skip SfM when DATASET/_sfm has a model")
    p.add_argument("--threads", type=int, default=max(2, (os.cpu_count() or 4) // 2))
    p.add_argument("--session", default="", help="ESOP control block name (TouchDesigner)")
    a = p.parse_args(own)
    a.extra = extra
    if not a.images and not a.video:
        p.error("one of --images or --video is required")

    rep = Reporter(a.session or None)
    t0 = time.time()
    try:
        out = Path(a.out)
        source = None
        if a.video:
            video = Path(a.video)
            images = extract_video(video, out, a.sample_fps, a.max_frames, rep)
            source = video_signature(video, a.sample_fps, a.max_frames)
            a.sequence = True  # video frames are ordered
        else:
            images = Path(a.images)
            if (images / "images").is_dir():
                images = images / "images"
        if not images.is_dir() or not any(f.suffix.lower() in IMAGE_EXTS for f in images.iterdir()):
            raise FileNotFoundError(f"no images in {images}")
        if out.resolve() == images.resolve().parent and (out / "images").resolve() == images.resolve():
            raise ValueError("--out must not be the folder that holds the source images/")
        ws = out / "_sfm"
        ws.mkdir(parents=True, exist_ok=True)
        # alignment progress starts over after video extraction
        rep.update(phase="sfm", stage="", progress=0.0, message="", dataset=str(out),
                   images=sum(1 for f in images.iterdir() if f.suffix.lower() in IMAGE_EXTS),
                   force=True)
        rep.check_stop()

        have = (ws / "sparse").is_dir() and any((d / "images.bin").exists() for d in (ws / "sparse").iterdir())
        # a model is only reused for the input it was built from (None = a photo folder)
        record = ws / VIDEO_SOURCE_FILE
        if not (a.reuse_sfm and have and _read_json(record) == source):
            record.unlink(missing_ok=True)
            if a.engine == "spirula":
                rc = run_spirula(find_engine("spirula", a.spirula), images, ws, a, rep)
                if rc not in (0, 3):  # 3 = partial reconstruction: still usable
                    raise RuntimeError(f"spirula sfm exited {rc}")
                if rc == 3:
                    rep.update(message="partial reconstruction (some images not registered)")
            else:
                rc = run_colmap(find_engine("colmap", a.colmap), images, ws, a, rep)
                if rc != 0:
                    raise RuntimeError(f"colmap exited {rc}")
            if source is not None:
                record.write_text(json.dumps(source), encoding="utf-8")
        rep.check_stop()

        model_dir = largest_model(ws / "sparse")
        gauge = read_gauge(model_dir, ws)
        model = cio.read_model(model_dir)
        if not rep.state["reproj_px"] and len(model.points.error):
            rep.update(reproj_px=float(np.mean(model.points.error)))
        rep.update(phase="undistort", registered=len(model.images), points=len(model.points.ids),
                   force=True)
        undistort(model, images, out / "images", rep, a.threads)
        zup = a.up == "z" or (a.up == "auto" and gauge.get("oriented") == "1")
        if zup:
            regauge(model, _ZUP_TO_COLMAP)
        cio.write_model(model, out / "sparse" / "0")
        write_previews(model, out)
        summary = dict(engine=a.engine, quality=a.quality, source_images=str(images),
                       source_video=str(Path(a.video).resolve()) if a.video else None,
                       sample_fps=a.sample_fps if a.video else None,
                       model=str(model_dir), gauge=gauge, regauged_zup=zup,
                       registered=len(model.images), images=rep.state["images"] or len(model.images),
                       points=len(model.points.ids), reproj_px=rep.state["reproj_px"],
                       cameras={c.id: dict(model=c.model, width=c.width, height=c.height,
                                           params=[float(v) for v in c.params])
                                for c in model.cameras.values()},
                       seconds=round(time.time() - t0, 1))
        (out / "esop_align.json").write_text(json.dumps(summary, indent=2))
        rep.stage("done", 1.0, phase="done", message=f"{len(model.images)} cameras, "
                  f"{len(model.points.ids):,} points in {summary['seconds']} s")
        rep.update(force=True)
        print("[align] done:", json.dumps({k: v for k, v in summary.items() if k != "cameras"}), flush=True)
        return 0
    except Stopped:
        rep.update(phase="stopped", message="stopped", force=True)
        return 1
    except Exception as e:  # reported to TD, then re-raised for the log
        rep.update(phase="failed", message=f"{type(e).__name__}: {e}", force=True)
        raise
    finally:
        time.sleep(0.3)


if __name__ == "__main__":
    raise SystemExit(main())
