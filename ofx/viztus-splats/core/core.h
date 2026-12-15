#define _USE_MATH_DEFINES
// Viztus splat core: PLY loading, effects, relighting, software rasteriser. No OFX in here, so it can be tested on its own.
#pragma once
#ifndef M_PI
#define M_PI 3.14159265358979323846
#endif
#include <cstdint>
#include <cstddef>
#include <string>
#include <vector>
#include <functional>

namespace vz {

struct Splat {                      // struct of arrays
    size_t n = 0;
    std::vector<float> P, C, A, S, Q;   // P,C,S: 3n; A: n; Q: 4n (w,x,y,z)
    void resize(size_t m) { n = m; P.assign(3 * m, 0); C.assign(3 * m, 0); A.assign(m, 0); S.assign(3 * m, 0); Q.assign(4 * m, 0); }
    void keep(const std::vector<uint8_t>& mask);          // drop splats where mask == 0
};

void parallel_for(size_t n, const std::function<void(size_t, size_t)>& fn, size_t min_parallel = 20000);   // fn(begin, end) in chunks

bool load_ply(const std::string& path, Splat& out, std::string& err);

struct Model {                      // how the file sits in the scene (world is Y up)
    int orient = 0;                 // 0 Y up as is (Viztus), 1 Y down (3DGS/COLMAP), 2 Z up (Blender)
    float rot[3] = {0, 0, 0};       // extra euler degrees (X,Y,Z)
    float scale = 1;
    float pos[3] = {0, 0, 0};
};
Splat to_world(const Splat& s, const Model& m);

// ---- effects
struct FxParams {
    int kind = 0;                   // 0 none, 1 static, 2 reveal
    int effect = 0;                 // index into the table of that kind
    bool reverse = false;
    float amount = 0.5f, size = 1.0f, cells = 0.25f, speed = 1.0f;
    int seed = 1;
    float edge = 0.25f, glow = 2.0f;
    float glow_color[3] = {1.0f, 0.5f, 0.1f};
    float axis[3] = {0, 1, 0};
    bool has_origin = false; float origin[3] = {0, 0, 0};
    float time = 0, progress = 1;
    int ramp = 0;
    bool invert = false;
    float exposure = 0, contrast = 1, hue = 0, sat = 0;
    float keep = 0.25f; int min_count = 4;
    float shrink = 0.5f, roundness = 0.6f, ease = 2.0f, dist_inf = 0.5f, falloff = 2.0f, displace = 0.3f;
    bool directional = false;
    bool has_clip = false; float clip_c[3] = {0, 0, 0}, clip_h[3] = {1, 1, 1};   // clip box: centre and half size
};
extern const char* STATIC_NAMES[]; extern const int N_STATIC;
extern const char* REVEAL_NAMES[]; extern const int N_REVEAL;
extern const char* RAMP_NAMES[]; extern const int N_RAMP;
void apply_effect(Splat& s, const FxParams& p);       // in place (may drop splats)

// ---- relighting
struct Light { int type = 0; /*0 point 1 sun 2 spot*/ float pos[3] = {0, 0, 0}; float dir[3] = {0, 0, 1}; float axis[3] = {0, 0, -1};
               float cone = 1.0f, blend = 0.15f; float color[3] = {1, 1, 1}; };   // color already times strength
struct RelightParams {
    float ambient[3] = {0.05f, 0.05f, 0.05f}; float exposure = 0, wrap = 0.15f, response = 1;
    bool shadows = true; float density = 1; int soft = 1; int res = 112; float fine = 0.04f, reach = 3.0f;
};
struct RelightCache;               // geometry and shadows, kept between frames
RelightCache* relight_new();
void relight_free(RelightCache*);
void relight_invalidate_geometry(RelightCache*);
void relight_apply(RelightCache*, Splat& s, const std::vector<Light>& lights, const RelightParams& p);   // s = world space, rest state

// ---- rendering
struct Camera { float pos[3] = {0, 1.5f, 5}; float target[3] = {0, 1, 0}; float roll = 0; float fov = 60; /*horizontal, degrees*/
                bool look_at = true; float yaw = 0, pitch = 0; };
// A good place to stand inside the scene (world space, Y up): a floor, eye height above it, walls around. Returns false if none found.
bool find_eye(const Splat& s, float eye[3]);
// RGBA float out (premultiplied), width*height*4
void render(const Splat& s, const Camera& cam, int w, int h, float splat_scale, std::vector<float>& out);

}  // namespace vz
