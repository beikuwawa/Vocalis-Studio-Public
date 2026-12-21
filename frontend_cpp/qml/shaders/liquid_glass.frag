// Bevel/refraction approach adapted from HuskarUI HusLiquidGlass (MIT).
// See third_party/huskarui/README.md. Added: SDF-gradient edge normals,
// chromatic dispersion, rim specular, caustics and thickness tint.
#version 440
layout(location = 0) in vec2 qt_TexCoord0;
layout(location = 0) out vec4 fragColor;

layout(std140, binding = 0) uniform buf {
    mat4 qt_Matrix;
    float qt_Opacity;
    vec2 resolution;
    float refraction;
    float bevelDepth;
    float bevelWidth;
    float frost;
    float radius;
    float specularIntensity;
    float tiltX;
    float tiltY;
    float magnify;
    float dispersion;
    float tintStrength;
    float iTime;
    vec4 tintColor;
};

layout(binding = 1) uniform sampler2D source;

float sdRoundBox(vec2 p, vec2 b, float r) {
    vec2 q = abs(p) - b + r;
    return length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - r;
}

vec3 sampleGlass(vec2 uv, float blurPx, vec2 texel) {
    vec3 sum = texture(source, clamp(uv, vec2(0.001), vec2(0.999))).rgb;
    if (blurPx > 0.05) {
        for (int i = 0; i < 8; i++) {
            float a = float(i) * 0.785398;
            vec2 o = vec2(cos(a), sin(a)) * texel * blurPx;
            sum += texture(source, clamp(uv + o, vec2(0.001), vec2(0.999))).rgb;
        }
        sum /= 9.0;
    }
    return sum;
}

void main() {
    vec2 uv = qt_TexCoord0;
    vec2 p = (uv - 0.5) * resolution;
    vec2 halfSize = resolution * 0.5;
    float d = sdRoundBox(p, halfSize, radius);
    float inShape = 1.0 - smoothstep(-1.2, 0.6, d);
    if (inShape <= 0.001) {
        fragColor = vec4(0.0);
        return;
    }

    float depth = -d;
    float minRes = min(resolution.x, resolution.y);
    float bevelPx = max(bevelWidth * minRes, 1.0);
    float bevel = clamp(depth / bevelPx, 0.0, 1.0);
    float rim = 1.0 - smoothstep(0.0, bevelPx, depth);
    float rimSharp = 1.0 - smoothstep(0.0, bevelPx * 0.45, depth);

    float e = 1.5;
    vec2 grad = vec2(
        sdRoundBox(p + vec2(e, 0.0), halfSize, radius) - sdRoundBox(p - vec2(e, 0.0), halfSize, radius),
        sdRoundBox(p + vec2(0.0, e), halfSize, radius) - sdRoundBox(p - vec2(0.0, e), halfSize, radius));
    vec2 n2 = normalize(grad + vec2(1e-5, 1e-5));

    vec2 light2 = normalize(vec2(-0.55, -0.68)
        + vec2(sin(iTime * 0.33), cos(iTime * 0.27)) * 0.03
        + vec2(tiltX, -tiltY) * 0.03);

    float srcScale = max(max(1.0 / max(magnify, 0.001), 1.0 + 2.0 * (refraction + bevelDepth)), 1.1);
    vec2 localUV = (uv - 0.5) / (srcScale * magnify) + 0.5;
    float bendPx = refraction * (0.35 + 0.65 * (1.0 - bevel)) * minRes;
    float lipPx = pow(1.0 - bevel, 6.0) * bevelDepth * minRes;
    vec2 offUV = n2 * (bendPx + lipPx) / (resolution * srcScale * magnify);
    vec2 tiltUV = vec2(tan(radians(tiltY)), -tan(radians(tiltX))) * 0.05 / srcScale;
    vec2 refrUV = localUV + offUV - tiltUV;

    float blurPx = frost * 14.0 * (1.0 - rim);
    vec3 col = sampleGlass(refrUV, blurPx, 1.0 / resolution);

    float disp = dispersion * (0.35 + 0.65 * rim);
    vec2 uvR = localUV + offUV * (1.0 - disp) - tiltUV;
    vec2 uvB = localUV + offUV * (1.0 + disp) - tiltUV;
    col.r = mix(col.r, texture(source, clamp(uvR, vec2(0.001), vec2(0.999))).r, rim);
    col.b = mix(col.b, texture(source, clamp(uvB, vec2(0.001), vec2(0.999))).b, rim);

    float thickness = 1.0 - bevel;
    col = mix(col, tintColor.rgb, clamp(tintStrength * thickness, 0.0, 1.0));

    float lum = dot(col, vec3(0.299, 0.587, 0.114));
    col = mix(vec3(lum), col, 1.04);
    col *= 1.0 - smoothstep(0.4, 0.95, lum) * 0.08;

    vec3 N = normalize(vec3(n2 * (0.25 + 0.75 * rim) * 1.7, 0.55 + 0.45 * bevel));
    vec3 L = normalize(vec3(light2, 1.05));
    float facing = max(dot(N, L), 0.0);
    col += vec3(1.0) * (pow(facing, 2.0) * 0.20 + pow(facing, 14.0) * 1.1) * rimSharp * specularIntensity;
    col += vec3(1.0, 0.99, 0.97) * pow(facing, 3.0) * rim * 0.20 * specularIntensity;

    float back = pow(max(dot(N, normalize(vec3(-light2, 0.55))), 0.0), 10.0);
    col += vec3(0.85, 0.92, 1.0) * back * rimSharp * 0.14 * specularIntensity;

    float shadowSide = max(dot(n2, -light2), 0.0);
    col *= 1.0 - smoothstep(bevelPx * 0.6, 0.0, depth) * shadowSide * 0.30;
    float caustic = smoothstep(bevelPx * 0.18, 0.0, depth) * shadowSide;
    col += vec3(1.0, 0.94, 0.86) * caustic * 0.12;

    float edgeLine = 1.0 - smoothstep(0.0, 2.2, depth);
    col += vec3(1.0) * edgeLine * (0.06 + 1.0 * max(dot(n2, light2), 0.0)) * specularIntensity;

    fragColor = vec4(col * inShape, inShape) * qt_Opacity;
}
