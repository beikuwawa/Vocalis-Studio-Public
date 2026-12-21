// 透视板片元着色器：顶点阶段已经把四边形摆到投影位置，这里只按插值好的 uv 取样。
#version 440
layout(location = 0) in vec2 qt_TexCoord0;
layout(location = 0) out vec4 fragColor;

layout(std140, binding = 0) uniform buf {
    mat4 qt_Matrix;
    float qt_Opacity;
    vec2 c0;
    vec2 c1;
    vec2 c2;
    vec2 c3;
};

layout(binding = 1) uniform sampler2D source;

void main() {
    fragColor = texture(source, qt_TexCoord0) * qt_Opacity;
}
