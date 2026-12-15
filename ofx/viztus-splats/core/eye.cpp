#include "core.h"
#include <algorithm>
#include <cmath>

namespace vz {

bool find_eye(const Splat& s, float eye[3]) {
    if (s.n < 1000) return false;
    const float c = 0.2f;
    std::vector<uint32_t> keep; keep.reserve(s.n / 2);
    for (size_t i = 0; i < s.n; i++) { float mx = std::max(s.S[3 * i], std::max(s.S[3 * i + 1], s.S[3 * i + 2])); if (s.A[i] > 0.3f && mx < 0.3f) keep.push_back((uint32_t)i); }
    if (keep.size() < 1000) return false;
    float lo[3], hi[3];
    for (int k = 0; k < 3; k++) { std::vector<float> v; size_t st = std::max<size_t>(1, keep.size() / 100000); for (size_t j = 0; j < keep.size(); j += st) v.push_back(s.P[3 * keep[j] + k]);
        std::sort(v.begin(), v.end()); lo[k] = v[v.size() / 100]; hi[k] = v[v.size() - 1 - v.size() / 100]; }
    int d[3]; for (int k = 0; k < 3; k++) d[k] = (int)std::ceil((hi[k] - lo[k]) / c) + 1;
    if ((long long)d[0] * d[1] * d[2] > 60000000LL) return false;
    std::vector<uint8_t> occ((size_t)d[0] * d[1] * d[2], 0);
    auto at = [&](int x, int y, int z) -> uint8_t { if (x < 0 || y < 0 || z < 0 || x >= d[0] || y >= d[1] || z >= d[2]) return 0; return occ[((size_t)x * d[1] + y) * d[2] + z]; };
    double cx = 0, cz = 0; size_t cn = 0;
    for (uint32_t i : keep) { int q[3]; bool ok = true; for (int k = 0; k < 3; k++) { q[k] = (int)std::floor((s.P[3 * i + k] - lo[k]) / c); if (q[k] < 0 || q[k] >= d[k]) ok = false; }
        if (ok) { occ[((size_t)q[0] * d[1] + q[1]) * d[2] + q[2]] = 1; cx += q[0]; cz += q[2]; cn++; } }
    if (!cn) return false; cx /= cn; cz /= cn;
    const int eyeH = 8;                                   // 1.6 m
    double best = -1e30; int bx = 0, by = 0, bz = 0; bool found = false;
    for (int x = 2; x < d[0] - 2; x += 2) for (int z = 2; z < d[2] - 2; z += 2) {
        for (int y = 0; y + eyeH + 2 < d[1]; y++) {
            if (!at(x, y, z) && !(at(x + 1, y, z) || at(x, y, z + 1))) continue;       // a floor voxel (or next to one)
            if (!at(x, y, z)) continue;
            bool free_ = true; for (int k = 1; k <= eyeH + 2 && free_; k++) for (int dx = -2; dx <= 2 && free_; dx++) for (int dz = -2; dz <= 2; dz++) if (at(x + dx, y + k, z + dz)) { free_ = false; break; }
            if (!free_) continue;                          // something stands over this spot
            int ey = y + eyeH; int hits = 0;
            for (int a = 0; a < 8; a++) { float ang = a * 0.7853982f, dx = std::cos(ang), dz = std::sin(ang); bool hit = false;
                for (int st = 3; st < 90 && !hit; st++) { int px = (int)std::lround(x + dx * st), pz = (int)std::lround(z + dz * st); for (int dy = -2; dy <= 2; dy++) if (at(px, ey + dy, pz)) { hit = true; break; } }
                hits += hit; }
            if (hits < 8) continue;
            double score = -std::hypot(x - cx, z - cz) * 0.5; if (score > best) { best = score; bx = x; by = ey; bz = z; found = true; }
        }
    }
    if (!found) return false;
    eye[0] = lo[0] + (bx + 0.5f) * c; eye[1] = lo[1] + (by + 0.5f) * c; eye[2] = lo[2] + (bz + 0.5f) * c;
    return true;
}

}  // namespace vz
