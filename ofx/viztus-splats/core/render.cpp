// A software splat rasteriser: project, sort by depth, bin to 16x16 tiles, composite front to back. CPU, all cores.
#include "core.h"
#include <algorithm>
#include <cmath>
#include <cstring>
#include <numeric>

namespace vz {

struct Proj { float x, y, depth, ca, cb, cc; float r; float cr, cg, cb2, alpha; };

void render(const Splat& s, const Camera& cam, int W, int H, float splat_scale, std::vector<float>& out) {
    out.assign((size_t)W * H * 4, 0.0f);
    if (!s.n || W < 1 || H < 1) return;
    // camera basis, Y up
    float pos[3] = {cam.pos[0], cam.pos[1], cam.pos[2]}, f[3];
    if (cam.look_at) { for (int k = 0; k < 3; k++) f[k] = cam.target[k] - pos[k]; }
    else { float yw = cam.yaw * (float)M_PI / 180.f, pt = cam.pitch * (float)M_PI / 180.f; f[0] = std::sin(yw) * std::cos(pt); f[1] = std::sin(pt); f[2] = -std::cos(yw) * std::cos(pt); }
    float fl = std::sqrt(f[0] * f[0] + f[1] * f[1] + f[2] * f[2]); if (fl < 1e-9f) { f[0] = 0; f[1] = 0; f[2] = -1; fl = 1; } for (int k = 0; k < 3; k++) f[k] /= fl;
    float up0[3] = {0, 1, 0}; if (std::fabs(f[1]) > 0.999f) { up0[1] = 0; up0[2] = -1; }
    float r[3] = {f[1] * up0[2] - f[2] * up0[1], f[2] * up0[0] - f[0] * up0[2], f[0] * up0[1] - f[1] * up0[0]};
    float rl = std::sqrt(r[0] * r[0] + r[1] * r[1] + r[2] * r[2]); for (int k = 0; k < 3; k++) r[k] /= rl;
    float u[3] = {r[1] * f[2] - r[2] * f[1], r[2] * f[0] - r[0] * f[2], r[0] * f[1] - r[1] * f[0]};
    float ro = cam.roll * (float)M_PI / 180.f, cr = std::cos(ro), sr = std::sin(ro);
    float r2[3], u2[3]; for (int k = 0; k < 3; k++) { r2[k] = r[k] * cr + u[k] * sr; u2[k] = -r[k] * sr + u[k] * cr; }
    float focal = 0.5f * W / std::tan(0.5f * cam.fov * (float)M_PI / 180.f);
    float cx = 0.5f * W, cy = 0.5f * H;
    // project
    std::vector<Proj> pr(s.n); std::vector<uint8_t> vis(s.n, 0);
    parallel_for(s.n, [&](size_t b, size_t e) {
        for (size_t i = b; i < e; i++) {
            const float* p = &s.P[3 * i]; float d[3] = {p[0] - pos[0], p[1] - pos[1], p[2] - pos[2]};
            float X = d[0] * r2[0] + d[1] * r2[1] + d[2] * r2[2], Y = d[0] * u2[0] + d[1] * u2[1] + d[2] * u2[2], Z = d[0] * f[0] + d[1] * f[1] + d[2] * f[2];
            if (Z < 0.05f || s.A[i] < 0.004f) continue;
            // 3D covariance R S S R^T
            const float* q = &s.Q[4 * i]; float qn = std::sqrt(q[0] * q[0] + q[1] * q[1] + q[2] * q[2] + q[3] * q[3]); float w = q[0] / qn, x = q[1] / qn, y = q[2] / qn, z = q[3] / qn;
            float Rm[9] = {1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y), 2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x), 2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)};
            float sc[3] = {s.S[3 * i] * splat_scale, s.S[3 * i + 1] * splat_scale, s.S[3 * i + 2] * splat_scale};
            float Sg[9]; for (int a = 0; a < 3; a++) for (int c = 0; c < 3; c++) Sg[3 * a + c] = Rm[3 * a] * sc[0] * sc[0] * Rm[3 * c] + Rm[3 * a + 1] * sc[1] * sc[1] * Rm[3 * c + 1] + Rm[3 * a + 2] * sc[2] * sc[2] * Rm[3 * c + 2];
            // view rows: r2, u2, f ; J (image y down): [fx/Z 0 -fx X/Z^2; 0 -fy/Z fy Y/Z^2]
            float lim = 1.3f * 0.5f * W / focal; (void)lim;
            float jx = focal / Z, jz = -focal * X / (Z * Z), jy = -focal / Z, jzy = focal * Y / (Z * Z);
            const float* V[3] = {r2, u2, f};
            float T0[3], T1[3];                                   // rows of J * W
            for (int c = 0; c < 3; c++) { T0[c] = jx * V[0][c] + jz * V[2][c]; T1[c] = jy * V[1][c] + jzy * V[2][c]; }
            float A0[3], A1[3];                                   // T * Sigma
            for (int c = 0; c < 3; c++) { A0[c] = T0[0] * Sg[c] + T0[1] * Sg[3 + c] + T0[2] * Sg[6 + c]; A1[c] = T1[0] * Sg[c] + T1[1] * Sg[3 + c] + T1[2] * Sg[6 + c]; }
            float c00 = A0[0] * T0[0] + A0[1] * T0[1] + A0[2] * T0[2] + 0.3f, c01 = A0[0] * T1[0] + A0[1] * T1[1] + A0[2] * T1[2], c11 = A1[0] * T1[0] + A1[1] * T1[1] + A1[2] * T1[2] + 0.3f;
            float det = c00 * c11 - c01 * c01; if (det <= 1e-12f) continue;
            float mid = 0.5f * (c00 + c11), lam = mid + std::sqrt(std::max(0.1f, mid * mid - det));
            float rad = std::ceil(3.0f * std::sqrt(lam));
            float px = cx + focal * X / Z, py = cy - focal * Y / Z;
            if (px + rad < 0 || px - rad >= W || py + rad < 0 || py - rad >= H) continue;
            pr[i] = {px, py, Z, c11 / det, -c01 / det, c00 / det, rad, s.C[3 * i], s.C[3 * i + 1], s.C[3 * i + 2], std::min(s.A[i], 0.99f)};
            vis[i] = 1;
        }
    });
    std::vector<uint32_t> order; order.reserve(s.n);
    for (size_t i = 0; i < s.n; i++) if (vis[i]) order.push_back((uint32_t)i);
    std::sort(order.begin(), order.end(), [&](uint32_t a, uint32_t b) { return pr[a].depth < pr[b].depth; });
    // tiles
    const int TS = 16; int TX = (W + TS - 1) / TS, TY = (H + TS - 1) / TS;
    std::vector<uint32_t> cnt((size_t)TX * TY + 1, 0);
    auto range = [&](const Proj& p, int& x0, int& x1, int& y0, int& y1) {
        x0 = std::max(0, (int)std::floor((p.x - p.r) / TS)); x1 = std::min(TX - 1, (int)std::floor((p.x + p.r) / TS));
        y0 = std::max(0, (int)std::floor((p.y - p.r) / TS)); y1 = std::min(TY - 1, (int)std::floor((p.y + p.r) / TS)); };
    for (uint32_t i : order) { int x0, x1, y0, y1; range(pr[i], x0, x1, y0, y1); for (int ty = y0; ty <= y1; ty++) for (int tx = x0; tx <= x1; tx++) cnt[ty * TX + tx + 1]++; }
    for (size_t t = 1; t < cnt.size(); t++) cnt[t] += cnt[t - 1];
    std::vector<uint32_t> list(cnt.back()), fillp(cnt.begin(), cnt.end() - 1);
    for (uint32_t i : order) { int x0, x1, y0, y1; range(pr[i], x0, x1, y0, y1); for (int ty = y0; ty <= y1; ty++) for (int tx = x0; tx <= x1; tx++) list[fillp[ty * TX + tx]++] = i; }
    parallel_for((size_t)TX * TY, [&](size_t tb, size_t te) {
        for (size_t t = tb; t < te; t++) {
            int tx = t % TX, ty = t / TX; int xa = tx * TS, ya = ty * TS, xb = std::min(W, xa + TS), yb = std::min(H, ya + TS);
            for (int y = ya; y < yb; y++) for (int x = xa; x < xb; x++) {
                float T = 1, R = 0, G = 0, B = 0; float fx = x + 0.5f, fy = y + 0.5f;
                for (uint32_t k = cnt[t]; k < cnt[t + 1]; k++) {
                    const Proj& p = pr[list[k]]; float dx = fx - p.x, dy = fy - p.y;
                    float pw = -0.5f * (p.ca * dx * dx + 2 * p.cb * dx * dy + p.cc * dy * dy); if (pw > 0 || pw < -9.0f) continue;
                    float a = std::min(0.99f, p.alpha * std::exp(pw)); if (a < 1.0f / 255.0f) continue;
                    float wgt = a * T; R += p.cr * wgt; G += p.cg * wgt; B += p.cb2 * wgt; T *= 1 - a; if (T < 1e-3f) break;
                }
                float* o = &out[((size_t)y * W + x) * 4]; o[0] = R; o[1] = G; o[2] = B; o[3] = 1 - T;
            }
        }
    }, 16);
}

}  // namespace vz
