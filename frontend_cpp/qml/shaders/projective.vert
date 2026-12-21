// 透视板顶点着色器：把单位四边形的四个角搬到投影后的位置，并让 GPU 做**透视正确插值**。
//
// 为什么必须带权重：只把四角摆到投影位置、纹理坐标按线性插值（gl_Position.w=1）时，
// 板子内部不是透视映射而是双拉伸——实测 684px 宽的「最近项目」板，中线处横向偏移
// 达 38px，列表行完全不向远侧压缩，看上去就是「轮廓对了、里面是歪的」。
// 做法：把齐次权重 w = Z/focal（深度本身）只写进 gl_Position（NDC 不变，因为 xyz 同乘
// w），光栅化器于是按 1/w 加权插值纹理坐标，板内每一点拿到的就是真正的平面 uv。
// 注意方向：GPU 用的是 Σ(λA/w)/Σ(λ/w)，所以传 Z 而不是 1/Z——反了会得到「反向透视」，
// 内容朝远侧鼓起来，梯形对角线上还有一道折痕。
#version 440
layout(location = 0) in vec4 qt_Vertex;
layout(location = 1) in vec2 qt_MultiTexCoord0;
layout(location = 0) out vec2 qt_TexCoord0;

layout(std140, binding = 0) uniform buf {
    mat4 qt_Matrix;
    float qt_Opacity;
    vec2 c0;
    vec2 c1;
    vec2 c2;
    vec2 c3;
    vec4 wq;   // 四角权重：(左上, 右上, 右下, 左下)，与 c0..c3 同序
};

void main() {
    vec2 t = qt_MultiTexCoord0;
    // c0=左上 c1=右上 c2=右下 c3=左下（与默认四边形顶点顺序一致）
    vec2 pos = mix(mix(c0, c1, t.x), mix(c3, c2, t.x), t.y);
    float w = mix(mix(wq.x, wq.y, t.x), mix(wq.w, wq.z, t.x), t.y);
    vec4 p = qt_Matrix * vec4(pos, 0.0, 1.0);
    // 只把 w 写进齐次分量：NDC = (p·w)/w 不变，但光栅化器改用透视正确插值。
    // 纹理坐标必须原样传（GPU 返回的就是「顶点原值」的透视插值）——这里再乘一次 w
    // 会把整张内容按 w 比例（本机 ~1.24）放大并裁掉远侧，实测见过这个错。
    gl_Position = vec4(p.xyz * w, w);
    qt_TexCoord0 = t;
}
