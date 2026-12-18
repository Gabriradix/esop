"""ESOP splat_in :: splat_in_util (mod DAT, stateless helpers)

Decides how pointfileinPOP maps the fields of a 3DGS file into the raw
attributes consumed by convert_compute. Supported inputs:

  * INRIA 3DGS .ply  (x y z, f_dc_0..2, f_rest_0..3K-1 channel-major, opacity,
                      scale_0..2, rot_0..3 = (w,x,y,z), optional filter_3D)
  * Niantic .spz     (fields exposed by TD's reader: r g b a, scalex..z,
                      rotw rotx roty rotz, sh<k>[rgb])

The PLY header is parsed in Python (first 64 KB only). The module-level cache
is keyed by (path, mtime, size) and holds no project state.
"""

import os

_cache = {}


def _ply_props(path):
    try:
        st = os.stat(path)
    except OSError:
        return []
    key = (path, st.st_mtime, st.st_size)
    if key in _cache:
        return _cache[key]
    props = []
    with open(path, 'rb') as f:
        head = f.read(65536)
    end = head.find(b'end_header')
    in_vertex = False
    for line in head[:end].decode('ascii', 'replace').splitlines():
        tok = line.split()
        if not tok:
            continue
        if tok[0] == 'element':
            in_vertex = tok[1] == 'vertex'
        elif tok[0] == 'property' and in_vertex and len(tok) >= 3:
            props.append(tok[-1])
    _cache.clear()
    _cache[key] = props
    return props


def is_spz(path):
    return str(path).lower().endswith('.spz')


def sh_coeffs_in_file(path):
    """Higher-order SH coefficients per channel stored in the file (0, 3, 8 or 15)."""
    if is_spz(path):
        return 15  # TD's SPZ reader always exposes sh0..sh14
    n = sum(1 for p in _ply_props(path) if p.startswith('f_rest_'))
    return n // 3


def sh_coeffs_loaded(path, max_degree):
    """Coefficients per channel actually loaded = min(file, (maxdeg+1)^2 - 1)."""
    want = (int(max_degree) + 1) ** 2 - 1
    return min(want, sh_coeffs_in_file(path))


def has_filter3d(path):
    return (not is_spz(path)) and ('filter_3D' in _ply_props(path))


# --- field patterns for the pointfileinPOP attribute blocks ---------------

def fields_color(path):
    return 'r g b a' if is_spz(path) else 'f_dc_0 f_dc_1 f_dc_2 opacity'


def fields_scale(path):
    return 'scalex scaley scalez' if is_spz(path) else 'scale_0 scale_1 scale_2'


def fields_orient(path):
    # always (w, x, y, z) so the shader has one convention to undo
    return 'rotw rotx roty rotz' if is_spz(path) else 'rot_0 rot_1 rot_2 rot_3'


def fields_sh(path, max_degree):
    k = sh_coeffs_loaded(path, max_degree)
    if k == 0:
        # keep the attribute alive so the shader compiles; uSh = 0 ignores it
        return 'scalex scalex scalex' if is_spz(path) else 'opacity opacity opacity'
    if is_spz(path):
        return 'sh$i[rgb]'
    kf = sh_coeffs_in_file(path)
    # element i = (f_rest_i, f_rest_{i+kf}, f_rest_{i+2kf}) = (R, G, B) of coeff i+1
    return 'f_rest_[$i-%d:%d]' % (3 * kf - 1, kf)


def sh_array_size(path, max_degree):
    return max(1, sh_coeffs_loaded(path, max_degree))


def fields_filter(path):
    return 'filter_3D' if has_filter3d(path) else ('a' if is_spz(path) else 'opacity')


def flip_default(path):
    """auto up-axis: INRIA/COLMAP PLY is Y-down -> flip; SPZ is already Y-up (RUB)."""
    return 0.0 if is_spz(path) else 1.0
