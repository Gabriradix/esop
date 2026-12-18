"""ESOP splat_render :: render_util (mod DAT, stateless helpers)

The camera basis for view_compute comes straight from the `cam_xform`
objectCHOP (compute = mat): columns of the camera world matrix
  right = (m00 m10 m20), up = (m01 m11 m21), fwd = -(m02 m12 m22), pos = (m03 m13 m23)
so the glslPOP only recooks when the camera actually moves.

This module only holds the frustum half-angle helper.
"""

import math


def tan_half_fov(cam, aspect, axis, margin=1.3):
    """tan(half fov) for x (axis 0) or y (axis 1), widened by `margin` so splats
    straddling the frustum edge are not culled. Supports the cameraCOMP
    viewanglemethod horzfov / vertfov / focalaperture."""
    method = cam.par.viewanglemethod.eval()
    if method == 'focalaperture':
        t = 0.5 * cam.par.aperture.eval() / max(cam.par.focal.eval(), 1e-6)
    else:
        t = math.tan(math.radians(cam.par.fov.eval()) * 0.5)
    if method == 'vertfov':
        tx, ty = t * aspect, t
    else:
        tx, ty = t, t / max(aspect, 1e-6)
    return (tx if axis == 0 else ty) * margin
