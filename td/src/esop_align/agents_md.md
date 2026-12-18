# esop_align  (ESOP: Easy Splat Operators)

Photos or a video -> camera poses -> a COLMAP dataset that `esop_train` trains on. Runs the
structure-from-motion engine as an external process; TouchDesigner only launches it and shows
progress.

## Public contract (custom pars)
Page **Align**
- `Inputmode` - photos | video | movie.
- `Images` - photos mode: folder of photos (or a dataset folder that has `images/`).
- `Video` - video mode: video file.
- `Moviefilein` - movie mode: a Movie File In TOP. One wired into the COMP's input (`movie_in`)
  wins. Its *file* is decoded by the bridge; trim, speed and effects of the TOP are ignored.
- `Samplefps` (2), `Maxframes` (300, 0 = unlimited) - video sampling. At the limit only the
  start of the video is used (`Message` and the log say so).
- `Dataset` - output folder. Empty = `<images folder>_esop` next to the photos, or
  `<video folder>/<video name>_esop`.
- `Engine` - `spirula` (Spirula Studio `spirula sfm auto`, GPL-3.0, separate binary) | `colmap` (fallback; needs colmap.exe).
- `Quality` - low | medium | high | extreme (Spirula's presets: working resolution, feature budget, pair breadth).
- `Cameramodel` - auto (OpenCV) | pinhole | opencv | opencv-fisheye | radial.
- `Sequence` - photos are video frames in file order (sequential matching + loop closure).
  Always on for video input.
- `Reusesfm` - skip SfM if `Dataset/_sfm` already has a model (only undistort + export again).
  Ignored when the video file or its sampling settings changed.
- `Spirulapath`, `Colmappath` - executables; empty = PATH, then ESOP `third_party/spirula/<ver>/`.
- `Start`, `Stop`, `Loadpreview`, `Openlog` (pulses).
- `Esoproot` - ESOP folder (bridge + venv); follows `esop_train`.
Page **Info** (read only): `Phase` (video / sfm / undistort / done / failed / stopped), `Stage`
(video_extract / extract / match / map / undistort), `Progress` 0..1 (restarts from 0 after video
extraction), `Videoprogress` 0..1 and `Extractedframes` (video input), `Message`,
`Registered` / `Imagecount`, `Points`, `Reproj` (mean reprojection error, px), `Output`
(dataset folder -> esop_train `Scene`). `Stage` "extract" is the engine's *feature* extraction,
not the video's.

The video pars, the two video info pars and `movie_in` are created by `setup_pars.setup(comp)`
(idempotent).

## Outputs
- out 1 `out_points` - sparse SfM point cloud (P, Color), TD Y-up, same frame as the splats.
- out 2 `out_cameras` - one point per registered camera (P = centre, N = viewing direction).

## What the bridge writes (`bridge/esop_bridge/align.py`)
`Dataset/images` (undistorted), `Dataset/sparse/0` (PINHOLE cameras: perf-gs reads only
PINHOLE / SIMPLE_PINHOLE), `esop_align.json` (summary), `esop_align.log`, `preview_points.ply`,
`preview_cameras.ply`, `_sfm/` (engine workspace: features, matches, raw model),
`_video_frames/` (video input: the sampled frames, replaced on each run).
Spirula writes its models upright with Z up; the bridge rotates the world +90 deg about X so the
dataset follows COLMAP's Y-down convention like every other COLMAP dataset (esop_train and
esop_splat_in "auto" then flip it to TD's Y-up).

## Gotchas
- Polling is a self-rescheduling `run(delayMilliSeconds=100)`: works with the timeline paused.
- `Stop` sends "stop" through the control block; the bridge terminates the engine; killed after 5 s.
- Spirula exit code 3 = partial reconstruction: accepted, `Message` says so.
- Training resolution: perf-gs downsamples x4 by default. The undistorted images keep the photos'
  resolution, so set `esop_train`'s downsample accordingly for big photos.
