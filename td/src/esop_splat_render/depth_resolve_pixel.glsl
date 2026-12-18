// ESOP splat_render :: depth_resolve_pixel  (glslTOP)
// Input 0: render colour buffer 1 = premultiplied (depth * a, 0, 0, a) blended "over".
// Output (rg32float): r = expected view depth of the composited splats
//                     (sum w_i z_i / sum w_i), g = accumulated alpha. 0 where empty.
// uEnabled (Vectors page, float): 0 when the Depth toggle is off (the input is
// then the colour buffer, so the output is forced to 0).

uniform float uEnabled;

out vec4 fragColor;

void main()
{
    vec4 acc = texture(sTD2DInputs[0], vUV.st);
    float d = (uEnabled > 0.5 && acc.a > 1e-4) ? acc.r / acc.a : 0.0;
    float a = uEnabled > 0.5 ? acc.a : 0.0;
    fragColor = TDOutputSwizzle(vec4(d, a, 0.0, 1.0));
}
