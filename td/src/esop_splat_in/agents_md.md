# esop_splat_in  (ESOP: Easy Splat Operators)

Loads a 3D Gaussian Splatting file and outputs a POP in the **ESOP canonical layout**.
All conversion runs on the GPU (glslPOP `convert`), no per-point Python.

## Public contract (custom pars, page "Splat In")
- `File` - INRIA 3DGS `.ply` (x y z, f_dc_0..2, f_rest_*, opacity, scale_0..2, rot_0..3, optional filter_3D)
  or Niantic `.spz` (decoded by TD's reader).
- `Shdegree` (0..3) - highest SH degree loaded (fewer coeffs = less VRAM).
- `Upaxis` - auto | asis | flipyz. auto: PLY -> flip (COLMAP/INRIA is Y-down, Z-forward), SPZ -> as is.
  flipyz = 180 deg rotation about X applied consistently to P, Orient and Sh.
- `Mipfilter` - if the PLY has `filter_3D` (Mip-Splatting), fold it in: S' = sqrt(S^2 + f^2),
  opacity *= sqrt(det(S^2)/det(S'^2)).
- `Reload` - re-read the file.
- Info page: `Pointcount`, `Shcoeffs` (coefficients per channel loaded: 0, 3, 8 or 15).

## Output: ESOP canonical layout (point attributes)
| attr   | type      | meaning |
|--------|-----------|---------|
| P      | vec3      | world position, TD Y-up |
| Color  | vec4      | rgb = 0.5 + 0.28209479177387814 * f_dc (base colour, unclamped); a = sigmoid(opacity) |
| Scale  | vec3      | linear scale = exp(scale_i) (after optional Mip 3D filter) |
| Orient | vec4      | unit quaternion in **TD order (x, y, z, w)** - same as tdu.Quaternion and TD's native splat `Rotate` (QUATERNION qualifier). PLY rot_0..3 is (w, x, y, z) and is reordered. |
| Sh     | vec3[K]   | raw higher-order SH, **coefficient-major**: element k = (R, G, B) of real SH basis k+1 in 3DGS order (k 0..2 = l1, 3..7 = l2, 8..14 = l3). K = 3/8/15. PLY stores channel-major (all R, then G, then B): Sh[k] = (f_rest_k, f_rest_{k+K}, f_rest_{k+2K}). Same layout TD's native SPZ decode uses. Coefficients are rotated into the world frame when Upaxis flips. |

## Network
pointfilein (raw fields -> Color/Scale/Orient/Sh/Filter3d, field patterns from `splat_in_util`)
-> convert (glslPOP, `convert_compute`) -> canonical (attributePOP, drops Filter3d) -> out1.

## Gotchas
- pointfileinPOP runs with `splatformat = none`; fields are mapped explicitly so the order is known.
- A degree-0 PLY (no f_rest) still gets a 1-element `Sh` filled from a dummy field so the shader compiles;
  `uSh = 0` zeroes it.
- `splat_in_util` parses only the PLY header (64 KB) and caches by (path, mtime, size) in a module global.
- VRAM: pointfilein keeps the raw buffers and convert writes new P/Color/Scale/Orient/Sh (~2x the file size on GPU).
