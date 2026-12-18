"""One-time ESOP setup on a new machine (Windows or macOS).

    python3 bridge/tools/setup_esop.py [--no-sfm]

1. fetches the pinned third-party sources if missing:
     third_party/perf-gs      electronicarts/perf-gs @ 6c3a9b6        (BSD-3-Clause, trainer)
     third_party/spirula-src  harry7557558/spirula-studio @ v2026.11.27 (GPL-3.0, SfM)
2. creates .venv (Python 3.11, uv if installed) with perf-gs installed into it,
3. builds Spirula's SfM tool into bin/<platform>/ (bridge/tools/build_spirula_sfm.py).

macOS extra requirement for training (perf-gs runs on Vulkan through MoltenVK):
    brew install molten-vk vulkan-loader
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCES = {
    "perf-gs": ("https://github.com/electronicarts/perf-gs", "6c3a9b6"),
    "spirula-src": ("https://github.com/harry7557558/spirula-studio", "v2026.11.27"),
}


def run(cmd, **kw):
    print("$", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run([str(c) for c in cmd], check=True, **kw)


def fetch_sources() -> None:
    for name, (url, ref) in SOURCES.items():
        dest = ROOT / "third_party" / name
        if (dest / ".git").exists() or (dest / "pyproject.toml").exists() or (dest / "CMakeLists.txt").exists():
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        run(["git", "clone", url, dest])
        run(["git", "-C", dest, "checkout", ref])


def venv_python() -> Path:
    return ROOT / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")


def make_venv() -> None:
    py = venv_python()
    if not py.exists():
        uv = shutil.which("uv")
        if uv:
            run([uv, "venv", "--python", "3.11", ROOT / ".venv"])
        else:
            if sys.version_info[:2] != (3, 11):
                sys.exit("Python 3.11 needed for the venv (or install uv: it fetches 3.11 itself)")
            run([sys.executable, "-m", "venv", ROOT / ".venv"])
    uv = shutil.which("uv")
    perf = ROOT / "third_party" / "perf-gs"
    if uv:
        run([uv, "pip", "install", "--python", py, "-e", perf])
    else:
        run([py, "-m", "pip", "install", "-e", perf])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-sfm", action="store_true", help="skip building Spirula's SfM tool")
    a = ap.parse_args()
    fetch_sources()
    make_venv()
    if not a.no_sfm:
        run([venv_python(), ROOT / "bridge" / "tools" / "build_spirula_sfm.py"])
    if sys.platform == "darwin" and not shutil.which("vulkaninfo"):
        print("note: for training on macOS run `brew install molten-vk vulkan-loader`")
    print("ESOP ready:", ROOT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
