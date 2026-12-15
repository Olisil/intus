#include "core.h"
#include <cmath>
#include <cstdio>
#include <cstring>
#include <map>
#include <thread>
#include <algorithm>

namespace vz {

void parallel_for(size_t n, const std::function<void(size_t, size_t)>& fn, size_t min_parallel) {
    unsigned t = std::max(1u, std::thread::hardware_concurrency());
    if (n < min_parallel || t == 1) { fn(0, n); return; }
    std::vector<std::thread> th;
    size_t chunk = (n + t - 1) / t;
    for (unsigned i = 0; i < t; i++) {
        size_t b = i * chunk, e = std::min(n, b + chunk);
        if (b >= e) break;
        th.emplace_back([=, &fn] { fn(b, e); });
    }
    for (auto& x : th) x.join();
}

void Splat::keep(const std::vector<uint8_t>& m) {
    size_t j = 0;
    for (size_t i = 0; i < n; i++) {
        if (!m[i]) continue;
        if (j != i) {
            for (int k = 0; k < 3; k++) { P[3 * j + k] = P[3 * i + k]; C[3 * j + k] = C[3 * i + k]; S[3 * j + k] = S[3 * i + k]; }
            for (int k = 0; k < 4; k++) Q[4 * j + k] = Q[4 * i + k];
            A[j] = A[i];
        }
        j++;
    }
    n = j; P.resize(3 * j); C.resize(3 * j); S.resize(3 * j); Q.resize(4 * j); A.resize(j);
}

static int tsize(const std::string& t) {
    if (t == "char" || t == "uchar" || t == "int8" || t == "uint8") return 1;
    if (t == "short" || t == "ushort" || t == "int16" || t == "uint16") return 2;
    if (t == "double" || t == "float64") return 8;
    return 4;
}
static double rd(const unsigned char* p, const std::string& t) {
    if (t == "float" || t == "float32") { float v; memcpy(&v, p, 4); return v; }
    if (t == "double" || t == "float64") { double v; memcpy(&v, p, 8); return v; }
    if (t == "uchar" || t == "uint8") return *p;
    if (t == "char" || t == "int8") return (signed char)*p;
    if (t == "short" || t == "int16") { int16_t v; memcpy(&v, p, 2); return v; }
    if (t == "ushort" || t == "uint16") { uint16_t v; memcpy(&v, p, 2); return v; }
    if (t == "uint" || t == "uint32") { uint32_t v; memcpy(&v, p, 4); return v; }
    int32_t v; memcpy(&v, p, 4); return v;
}

bool load_ply(const std::string& path, Splat& out, std::string& err) {
    FILE* f = fopen(path.c_str(), "rb");
    if (!f) { err = "Cannot open " + path; return false; }
    std::string head; char ch; size_t n = 0; bool binary = false;
    struct Prop { std::string name, type; int off; };
    std::vector<Prop> props; int stride = 0; bool in_vertex = false;
    char line[512];
    while (fgets(line, sizeof line, f)) {
        std::string l(line);
        while (!l.empty() && (l.back() == '\n' || l.back() == '\r')) l.pop_back();
        if (l.rfind("format ", 0) == 0) binary = l.find("binary_little_endian") != std::string::npos;
        else if (l.rfind("element ", 0) == 0) { in_vertex = l.rfind("element vertex", 0) == 0; if (in_vertex) n = strtoull(l.c_str() + 14, nullptr, 10); }
        else if (l.rfind("property ", 0) == 0 && in_vertex) {
            char t[64], nm[128]; if (sscanf(l.c_str(), "property %63s %127s", t, nm) == 2) { props.push_back({nm, t, stride}); stride += tsize(t); }
        } else if (l == "end_header") break;
    }
    (void)ch; (void)head;
    if (!binary || !n || props.empty()) { fclose(f); err = "Only binary little-endian PLY files with vertices are supported."; return false; }
    std::map<std::string, int> ix; for (size_t i = 0; i < props.size(); i++) ix[props[i].name] = (int)i;
    auto has = [&](const char* s) { return ix.count(s) > 0; };
    if (!has("x") || !has("y") || !has("z")) { fclose(f); err = "The PLY has no x/y/z."; return false; }
    bool gauss = has("scale_0") && has("rot_0");
    std::vector<unsigned char> buf(n * (size_t)stride);
    size_t got = fread(buf.data(), 1, buf.size(), f); fclose(f);
    if (got < buf.size()) { err = "The PLY file is cut short."; return false; }
    out.resize(n);
    auto P = [&](const char* nm) { return props[ix[nm]]; };
    const double SH0 = 0.28209479177387814;
    Prop px = P("x"), py = P("y"), pz = P("z");
    Prop fd[3], sc[3], ro[4], op, rgb[3];
    bool dc = has("f_dc_0"), col = has("red"), hop = has("opacity");
    if (dc) for (int i = 0; i < 3; i++) fd[i] = P(("f_dc_" + std::to_string(i)).c_str());
    if (col) { rgb[0] = P("red"); rgb[1] = P("green"); rgb[2] = P("blue"); }
    if (gauss) { for (int i = 0; i < 3; i++) sc[i] = P(("scale_" + std::to_string(i)).c_str()); for (int i = 0; i < 4; i++) ro[i] = P(("rot_" + std::to_string(i)).c_str()); }
    if (hop) op = P("opacity");
    parallel_for(n, [&](size_t b, size_t e) {
        for (size_t i = b; i < e; i++) {
            const unsigned char* r = buf.data() + i * stride;
            out.P[3 * i] = (float)rd(r + px.off, px.type); out.P[3 * i + 1] = (float)rd(r + py.off, py.type); out.P[3 * i + 2] = (float)rd(r + pz.off, pz.type);
            for (int k = 0; k < 3; k++) {
                if (dc) out.C[3 * i + k] = (float)(0.5 + SH0 * rd(r + fd[k].off, fd[k].type));
                else if (col) out.C[3 * i + k] = (float)(rd(r + rgb[k].off, rgb[k].type) / 255.0);
                else out.C[3 * i + k] = 0.7f;
            }
            out.A[i] = hop ? (float)(1.0 / (1.0 + std::exp(-rd(r + op.off, op.type)))) : 1.0f;
            if (gauss) {
                for (int k = 0; k < 3; k++) out.S[3 * i + k] = (float)std::exp(rd(r + sc[k].off, sc[k].type));
                double q[4], nn = 0; for (int k = 0; k < 4; k++) { q[k] = rd(r + ro[k].off, ro[k].type); nn += q[k] * q[k]; }
                nn = std::sqrt(std::max(nn, 1e-12)); for (int k = 0; k < 4; k++) out.Q[4 * i + k] = (float)(q[k] / nn);
            } else { for (int k = 0; k < 3; k++) out.S[3 * i + k] = 0.01f; out.Q[4 * i] = 1; }
        }
    });
    return true;
}

static void quat_from_mat(const double R[9], double q[4]) {      // row-major R
    double t = R[0] + R[4] + R[8];
    if (t > 0) { double s = std::sqrt(t + 1) * 2; q[0] = 0.25 * s; q[1] = (R[7] - R[5]) / s; q[2] = (R[2] - R[6]) / s; q[3] = (R[3] - R[1]) / s; }
    else if (R[0] > R[4] && R[0] > R[8]) { double s = std::sqrt(1 + R[0] - R[4] - R[8]) * 2; q[0] = (R[7] - R[5]) / s; q[1] = 0.25 * s; q[2] = (R[1] + R[3]) / s; q[3] = (R[2] + R[6]) / s; }
    else if (R[4] > R[8]) { double s = std::sqrt(1 + R[4] - R[0] - R[8]) * 2; q[0] = (R[2] - R[6]) / s; q[1] = (R[1] + R[3]) / s; q[2] = 0.25 * s; q[3] = (R[5] + R[7]) / s; }
    else { double s = std::sqrt(1 + R[8] - R[0] - R[4]) * 2; q[0] = (R[3] - R[1]) / s; q[1] = (R[2] + R[6]) / s; q[2] = (R[5] + R[7]) / s; q[3] = 0.25 * s; }
}
static void mm(const double a[9], const double b[9], double o[9]) { for (int i = 0; i < 3; i++) for (int j = 0; j < 3; j++) { o[3 * i + j] = 0; for (int k = 0; k < 3; k++) o[3 * i + j] += a[3 * i + k] * b[3 * k + j]; } }

Splat to_world(const Splat& s, const Model& m) {
    Splat o; o.n = s.n; o.C = s.C; o.A = s.A;
    double R0[9] = {1, 0, 0, 0, 1, 0, 0, 0, 1};
    if (m.orient == 1) { double F[9] = {1, 0, 0, 0, -1, 0, 0, 0, -1}; memcpy(R0, F, sizeof F); }                 // 180 about X
    if (m.orient == 2) { double Z[9] = {1, 0, 0, 0, 0, 1, 0, -1, 0}; memcpy(R0, Z, sizeof Z); }                  // Z up -> Y up (y = z, z = -y)
    const double d = M_PI / 180.0;
    double cx = cos(m.rot[0] * d), sx = sin(m.rot[0] * d), cy = cos(m.rot[1] * d), sy = sin(m.rot[1] * d), cz = cos(m.rot[2] * d), sz = sin(m.rot[2] * d);
    double RX[9] = {1, 0, 0, 0, cx, -sx, 0, sx, cx}, RY[9] = {cy, 0, sy, 0, 1, 0, -sy, 0, cy}, RZ[9] = {cz, -sz, 0, sz, cz, 0, 0, 0, 1};
    double T[9], R[9], t2[9]; mm(RY, RX, t2); mm(RZ, t2, T); mm(T, R0, R);
    double q[4]; quat_from_mat(R, q);
    o.P.resize(3 * s.n); o.S.resize(3 * s.n); o.Q.resize(4 * s.n);
    float sc = m.scale;
    parallel_for(s.n, [&](size_t b, size_t e) {
        for (size_t i = b; i < e; i++) {
            const float* p = &s.P[3 * i];
            for (int r = 0; r < 3; r++) o.P[3 * i + r] = (float)(sc * (R[3 * r] * p[0] + R[3 * r + 1] * p[1] + R[3 * r + 2] * p[2]) + m.pos[r]);
            for (int r = 0; r < 3; r++) o.S[3 * i + r] = s.S[3 * i + r] * sc;
            const float* a = &s.Q[4 * i];
            double w = q[0] * a[0] - q[1] * a[1] - q[2] * a[2] - q[3] * a[3], x = q[0] * a[1] + q[1] * a[0] + q[2] * a[3] - q[3] * a[2],
                   y = q[0] * a[2] - q[1] * a[3] + q[2] * a[0] + q[3] * a[1], z = q[0] * a[3] + q[1] * a[2] - q[2] * a[1] + q[3] * a[0];
            o.Q[4 * i] = (float)w; o.Q[4 * i + 1] = (float)x; o.Q[4 * i + 2] = (float)y; o.Q[4 * i + 3] = (float)z;
        }
    });
    return o;
}

}  // namespace vz
