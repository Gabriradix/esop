// ESOP train :: decode_compute  (glslPOP, point class, one thread per splat)
// Decodes a live training snapshot (ESOP protocol v3, see bridge/esop_bridge/shm.py) into the
// ESOP canonical layout - the same layout esop_splat_in outputs, so esop_splat_render draws both.
//
// The snapshot texture holds the trainer's RAW buffers byte for byte (RGBA32F, W texels wide,
// texelFetch row 0 = first row of the payload, for both the gpu and the shm transport):
//   rows from 0:          n Gaussian3D records, uParams.x floats each (perf-gs reflected layout)
//   rows from uSect.y:    filter3d, 1 float per splat (Mip-Splatting), if uSect.y >= 0
//   rows from uSect.z:    higher-order SH, uParams.w uint32 words per splat, two fp16 per word
//                         (low half first), coefficient-major rgb interleaved
//
// Uniforms:  uFlip   float  1 = COLMAP/INRIA (Y-down, Z-fwd) -> TD Y-up (180 deg about X)
//            uParams vec4   x = record stride (floats), y = SH coeffs per channel streamed,
//                           z = texture width W, w = SH words per splat
//            uFields vec4   float offset in the record of x = mean, y = log_scale,
//                           z = rot_quat (w,x,y,z), w = opacity (logit)
//            uSect   vec4   x = sh0 offset in the record, y = filter3d first row (-1 = none),
//                           z = SH first row (-1 = none)

const float SH_C0 = 0.28209479177387814;

// sign of each real SH basis (3DGS order, k = 0..14) under (x,y,z) -> (x,-y,-z)
const float SH_FLIP[15] = float[15](
    -1.0, -1.0,  1.0,
    -1.0,  1.0,  1.0, -1.0,  1.0,
    -1.0,  1.0, -1.0, -1.0,  1.0, -1.0,  1.0
);

float sigmoid(float x) { return 1.0 / (1.0 + exp(-x)); }

// float number f of the section starting at row `row0`
float fetchFloat(uint row0, uint f)
{
    uint W = uint(uParams.z);
    uint t = f >> 2u;
    return texelFetch(sSnapshot, ivec2(int(t % W), int(row0 + t / W)), 0)[f & 3u];
}

vec3 fetch3(uint base) { return vec3(fetchFloat(0u, base), fetchFloat(0u, base + 1u), fetchFloat(0u, base + 2u)); }

void main()
{
    const uint id = TDIndex();
    if (id >= TDNumElements())
        return;

    uint rec = id * uint(uParams.x);
    bool flip = uFlip > 0.5;

    vec3 p = fetch3(rec + uint(uFields.x));
    if (flip) p = vec3(p.x, -p.y, -p.z);
    P[id] = p;

    // opacity + scale, with the Mip-Splatting 3D filter folded in (perf-gs project.slang)
    float a = sigmoid(fetchFloat(0u, rec + uint(uFields.w)));
    vec3 s2 = exp(2.0 * fetch3(rec + uint(uFields.y)));
    if (uSect.y >= 0.0) {
        float f3 = fetchFloat(uint(uSect.y), id);
        if (f3 > 0.0) {
            vec3 s2f = s2 + vec3(f3 * f3);
            a *= sqrt((s2.x * s2.y * s2.z) / max(s2f.x * s2f.y * s2f.z, 1e-30));
            s2 = s2f;
        }
    }
    Scale[id] = sqrt(s2);
    Color[id] = vec4(vec3(0.5) + SH_C0 * fetch3(rec + uint(uSect.x)), a);

    // (w,x,y,z) -> TD (x,y,z,w)
    uint qo = rec + uint(uFields.z);
    vec4 q = vec4(fetchFloat(0u, qo + 1u), fetchFloat(0u, qo + 2u), fetchFloat(0u, qo + 3u), fetchFloat(0u, qo));
    float ql = length(q);
    q = ql > 0.0 ? q / ql : vec4(0.0, 0.0, 0.0, 1.0);
    if (flip) q = vec4(q.w, -q.z, q.y, -q.x);
    Orient[id] = q;

    const uint n = cTDArraySize_Sh;
    uint streamed = uSect.z >= 0.0 ? uint(uParams.y) : 0u;
    uint words = uint(uParams.w);
    for (uint k = 0u; k < n; k++) {
        vec3 c = vec3(0.0);
        if (k < streamed) {
            for (uint ch = 0u; ch < 3u; ch++) {
                uint h = 3u * k + ch;  // half index inside this splat's SH words
                uint w = floatBitsToUint(fetchFloat(uint(uSect.z), id * words + (h >> 1u)));
                c[ch] = unpackHalf2x16(w)[h & 1u];
            }
            if (flip) c *= SH_FLIP[k];
        }
        Sh[id][k] = c;
    }
}
