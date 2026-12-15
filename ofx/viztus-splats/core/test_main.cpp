#include "core.h"
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
using namespace vz;
static double now() { return std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count(); }
int main(int argc, char** argv) {
    if (argc < 3) { puts("test file.ply out.ppm [static N|reveal N] [progress] [light]"); return 1; }
    Splat s; std::string err; double t0 = now();
    if (!load_ply(argv[1], s, err)) { puts(err.c_str()); return 1; }
    printf("loaded %zu in %.2fs\n", s.n, now() - t0);
    Model m; m.orient = argc > 7 ? atoi(argv[7]) : 0; Splat w = to_world(s, m);
    float lo[3] = {1e9, 1e9, 1e9}, hi[3] = {-1e9, -1e9, -1e9};
    for (size_t i = 0; i < w.n; i++) for (int k = 0; k < 3; k++) { lo[k] = std::min(lo[k], w.P[3 * i + k]); hi[k] = std::max(hi[k], w.P[3 * i + k]); }
    printf("bbox %.1f %.1f %.1f .. %.1f %.1f %.1f\n", lo[0], lo[1], lo[2], hi[0], hi[1], hi[2]);
    Camera cam; for (int k = 0; k < 3; k++) cam.target[k] = 0.5f * (lo[k] + hi[k]);
    float ext = std::max(hi[0] - lo[0], hi[2] - lo[2]); cam.pos[0] = cam.target[0]; cam.pos[1] = cam.target[1] + ext * 0.2f; cam.pos[2] = cam.target[2] + ext * 1.1f; cam.fov = 60;
    RelightCache* rc = relight_new();
    if (argc > 5 && atoi(argv[5])) {
        RelightParams rp; Light L; L.type = 0; L.pos[0] = cam.target[0]; L.pos[1] = cam.target[1]; L.pos[2] = cam.target[2]; L.color[0] = L.color[1] = L.color[2] = 400;
        std::vector<Light> ls{L}; t0 = now(); relight_apply(rc, w, ls, rp); printf("relight %.2fs\n", now() - t0);
    }
    FxParams fp; if (argc > 3 && strcmp(argv[3], "none")) { fp.kind = strcmp(argv[3], "static") ? 2 : 1; fp.effect = atoi(argv[4]); fp.progress = argc > 6 ? atof(argv[6]) : 0.5f; fp.time = 0.5f; fp.size = 1.0f; fp.cells = 0.3f;
        t0 = now(); apply_effect(w, fp); printf("effect %.2fs (%zu left)\n", now() - t0, w.n); }
    std::vector<float> img; t0 = now(); render(w, cam, 960, 540, 1.0f, img); printf("render %.2fs\n", now() - t0);
    FILE* f = fopen(argv[2], "wb"); fprintf(f, "P6\n960 540\n255\n");
    for (size_t i = 0; i < 960u * 540; i++) { float a = img[4 * i + 3]; for (int k = 0; k < 3; k++) { float v = img[4 * i + k] + (1 - a) * 0.08f; v = v < 0 ? 0 : (v > 1 ? 1 : v); fputc((int)(v * 255), f); } }
    fclose(f); return 0;
}
