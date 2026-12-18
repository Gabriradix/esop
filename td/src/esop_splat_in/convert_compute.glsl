// ESOP splat_in :: convert_compute  (glslPOP, point class, one thread per splat)
// Converts the raw 3DGS fields read by pointfileinPOP into the ESOP canonical layout.
//
// INPUT (raw, as mapped by pointfilein):
//   P      vec3            file position
//   Color  vec4            (f_dc_0, f_dc_1, f_dc_2, opacity_logit)
//   Scale  vec3            log scale
//   Orient vec4            raw quaternion in FILE order (w, x, y, z)
//   Sh     vec3[K]         K = coefficients per channel actually loaded (1..15),
//                          element k = (R_k, G_k, B_k) of SH coefficient k+1
//   Filter3d float         mip-splatting 3D filter (only meaningful when uMip.x > 0)
//
// OUTPUT (ESOP canonical):
//   P      vec3   world position (TD Y-up after optional COLMAP flip)
//   Color  vec4   rgb = 0.5 + C0 * f_dc (base colour), a = sigmoid(opacity)
//   Scale  vec3   linear scale = exp(log scale)
//   Orient vec4   unit quaternion, TD order (x, y, z, w)
//   Sh     vec3[K] raw higher-order SH, coefficient-major, rotated into world frame
//
// Uniforms (Vectors page):
//   uFlip  float  1 = rotate 180 deg about X (COLMAP/INRIA Y-down,Z-fwd -> TD Y-up)
//   uMip   vec2   x: 1 = apply mip-splatting 3D filter, y: unused
//   uSh    float  number of SH coefficients per channel present (0 = degree 0 file)

const float SH_C0 = 0.28209479177387814;

// sign of each real SH basis function (3DGS ordering, k = 0..14) under (x,y,z)->(x,-y,-z)
const float SH_FLIP[15] = float[15](
    -1.0, -1.0,  1.0,                         // l=1 : y, z, x
    -1.0,  1.0,  1.0, -1.0,  1.0,             // l=2 : xy, yz, 2zz-xx-yy, xz, xx-yy
    -1.0,  1.0, -1.0, -1.0,  1.0, -1.0,  1.0  // l=3
);

float sigmoid(float x) { return 1.0 / (1.0 + exp(-x)); }

void main()
{
    const uint id = TDIndex();
    if (id >= TDNumElements())
        return;

    bool flip = uFlip > 0.5;

    // position ---------------------------------------------------------
    vec3 p = TDIn_P();
    if (flip) p = vec3(p.x, -p.y, -p.z);
    P[id] = p;

    // scale + opacity --------------------------------------------------
    vec4 raw = TDIn_Color();
    vec3 s = exp(TDIn_Scale());
    float a = sigmoid(raw.a);
    if (uMip.x > 0.5) {
        // Mip-Splatting: S' = S^2 + f^2, opacity *= sqrt(det(S^2) / det(S'))
        float f2 = TDIn_Filter3d() * TDIn_Filter3d();
        vec3 s2 = s * s;
        vec3 s2f = s2 + vec3(f2);
        a *= sqrt((s2.x * s2.y * s2.z) / max(s2f.x * s2f.y * s2f.z, 1e-30));
        s = sqrt(s2f);
    }
    Scale[id] = s;
    Color[id] = vec4(vec3(0.5) + SH_C0 * raw.rgb, a);

    // orientation: file (w,x,y,z) -> TD (x,y,z,w) ----------------------
    vec4 r = TDIn_Orient();
    vec4 q = vec4(r.y, r.z, r.w, r.x);
    float ql = length(q);
    q = ql > 0.0 ? q / ql : vec4(0.0, 0.0, 0.0, 1.0);
    if (flip) {
        // q' = qx(180deg) * q
        q = vec4(q.w, -q.z, q.y, -q.x);
    }
    Orient[id] = q;

    // spherical harmonics ----------------------------------------------
    const uint n = cTDArraySize_Sh;
    for (uint k = 0u; k < n; k++) {
        vec3 c = (float(k) < uSh) ? TDIn_Sh(0, id, k) : vec3(0.0);
        if (flip) c *= SH_FLIP[k];
        Sh[id][k] = c;   // output array attributes are indexed [element][arrayIndex]
    }
}
