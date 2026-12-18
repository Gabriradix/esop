"""Build ESOP's structure-from-motion engine from the vendored Spirula Studio source.

    python bridge/tools/build_spirula_sfm.py            # Windows or macOS

Builds only `spirula-sfm` (Spirula's standalone SfM tool: no GUI, no training engine) from
third_party/spirula-src (harry7557558/spirula-studio, GPL-3.0) with the Vulkan backend, and
copies it to bin/<platform>/ where esop_align finds it.

Windows: needs Visual Studio 2022 (C++ build tools) and CMake. No Vulkan SDK: the Vulkan headers
are downloaded and the loader import library is generated from the driver's vulkan-1.dll.
macOS:   needs Xcode command line tools and CMake (+ Ninja if available). Spirula links MoltenVK
statically, fetched by its own CMake, so no Vulkan SDK there either.
slangc (Spirula's pinned version) is fetched by Spirula's CMake on both.
"""
from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "third_party" / "spirula-src"
VK_HEADERS = "1.4.357"  # what Spirula's cmake/SsVulkan.cmake pins


def platform_tag() -> str:
    mach = platform.machine().lower()
    arch = {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(mach, mach)
    return {"win32": "windows", "darwin": "macos"}.get(sys.platform, sys.platform) + "-" + arch


def exe(name: str, env: dict | None) -> str:
    """Full path of a tool on the PATH of ``env`` (Windows looks a bare name up in OUR PATH)."""
    path = (env or os.environ).get("PATH")
    return shutil.which(name, path=path) or name


def run(cmd, env=None, cwd=None):
    cmd = [exe(str(cmd[0]), env)] + [str(c) for c in cmd[1:]]
    print("$", " ".join(cmd), flush=True)
    subprocess.run(cmd, env=env, cwd=cwd, check=True)


def msvc_env() -> dict:
    vswhere = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / \
        "Microsoft Visual Studio/Installer/vswhere.exe"
    vs = subprocess.run([str(vswhere), "-latest", "-products", "*", "-requires",
                         "Microsoft.VisualStudio.Component.VC.Tools.x86.x64", "-property",
                         "installationPath"], capture_output=True, text=True).stdout.strip()
    if not vs:
        sys.exit("Visual Studio 2022 with the C++ build tools is required")
    vcvars = Path(vs) / "VC/Auxiliary/Build/vcvars64.bat"
    out = subprocess.run(f'"{vcvars}" >nul && set', shell=True, capture_output=True, text=True).stdout
    env: dict = {}
    for line in out.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            # Windows env names are case-insensitive: keep one PATH, the one vcvars extended.
            if k.upper() == "PATH":
                if "MSVC" not in v and "PATH" in env:
                    continue
                k = "PATH"
            env[k] = v
    ninja = Path(vs) / "Common7/IDE/CommonExtensions/Microsoft/CMake/Ninja"
    if not shutil.which("ninja", path=env.get("PATH", "")) and ninja.is_dir():
        env["PATH"] = env.get("PATH", "") + os.pathsep + str(ninja)
    return env


def vulkan_sdkless(build: Path, env: dict) -> list[str]:
    """Windows: headers from Khronos + an import library made from System32\\vulkan-1.dll."""
    deps = build / "_esop_deps"
    deps.mkdir(parents=True, exist_ok=True)
    inc = deps / f"Vulkan-Headers-{VK_HEADERS}" / "include"
    if not (inc / "vulkan" / "vulkan_core.h").exists():
        url = f"https://github.com/KhronosGroup/Vulkan-Headers/archive/refs/tags/v{VK_HEADERS}.tar.gz"
        tgz = deps / "vk_headers.tar.gz"
        print("download", url, flush=True)
        urllib.request.urlretrieve(url, tgz)
        with tarfile.open(tgz) as t:
            t.extractall(deps, filter="data")
    lib = deps / "vulkan-1.lib"
    if not lib.exists():
        dll = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "vulkan-1.dll"
        if not dll.exists():
            sys.exit("vulkan-1.dll not found: install a GPU driver with Vulkan support")
        out = subprocess.run([exe("dumpbin", env), "/exports", str(dll)], env=env, capture_output=True,
                             text=True, check=True).stdout
        names, started = [], False
        for line in out.splitlines():
            parts = line.split()
            if parts[:4] == ["ordinal", "hint", "RVA", "name"]:
                started = True
                continue
            if started and len(parts) >= 4 and parts[0].isdigit():
                names.append(parts[3])
            elif started and names and not parts:
                break
        (deps / "vulkan-1.def").write_text("LIBRARY vulkan-1\nEXPORTS\n" + "\n".join(names) + "\n")
        run(["lib", "/nologo", f"/def:{deps / 'vulkan-1.def'}", "/machine:x64", f"/out:{lib}"], env=env)
    return [f"-DVulkan_INCLUDE_DIR={inc}", f"-DVulkan_LIBRARY={lib}"]


def main() -> int:
    if not (SRC / "CMakeLists.txt").exists():
        sys.exit(f"Spirula source missing: {SRC} (git clone --branch v2026.11.27 "
                 "https://github.com/harry7557558/spirula-studio third_party/spirula-src)")
    build = SRC / "build_esop"
    env = dict(os.environ)
    args = ["-DSS_BACKEND=vulkan", "-DSS_BUILD_GUI=OFF", "-DSS_SEPARATE_TOOLS=ON",
            # Spirula's own source lints guard its contributions, not a vendored build
            "-DSS_CHECK_COMMENTS=OFF", "-DSS_CHECK_UI_TEXT=OFF", "-DCMAKE_BUILD_TYPE=Release"]
    if sys.platform == "win32":
        env = msvc_env()
        args += vulkan_sdkless(build, env)
    gen = ["-G", "Ninja"] if shutil.which("ninja", path=env.get("PATH")) else []
    run(["cmake", *gen, "-S", SRC, "-B", build, *args], env=env)
    run(["cmake", "--build", build, "--target", "spirula-sfm", "-j", str(os.cpu_count() or 4)], env=env)
    exe = "spirula-sfm.exe" if sys.platform == "win32" else "spirula-sfm"
    built = next((p for p in build.rglob(exe) if p.is_file()), None)
    if built is None:
        sys.exit(f"{exe} not found under {build}")
    dest = ROOT / "bin" / platform_tag()
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copy2(built, dest / exe)
    (dest / "SPIRULA_LICENSE.txt").write_text((SRC / "LICENSE").read_text(encoding="utf-8"), encoding="utf-8")
    print("built", dest / exe, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
