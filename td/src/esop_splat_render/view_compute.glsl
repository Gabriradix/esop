// ESOP splat_render :: view_compute  (glslPOP, point class, one thread per splat)
// Per-frame, per-camera pass over the canonical splat POP:
//   * evaluates view-dependent colour from SH (degree 0..3) for the camera position
//   * writes a view-space depth key for the back-to-front sort
//   * frustum + opacity cull (culled splats get Depth = -1 and ViewColor.a = 0;
//     they sort to the end of the draw order and the vertex shader collapses them)
//
// Reads (canonical):  P vec3, Color vec4, Sh vec3[K]
// Creates:            ViewColor vec4 (straight rgb, a = opacity), Depth float
//
// Uniforms (Vectors page):
//   uCamPos   vec3  camera world position
//   uCamFwd   vec3  camera forward (world, unit)  -- view direction (-Z of the camera)
//   uCamRight vec3  camera right   (world, unit)
//   uCamUp    vec3  camera up      (world, unit)
//   uFrustum  vec4  x,y = tan(half fov) * margin, z = near, w = far
//   uOpts     vec4  x = SH degree used (0..3), y = alpha cutoff

const float SH_C1 = 0.4886025119029199;
const float SH_C2[5] = float[5](1.0925484305920792, -1.0925484305920792, 0.31539156525252005,
                                -1.0925484305920792, 0.5462742152960396);
const float SH_C3[7] = float[7](-0.5900435899266435, 2.890611442640554, -0.4570457994644658,
                                0.3731763325901154, -0.4570457994644658, 1.445305721320277,
                                -0.5900435899266435);

vec3 sh(uint id, uint k) { return TDIn_Sh(0, id, k); }

vec3 evalSH(uint id, int deg, vec3 d)
{
    vec3 c = vec3(0.0);
    if (deg < 1) return c;
    float x = d.x, y = d.y, z = d.z;
    c += SH_C1 * (-y * sh(id, 0u) + z * sh(id, 1u) - x * sh(id, 2u));
    if (deg < 2) return c;
    float xx = x * x, yy = y * y, zz = z * z, xy = x * y, yz = y * z, xz = x * z;
    c += SH_C2[0] * xy * sh(id, 3u)
       + SH_C2[1] * yz * sh(id, 4u)
       + SH_C2[2] * (2.0 * zz - xx - yy) * sh(id, 5u)
       + SH_C2[3] * xz * sh(id, 6u)
       + SH_C2[4] * (xx - yy) * sh(id, 7u);
    if (deg < 3) return c;
    c += SH_C3[0] * y * (3.0 * xx - yy) * sh(id, 8u)
       + SH_C3[1] * xy * z * sh(id, 9u)
       + SH_C3[2] * y * (4.0 * zz - xx - yy) * sh(id, 10u)
       + SH_C3[3] * z * (2.0 * zz - 3.0 * xx - 3.0 * yy) * sh(id, 11u)
       + SH_C3[4] * x * (4.0 * zz - xx - yy) * sh(id, 12u)
       + SH_C3[5] * z * (xx - yy) * sh(id, 13u)
       + SH_C3[6] * x * (xx - 3.0 * yy) * sh(id, 14u);
    return c;
}

void main()
{
    const uint id = TDIndex();
    if (id >= TDNumElements())
        return;

    vec3 p = TDIn_P();
    vec4 base = TDIn_Color();
    vec3 rel = p - uCamPos;
    float z = dot(rel, uCamFwd);

    bool visible = base.a >= uOpts.y
                && z > uFrustum.z && z < uFrustum.w
                && abs(dot(rel, uCamRight)) < z * uFrustum.x
                && abs(dot(rel, uCamUp))    < z * uFrustum.y;

    if (!visible) {
        ViewColor[id] = vec4(0.0);
        Depth[id] = -1.0;
        return;
    }

    // max SH degree the loaded array supports: 3 -> 1, 8 -> 2, 15 -> 3
    const uint n = cTDArraySize_Sh;
    int maxDeg = n >= 15u ? 3 : (n >= 8u ? 2 : (n >= 3u ? 1 : 0));
    int deg = min(int(uOpts.x + 0.5), maxDeg);

    vec3 dir = rel / max(length(rel), 1e-8);
    vec3 rgb = max(base.rgb + evalSH(id, deg, dir), vec3(0.0));

    ViewColor[id] = vec4(rgb, base.a);
    Depth[id] = z;
}
