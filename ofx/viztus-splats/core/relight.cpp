// Relighting a splat with lamps: normals from the shortest axis, a voxel grid of absorbed light, shadows marched per occupied voxel.
// A port of relight.py (the Blender add-on), so the two look alike.
#include "core.h"
#include <algorithm>
#include <cmath>
#include <cstring>
#include <map>
#include <memory>

namespace vz {

struct Grid {
    float lo[3]; float c; long long dims[3];
    std::vector<float> tau;               // dense, dims
    std::vector<int32_t> vox;             // flat index of each occupied voxel
    std::vector<int32_t> inv;             // per splat: its occupied voxel number
    std::vector<float> M;                 // per occupied voxel: mean n x n (xx yy zz xy xz yz)
    std::vector<float> cnt;
    std::vector<float> n;                 // per splat normals
    size_t N = 0;
};

static void normal_of(const float* S, const float* Q, float n[3]) {
    float nn = std::sqrt(Q[0] * Q[0] + Q[1] * Q[1] + Q[2] * Q[2] + Q[3] * Q[3]); nn = std::max(nn, 1e-9f);
    float w = Q[0] / nn, x = Q[1] / nn, y = Q[2] / nn, z = Q[3] / nn;
    int i = (S[0] <= S[1] && S[0] <= S[2]) ? 0 : (S[1] <= S[2] ? 1 : 2);
    if (i == 0) { n[0] = 1 - 2 * (y * y + z * z); n[1] = 2 * (x * y + w * z); n[2] = 2 * (x * z - w * y); }
    else if (i == 1) { n[0] = 2 * (x * y - w * z); n[1] = 1 - 2 * (x * x + z * z); n[2] = 2 * (y * z + w * x); }
    else { n[0] = 2 * (x * z + w * y); n[1] = 2 * (y * z - w * x); n[2] = 1 - 2 * (x * x + y * y); }
}
static float pct(std::vector<float> v, double q) {
    size_t stride = std::max<size_t>(1, v.size() / 200000); std::vector<float> s; for (size_t i = 0; i < v.size(); i += stride) s.push_back(v[i]);
    size_t k = (size_t)std::llround(q / 100.0 * (s.size() - 1)); std::nth_element(s.begin(), s.begin() + k, s.end()); return s[k];
}
static void blur3(std::vector<float>& t, const long long d[3]) {          // 3-tap box blur on each axis (edges clamp)
    std::vector<float> o(t.size());
    for (int ax = 0; ax < 3; ax++) {
        long long st = ax == 0 ? d[1] * d[2] : (ax == 1 ? d[2] : 1), len = d[ax];
        parallel_for((size_t)(d[0] * d[1] * d[2]), [&](size_t b, size_t e) {
            for (size_t f = b; f < e; f++) {
                long long c = (f / st) % len;
                float a = t[f], l = c > 0 ? t[f - st] : t[f], r = c + 1 < len ? t[f + st] : t[f];
                o[f] = (l + a + r) / 3.0f;
            }
        });
        t.swap(o);
    }
}

// cell/box given: a fine grid in exactly that box
static std::shared_ptr<Grid> prepare(const Splat& s, int res, float density, int soft, float cell = 0, const float* blo = nullptr, const float* bhi = nullptr) {
    auto G = std::make_shared<Grid>(); G->N = s.n;
    G->n.resize(3 * s.n);
    parallel_for(s.n, [&](size_t b, size_t e) { for (size_t i = b; i < e; i++) normal_of(&s.S[3 * i], &s.Q[4 * i], &G->n[3 * i]); });
    float lo[3], hi[3]; float c;
    if (blo) { for (int k = 0; k < 3; k++) { lo[k] = blo[k]; hi[k] = bhi[k]; } c = cell; }
    else {
        std::vector<float> v(s.n); float mx = 0;
        for (int k = 0; k < 3; k++) { for (size_t i = 0; i < s.n; i++) v[i] = s.P[3 * i + k]; lo[k] = pct(v, 0.2); hi[k] = pct(v, 99.8); }
        for (int k = 0; k < 3; k++) { float pad = (hi[k] - lo[k]) * 0.01f + 1e-3f; lo[k] -= pad; hi[k] += pad; mx = std::max(mx, hi[k] - lo[k]); }
        c = mx / std::max(res, 8);
    }
    G->c = c; for (int k = 0; k < 3; k++) { G->lo[k] = lo[k]; G->dims[k] = (long long)std::ceil((hi[k] - lo[k]) / c) + 1; }
    long long D0 = G->dims[0], D1 = G->dims[1], D2 = G->dims[2]; size_t total = (size_t)(D0 * D1 * D2);
    std::vector<int32_t> flat(s.n);
    std::vector<double> tau(total, 0.0);
    for (size_t i = 0; i < s.n; i++) {
        long long q[3]; for (int k = 0; k < 3; k++) q[k] = std::min(std::max((long long)std::floor((s.P[3 * i + k] - lo[k]) / c), 0LL), G->dims[k] - 1);
        long long f = (q[0] * D1 + q[1]) * D2 + q[2]; flat[i] = (int32_t)f;
        float sa = s.S[3 * i], sb = s.S[3 * i + 1], sc = s.S[3 * i + 2]; float m0 = std::max(sa, std::max(sb, sc)), m2 = std::min(sa, std::min(sb, sc)), m1 = sa + sb + sc - m0 - m2;
        float area = 2 * (float)M_PI * m0 * m1; float a = std::min(std::max(s.A[i], 0.f), 1.f);
        tau[f] += a * a * std::min(area, c * c) / (c * c);
    }
    G->tau.resize(total); for (size_t i = 0; i < total; i++) G->tau[i] = (float)(tau[i] * density);
    for (int it = 0; it < soft; it++) blur3(G->tau, G->dims);
    std::vector<int32_t> map(total, -1); std::vector<int32_t> occ;
    for (size_t i = 0; i < s.n; i++) if (map[flat[i]] < 0) { map[flat[i]] = 0; occ.push_back(flat[i]); }
    std::sort(occ.begin(), occ.end()); for (size_t j = 0; j < occ.size(); j++) map[occ[j]] = (int32_t)j;
    G->vox = occ; G->inv.resize(s.n); for (size_t i = 0; i < s.n; i++) G->inv[i] = map[flat[i]];
    size_t V = occ.size(); G->cnt.assign(V, 0); G->M.assign(6 * V, 0);
    std::vector<double> M(6 * V, 0.0);
    for (size_t i = 0; i < s.n; i++) { const float* n = &G->n[3 * i]; size_t j = G->inv[i]; G->cnt[j] += 1;
        M[6 * j] += n[0] * n[0]; M[6 * j + 1] += n[1] * n[1]; M[6 * j + 2] += n[2] * n[2]; M[6 * j + 3] += n[0] * n[1]; M[6 * j + 4] += n[0] * n[2]; M[6 * j + 5] += n[1] * n[2]; }
    for (size_t j = 0; j < V; j++) for (int k = 0; k < 6; k++) G->M[6 * j + k] = (float)(M[6 * j + k] / std::max(G->cnt[j], 1.0f));
    return G;
}

// transmittance per occupied voxel
static std::vector<float> transmittance(const Grid& G, const Light& L, int smoothn) {
    long long D0 = G.dims[0], D1 = G.dims[1], D2 = G.dims[2]; size_t V = G.vox.size();
    std::vector<float> Tv(V);
    int kmax = (int)std::sqrt((double)(D0 * D0 + D1 * D1 + D2 * D2)) + 2; float c = G.c;
    parallel_for(V, [&](size_t b, size_t e) {
        for (size_t j = b; j < e; j++) {
            long long f = G.vox[j]; long long i = f / (D1 * D2), jj = (f / D2) % D1, k = f % D2;
            float pc[3] = {G.lo[0] + (i + 0.5f) * c, G.lo[1] + (jj + 0.5f) * c, G.lo[2] + (k + 0.5f) * c}; float d[3]; float dist;
            if (L.type == 1) { for (int a = 0; a < 3; a++) d[a] = L.dir[a]; dist = 1e9f; }
            else { float v[3] = {L.pos[0] - pc[0], L.pos[1] - pc[1], L.pos[2] - pc[2]}; dist = std::sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2]); for (int a = 0; a < 3; a++) d[a] = v[a] / std::max(dist, 1e-6f); }
            float acc = 0;
            for (int st = 0; st < kmax; st++) {
                float t = (st + 2.5f) * c; if (t >= dist) break;
                long long q[3]; bool ok = true;
                for (int a = 0; a < 3; a++) { q[a] = (long long)std::floor((pc[a] + d[a] * t - G.lo[a]) / c); if (q[a] < 0 || q[a] >= G.dims[a]) { ok = false; break; } }
                if (!ok) break;
                acc += G.tau[(q[0] * D1 + q[1]) * D2 + q[2]];
            }
            Tv[j] = std::exp(-acc);
        }
    });
    // smooth over neighbouring occupied voxels
    size_t total = (size_t)(D0 * D1 * D2);
    std::vector<float> Tg(total, 0.f), Wg(total, 0.f);
    for (size_t j = 0; j < V; j++) { Tg[G.vox[j]] = Tv[j]; Wg[G.vox[j]] = 1; }
    for (int it = 0; it < smoothn; it++) { blur3(Tg, G.dims); blur3(Wg, G.dims); }
    for (size_t j = 0; j < V; j++) Tv[j] = Tg[G.vox[j]] / std::max(Wg[G.vox[j]], 1e-6f);
    return Tv;
}

static void irradiance(const Grid& G, const float* P, size_t n, const Light& L, const std::vector<float>* Tv, float wrap, float* out /* 3n, added */, const uint32_t* idx = nullptr, const float* w3 = nullptr) {
    (void)idx; (void)w3;
    parallel_for(n, [&](size_t b, size_t e) {
        for (size_t i = b; i < e; i++) {
            const float* nn = &G.n[3 * i]; float l[3], en;
            if (L.type == 1) { for (int a = 0; a < 3; a++) l[a] = L.dir[a]; en = 1; }
            else { float v[3] = {L.pos[0] - P[3 * i], L.pos[1] - P[3 * i + 1], L.pos[2] - P[3 * i + 2]}; float r2 = std::max(v[0] * v[0] + v[1] * v[1] + v[2] * v[2], 1e-4f); float r = std::sqrt(r2);
                for (int a = 0; a < 3; a++) l[a] = v[a] / r; en = 1.0f / (4.0f * (float)M_PI * (float)M_PI * r2);
                if (L.type == 2) { float cs = -(l[0] * L.axis[0] + l[1] * L.axis[1] + l[2] * L.axis[2]); float half = std::cos(L.cone * 0.5f); float bl = std::max(L.blend, 1e-3f);
                    en *= std::min(std::max((cs - half) / (bl * (1 - half) + 1e-6f), 0.f), 1.f); } }
            size_t j = G.inv[i]; const float* M = &G.M[6 * j];
            float q = l[0] * l[0] * M[0] + l[1] * l[1] * M[1] + l[2] * l[2] * M[2] + 2 * l[0] * l[1] * M[3] + 2 * l[0] * l[2] * M[4] + 2 * l[1] * l[2] * M[5];
            float own = std::fabs(nn[0] * l[0] + nn[1] * l[1] + nn[2] * l[2]); float k = G.cnt[j] >= 4 ? 0.85f : 0.0f;
            float cosn = own * (1 - k) + std::sqrt(std::max(q, 0.f)) * k;
            float lam = cosn * (1 - wrap) + wrap; float T = Tv ? (*Tv)[j] : 1.0f; float w = en * lam * T;
            for (int a = 0; a < 3; a++) out[3 * i + a] += w * L.color[a];
        }
    });
}

struct RelightCache {
    std::shared_ptr<Grid> G; size_t N = 0; int res = 0; float density = -1; int soft = -1; const void* tag = nullptr;
    struct Fine { std::vector<uint32_t> m; std::shared_ptr<Grid> G2; std::vector<float> T2; };
    std::map<std::string, std::vector<float>> T;       // coarse shadow per light
    std::map<std::string, Fine> F;
};
RelightCache* relight_new() { return new RelightCache(); }
void relight_free(RelightCache* c) { delete c; }
void relight_invalidate_geometry(RelightCache* c) { c->G.reset(); c->T.clear(); c->F.clear(); }

static std::string lkey(const Light& L, const char* tag) {
    char b[200]; snprintf(b, sizeof b, "%s%d:%.3f,%.3f,%.3f:%.3f,%.3f,%.3f", tag, L.type, L.pos[0], L.pos[1], L.pos[2], L.dir[0], L.dir[1], L.dir[2]); return b;
}

void relight_apply(RelightCache* rc, Splat& s, const std::vector<Light>& lights, const RelightParams& p) {
    if (!s.n) return;
    if (!rc->G || rc->N != s.n || rc->res != p.res || rc->density != p.density || rc->soft != p.soft) {
        rc->G = prepare(s, p.res, p.density, p.soft); rc->N = s.n; rc->res = p.res; rc->density = p.density; rc->soft = p.soft; rc->T.clear(); rc->F.clear();
    }
    const Grid& G = *rc->G;
    std::vector<float> lit(3 * s.n);
    parallel_for(s.n, [&](size_t b, size_t e) { for (size_t i = b; i < e; i++) for (int k = 0; k < 3; k++) lit[3 * i + k] = p.ambient[k]; });
    for (const Light& L : lights) {
        const std::vector<float>* Tv = nullptr;
        if (p.shadows) { std::string key = lkey(L, "c"); auto it = rc->T.find(key); if (it == rc->T.end()) { if (rc->T.size() > 24) rc->T.clear(); it = rc->T.emplace(key, transmittance(G, L, std::max(1, p.soft))).first; } Tv = &it->second; }
        std::vector<float> e(3 * s.n, 0.f);
        irradiance(G, s.P.data(), s.n, L, Tv, p.wrap, e.data());
        if (p.fine > 0 && L.type != 1) {
            char tag[64]; snprintf(tag, sizeof tag, "f%.4f,%.2f,", p.fine, p.reach); std::string key = lkey(L, tag);
            auto it = rc->F.find(key);
            if (it == rc->F.end()) {
                if (rc->F.size() > 8) rc->F.clear();
                RelightCache::Fine f;
                for (size_t i = 0; i < s.n; i++) { float dx = s.P[3 * i] - L.pos[0], dy = s.P[3 * i + 1] - L.pos[1], dz = s.P[3 * i + 2] - L.pos[2]; if (dx * dx + dy * dy + dz * dz < p.reach * p.reach) f.m.push_back((uint32_t)i); }
                if (f.m.size() >= 50) {
                    Splat sub; sub.resize(f.m.size());
                    for (size_t j = 0; j < f.m.size(); j++) { size_t i = f.m[j]; for (int k = 0; k < 3; k++) { sub.P[3 * j + k] = s.P[3 * i + k]; sub.S[3 * j + k] = s.S[3 * i + k]; } for (int k = 0; k < 4; k++) sub.Q[4 * j + k] = s.Q[4 * i + k]; sub.A[j] = s.A[i]; }
                    float blo[3], bhi[3]; for (int k = 0; k < 3; k++) { blo[k] = L.pos[k] - p.reach - p.fine; bhi[k] = L.pos[k] + p.reach + p.fine; }
                    f.G2 = prepare(sub, 0, p.density, p.soft, p.fine, blo, bhi);
                    if (p.shadows) f.T2 = transmittance(*f.G2, L, 1);
                }
                it = rc->F.emplace(key, std::move(f)).first;
            }
            RelightCache::Fine& f = it->second;
            if (f.G2) {
                size_t m = f.m.size(); std::vector<float> P2(3 * m), e2(3 * m, 0.f);
                for (size_t j = 0; j < m; j++) for (int k = 0; k < 3; k++) P2[3 * j + k] = s.P[3 * f.m[j] + k];
                irradiance(*f.G2, P2.data(), m, L, p.shadows ? &f.T2 : nullptr, p.wrap, e2.data());
                for (size_t j = 0; j < m; j++) { size_t i = f.m[j]; float d = std::sqrt(std::pow(s.P[3 * i] - L.pos[0], 2.f) + std::pow(s.P[3 * i + 1] - L.pos[1], 2.f) + std::pow(s.P[3 * i + 2] - L.pos[2], 2.f));
                    float w = std::min(std::max((p.reach - d) / (0.3f * p.reach), 0.f), 1.f); w = w * w * (3 - 2 * w);
                    for (int k = 0; k < 3; k++) e[3 * i + k] = e[3 * i + k] * (1 - w) + e2[3 * j + k] * w; }
            }
        }
        for (size_t i = 0; i < 3 * s.n; i++) lit[i] += e[i];
    }
    float ex = std::pow(2.0f, p.exposure), k = std::min(std::max(p.response, 0.f), 1.f);
    parallel_for(s.n, [&](size_t b, size_t e) { for (size_t i = b; i < e; i++) for (int a = 0; a < 3; a++) { float c = s.C[3 * i + a]; s.C[3 * i + a] = c * (1 - k) + c * lit[3 * i + a] * ex * k; } });
}

}  // namespace vz
