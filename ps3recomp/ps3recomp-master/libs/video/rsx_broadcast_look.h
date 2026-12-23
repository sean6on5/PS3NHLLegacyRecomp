/* [NHL local patch #382] Broadcast Look: the pixel shader of the last blit (sc_blit in
 * rsx_d3d12_backend.c) that makes the finished picture look like a TV broadcast of its time.
 *
 * Compiled once per look, LOOK = 1 (70s), 2 (80s / 90s), 3 (00s). The scan lines and pixel grid are
 * whole numbers of screen pixels, so they stay even at any window size and don't shimmer; the
 * picture under them is filtered down to about standard definition first.
 *
 * t0 = the finished game picture, b0 = the picture's size on screen in pixels and a frame number. */
#ifndef RSX_BROADCAST_LOOK_H
#define RSX_BROADCAST_LOOK_H

enum { RSX_LOOK_OFF = 0, RSX_LOOK_70S, RSX_LOOK_80S, RSX_LOOK_00S, RSX_LOOK_COUNT };

static const char k_rsx_look_ps[] =
"Texture2D t : register(t0); SamplerState s : register(s0);\n"
"cbuffer C : register(b0) { float2 size; float frame; float pad; };\n"
"#if LOOK == 1\n"          /* 70s and earlier: soft, faded, noisy */
"static const float SAT = 0.62, LUMA_W = 1.10, CHROMA_W = 3.6, SCAN = 0.30, MASK = 0.10;\n"
"static const float NOISE = 0.055, VIGNETTE = 0.30, CURVE = 0.016, GLOW = 0.10;\n"
"static const float3 TINT = float3(1.045, 1.0, 0.90);\n"
"static const float LIFT = 0.045;\n"
"#elif LOOK == 2\n"        /* 80s and 90s: full colour that bleeds sideways */
"static const float SAT = 1.08, LUMA_W = 0.75, CHROMA_W = 2.8, SCAN = 0.30, MASK = 0.12;\n"
"static const float NOISE = 0.022, VIGNETTE = 0.18, CURVE = 0.010, GLOW = 0.08;\n"
"static const float3 TINT = float3(1.0, 1.0, 1.0);\n"
"static const float LIFT = 0.015;\n"
"#endif\n"
"static const float3 LUMA = float3(0.299, 0.587, 0.114);\n"
"float3 yiq(float3 c) { return float3(dot(c, LUMA), dot(c, float3(0.596, -0.274, -0.322)), dot(c, float3(0.211, -0.523, 0.312))); }\n"
"float3 rgb(float3 c) { return float3(dot(c, float3(1, 0.956, 0.621)), dot(c, float3(1, -0.272, -0.647)), dot(c, float3(1, -1.106, 1.703))); }\n"
"float hash(float3 p) { p = frac(p * 0.1031); p += dot(p, p.yzx + 33.33); return frac((p.x + p.y) * p.z); }\n"
/* one column (or row) of an RGB triad brighter, the others darker; averages to 1 */
"float3 stripes(float x, float n, float k) { float i = floor(fmod(x, n) * 3 / n);\n"
"  return float3(1, 1, 1) + k * (i < 0.5 ? float3(2, -1, -1) : i < 1.5 ? float3(-1, 2, -1) : float3(-1, -1, 2)); }\n"
"#if LOOK != 3\n"
"float4 main(float4 p : SV_Position, float2 uv : TEXCOORD0) : SV_Target {\n"
"  float2 px = floor(uv * size), c = uv * 2 - 1;\n"
/* bulging glass: the corners pull in, nothing at the edges is cut off */
"  float2 w = (c * (1 + CURVE * c.yx * c.yx)) * 0.5 + 0.5;\n"
"  float2 e = min(w, 1 - w) * size;\n"
"  float inside = saturate(min(e.x, e.y) + 0.5);\n"
"  float2 sd = float2(1.0 / 720, 1.0 / 480);\n"
/* brightness is sharper than colour, as in an analogue signal */
"  float y = 0, yw = 0; float2 iq = 0; float iw = 0; float wide = 0, ww = 0; int i;\n"
"  [unroll] for (i = -4; i <= 4; i++) {\n"
"    float a = i * 0.5, g = exp(-0.5 * a * a / (LUMA_W * LUMA_W * 0.5)), v = (i & 1) ? 0.3 : -0.3;\n"
"    y += g * dot(t.SampleLevel(s, w + float2(a, v) * sd, 0).rgb, LUMA); yw += g; }\n"
"  [unroll] for (i = -4; i <= 4; i++) {\n"
"    float b = i * 0.5, h = exp(-0.5 * b * b);\n"
"    float3 q = yiq(t.SampleLevel(s, w + float2(b * CHROMA_W + 1.0, (i & 1) ? 0.5 : -0.5) * sd, 0).rgb);\n"
"    iq += h * q.yz; iw += h; wide += h * q.x; ww += h; }\n"
"  y /= yw; iq /= iw; wide /= ww;\n"
"  y += GLOW * wide * wide;\n"
"  float3 col = rgb(float3(y, iq * SAT)) * TINT;\n"
"  col = LIFT + col * (1 - LIFT);\n"
"  float2 cell = floor(w * float2(720, 480));\n"
"  col += NOISE * (hash(float3(cell, frame)) - 0.5);\n"
/* scan lines: about 240 of them, softer where the picture is bright, average brightness kept */
"  float n = max(3, round(size.y / 240)), k = SCAN * (1 - 0.55 * saturate(dot(col, LUMA)));\n"
"  k *= saturate((size.y - 360) / 360);\n"
"  col *= 1 + k * cos((px.y + 0.5) / n * 6.2831853);\n"
"  if (size.y >= 1000) col *= stripes(px.x, max(3, round(size.y / 1080) * 3), MASK * 0.5);\n"
"  col *= 1 - VIGNETTE * dot(c, c) * dot(c, c) * 0.25;\n"
"  return float4(saturate(col) * inside, 1);\n"
"}\n"
"#else\n"                  /* 00s: an early flat panel: hard edges, cool, grey blacks, a visible pixel grid */
"float4 main(float4 p : SV_Position, float2 uv : TEXCOORD0) : SV_Target {\n"
"  float2 px = floor(uv * size);\n"
"  float n = max(3, round(size.y / 480));\n"
"  float2 sd = float2(1.0 / 960, 1.0 / 540);\n"
/* a little of the panel's own pixel size, the rest smooth, so small text stays readable */
"  float2 at = lerp(uv, (floor(px / n) + 0.5) * n / size, 0.35);\n"
"  float3 m = 0, around = 0; int i;\n"
"  [unroll] for (i = 0; i < 4; i++) {\n"
"    float2 o = float2(i & 1 ? 1 : -1, i & 2 ? 1 : -1);\n"
"    m += t.SampleLevel(s, at + o * 0.3 * sd, 0).rgb * 0.25;\n"
"    around += t.SampleLevel(s, at + o * 1.5 * sd, 0).rgb * 0.25; }\n"
"  float3 col = m + 0.45 * clamp(m - around, -0.25, 0.25);\n"   /* the edge enhancement of the time */
"  float y = dot(col, LUMA);\n"
"  col = lerp(y.xxx, col, 0.94) * float3(0.955, 0.995, 1.05);\n"
"  col = 0.05 + col * 0.93;\n"
"  float2 q = fmod(px, n);\n"
"  float gap = (q.y > n - 1.5 ? 1 : 0), k = 0.13 * saturate((size.y - 360) / 360);\n"
"  col *= 1 + k / n - k * gap;\n"
"  col *= stripes(px.x, n, 0.035);\n"
"  return float4(saturate(col), 1);\n"
"}\n"
"#endif\n";

#endif
