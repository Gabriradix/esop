# ESOP — Easy Splat Operators

A TouchDesigner (2025+) operator family for 3D Gaussian Splatting: photos -> camera poses ->
live training -> load / render, with a workflow panel. Later: edit, relight, 4DGS.

[![ESOP workflow panel training a splat live](td/screens/esop_live_training.gif)](td/screens/esop_live_training.mp4)

**[Watch the full video (48 s, 1080p)](td/screens/esop_live_training.mp4)**

*ESOP workflow panel: from 67 photos to a trained splat in about 3 min 20 s on a GTX 1650 (4 GB).
Sped up where noted. Photos: [Buddha dataset](https://github.com/alicevision/dataset_buddha), AliceVision,
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), resized.*

Licence: **GPL-3.0** (ESOP vendors and builds Spirula Studio's SfM source). See `NOTICE`.

## Install

On Windows x64, distribute only `td/ESOP_family.tox` (TouchDesigner 2025+).
Drop it into your network: an installation popup offers to install the dependencies.
It contains the bridge, the modified PERF-GS source, shaders and the Spirula SfM binary.
The installer downloads uv 0.9.13, Python 3.11 and Python dependencies into
`%LOCALAPPDATA%/ESOP/runtime-v1`, without requiring Git, CMake or Visual Studio.
Internet is required for the first installation. Installation runs in a background thread and
the popup shows the current step; failures can be retried from the same popup.
The runtime log is `install.log` in that directory. Operator roots are set automatically.
Subsequent imports reuse the installed runtime; when a newer `.tox` carries a different runtime
payload the popup offers **Update runtime** (re-extracts the files, keeps Python and cached packages).
The popup also presents ESOP and gives the quick-start instructions.

Maintainers: `python bridge/tools/build_payload.py` rebuilds `td/src/installer/payload.b64`
(bridge + perf-gs source + Spirula SfM binary) from the repo; load it into `/ESOP_FAMILY/payload`
and re-save the `.tox`.

macOS is not bundled yet; use `python3 bridge/tools/setup_esop.py` and the source workflow.

## Platforms

| | Windows (NVIDIA) | Windows (other GPU) | macOS (Apple Silicon) |
|---|---|---|---|
| Align (Spirula SfM, Vulkan) | tested | should work | builds with static MoltenVK - untested |
| Train (perf-gs) | D3D12, tested | D3D12 | Vulkan via MoltenVK - untested |
| Live transport | gpu (zero-copy) or shm | shm | shm (file-backed mapping) - untested |
| Load / render | tested | yes | TD POPs - untested |

`Transport = auto` picks gpu where TD can import the trainer's buffers (Windows + NVIDIA driver),
shm everywhere else. On macOS/Linux the shared blocks are memory-mapped files in the temp folder
(`ESOP_SHM_FILES=1` forces that path on Windows for testing).

## Layout

| Path | What |
|---|---|
| `td/ESOP_family.tox` | The family package: TDFam_create (Apache-2.0) + master copies of every ESOP operator |
| `td/*.tox` | Exported operators (`esop_align`, `esop_splat_in`, `esop_splat_render`, `esop_train`, `esop_ui`, `esop_demo`) |
| `td/src/esop_ui/build_ui.py` | Builds the workflow panel (run inside TD) |
| `bridge/tools/setup_esop.py`, `build_spirula_sfm.py` | One-time setup; builds `bin/<platform>/spirula-sfm` from `third_party/spirula-src` |
| `td/src/<op>/` | Source of every DAT inside the operators (GLSL + Python), kept in sync by hand |
| `bridge/esop_bridge/` | External processes that feed TD. `train.py` runs perf-gs headless; `align.py` runs structure from motion; `shm.py` is the protocol, `gpu_share.py` the D3D12 -> CUDA sharing (both imported by TD too); `colmap_io.py` reads/writes COLMAP models |
| `bridge/tools/smoke_client.py` | Stand-in for TD to test the training bridge without TD (both transports) |
| `bridge/tools/gpu_share_test.py` | Cross-process test of the D3D12 -> CUDA buffer sharing |
| `third_party/spirula-src` | Spirula Studio source, tag v2026.11.27 (GPL-3.0); ESOP builds only its SfM tool |
| `third_party/perf-gs` | EA PERF-GS trainer, pinned at `6c3a9b6` (BSD-3-Clause), installed editable into `.venv` |
| `.venv` | Python 3.11 venv for the trainer (slangpy 0.42) |
| `datasets/`, `runs/` | Test data (Tanks&Temples "train", research-only licence) and run outputs — not part of the family |

## Canonical splat POP (every ESOP operator speaks this)

| Attribute | Type | Meaning |
|---|---|---|
| `P` | vec3 | world position, TD Y-up |
| `Color` | vec4 | rgb = 0.5 + 0.28209479·f_dc (unclamped base colour), a = opacity 0..1 |
| `Scale` | vec3 | linear scale (Mip-Splatting 3D filter already folded in) |
| `Orient` | vec4 | unit quaternion, TD order (x, y, z, w) |
| `Sh` | vec3[K] | higher-order SH, coefficient-major, element k = RGB of basis k+1 (K = 3/8/15) |

## Photos or video -> dataset (`esop_align`)

Input (`Inputmode`): a photos folder, a video file, or a Movie File In TOP (wired into the
`esop_align` input, or chosen in `Moviefilein`). Video frames are sampled at `Samplefps`
(up to `Maxframes`, 0 = all) into `<dataset>/_video_frames`, then aligned with sequential
matching; `Videoprogress` / `Extractedframes` report the extraction. Movie TOP mode reads the TOP's
file, so the TOP's trim/speed settings are not applied. Default dataset: `<video folder>/<stem>_esop`.

`esop_align` launches `python -m esop_bridge.align`, which runs ESOP's own build of Spirula's SfM
(`bin/<platform>/spirula-sfm auto`; a Spirula Studio install or COLMAP also work), then makes the model trainable by perf-gs: it undistorts every non-pinhole camera to
PINHOLE with OpenCV (images and 2D observations), rotates Spirula's Z-up model into COLMAP's
Y-down convention, and writes `images/`, `sparse/0/`, `esop_align.json` and two preview PLYs
(sparse points, camera centres) in TD's Y-up frame. Progress (stage, registered images,
reprojection error) reaches TD through the ESOP control block.

Measured on Tanks&Temples train (301 photos, 980x545), RTX 3050: 301/301 registered in ~2 min at
quality high, 0.43 px mean reprojection, identical after undistortion (checked by reprojecting
every observation through the written PINHOLE model). Training on it matches the reference
dataset (PSNR 23.7 vs 23.1 dB at 2000 iterations, same resolution).

## Live training

`esop_train` launches `python -m esop_bridge.train` from `.venv` on D3D12. The bridge replaces
perf-gs's viewer with `TDViewerSession`: pause/resume/stop arrive through a shared-memory mailbox,
status (step, loss, PSNR, count) goes back the same way. Snapshots are the trainer's RAW buffers
(protocol v3, `shm.py`): records, Mip filter, fp16 SH, each section on its own texture row;
`decode` (glslPOP) turns them into the canonical layout on the GPU.

Transports (`Transport` par):
- **gpu** (default): the sections are copied GPU->GPU into two D3D12 shared buffers. Their NT
  handles are duplicated into TD's process; TD imports them with the CUDA driver API (ctypes on
  nvcuda.dll, no CUDA toolkit) and `scriptTOP.copyCUDAMemory` copies them into the texture. No CPU
  copy anywhere; no C++ operator needed. Double-buffered + acknowledged, so TD never reads a
  buffer the trainer is writing.
- **shm**: the same sections through a readback heap and named shared memory (any GPU).

Measured on RTX 3050 8 GB, Tanks&Temples train, preset Balanced, 1500 iterations from TD while TD
renders the live model: shm 42.0 s and ~2.4 snapshots/s, gpu 37.5 s and ~3.9 snapshots/s
(same PSNR). Rendering 1M splats in TD costs ~7 ms GPU per frame; it competes with training.

## Workflow panel (`esop_ui`)

One panel: Align (photos folder, start/stop, progress, registered photos, reprojection error),
Train (dataset, start/pause/stop, step, PSNR, gaussians), View (live / trained PLY / open
file, frame the scene from an aligned camera). It drives the operators named on its Targets
page; colours and sizes are root pars (Style, Geom). Built by `td/src/esop_ui/build_ui.py`,
then `upgrade_workflow.upgrade(root, src)` adds:
- **Create / connect workflow**: creates and wires align, train, splat in/render, camera viewport.
- Input strip: Photos / Video file / Movie TOP / Input settings.
- One progress bar per process: frame extraction, camera alignment (SfM), training.
- Camera viewport: SfM points + cameras, live training splat, finished splat (orbit / zoom / frame).
- Resource monitor (`resource_monitor.py`, no TD API, no psutil): CPU, RAM, TD RAM, GPU load and
  temperature, VRAM, and RAM/VRAM of the trainer / aligner child processes; refreshed every second
  with a millisecond timer (works with a paused timeline).
The trainer stops by itself if TouchDesigner exits (no orphan holding VRAM).

## Next steps

- Selection / edit (transforms that rotate SH), cleanup, export (PLY/SPZ/SOG), relighting, 4DGS.
