// ESOP splat_render :: splat_mat_pixel  (glslMAT pixel shader)
// Gaussian falloff + premultiplied output for "over" blending
// (srcblend = one, destblend = one-minus-src-alpha, depth write off).
//
// Buffer 0: colour, premultiplied RGBA
// Buffer 1: alpha-weighted view depth (r = depth * a, a = a); the render COMP
//           resolves depth = r / a in a GLSL TOP afterwards.

uniform vec4 uParams;

in vec2 vCoord;
in vec4 vColor;
in float vDepth;

layout(location = 0) out vec4 oColor;
layout(location = 1) out vec4 oDepth;

void main()
{
    float a = min(0.99, vColor.a * exp(-0.5 * dot(vCoord, vCoord)));
    if (a < uParams.z)
        discard;
    oColor = TDOutputSwizzle(vec4(vColor.rgb * a, a));
    oDepth = TDOutputSwizzle(vec4(vDepth * a, 0.0, 0.0, a));
}
