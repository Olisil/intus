#include "core.h"
#include <algorithm>
#include <cmath>
#include <cstring>

namespace vz {

const char* STATIC_NAMES[] = {"Ripple", "Turbulence", "Glitch", "Point cloud", "Voxel blocks", "Twist", "Breathe", "Dust motes", "Neon", "Hologram",
                              "Height colours", "Distance colours", "Normals", "Clip box", "Colour grade", "Simplify", "Remove floaters"};
const int N_STATIC = 17;
const char* REVEAL_NAMES[] = {"Radial sweep", "Directional wipe", "Dissolve", "Points to splat", "Assemble", "Dust", "Rain down", "Vortex", "Plasma burn", "Digital blocks",
                              "Grow (ragged front)", "Attract to target"};
const int N_REVEAL = 12;
const char* RAMP_NAMES[] = {"Spectrum", "Fire", "Ice", "Mono"};
const int N_RAMP = 4;

static const float TAU = 6.28318530718f;
static inline float clamp01(float x) { return x < 0 ? 0 : (x > 1 ? 1 : x); }
static inline float smooth(float x) { x = clamp01(x); return x * x * (3 - 2 * x); }
static inline float lerp(float a, float b, float t) { return a + (b - a) * t; }
static inline float fract(float x) { return x - std::floor(x); }
static inline float fmodp(float x, float m) { float r = std::fmod(x, m); return r < 0 ? r + m : r; }

static inline uint32_t hash32(uint32_t x) { x ^= x >> 16; x *= 0x7feb352dU; x ^= x >> 15; x *= 0x846ca68bU; x ^= x >> 16; return x; }
static inline float rnd(size_t i, int seed, int k = 0) { return (hash32((uint32_t)i * 2654435761U ^ hash32((uint32_t)seed * 7919 + k * 104729 + 1)) >> 8) * (1.0f / 16777216.0f); }

static void sinnoise(const float* p, float f, float t, int seed, float out[3]) {
    float s = seed * 1.618f, x = p[0] * f, y = p[1] * f, z = p[2] * f;
    out[0] = (std::sin(y * 1.3f + z * 0.7f + t * 1.1f + s) + 0.5f * std::sin(z * 2.9f - x * 1.7f - t * 1.7f + s * 2)) / 1.5f;
    out[1] = (std::sin(z * 1.1f + x * 0.9f - t * 0.9f + s * 3) + 0.5f * std::sin(x * 2.7f + y * 1.9f + t * 1.3f + s)) / 1.5f;
    out[2] = (std::sin(x * 1.2f + y * 0.8f + t * 1.3f + s * 5) + 0.5f * std::sin(y * 3.1f - z * 1.5f - t * 1.9f + s * 4)) / 1.5f;
}
static float noise1(const float* p, float f, int seed) { float v[3]; sinnoise(p, f, 0, seed, v); return 0.5f + 0.5f * v[0]; }

static float pct(const std::vector<float>& v, double q) {
    if (v.empty()) return 0;
    size_t stride = std::max<size_t>(1, v.size() / 200000);
    std::vector<float> s; s.reserve(v.size() / stride + 1);
    for (size_t i = 0; i < v.size(); i += stride) s.push_back(v[i]);
    size_t k = (size_t)std::llround(q / 100.0 * (s.size() - 1));
    std::nth_element(s.begin(), s.begin() + k, s.end());
    return s[k];
}

struct Frame { float lo[3], hi[3], size[3], centre[3], ax[3], org[3], diag; std::vector<float> u, d; };

static Frame frame(const Splat& s, const FxParams& p) {
    Frame F; size_t n = s.n;
    std::vector<float> c(n);
    for (int k = 0; k < 3; k++) {
        for (size_t i = 0; i < n; i++) c[i] = s.P[3 * i + k];
        F.lo[k] = pct(c, 0.5); F.hi[k] = pct(c, 99.5);
        F.size[k] = std::max(F.hi[k] - F.lo[k], 1e-3f); F.centre[k] = 0.5f * (F.lo[k] + F.hi[k]);
    }
    float al = std::sqrt(p.axis[0] * p.axis[0] + p.axis[1] * p.axis[1] + p.axis[2] * p.axis[2]); al = std::max(al, 1e-9f);
    for (int k = 0; k < 3; k++) F.ax[k] = p.axis[k] / al;
    F.u.resize(n); F.d.resize(n);
    for (size_t i = 0; i < n; i++) c[i] = s.P[3 * i] * F.ax[0] + s.P[3 * i + 1] * F.ax[1] + s.P[3 * i + 2] * F.ax[2];
    float a0 = pct(c, 0.5), a1 = pct(c, 99.5);
    for (size_t i = 0; i < n; i++) F.u[i] = clamp01((c[i] - a0) / std::max(a1 - a0, 1e-6f));
    for (int k = 0; k < 3; k++) F.org[k] = p.has_origin ? p.origin[k] : F.centre[k];
    for (size_t i = 0; i < n; i++) { float dx = s.P[3 * i] - F.org[0], dy = s.P[3 * i + 1] - F.org[1], dz = s.P[3 * i + 2] - F.org[2]; c[i] = std::sqrt(dx * dx + dy * dy + dz * dz); }
    float d1 = std::max(pct(c, 99.5), 1e-6f);
    for (size_t i = 0; i < n; i++) F.d[i] = clamp01(c[i] / d1);
    F.diag = std::sqrt(F.size[0] * F.size[0] + F.size[1] * F.size[1] + F.size[2] * F.size[2]);
    return F;
}

static float stage(const FxParams& p, float f) {
    float w = std::max(p.edge, 0.02f), pr = clamp01(p.progress);
    return clamp01((pr * (1 + w) - f) / w);
}

static void huesat(float* c, float hue, float sat) {
    float h = hue * TAU, cs = std::cos(h), sn = std::sin(h), k = 0.57735027f;
    float cr[3] = {k * c[2] - k * c[1], k * c[0] - k * c[2], k * c[1] - k * c[0]};     // k x C
    float dot = k * (c[0] + c[1] + c[2]);
    float o[3]; for (int i = 0; i < 3; i++) o[i] = c[i] * cs + cr[i] * sn + k * dot * (1 - cs);
    float y = 0.2126f * c[0] + 0.7152f * c[1] + 0.0722f * c[2];
    for (int i = 0; i < 3; i++) c[i] = std::max(y + (o[i] - y) * sat, 0.0f);
}

static void ramp_col(float t, int name, float out[3]) {
    struct Pt { float x, r, g, b; };
    static const std::vector<std::vector<Pt>> R = {
        {{0, .02f, .05f, .6f}, {.25f, .02f, .6f, .8f}, {.5f, .1f, .8f, .1f}, {.75f, .9f, .7f, .02f}, {1, .85f, .05f, .02f}},
        {{0, .02f, 0, 0}, {.35f, .7f, .05f, 0}, {.7f, 1, .45f, .02f}, {1, 1, .95f, .6f}},
        {{0, .02f, .03f, .2f}, {.5f, .1f, .4f, .9f}, {1, .85f, .95f, 1}},
        {{0, .02f, .02f, .02f}, {1, 1, 1, 1}}};
    const auto& r = R[std::min(std::max(name, 0), 3)];
    t = clamp01(t);
    for (size_t i = 1; i < r.size(); i++) if (t <= r[i].x || i + 1 == r.size()) {
        float u = clamp01((t - r[i - 1].x) / std::max(r[i].x - r[i - 1].x, 1e-6f));
        out[0] = lerp(r[i - 1].r, r[i].r, u); out[1] = lerp(r[i - 1].g, r[i].g, u); out[2] = lerp(r[i - 1].b, r[i].b, u); return;
    }
}
static float tri(float x) { return 1.0f - std::fabs(2.0f * (x - std::floor(x)) - 1.0f); }

static void normal_of(const float* S, const float* Q, float n[3]) {
    float nn = std::sqrt(Q[0] * Q[0] + Q[1] * Q[1] + Q[2] * Q[2] + Q[3] * Q[3]); nn = std::max(nn, 1e-9f);
    float w = Q[0] / nn, x = Q[1] / nn, y = Q[2] / nn, z = Q[3] / nn;
    int i = (S[0] <= S[1] && S[0] <= S[2]) ? 0 : (S[1] <= S[2] ? 1 : 2);
    if (i == 0) { n[0] = 1 - 2 * (y * y + z * z); n[1] = 2 * (x * y + w * z); n[2] = 2 * (x * z - w * y); }
    else if (i == 1) { n[0] = 2 * (x * y - w * z); n[1] = 1 - 2 * (x * x + z * z); n[2] = 2 * (y * z + w * x); }
    else { n[0] = 2 * (x * z + w * y); n[1] = 2 * (y * z - w * x); n[2] = 1 - 2 * (x * x + y * y); }
}

static void qmul(const float* a, const float* b, float* o) {
    o[0] = a[0] * b[0] - a[1] * b[1] - a[2] * b[2] - a[3] * b[3];
    o[1] = a[0] * b[1] + a[1] * b[0] + a[2] * b[3] - a[3] * b[2];
    o[2] = a[0] * b[2] - a[1] * b[3] + a[2] * b[0] + a[3] * b[1];
    o[3] = a[0] * b[3] + a[1] * b[2] - a[2] * b[1] + a[3] * b[0];
}
static void rot_about(float* p, const float c[3], const float ax[3], float ang, float q[4]) {
    float cs = std::cos(ang), sn = std::sin(ang);
    float d[3] = {p[0] - c[0], p[1] - c[1], p[2] - c[2]};
    float cr[3] = {ax[1] * d[2] - ax[2] * d[1], ax[2] * d[0] - ax[0] * d[2], ax[0] * d[1] - ax[1] * d[0]};
    float dot = ax[0] * d[0] + ax[1] * d[1] + ax[2] * d[2];
    for (int i = 0; i < 3; i++) p[i] = d[i] * cs + cr[i] * sn + ax[i] * dot * (1 - cs) + c[i];
    float h = ang * 0.5f; q[0] = std::cos(h); for (int i = 0; i < 3; i++) q[1 + i] = std::sin(h) * ax[i];
}
static float lum(const float* c) { return 0.2126f * c[0] + 0.7152f * c[1] + 0.0722f * c[2]; }
static float median_max_scale(const Splat& s) {
    std::vector<float> m(s.n); for (size_t i = 0; i < s.n; i++) m[i] = std::max(s.S[3 * i], std::max(s.S[3 * i + 1], s.S[3 * i + 2]));
    return pct(m, 50);
}
static void roundish(float* S, float k) {
    float m = std::cbrt(std::max(S[0], 1e-9f) * std::max(S[1], 1e-9f) * std::max(S[2], 1e-9f));
    for (int i = 0; i < 3; i++) S[i] = S[i] * (1 - k) + m * k;
}
static void glow_add(float* c, float mask, const FxParams& p) { for (int i = 0; i < 3; i++) c[i] += mask * p.glow * p.glow_color[i]; }
static void side_of(const float ax[3], float side[3]) {
    float t[3] = {0, 0, 1}; if (std::fabs(ax[2]) >= 0.9f) { t[0] = 1; t[2] = 0; }
    side[0] = ax[1] * t[2] - ax[2] * t[1]; side[1] = ax[2] * t[0] - ax[0] * t[2]; side[2] = ax[0] * t[1] - ax[1] * t[0];
    float l = std::sqrt(side[0] * side[0] + side[1] * side[1] + side[2] * side[2]); for (int i = 0; i < 3; i++) side[i] /= l;
}
#define LOOP(...) parallel_for(s.n, [&](size_t b_, size_t e_) { for (size_t i = b_; i < e_; i++) { __VA_ARGS__ } })
#define P3 (&s.P[3 * i])
#define C3 (&s.C[3 * i])
#define S3 (&s.S[3 * i])
#define Q4 (&s.Q[4 * i])

// ----------------------------------------------------------------- STATIC
static void s_ripple(Splat& s, const FxParams& p) {
    Frame F = frame(s, p);
    LOOP(float ph = F.d[i] * F.diag / std::max(p.size, 1e-3f) * TAU - p.time * p.speed * TAU;
         float off = std::sin(ph) * p.amount * 0.15f * p.size * std::exp(-F.d[i] * 1.5f);
         for (int k = 0; k < 3; k++) P3[k] += off * F.ax[k];);
}
static void s_turbulence(Splat& s, const FxParams& p) {
    LOOP(float v[3]; sinnoise(P3, 1.0f / std::max(p.size, 1e-3f), p.time * p.speed, p.seed, v); for (int k = 0; k < 3; k++) P3[k] += v[k] * p.amount * 0.25f * p.size;);
}
static void s_glitch(Splat& s, const FxParams& p) {
    Frame F = frame(s, p); float side[3]; side_of(F.ax, side);
    float tick = std::floor(p.time * p.speed * 8.0f);
    LOOP(float bands = std::floor(F.u[i] * 52.0f);
         float h = fmodp(std::sin(bands * 12.9898f + tick * 78.233f + p.seed) * 43758.5453f, 1.0f);
         bool on = h > (1.0f - 0.35f * p.amount - 0.05f);
         if (on) { float sh = (h * 2 - 1) * p.size * 0.4f * p.amount; for (int k = 0; k < 3; k++) P3[k] += sh * side[k]; C3[0] *= 1 + 2 * p.amount; C3[2] *= 0.6f; if (h > 0.97f) s.A[i] = 0; });
}
static void s_points(Splat& s, const FxParams& p) {
    float k = clamp01(p.amount), dot = median_max_scale(s) * 0.3f;
    LOOP(for (int j = 0; j < 3; j++) { S3[j] = S3[j] * (1 - k) + dot * k; C3[j] *= 1 + 0.5f * k; } s.A[i] = std::max(s.A[i], k * 0.9f););
}
static void s_voxels(Splat& s, const FxParams& p) {
    float cell = std::max(p.cells, 1e-3f), k = clamp01(p.amount);
    LOOP(for (int j = 0; j < 3; j++) { float g = (std::floor(P3[j] / cell) + 0.5f) * cell; P3[j] = P3[j] * (1 - k) + g * k; S3[j] = S3[j] * (1 - k) + cell * 0.28f * k; });
}
static void s_twist(Splat& s, const FxParams& p) {
    Frame F = frame(s, p); float sw = 1 + 0.5f * std::sin(p.time * p.speed);
    LOOP(float ang = (F.u[i] - 0.5f) * TAU * p.amount * 0.5f * sw; float q[4], o[4]; rot_about(P3, F.centre, F.ax, ang, q); qmul(q, Q4, o); memcpy(Q4, o, sizeof o););
}
static void s_pulse(Splat& s, const FxParams& p) {
    Frame F = frame(s, p);
    LOOP(float ph = std::sin(p.time * p.speed * TAU * 0.5f - F.d[i] * 2.0f); float k = 1 + p.amount * 0.15f * ph;
         for (int j = 0; j < 3; j++) { P3[j] = F.org[j] + (P3[j] - F.org[j]) * k; S3[j] *= 1 + 0.2f * p.amount * ph; });
}
static void s_float(Splat& s, const FxParams& p) {
    float t = p.time * p.speed, a = p.amount * 0.12f * p.size;
    LOOP(float r1 = rnd(i, p.seed, 1), r2 = rnd(i, p.seed, 2), r3 = rnd(i, p.seed, 3);
         P3[0] += std::sin(t * (0.6f + r1) + r2 * TAU) * a; P3[1] += std::cos(t * (0.5f + r2) + r3 * TAU) * a; P3[2] += std::sin(t * (0.8f + r3) + r1 * TAU) * a;);
}
static void s_neon(Splat& s, const FxParams& p) {
    Frame F = frame(s, p); float k = clamp01(p.amount), t = p.time * p.speed * 0.25f;
    LOOP(float ph = fract(F.u[i] + t); float r[3] = {0.5f + 0.5f * std::cos(TAU * ph), 0.5f + 0.5f * std::cos(TAU * (ph + 0.33f)), 0.5f + 0.5f * std::cos(TAU * (ph + 0.67f))};
         float L = lum(C3); float bd = fmodp(F.u[i] - fmodp(t, 1.0f) + 0.5f, 1.0f) - 0.5f; float band = std::exp(-(bd / 0.06f) * (bd / 0.06f));
         for (int j = 0; j < 3; j++) C3[j] = C3[j] * (1 - k) + r[j] * (0.3f + 1.7f * L) * (1 + p.glow * band) * k;);
}
static void s_hologram(Splat& s, const FxParams& p) {
    Frame F = frame(s, p); float k = clamp01(p.amount), t = p.time * p.speed, flick = 0.85f + 0.15f * std::sin(t * 37.0f) * std::sin(t * 11.0f);
    float side[3]; side_of(F.ax, side); float tk = std::floor(t * 10.0f) * 7.0f;
    LOOP(float lines = 0.5f + 0.5f * std::sin((F.u[i] * F.diag / std::max(p.size, 1e-3f) * 8.0f - t * 2.0f) * TAU);
         float L = lum(C3); float tint[3] = {0.15f, 0.75f, 1.0f};
         for (int j = 0; j < 3; j++) C3[j] = C3[j] * (1 - k) + tint[j] * (0.4f + 1.6f * L) * (0.5f + 0.8f * lines) * flick * k;
         s.A[i] = s.A[i] * (1 - k) + s.A[i] * (0.35f + 0.65f * lines) * k;
         if (std::fmod(std::floor(F.u[i] * 60.0f + tk), 7.0f) == 0) { float sh = 0.02f * p.size * k; for (int j = 0; j < 3; j++) P3[j] += sh * side[j]; });
}
static void mixc(float* c, const float* t, float k) { for (int i = 0; i < 3; i++) c[i] = c[i] * (1 - k) + t[i] * k; }
static void s_height(Splat& s, const FxParams& p) {
    Frame F = frame(s, p); float k = clamp01(p.amount);
    LOOP(float r[3]; ramp_col(tri(F.u[i] + p.time * p.speed * 0.05f), p.ramp, r); mixc(C3, r, k););
}
static void s_depth(Splat& s, const FxParams& p) {
    Frame F = frame(s, p); float k = clamp01(p.amount);
    LOOP(float r[3]; ramp_col(tri(F.d[i] + p.time * p.speed * 0.05f), p.ramp, r); mixc(C3, r, k););
}
static void s_normals(Splat& s, const FxParams& p) {
    float k = clamp01(p.amount);
    LOOP(float n[3]; normal_of(S3, Q4, n); float r[3] = {clamp01(std::fabs(n[0]) * 0.9f + 0.1f), clamp01(std::fabs(n[1]) * 0.9f + 0.1f), clamp01(std::fabs(n[2]) * 0.9f + 0.1f)}; mixc(C3, r, k););
}
static void s_clip(Splat& s, const FxParams& p) {
    float c[3], h[3];
    if (p.has_clip) { for (int k = 0; k < 3; k++) { c[k] = p.clip_c[k]; h[k] = std::max(p.clip_h[k], 1e-4f); } }
    else { Frame F = frame(s, p); for (int k = 0; k < 3; k++) { c[k] = F.centre[k]; h[k] = std::max(F.size[k] * 0.5f * std::max(p.amount, 0.05f), 1e-4f); } }
    float w = std::max(p.edge, 0.02f) * 0.25f;
    std::vector<uint8_t> keep(s.n);
    LOOP(float r = 0; for (int k = 0; k < 3; k++) r = std::max(r, std::fabs((P3[k] - c[k]) / h[k]));
         float t = smooth((r - 1.0f) / w + 0.5f); float inside = p.invert ? t : 1.0f - t;
         float rim = std::exp(-std::pow((r - 1.0f) / (w * 1.5f), 2.0f));
         keep[i] = inside > 0.002f;
         if (p.glow > 0 && inside > 0.01f) glow_add(C3, rim, p);
         s.A[i] *= inside; float f = 0.3f + 0.7f * inside; for (int k = 0; k < 3; k++) S3[k] *= f;);
    s.keep(keep);
}
static void s_grade(Splat& s, const FxParams& p) {
    float ex = std::pow(2.0f, p.exposure);
    LOOP(for (int k = 0; k < 3; k++) C3[k] = std::max((C3[k] * ex - 0.18f) * p.contrast + 0.18f, 0.0f); huesat(C3, p.hue, 1.0f + p.sat););
}
static void s_simplify(Splat& s, const FxParams& p) {
    float keep = std::min(std::max(p.keep, 0.005f), 1.0f), f = std::cbrt(1.0f / keep);
    std::vector<uint8_t> m(s.n);
    LOOP(m[i] = rnd(i, p.seed, 3) < keep; if (m[i]) for (int k = 0; k < 3; k++) S3[k] *= f;);
    s.keep(m);
}
static void s_cleanup(Splat& s, const FxParams& p) {
    float cell = std::max(p.cells, 1e-3f); float lo[3] = {1e30f, 1e30f, 1e30f}, hi[3] = {-1e30f, -1e30f, -1e30f};
    for (size_t i = 0; i < s.n; i++) for (int k = 0; k < 3; k++) { lo[k] = std::min(lo[k], s.P[3 * i + k]); hi[k] = std::max(hi[k], s.P[3 * i + k]); }
    long long d[3]; for (int k = 0; k < 3; k++) d[k] = (long long)std::floor((hi[k] - lo[k]) / cell) + 1;
    std::vector<std::pair<long long, size_t>> key(s.n);
    for (size_t i = 0; i < s.n; i++) { long long a = (long long)std::floor((s.P[3 * i] - lo[0]) / cell), b = (long long)std::floor((s.P[3 * i + 1] - lo[1]) / cell), c = (long long)std::floor((s.P[3 * i + 2] - lo[2]) / cell); key[i] = {(a * d[1] + b) * d[2] + c, i}; }
    std::sort(key.begin(), key.end());
    std::vector<uint8_t> keep(s.n, 0);
    for (size_t a = 0; a < s.n;) { size_t b = a; while (b < s.n && key[b].first == key[a].first) b++; bool ok = (int)(b - a) >= p.min_count;
        for (size_t j = a; j < b; j++) { size_t i = key[j].second; float mx = std::max(S3[0], std::max(S3[1], S3[2])); keep[i] = ok && mx <= p.size && s.A[i] > 0.02f; } a = b; }
    s.keep(keep);
}

// ----------------------------------------------------------------- REVEAL
static float edge_of(float q) { return (q > 0 && q < 1) ? std::sin(q * (float)M_PI) : 0.0f; }
static void r_radial(Splat& s, const FxParams& p) {
    Frame F = frame(s, p);
    LOOP(float q = stage(p, F.d[i]); glow_add(C3, edge_of(q), p); s.A[i] *= smooth(q * 3); float f = std::sqrt(smooth(q)); for (int k = 0; k < 3; k++) S3[k] *= f;);
}
static void r_wipe(Splat& s, const FxParams& p) {
    Frame F = frame(s, p);
    LOOP(float q = stage(p, F.u[i]); float e = edge_of(q); glow_add(C3, e, p); float pop = smooth(q) * (1 + 0.4f * std::sin(q * (float)M_PI)); s.A[i] *= smooth(q * 4); for (int k = 0; k < 3; k++) S3[k] *= pop;);
}
static void r_dissolve(Splat& s, const FxParams& p) {
    Frame F = frame(s, p); std::vector<float> f(s.n); float lo = 1e9f, hi = -1e9f;
    for (size_t i = 0; i < s.n; i++) { f[i] = 0.65f * noise1(&s.P[3 * i], 1.0f / std::max(p.size, 1e-3f), p.seed) + 0.35f * rnd(i, p.seed); lo = std::min(lo, f[i]); hi = std::max(hi, f[i]); }
    LOOP(float ff = (f[i] - lo) / std::max(hi - lo, 1e-6f); float q = stage(p, ff); glow_add(C3, edge_of(q), p); s.A[i] *= q > 0.02f; float g = smooth(q); for (int k = 0; k < 3; k++) S3[k] *= g;);
}
static void r_points(Splat& s, const FxParams& p) {
    Frame F = frame(s, p); float dot = median_max_scale(s) * 0.3f;
    LOOP(float q = stage(p, std::pow(F.d[i], 0.9f)); float grow = smooth((q - 0.35f) / 0.65f); float br = 1 + 0.5f * p.glow * (1 - grow) * (q > 0);
         for (int k = 0; k < 3; k++) { S3[k] = (dot * (1 - grow) + S3[k] * grow) * (q > 0); C3[k] *= br; } s.A[i] *= q > 0.01f;);
}
static void r_assemble(Splat& s, const FxParams& p) {
    Frame F = frame(s, p);
    LOOP(float q = stage(p, 0.7f * F.u[i] + 0.3f * rnd(i, p.seed, 5)); float v[3] = {rnd(i, p.seed, 7) * 2 - 1, rnd(i, p.seed, 8) * 2 - 1, rnd(i, p.seed, 9) * 2 - 1};
         float far = p.amount * 1.2f * p.size * (0.4f + rnd(i, p.seed, 10)); float e = (1 - smooth(q)) * (1 - smooth(q));
         for (int k = 0; k < 3; k++) P3[k] += v[k] * far * e; s.A[i] *= smooth(q * 5); float g = 0.3f + 0.7f * smooth(q); for (int k = 0; k < 3; k++) S3[k] *= g;);
}
static void r_dust(Splat& s, const FxParams& p) {
    Frame F = frame(s, p); float wind[3] = {-F.ax[0] * 0.6f + 0.8f, -F.ax[1] * 0.6f + 0.24f, -F.ax[2] * 0.6f};
    LOOP(float q = stage(p, 1.0f - F.u[i] + 0.05f * rnd(i, p.seed)); float t[3]; sinnoise(P3, 1.0f / std::max(p.size, 1e-3f), p.time * p.speed, p.seed, t);
         float k = std::pow(1 - q, 1.5f); float m = p.amount * 1.5f * p.size * k * (0.5f + rnd(i, p.seed, 3));
         for (int j = 0; j < 3; j++) P3[j] += (wind[j] + t[j]) * m; s.A[i] *= smooth(q * 2); float g = 0.15f + 0.85f * smooth(q); for (int j = 0; j < 3; j++) S3[j] *= g;);
}
static void r_rain(Splat& s, const FxParams& p) {
    Frame F = frame(s, p);
    LOOP(float q = stage(p, 0.6f * F.u[i] + 0.4f * rnd(i, p.seed, 11)); float e = 1 - q;
         float bounce = q < 1 ? e * e * (1 - 0.25f * std::sin(q * 9.0f) * (q > 0.6f)) : 0.0f; float drop = p.amount * 1.5f * F.size[2] * bounce;
         for (int k = 0; k < 3; k++) P3[k] += F.ax[k] * drop; s.A[i] *= q > 0.0f; float g = smooth(q * 2); for (int k = 0; k < 3; k++) S3[k] *= g;);
}
static void r_vortex(Splat& s, const FxParams& p) {
    Frame F = frame(s, p);
    LOOP(float q = stage(p, F.d[i] * 0.7f + 0.3f * F.u[i]); float e = std::pow(1 - smooth(q), 1.5f); float ang = e * TAU * 1.5f * p.amount * 2.0f;
         float rq[4], o[4]; rot_about(P3, F.org, F.ax, ang, rq); for (int k = 0; k < 3; k++) P3[k] = F.org[k] + (P3[k] - F.org[k]) * (1 + 0.6f * e);
         s.A[i] *= smooth(q * 3); float g = 0.2f + 0.8f * smooth(q); for (int k = 0; k < 3; k++) S3[k] *= g; qmul(rq, Q4, o); memcpy(Q4, o, sizeof o););
}
static void r_plasma(Splat& s, const FxParams& p) {
    Frame F = frame(s, p); std::vector<float> f(s.n); float lo = 1e9f, hi = -1e9f;
    for (size_t i = 0; i < s.n; i++) { f[i] = 0.75f * F.u[i] + 0.25f * noise1(&s.P[3 * i], 1.0f / std::max(p.size, 1e-3f), p.seed); lo = std::min(lo, f[i]); hi = std::max(hi, f[i]); }
    LOOP(float q = stage(p, (f[i] - lo) / std::max(hi - lo, 1e-6f)); float heat = 1 - smooth(q);
         float rp[3] = {std::min(std::max(heat * 3.0f, 0.f), 1.5f), std::min(std::max(heat * 3.0f - 0.7f, 0.f), 1.2f), std::min(std::max(heat * 3.0f - 1.9f, 0.f), 1.0f)};
         float mx = smooth((q - 0.5f) / 0.5f); bool live = q > 0;
         if (live) for (int k = 0; k < 3; k++) C3[k] = rp[k] * (1 + 6 * heat) * p.glow * 0.5f * (1 - mx) + C3[k] * mx;
         s.A[i] *= q > 0.01f; float g = (live ? 1 + 0.8f * heat : 1.0f) * smooth(q * 4); for (int k = 0; k < 3; k++) S3[k] *= g;);
}
static void r_blocks(Splat& s, const FxParams& p) {
    float cell = std::max(p.cells, 1e-3f), tick = std::floor(p.time * p.speed * 12.0f);
    LOOP(float g0 = std::floor(P3[0] / cell), g1 = std::floor(P3[1] / cell), g2 = std::floor(P3[2] / cell);
         float h = fmodp(std::sin(g0 * 12.9898f + g1 * 78.233f + g2 * 37.719f + p.seed) * 43758.5453f, 1.0f);
         float q = stage(p, h); float fl = fmodp(std::sin(g0 * 3.1f + g1 * 5.3f + tick) * 9973.1f, 1.0f); bool ing = q > 0 && q < 1;
         if (ing) { C3[0] = 0.1f * (1 + p.glow); C3[1] = 1.0f * (1 + p.glow); C3[2] = 1.0f * (1 + p.glow); }
         bool vis = q >= 1 || (ing && fl > 0.5f); s.A[i] *= vis;);
}
static void r_grow(Splat& s, const FxParams& p) {
    Frame F = frame(s, p);
    LOOP(float f = p.directional ? F.u[i] : F.d[i]; float nz = noise1(P3, 1.0f / std::max(p.size, 1e-3f), p.seed);
         f = clamp01(f + (nz - 0.5f) * p.amount * 0.35f); float q = stage(p, f); float front = edge_of(q); float near_ = (1 - smooth(q)) * (q > 0);
         float sh = 1 - p.shrink * near_; roundish(S3, p.roundness * near_); for (int k = 0; k < 3; k++) S3[k] *= sh;
         float d[3]; sinnoise(P3, 1.0f / std::max(p.size, 1e-3f), p.time * p.speed, p.seed, d); float dm = front * p.displace * p.size * 0.3f; for (int k = 0; k < 3; k++) P3[k] += d[k] * dm;
         float g = std::pow(front, std::max(p.falloff, 0.1f)); if (p.hue != 0 || p.sat != 0) huesat(C3, p.hue * front, 1 + p.sat * front); glow_add(C3, g, p); s.A[i] *= smooth(q * 4););
}
static void r_attract(Splat& s, const FxParams& p) {
    Frame F = frame(s, p); float a = 1 - clamp01(p.progress), spread = std::max(p.edge, 0.02f), dinf = p.dist_inf;
    LOOP(float delay = 0.7f * (spread * rnd(i, p.seed, 5) + dinf * F.d[i]) / (spread + dinf + 1e-6f); float lp = clamp01((a - delay) / 0.3f);
         float e = std::pow(lp, std::max(p.ease, 0.1f)); float w[3]; sinnoise(P3, 1.0f / std::max(p.size, 1e-3f), p.time * p.speed, p.seed, w);
         float wm = std::sin(lp * (float)M_PI) * p.amount * p.size * 0.5f; for (int k = 0; k < 3; k++) P3[k] += (F.org[k] - P3[k]) * e + w[k] * wm;
         roundish(S3, p.roundness * lp); for (int k = 0; k < 3; k++) S3[k] *= 1 - p.shrink * e;
         huesat(C3, p.hue * e, 1 + p.sat * e); glow_add(C3, smooth(lp) * (lp < 1.0f), p); s.A[i] *= lp < 0.999f;);
}

void apply_effect(Splat& s, const FxParams& pin) {
    FxParams p = pin;
    if (p.kind == 2) {
        float pr = clamp01(p.progress); p.progress = p.reverse ? 1 - pr : pr;
        if (p.progress >= 1.0f) return;
        static void (*R[])(Splat&, const FxParams&) = {r_radial, r_wipe, r_dissolve, r_points, r_assemble, r_dust, r_rain, r_vortex, r_plasma, r_blocks, r_grow, r_attract};
        if (p.effect >= 0 && p.effect < N_REVEAL) R[p.effect](s, p);
    } else if (p.kind == 1) {
        static void (*S[])(Splat&, const FxParams&) = {s_ripple, s_turbulence, s_glitch, s_points, s_voxels, s_twist, s_pulse, s_float, s_neon, s_hologram, s_height, s_depth, s_normals, s_clip, s_grade, s_simplify, s_cleanup};
        if (p.effect >= 0 && p.effect < N_STATIC) S[p.effect](s, p);
    }
}

}  // namespace vz
