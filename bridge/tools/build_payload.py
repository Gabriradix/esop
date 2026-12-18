"""Build the runtime payload embedded in td/ESOP_family.tox (Windows x64).

    python bridge/tools/build_payload.py

Writes td/src/installer/payload.b64: a base64 zip of everything the installer extracts to
%LOCALAPPDATA%/ESOP/runtime-v1 - the ESOP bridge, the perf-gs trainer source (installed with uv
by the installer), the Spirula SfM binary and the licence files. Afterwards load the file into
the /ESOP_FAMILY/payload DAT and re-save the .tox (the installer compares a hash of the payload
with the installed one and offers "Update runtime" when they differ).
"""
from __future__ import annotations

import base64
import io
import subprocess
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "td" / "src" / "installer" / "payload.b64"
PERF = ROOT / "third_party" / "perf-gs"
PERF_DIRS = ("shaders/", "src/trainer/")
PERF_FILES = {"LICENSE", "MANIFEST.in", "NOTICE.md", "README.md", "pyproject.toml", "setup.py"}


def files() -> list[tuple[Path, str]]:
    out: list[tuple[Path, str]] = []
    for name in ("LICENSE", "NOTICE", "README.md", "td/TDFAM_LICENSE.txt", "td/TDFAM_NOTICE.txt"):
        out.append((ROOT / name, name))
    for f in sorted((ROOT / "bridge" / "esop_bridge").glob("*.py")):
        out.append((f, f.relative_to(ROOT).as_posix()))
    for f in sorted((ROOT / "bin" / "windows-x64").iterdir()):
        out.append((f, f.relative_to(ROOT).as_posix()))
    tracked = subprocess.run(["git", "-C", str(PERF), "ls-files"], check=True, capture_output=True,
                             text=True).stdout.split()
    for rel in tracked:
        if rel in PERF_FILES or rel.startswith(PERF_DIRS):
            out.append((PERF / rel, "third_party/perf-gs/" + rel))
    return out


def main() -> int:
    buf = io.BytesIO()
    entries = files()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for src, arc in entries:
            if not src.is_file():
                raise FileNotFoundError(src)
            z.write(src, arc)
    OUT.write_text(base64.b64encode(buf.getvalue()).decode("ascii"), encoding="ascii")
    print(f"{len(entries)} files, {buf.tell() / 1e6:.1f} MB zip -> {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
