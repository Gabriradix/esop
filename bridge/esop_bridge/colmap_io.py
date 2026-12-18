"""Minimal COLMAP sparse-model I/O (binary format), numpy only.

Reads and writes cameras.bin / images.bin / points3D.bin losslessly, so a model can be
transformed (undistorted, re-gauged) and written back for any trainer that reads COLMAP.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

# model id -> (name, number of params)
CAMERA_MODELS = {
    0: ("SIMPLE_PINHOLE", 3), 1: ("PINHOLE", 4), 2: ("SIMPLE_RADIAL", 4), 3: ("RADIAL", 5),
    4: ("OPENCV", 8), 5: ("OPENCV_FISHEYE", 8), 6: ("FULL_OPENCV", 12), 7: ("FOV", 5),
    8: ("SIMPLE_RADIAL_FISHEYE", 4), 9: ("RADIAL_FISHEYE", 5), 10: ("THIN_PRISM_FISHEYE", 12),
    11: ("RAD_TAN_THIN_PRISM_FISHEYE", 16),
}
MODEL_IDS = {name: mid for mid, (name, _n) in CAMERA_MODELS.items()}

_P2D = np.dtype([("xy", "<f8", 2), ("id", "<i8")])


@dataclass
class Camera:
    id: int
    model: str
    width: int
    height: int
    params: np.ndarray


@dataclass
class Image:
    id: int
    qvec: np.ndarray  # (w, x, y, z), world -> camera
    tvec: np.ndarray
    camera_id: int
    name: str
    points2d: np.ndarray = field(default_factory=lambda: np.zeros(0, _P2D))

    def rotation(self) -> np.ndarray:
        return qvec_to_rotmat(self.qvec)

    def center(self) -> np.ndarray:
        return -self.rotation().T @ self.tvec


@dataclass
class Points3D:
    """Struct of arrays; tracks stay as raw bytes per point (we never edit them)."""
    ids: np.ndarray
    xyz: np.ndarray
    rgb: np.ndarray
    error: np.ndarray
    tracks: list  # list of (n, 2) int32 arrays (image_id, point2d_idx)


@dataclass
class Model:
    cameras: dict
    images: dict
    points: Points3D


def qvec_to_rotmat(q: np.ndarray) -> np.ndarray:
    w, x, y, z = q
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
        [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
        [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)]])


def rotmat_to_qvec(r: np.ndarray) -> np.ndarray:
    """Inverse of :func:`qvec_to_rotmat` (Shepperd's method), w >= 0."""
    tr = np.trace(r)
    i = int(np.argmax([tr, r[0, 0], r[1, 1], r[2, 2]]))
    if i == 0:
        s = 2.0 * np.sqrt(1.0 + tr)
        q = [0.25 * s, (r[2, 1] - r[1, 2]) / s, (r[0, 2] - r[2, 0]) / s, (r[1, 0] - r[0, 1]) / s]
    elif i == 1:
        s = 2.0 * np.sqrt(1.0 + r[0, 0] - r[1, 1] - r[2, 2])
        q = [(r[2, 1] - r[1, 2]) / s, 0.25 * s, (r[0, 1] + r[1, 0]) / s, (r[0, 2] + r[2, 0]) / s]
    elif i == 2:
        s = 2.0 * np.sqrt(1.0 + r[1, 1] - r[0, 0] - r[2, 2])
        q = [(r[0, 2] - r[2, 0]) / s, (r[0, 1] + r[1, 0]) / s, 0.25 * s, (r[1, 2] + r[2, 1]) / s]
    else:
        s = 2.0 * np.sqrt(1.0 + r[2, 2] - r[0, 0] - r[1, 1])
        q = [(r[1, 0] - r[0, 1]) / s, (r[0, 2] + r[2, 0]) / s, (r[1, 2] + r[2, 1]) / s, 0.25 * s]
    q = np.array(q) / np.linalg.norm(q)
    return -q if q[0] < 0 else q


# -------------------------------------------------------------------------------------- read
def read_model(d: str | Path) -> Model:
    d = Path(d)
    return Model(read_cameras(d / "cameras.bin"), read_images(d / "images.bin"),
                 read_points(d / "points3D.bin"))


def read_cameras(path: Path) -> dict:
    cams = {}
    with open(path, "rb") as f:
        (n,) = struct.unpack("<Q", f.read(8))
        for _ in range(n):
            cid, mid, w, h = struct.unpack("<iiQQ", f.read(24))
            name, npar = CAMERA_MODELS[mid]
            cams[cid] = Camera(cid, name, w, h, np.array(struct.unpack(f"<{npar}d", f.read(8 * npar))))
    return cams


def read_images(path: Path) -> dict:
    imgs = {}
    data = Path(path).read_bytes()
    (n,) = struct.unpack_from("<Q", data, 0)
    off = 8
    for _ in range(n):
        iid, = struct.unpack_from("<i", data, off)
        q = np.array(struct.unpack_from("<4d", data, off + 4))
        t = np.array(struct.unpack_from("<3d", data, off + 36))
        cid, = struct.unpack_from("<i", data, off + 60)
        off += 64
        end = data.index(b"\0", off)
        name = data[off:end].decode("utf-8")
        off = end + 1
        (np2,) = struct.unpack_from("<Q", data, off)
        off += 8
        p2d = np.frombuffer(data, _P2D, count=np2, offset=off).copy()
        off += np2 * _P2D.itemsize
        imgs[iid] = Image(iid, q, t, cid, name, p2d)
    return imgs


def read_points(path: Path) -> Points3D:
    data = Path(path).read_bytes()
    (n,) = struct.unpack_from("<Q", data, 0)
    ids = np.empty(n, np.uint64)
    xyz = np.empty((n, 3))
    rgb = np.empty((n, 3), np.uint8)
    err = np.empty(n)
    tracks = []
    off = 8
    head = struct.Struct("<Q3d3Bd")
    for i in range(n):
        pid, x, y, z, r, g, b, e = head.unpack_from(data, off)
        off += head.size
        (tl,) = struct.unpack_from("<Q", data, off)
        off += 8
        tracks.append(np.frombuffer(data, "<i4", count=2 * tl, offset=off).reshape(tl, 2))
        off += 8 * tl
        ids[i], xyz[i], rgb[i], err[i] = pid, (x, y, z), (r, g, b), e
    return Points3D(ids, xyz, rgb, err, tracks)


# ------------------------------------------------------------------------------------- write
def write_model(model: Model, d: str | Path) -> None:
    d = Path(d)
    d.mkdir(parents=True, exist_ok=True)
    with open(d / "cameras.bin", "wb") as f:
        f.write(struct.pack("<Q", len(model.cameras)))
        for c in model.cameras.values():
            f.write(struct.pack("<iiQQ", c.id, MODEL_IDS[c.model], c.width, c.height))
            f.write(np.asarray(c.params, "<f8").tobytes())
    with open(d / "images.bin", "wb") as f:
        f.write(struct.pack("<Q", len(model.images)))
        for im in model.images.values():
            f.write(struct.pack("<i4d3di", im.id, *im.qvec, *im.tvec, im.camera_id))
            f.write(im.name.encode("utf-8") + b"\0")
            f.write(struct.pack("<Q", len(im.points2d)))
            f.write(np.ascontiguousarray(im.points2d, _P2D).tobytes())
    p = model.points
    head = struct.Struct("<Q3d3Bd")
    parts = [struct.pack("<Q", len(p.ids))]
    for i in range(len(p.ids)):
        parts.append(head.pack(int(p.ids[i]), *p.xyz[i], *(int(v) for v in p.rgb[i]), float(p.error[i])))
        parts.append(struct.pack("<Q", len(p.tracks[i])))
        parts.append(np.ascontiguousarray(p.tracks[i], "<i4").tobytes())
    (d / "points3D.bin").write_bytes(b"".join(parts))


def write_ply_points(path: str | Path, xyz: np.ndarray, rgb: np.ndarray | None = None,
                     normals: np.ndarray | None = None) -> None:
    """Binary little-endian PLY of points: float x y z [nx ny nz] [r g b a].

    Colours are written as floats 0..1 named r g b a: the field names TouchDesigner's
    pointfileinPOP maps to Color by default."""
    n = len(xyz)
    fields = [("x", "<f4"), ("y", "<f4"), ("z", "<f4")]
    if normals is not None:
        fields += [("nx", "<f4"), ("ny", "<f4"), ("nz", "<f4")]
    if rgb is not None:
        fields += [("r", "<f4"), ("g", "<f4"), ("b", "<f4"), ("a", "<f4")]
    arr = np.empty(n, np.dtype(fields))
    arr["x"], arr["y"], arr["z"] = xyz.T
    if normals is not None:
        arr["nx"], arr["ny"], arr["nz"] = normals.T
    if rgb is not None:
        arr["r"], arr["g"], arr["b"] = (np.asarray(rgb, np.float32) / 255.0).T
        arr["a"] = 1.0
    types = {"<f4": "float"}
    header = ["ply", "format binary_little_endian 1.0", f"element vertex {n}"]
    header += [f"property {types[t]} {name}" for name, t in fields]
    header += ["end_header", ""]
    Path(path).write_bytes("\n".join(header).encode() + arr.tobytes())
