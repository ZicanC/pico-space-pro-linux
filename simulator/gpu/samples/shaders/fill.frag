#version 450
// 按像素坐标和帧号出整数色块（R8G8B8A8_UNORM 下可精确还原）：
//   r = x & 255, g = y & 255, b = (x ^ y ^ frame) & 255, a = (frame * 7 + 1) & 255
// 每帧不同，读回旧帧能被认出来。CPU 参考见 vkgpu-sample.c 的 ref_pixel()。
// loops > 0 时加一段与结果无关、编译器删不掉的整数运算，用来放大每个像素的 GPU 工作量（结果不变）。
layout(push_constant) uniform PC { uint frame; uint loops; } pc;
layout(location = 0) out vec4 o;

void main()
{
    uvec2 p = uvec2(gl_FragCoord.xy);
    uint acc = p.x * 2654435761u ^ p.y;
    for (uint k = 0u; k < pc.loops; ++k)
        acc = (acc ^ (acc >> 13)) * 0x5bd1e995u + k;
    uint b = (p.x ^ p.y ^ pc.frame) & 255u;
    // acc 只在一个永远不成立的条件下影响输出（pc.loops 的最高位不会被样例设上）
    if ((pc.loops & 0x80000000u) != 0u)
        b = acc & 255u;
    o = vec4(float(p.x & 255u), float(p.y & 255u), float(b), float((pc.frame * 7u + 1u) & 255u)) / 255.0;
}
