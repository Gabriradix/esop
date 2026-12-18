# esop_splat_render  (ESOP: Easy Splat Operators)

Renders an ESOP canonical splat POP (input 0, see esop_splat_in) through a Render TOP.

## Public contract (custom pars, page "Splat Render")
- `Camera` - camera COMP. `Resolution` (w, h).
- `Shdegree` 0..3 - SH degree used (clamped to what the input carries).
- `Splatscale` - multiplier on Scale. `Alphacutoff` - cull/discard threshold (default 1/255).
- `Dilation` - px^2 added to the 2D covariance (3DGS 0.3). `Aacompensate` - Mip-Splatting opacity
  compensation sqrt(det/det_dilated) (use with Dilation 0.1 for Mip-Splatting models).
- `Maxradius` - clamp of the quad half-extent in px. `Bgcolor` - Render TOP background (RGBA).
- `Depth` - second render buffer with alpha-weighted view depth (doubles render bandwidth, off by default).
- `Extrageo` - extra geometry COMPs (paths relative to this COMP) drawn in the same Render TOP before the splats.

Outputs: 0 = colour, premultiplied RGBA (rgba16float). 1 = depth (rg32float: r = view depth, g = alpha; 0 when Depth is off).

## Pipeline (per frame, only when the camera or a par changes)
1. `view` glslPOP (`view_compute`): SH -> view-dependent rgb for the camera position, depth key =
   view-space z, frustum + opacity cull (Depth = -1). Camera basis comes from the `cam_xform`
   objectCHOP (compute = mat), so nothing cooks while the camera is still.
2. `sort` sortPOP, by attribute Depth, reversed (back-to-front), output = `SortedIndex` only
   (SortedIndex[i] = index of the i-th splat to draw). No attribute is reordered.
3. `splat_geo` geometryCOMP: one quad (rectanglePOP, corners +-1) instanced N times
   (N = input point count). `splat_mat` glslMAT reads the POP buffers of `sort`
   (SortedIndex, P, Scale, Orient, ViewColor, Depth) with TDBuffer_*().
   Vertex: EWA projection Sigma2D = J W R S S^T R^T W^T J^T + dilation, eigen-aligned quad,
   extent min(3, sqrt(2 ln(255 a))) sigma. Pixel: a = opacity * exp(-0.5 |x|^2),
   premultiplied output, blend one / one-minus-src-alpha, depth test on, depth write off.
4. `render` renderTOP (antialias off - splats are already filtered).

## Gotchas
- geometryCOMP instance count mode `oplength` gives 1 instance for a POP: count is set manually
  from `op('sort').numPoints(max=True)`.
- The splats are assumed to be in world space (the geo COMP transform is honoured by the MAT,
  but SH direction / culling in `view` ignore it).
- Culled splats are still drawn as degenerate quads (cheap vertex work, no fragments).
