// ESOP splat_render :: splat_mat_vertex  (glslMAT vertex shader)
// One instanced quad (corners at +-1 in XY) per splat. Instance i draws the
// splat at sort position i: id = SortedIndex[i] (back-to-front order).
//
// POP buffers (glslMAT "POP Buffers" page, all from the sort POP):
//   TDBuffer_SortedIndex(i) uint   index of the i-th splat in back-to-front order
//   TDBuffer_P(id)          vec3   world position
//   TDBuffer_Scale(id)      vec3   linear scale
//   TDBuffer_Orient(id)     vec4   unit quaternion (x, y, z, w)
//   TDBuffer_ViewColor(id)  vec4   view-dependent rgb + opacity (from view_compute)
//   TDBuffer_Depth(id)      float  view depth, < 0 = culled
//
// EWA projection (Zwicker et al. 2002 / Kerbl et al. 2023):
//   Sigma   = R S S^T R^T                  (world, from Orient + Scale)
//   Sigma2D = J W Sigma W^T J^T + dilation (pixels^2)
// The quad is aligned with the eigenvectors of Sigma2D and spans k sigma along
// each axis (k <= 3, shrunk for faint splats), so the pixel shader evaluates the
// Gaussian as exp(-0.5 |vCoord|^2) -- identical to evaluating the 2D conic.
//
// Uniforms (Vectors page):
//   uRes     vec4  x,y = render resolution (px)
//   uParams  vec4  x = splat scale mult, y = dilation (px^2), z = alpha cutoff,
//                  w = max radius (px)
//   uAA      vec4  x = 1 -> Mip-Splatting opacity compensation

uniform vec4 uRes;
uniform vec4 uParams;
uniform vec4 uAA;

out vec2 vCoord;            // position inside the splat, in sigma units
out vec4 vColor;            // straight rgb, a = opacity (after AA compensation)
out float vDepth;           // view depth (for the depth buffer)

mat3 quatToMat(vec4 q)
{
    float x = q.x, y = q.y, z = q.z, w = q.w;
    return mat3(
        1.0 - 2.0 * (y * y + z * z), 2.0 * (x * y + w * z),       2.0 * (x * z - w * y),
        2.0 * (x * y - w * z),       1.0 - 2.0 * (x * x + z * z), 2.0 * (y * z + w * x),
        2.0 * (x * z + w * y),       2.0 * (y * z - w * x),       1.0 - 2.0 * (x * x + y * y));
}

void cull()
{
    gl_Position = vec4(2.0, 2.0, 2.0, 1.0);   // outside the clip volume, degenerate quad
    vCoord = vec2(0.0);
    vColor = vec4(0.0);
    vDepth = 0.0;
}

void main()
{
    uint id = TDBuffer_SortedIndex(uint(TDInstanceID()));
    vec4 col = TDBuffer_ViewColor(id);
    if (TDBuffer_Depth(id) < 0.0 || col.a < uParams.z) { cull(); return; }

    mat4 view = uTDMats[0].cam * uTDMats[0].world;
    mat4 proj = uTDMats[0].proj;
    vec4 t = view * vec4(TDBuffer_P(id), 1.0);
    float w = -t.z;
    if (w <= 0.0) { cull(); return; }

    // 3D covariance in object space
    mat3 M = quatToMat(normalize(TDBuffer_Orient(id))) * mat3(
        uParams.x * TDBuffer_Scale(id).x, 0.0, 0.0,
        0.0, uParams.x * TDBuffer_Scale(id).y, 0.0,
        0.0, 0.0, uParams.x * TDBuffer_Scale(id).z);
    mat3 Sigma = M * transpose(M);

    // Jacobian of object->pixel at the splat centre (perspective, TD clip space)
    vec2 hres = 0.5 * uRes.xy;
    vec4 clip = proj * t;
    vec2 ndc = clip.xy / clip.w;
    vec2 ndcl = clamp(ndc, vec2(-1.3), vec2(1.3));        // 3DGS frustum clamp
    float j00 = proj[0][0] / w * hres.x;
    float j11 = proj[1][1] / w * hres.y;
    float j02 = (proj[2][0] + ndcl.x) / w * hres.x;
    float j12 = (proj[2][1] + ndcl.y) / w * hres.y;
    mat3 J = mat3(j00, 0.0, 0.0,   0.0, j11, 0.0,   j02, j12, 0.0);
    mat3 T = J * mat3(view);
    mat3 C = T * Sigma * transpose(T);

    float a = C[0][0], b = C[0][1], c = C[1][1];
    float det0 = a * c - b * b;
    a += uParams.y;
    c += uParams.y;
    float det = a * c - b * b;
    if (det <= 0.0) { cull(); return; }
    float opacity = col.a;
    if (uAA.x > 0.5) opacity *= sqrt(max(det0, 0.0) / det);
    if (opacity < uParams.z) { cull(); return; }

    // eigen decomposition of the 2x2 covariance
    float mid = 0.5 * (a + c);
    float rad = sqrt(max(0.25 * (a - c) * (a - c) + b * b, 0.0));
    float l1 = mid + rad;
    float l2 = max(mid - rad, 1e-6);
    vec2 v1 = abs(b) > 1e-9 ? normalize(vec2(b, l1 - a)) : (a >= c ? vec2(1.0, 0.0) : vec2(0.0, 1.0));
    vec2 v2 = vec2(-v1.y, v1.x);

    // extent in sigmas: 3 sigma, shrunk where the Gaussian falls below 1/255
    float k = min(3.0, sqrt(max(2.0 * log(255.0 * opacity), 0.0)));
    float r1 = min(k * sqrt(l1), uParams.w);
    float r2 = min(k * sqrt(l2), uParams.w);
    if (r1 < 0.25) { cull(); return; }             // sub-pixel, invisible

    vec2 corner = TDPos().xy;                     // quad corners at +-1
    vec2 offPx = corner.x * r1 * v1 + corner.y * r2 * v2;
    clip.xy += offPx / hres * clip.w;

    gl_Position = clip;
    vCoord = corner * vec2(r1 / sqrt(l1), r2 / sqrt(l2));
    vColor = vec4(col.rgb, opacity);
    vDepth = w;
}
