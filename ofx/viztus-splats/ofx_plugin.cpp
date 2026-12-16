// Viztus Splats: an OpenFX plugin for DaVinci Resolve (and other OFX hosts). Renders a Gaussian splat PLY with a camera,
// the Viztus splat effects and relighting with lamps. CPU renderer (all cores).
#include <algorithm>
#include <cmath>
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <map>
#include <unordered_map>
#include <memory>
#include <mutex>
#include <string>
#include <sys/stat.h>
#include <vector>
#include "ofxCore.h"
#include "ofxImageEffect.h"
#include "ofxMemory.h"
#include "ofxMultiThread.h"
#include "ofxParam.h"
#include "ofxProperty.h"
#include "core/core.h"

using namespace vz;

static OfxHost* gHost = nullptr;
static OfxImageEffectSuiteV1* gEff = nullptr;
static OfxPropertySuiteV1* gProp = nullptr;
static OfxParameterSuiteV1* gParam = nullptr;

static void logf_(const char* fmt, ...) {
    const char* t = getenv("TEMP"); std::string p = std::string(t ? t : ".") + "/viztus_ofx.log";
    FILE* f = fopen(p.c_str(), "a"); if (!f) return; va_list a; va_start(a, fmt); vfprintf(f, fmt, a); va_end(a); fputc('\n', f); fclose(f);
}

// ------------------------------------------------------------------------- parameter table
struct PD { const char* name; const char* label; char type; double def, mn, mx; const char* opts; const char* group; bool hard; };
// types: p 2D on-screen point, g group, d double, i int, b bool, c choice, r rgb, s file path
#define NL(n) 
static std::vector<PD> g_pd;
static void add(const char* name, const char* label, char type, double def = 0, double mn = 0, double mx = 1, const char* opts = nullptr, const char* group = nullptr, bool hard = false) { g_pd.push_back({name, label, type, def, mn, mx, opts, group, hard}); }
static std::deque<std::string> g_keep;      // names built at runtime
static const char* keep(const std::string& s) { g_keep.push_back(s); return g_keep.back().c_str(); }
static std::string join(const char* const* names, int n) { std::string s; for (int i = 0; i < n; i++) { if (i) s += "|"; s += names[i]; } return s; }

static void vec3(const char* base, const char* label, const char* group, double x, double y, double z, double mn = -100, double mx = 100) {
    const char* axes[3] = {"X", "Y", "Z"}; double v[3] = {x, y, z};
    for (int i = 0; i < 3; i++) add(keep(std::string(base) + "_" + (char)('x' + i)), keep(std::string(label) + " " + axes[i]), 'd', v[i], mn, mx, nullptr, group);
}

static void build_table() {
    if (!g_pd.empty()) return;
    add("g_file", "Splat file", 'g'); add("file", "PLY file", 's', 0, 0, 0, nullptr, "g_file");
    add("orient", "Orientation", 'c', 0, 0, 0, "Viztus / Y up|3DGS / Y down (COLMAP)|Z up (Blender)", "g_file");
    vec3("mrot", "Rotate", "g_file", 0, 0, 0, -360, 360); add("mscale", "Scale", 'd', 1, 0.01, 100, nullptr, "g_file"); vec3("mpos", "Move", "g_file", 0, 0, 0);
    add("ssize", "Splat size", 'd', 0.7, 0.2, 3, nullptr, "g_file");
    add("maxsz", "Hide splats larger than (m, 0 = off)", 'd', 0.05, 0, 2, nullptr, "g_file");
    add("minop", "Hide splats below opacity", 'd', 0.4, 0, 1, nullptr, "g_file");
    add("clean", "Experimental: keep dense-surface big splats (max 0.3 m, opacity 0.7)", 'b', 0, 0, 0, nullptr, "g_file");
    add("g_cam", "Camera", 'g'); add("aimpt", "Aim (drag in viewer)", 'p', 0, 0, 0, nullptr, "g_cam"); add("movept", "Move (drag in viewer)", 'p', 0, 0, 0, nullptr, "g_cam"); add("cmode", "Camera mode", 'c', 3, 0, 0, "Orbit (auto-framed)|Look at target|Free (yaw / pitch)|Inside (auto, yaw / pitch)", "g_cam");
    add("az", "Orbit: turn (deg)", 'd', 30, -720, 720, nullptr, "g_cam"); add("el", "Orbit: height angle (deg)", 'd', 15, -89, 89, nullptr, "g_cam");
    add("dist", "Orbit: distance (1 = scene radius)", 'd', 0.6, 0.02, 3, nullptr, "g_cam"); vec3("oofs", "Orbit: move centre", "g_cam", 0, 0, 0, -50, 50);
    vec3("cpos", "Look at: position", "g_cam", 0, 1.5, 5); vec3("ctgt", "Look at: target", "g_cam", 0, 1, 0);
    add("yaw", "Free: yaw", 'd', 0, -360, 360, nullptr, "g_cam"); add("pitch", "Free: pitch", 'd', 0, -89, 89, nullptr, "g_cam"); add("roll", "Roll", 'd', 0, -180, 180, nullptr, "g_cam");
    add("fov", "Field of view", 'd', 60, 10, 140, nullptr, "g_cam", true);
    add("splatonly", "Splat only (no source behind)", 'b', 0, 0, 0, nullptr, "g_cam");
    std::string st = join(STATIC_NAMES, N_STATIC), rv = join(REVEAL_NAMES, N_REVEAL), rp = join(RAMP_NAMES, N_RAMP);
    add("g_fx", "Effect", 'g'); add("fxkind", "Type", 'c', 0, 0, 0, "None|Look / loop (static)|Reveal / vanish", "g_fx");
    add("fxs", "Look effect", 'c', 0, 0, 0, keep(st), "g_fx"); add("fxr", "Reveal effect", 'c', 0, 0, 0, keep(rv), "g_fx");
    add("progress", "Progress (keyframe 0 to 1)", 'd', 1, 0, 1, nullptr, "g_fx", true); add("reverse", "Vanish (run backwards)", 'b', 0, 0, 0, nullptr, "g_fx");
    add("amount", "Amount", 'd', 0.5, 0, 3, nullptr, "g_fx"); add("size", "Feature size (m)", 'd', 1, 0.05, 20, nullptr, "g_fx"); add("speed", "Speed", 'd', 1, 0, 5, nullptr, "g_fx");
    add("seed", "Seed", 'i', 1, 0, 1000, nullptr, "g_fx"); add("edge", "Soft edge", 'd', 0.25, 0, 1, nullptr, "g_fx"); add("glow", "Glow", 'd', 2, 0, 20, nullptr, "g_fx");
    add("glowcol", "Glow colour", 'r', 0, 0, 0, nullptr, "g_fx");
    add("axis", "Direction", 'c', 3, 0, 0, "+X|-X|+Y (up)|-Y|+Z|-Z", "g_fx");
    add("useorg", "Use origin point", 'b', 0, 0, 0, nullptr, "g_fx"); vec3("org", "Origin", "g_fx", 0, 1, 0);
    add("ramp", "Colour ramp", 'c', 0, 0, 0, keep(rp), "g_fx"); add("invert", "Invert", 'b', 0, 0, 0, nullptr, "g_fx");
    add("exposure", "Grade: exposure", 'd', 0, -6, 6, nullptr, "g_fx"); add("contrast", "Grade: contrast", 'd', 1, 0, 3, nullptr, "g_fx");
    add("hue", "Hue shift", 'd', 0, -1, 1, nullptr, "g_fx"); add("sat", "Saturation boost", 'd', 0, -1, 3, nullptr, "g_fx");
    add("keep", "Simplify: keep share", 'd', 0.25, 0.005, 1, nullptr, "g_fx"); add("cells", "Block size (m)", 'd', 0.25, 0.02, 5, nullptr, "g_fx");
    add("mincount", "Floaters: min neighbours", 'i', 4, 1, 50, nullptr, "g_fx");
    add("shrink", "Shrink", 'd', 0.5, 0, 1, nullptr, "g_fx"); add("round", "Roundness", 'd', 0.6, 0, 1, nullptr, "g_fx"); add("ease", "Ease", 'd', 2, 0.2, 6, nullptr, "g_fx");
    add("distinf", "Distance influence", 'd', 0.5, 0, 1, nullptr, "g_fx"); add("falloff", "Glow falloff", 'd', 2, 0.2, 8, nullptr, "g_fx"); add("displace", "Displace", 'd', 0.3, 0, 2, nullptr, "g_fx");
    add("directional", "Grow along direction", 'b', 0, 0, 0, nullptr, "g_fx");
    add("useclip", "Clip box on", 'b', 0, 0, 0, nullptr, "g_fx"); vec3("clipc", "Clip centre", "g_fx", 0, 1, 0); vec3("cliph", "Clip half size", "g_fx", 2, 2, 2, 0.01, 100);
    add("g_rl", "Relight", 'g'); add("rl", "Relight with lamps", 'b', 0, 0, 0, nullptr, "g_rl"); add("rlresp", "Light response", 'd', 1, 0, 1, nullptr, "g_rl", true);
    add("ambient", "Ambient", 'd', 0.06, 0, 2, nullptr, "g_rl"); add("ambcol", "Ambient colour", 'r', 0, 0, 0, nullptr, "g_rl");
    add("rlexp", "Exposure", 'd', 0, -6, 6, nullptr, "g_rl"); add("wrap", "Soft light", 'd', 0.15, 0, 1, nullptr, "g_rl", true);
    add("shadows", "Shadows", 'b', 1, 0, 0, nullptr, "g_rl"); add("density", "Shadow density", 'd', 1, 0, 8, nullptr, "g_rl"); add("soft", "Softness", 'i', 1, 0, 4, nullptr, "g_rl", true);
    add("quality", "Quality", 'c', 1, 0, 0, "Low|Medium|High", "g_rl"); add("fine", "Detail near lamps (cm, 0 = off)", 'd', 4, 0, 20, nullptr, "g_rl", true); add("reach", "Detail reach (m)", 'd', 3, 0.5, 10, nullptr, "g_rl");
    for (int l = 1; l <= 4; l++) {
        std::string p = "l" + std::to_string(l), gp = "g_" + p;
        add(keep(gp), keep("Lamp " + std::to_string(l)), 'g');
        add(keep(p + "_on"), "On", 'b', l == 1, 0, 0, nullptr, keep(gp)); add(keep(p + "_type"), "Type", 'c', 0, 0, 0, "Point|Sun|Spot", keep(gp));
        const char* ax[3] = {"X", "Y", "Z"}; double pos[3] = {0, 2, 0}, aim[3] = {0, 0, 0};
        for (int i = 0; i < 3; i++) add(keep(p + "_p" + (char)('x' + i)), keep(std::string("Position ") + ax[i]), 'd', pos[i], -100, 100, nullptr, keep(gp));
        for (int i = 0; i < 3; i++) add(keep(p + "_a" + (char)('x' + i)), keep(std::string("Aim at ") + ax[i]), 'd', aim[i], -100, 100, nullptr, keep(gp));
        add(keep(p + "_col"), "Colour", 'r', 0, 0, 0, nullptr, keep(gp)); add(keep(p + "_pow"), "Power (W; sun: W/m2)", 'd', 400, 0, 5000, nullptr, keep(gp));
        add(keep(p + "_cone"), "Spot cone (deg)", 'd', 60, 5, 170, nullptr, keep(gp)); add(keep(p + "_blend"), "Spot blend", 'd', 0.15, 0, 1, nullptr, keep(gp));
    }
}

static void defaults_rgb(const char* n, double& r, double& g, double& b) {
    r = g = b = 1; std::string s(n);
    if (s == "glowcol") { r = 1; g = 0.5; b = 0.1; } else if (s == "ambcol") { r = 0.8; g = 0.88; b = 1; }
}

static OfxStatus describeParams(OfxImageEffectHandle effect) {
    build_table();
    OfxParamSetHandle ps; gEff->getParamSet(effect, &ps);
    for (const PD& d : g_pd) {
        OfxPropertySetHandle p;
        const char* type = d.type == 'g' ? kOfxParamTypeGroup : d.type == 'd' ? kOfxParamTypeDouble : d.type == 'i' ? kOfxParamTypeInteger : d.type == 'b' ? kOfxParamTypeBoolean
                         : d.type == 'p' ? kOfxParamTypeDouble2D : d.type == 'c' ? kOfxParamTypeChoice : d.type == 'r' ? kOfxParamTypeRGB : kOfxParamTypeString;
        if (gParam->paramDefine(ps, type, d.name, &p) != kOfxStatOK) continue;
        gProp->propSetString(p, kOfxPropLabel, 0, d.label);
        if (d.group) gProp->propSetString(p, kOfxParamPropParent, 0, d.group);
        switch (d.type) {
            case 'g': gProp->propSetInt(p, kOfxParamPropGroupOpen, 0, strcmp(d.name, "g_file") == 0 || strcmp(d.name, "g_cam") == 0 ? 1 : 0); break;
            case 'd': gProp->propSetDouble(p, kOfxParamPropDefault, 0, d.def);
                if (d.hard) { gProp->propSetDouble(p, kOfxParamPropMin, 0, d.mn); gProp->propSetDouble(p, kOfxParamPropMax, 0, d.mx); }
                gProp->propSetDouble(p, kOfxParamPropDisplayMin, 0, d.mn); gProp->propSetDouble(p, kOfxParamPropDisplayMax, 0, d.mx); break;
            case 'p': gProp->propSetString(p, kOfxParamPropDoubleType, 0, kOfxParamDoubleTypeXYAbsolute); gProp->propSetString(p, kOfxParamPropDefaultCoordinateSystem, 0, kOfxParamCoordinatesNormalised); gProp->propSetDouble(p, kOfxParamPropDefault, 0, 0.5); gProp->propSetDouble(p, kOfxParamPropDefault, 1, 0.5);
                gProp->propSetDouble(p, kOfxParamPropDisplayMin, 0, 0.0); gProp->propSetDouble(p, kOfxParamPropDisplayMin, 1, 0.0); gProp->propSetDouble(p, kOfxParamPropDisplayMax, 0, 1.0); gProp->propSetDouble(p, kOfxParamPropDisplayMax, 1, 1.0); break;
            case 'i': gProp->propSetInt(p, kOfxParamPropDefault, 0, (int)d.def); gProp->propSetInt(p, kOfxParamPropMin, 0, (int)d.mn); gProp->propSetInt(p, kOfxParamPropMax, 0, (int)d.mx);
                gProp->propSetInt(p, kOfxParamPropDisplayMin, 0, (int)d.mn); gProp->propSetInt(p, kOfxParamPropDisplayMax, 0, (int)d.mx); break;
            case 'b': gProp->propSetInt(p, kOfxParamPropDefault, 0, (int)d.def); break;
            case 'c': { std::string o(d.opts); size_t a = 0; int k = 0; while (true) { size_t b = o.find('|', a); std::string t = o.substr(a, b == std::string::npos ? b : b - a);
                    gProp->propSetString(p, kOfxParamPropChoiceOption, k++, t.c_str()); if (b == std::string::npos) break; a = b + 1; }
                gProp->propSetInt(p, kOfxParamPropDefault, 0, (int)d.def); break; }
            case 'r': { double r, g, b; defaults_rgb(d.name, r, g, b); gProp->propSetDouble(p, kOfxParamPropDefault, 0, r); gProp->propSetDouble(p, kOfxParamPropDefault, 1, g); gProp->propSetDouble(p, kOfxParamPropDefault, 2, b); break; }
            case 's': gProp->propSetString(p, kOfxParamPropStringMode, 0, kOfxParamStringIsFilePath); gProp->propSetInt(p, kOfxParamPropStringFilePathExists, 0, 1);
                gProp->propSetString(p, kOfxParamPropDefault, 0, ""); gProp->propSetInt(p, kOfxParamPropAnimates, 0, 0); break;
        }
        if (d.type == 'b' || d.type == 'c' || d.type == 'i' || d.type == 's') {}
    }
    return kOfxStatOK;
}

// ------------------------------------------------------------------------- instance
struct Shared { Splat rest; std::string err; time_t mtime = 0; };
static std::mutex g_mu;
static std::map<std::string, std::shared_ptr<Shared>> g_files;

struct Inst {
    OfxImageEffectHandle effect = nullptr;
    std::map<std::string, OfxParamHandle> h;
    std::mutex mu;
    std::shared_ptr<Shared> file; std::string worldKey; Splat world; bool haveEye = false; float eye[3] = {0, 1.6f, 0}; float ctr[3] = {0, 1, 0}; float rad = 5;
    RelightCache* rc = relight_new(); std::string litKey; Splat lit; bool litOK = false;
    ~Inst() { relight_free(rc); }
};

static double getD(Inst* I, const char* n, double t) { double v = 0; gParam->paramGetValueAtTime(I->h[n], t, &v); return v; }
static void getP(Inst* I, const char* n, double t, double& x, double& y) { x = 0.5; y = 0.5; gParam->paramGetValueAtTime(I->h[n], t, &x, &y); }
static int getI(Inst* I, const char* n, double t) { int v = 0; gParam->paramGetValueAtTime(I->h[n], t, &v); return v; }
static void getRGB(Inst* I, const char* n, double t, float out[3]) { double r = 1, g = 1, b = 1; gParam->paramGetValueAtTime(I->h[n], t, &r, &g, &b); out[0] = (float)r; out[1] = (float)g; out[2] = (float)b; }
static void getV3(Inst* I, const std::string& base, double t, float out[3]) { for (int i = 0; i < 3; i++) out[i] = (float)getD(I, (base + "_" + (char)('x' + i)).c_str(), t); }

static std::shared_ptr<Shared> load_file(const std::string& path) {
    std::lock_guard<std::mutex> lk(g_mu);
    struct stat st; time_t mt = stat(path.c_str(), &st) == 0 ? st.st_mtime : 0;
    auto it = g_files.find(path);
    if (it != g_files.end() && it->second->mtime == mt) return it->second;
    if (g_files.size() > 3) g_files.clear();
    auto s = std::make_shared<Shared>(); s->mtime = mt;
    if (!load_ply(path, s->rest, s->err)) logf_("load %s: %s", path.c_str(), s->err.c_str());
    else logf_("loaded %s: %zu splats", path.c_str(), s->rest.n);
    g_files[path] = s; return s;
}

static OfxStatus createInstance(OfxImageEffectHandle effect) {
    build_table();
    Inst* I = new Inst(); I->effect = effect;
    OfxParamSetHandle ps; gEff->getParamSet(effect, &ps);
    for (const PD& d : g_pd) { if (d.type == 'g') continue; OfxParamHandle h; if (gParam->paramGetHandle(ps, d.name, &h, nullptr) == kOfxStatOK) I->h[d.name] = h; }
    OfxPropertySetHandle props; gEff->getPropertySet(effect, &props); gProp->propSetPointer(props, kOfxPropInstanceData, 0, I);
    return kOfxStatOK;
}
static Inst* inst(OfxImageEffectHandle effect) { OfxPropertySetHandle props; gEff->getPropertySet(effect, &props); void* p = nullptr; gProp->propGetPointer(props, kOfxPropInstanceData, 0, &p); return (Inst*)p; }

static const float AXES[6][3] = {{1, 0, 0}, {-1, 0, 0}, {0, 1, 0}, {0, -1, 0}, {0, 0, 1}, {0, 0, -1}};

static OfxStatus render(OfxImageEffectHandle effect, OfxPropertySetHandle inArgs) {
    Inst* I = inst(effect); if (!I) return kOfxStatFailed;
    std::lock_guard<std::mutex> lk(I->mu);
    double t; gProp->propGetDouble(inArgs, kOfxPropTime, 0, &t);
    OfxRectI win; gProp->propGetIntN(inArgs, kOfxImageEffectPropRenderWindow, 4, &win.x1);
    OfxImageClipHandle outc, srcc = nullptr;
    gEff->clipGetHandle(effect, kOfxImageEffectOutputClipName, &outc, nullptr);
    bool haveSrcClip = gEff->clipGetHandle(effect, kOfxImageEffectSimpleSourceClipName, &srcc, nullptr) == kOfxStatOK;
    double fps = 24; { OfxPropertySetHandle cp; if (gEff->clipGetPropertySet(outc, &cp) == kOfxStatOK) gProp->propGetDouble(cp, kOfxImageEffectPropFrameRate, 0, &fps); }
    if (fps <= 0) fps = 24;
    OfxPropertySetHandle oimg = nullptr, simg = nullptr;
    if (gEff->clipGetImage(outc, t, nullptr, &oimg) != kOfxStatOK) return kOfxStatFailed;
    OfxStatus status = kOfxStatOK;
    int orb = 0; OfxRectI ob; void* optr = nullptr;
    gProp->propGetInt(oimg, kOfxImagePropRowBytes, 0, &orb); gProp->propGetIntN(oimg, kOfxImagePropBounds, 4, &ob.x1); gProp->propGetPointer(oimg, kOfxImagePropData, 0, &optr);
    int W = ob.x2 - ob.x1, H = ob.y2 - ob.y1;
    const char* depth = nullptr; gProp->propGetString(oimg, kOfxImageEffectPropPixelDepth, 0, (char**)&depth);
    bool isFloat = depth && strcmp(depth, kOfxBitDepthFloat) == 0;

    // --- the file
    char* pathc = nullptr; gParam->paramGetValueAtTime(I->h["file"], t, &pathc); std::string path = pathc ? pathc : "";
    std::vector<float> img;
    if (path.empty() || !isFloat) { img.assign((size_t)W * H * 4, 0.f); }
    else {
        auto file = load_file(path); I->file = file;
        if (!file->err.empty() || !file->rest.n) { img.assign((size_t)W * H * 4, 0.f); if (!file->err.empty()) logf_("render: %s", file->err.c_str()); }
        else {
            float maxsz = (float)getD(I, "maxsz", t), minop = (float)getD(I, "minop", t);
            Model m; m.orient = getI(I, "orient", t); getV3(I, "mrot", t, m.rot); m.scale = (float)getD(I, "mscale", t); getV3(I, "mpos", t, m.pos);
            char wk[300]; snprintf(wk, sizeof wk, "%p|%d|%.3f,%.3f,%.3f|%.4f|%.3f,%.3f,%.3f|%.3f|%.3f|%d", (void*)file.get(), m.orient, m.rot[0], m.rot[1], m.rot[2], m.scale, m.pos[0], m.pos[1], m.pos[2], maxsz, minop, getI(I, "clean", t));
            if (I->worldKey != wk) { I->world = to_world(file->rest, m); I->worldKey = wk;
                { const Splat& W_ = I->world; std::vector<uint8_t> kp(W_.n); float lim = maxsz > 0 ? maxsz * m.scale : 1e9f; bool clean = getI(I, "clean", t) != 0 && maxsz > 0;
                  std::vector<float> mxs(W_.n); for (size_t i = 0; i < W_.n; i++) mxs[i] = std::max(W_.S[3 * i], std::max(W_.S[3 * i + 1], W_.S[3 * i + 2]));
                  std::unordered_map<uint64_t, uint32_t> grid; const float cs = 0.1f * m.scale;
                  auto key = [&](int x, int y, int z) { return ((uint64_t)(uint32_t)(x + 100000) << 42) ^ ((uint64_t)(uint32_t)(y + 100000) << 21) ^ (uint64_t)(uint32_t)(z + 100000); };
                  auto cell = [&](size_t i, int c[3]) { for (int k = 0; k < 3; k++) c[k] = (int)std::floor(W_.P[3 * i + k] / cs); };
                  if (clean) { grid.reserve(W_.n / 2); for (size_t i = 0; i < W_.n; i++) if (mxs[i] <= lim && W_.A[i] >= minop) { int c[3]; cell(i, c); grid[key(c[0], c[1], c[2])]++; } }
                  for (size_t i = 0; i < W_.n; i++) {
                      if (W_.A[i] < minop) { kp[i] = 0; continue; }
                      if (mxs[i] <= lim) { kp[i] = 1; continue; }
                      if (!clean || (mxs[i] > 0.3f * m.scale || W_.A[i] < 0.7f)) { kp[i] = clean ? 0 : (maxsz > 0 ? 0 : 1); continue; }
                      int c[3]; cell(i, c); uint32_t n = 0; for (int a = -1; a <= 1; a++) for (int b = -1; b <= 1; b++) for (int d = -1; d <= 1; d++) { auto it = grid.find(key(c[0] + a, c[1] + b, c[2] + d)); if (it != grid.end()) n += it->second; }
                      kp[i] = n >= 40 ? 1 : 0; }
                  I->world.keep(kp); }
                I->haveEye = find_eye(I->world, I->eye);
                { size_t st = std::max<size_t>(1, I->world.n / 100000); for (int k = 0; k < 3; k++) { std::vector<float> v; for (size_t i = 0; i < I->world.n; i += st) v.push_back(I->world.P[3 * i + k]);
                    std::sort(v.begin(), v.end()); float lo = v[v.size() / 20], hi = v[v.size() - 1 - v.size() / 20]; I->ctr[k] = 0.5f * (lo + hi); I->rad = k == 0 ? 0 : I->rad; I->rad = std::max(I->rad, 0.5f * (hi - lo)); } I->rad = std::max(I->rad, 0.5f); } I->litOK = false; relight_invalidate_geometry(I->rc); }
            // --- relight (rest state, cached)
            const Splat* base = &I->world;
            if (getI(I, "rl", t)) {
                RelightParams rp; float ac[3]; getRGB(I, "ambcol", t, ac); float am = (float)getD(I, "ambient", t); for (int k = 0; k < 3; k++) rp.ambient[k] = ac[k] * am;
                rp.exposure = (float)getD(I, "rlexp", t); rp.wrap = (float)getD(I, "wrap", t); rp.response = (float)getD(I, "rlresp", t); rp.shadows = getI(I, "shadows", t) != 0;
                rp.density = (float)getD(I, "density", t); rp.soft = getI(I, "soft", t); int q = getI(I, "quality", t); rp.res = q == 0 ? 64 : q == 1 ? 112 : 192;
                rp.fine = (float)getD(I, "fine", t) / 100.0f; rp.reach = (float)getD(I, "reach", t);
                std::vector<Light> ls;
                for (int l = 1; l <= 4; l++) {
                    std::string p = "l" + std::to_string(l); if (!getI(I, (p + "_on").c_str(), t)) continue;
                    Light L; L.type = getI(I, (p + "_type").c_str(), t); getV3(I, p + "_p", t, L.pos); float aim[3]; getV3(I, p + "_a", t, aim);
                    float col[3]; getRGB(I, (p + "_col").c_str(), t, col); float pw = (float)getD(I, (p + "_pow").c_str(), t); for (int k = 0; k < 3; k++) L.color[k] = col[k] * pw;
                    float d[3] = {L.pos[0] - aim[0], L.pos[1] - aim[1], L.pos[2] - aim[2]}; float dl = std::sqrt(d[0] * d[0] + d[1] * d[1] + d[2] * d[2]); if (dl < 1e-6f) { d[1] = 1; dl = 1; }
                    for (int k = 0; k < 3; k++) { L.dir[k] = d[k] / dl; L.axis[k] = -d[k] / dl; }
                    L.cone = (float)getD(I, (p + "_cone").c_str(), t) * 3.14159265f / 180.f; L.blend = (float)getD(I, (p + "_blend").c_str(), t); ls.push_back(L);
                }
                char lk[1500]; int o = snprintf(lk, sizeof lk, "%s|%.3f|%.3f%.3f%.3f%.3f|%d|%.3f|%d|%d|%.4f|%.2f|", I->worldKey.c_str(), rp.ambient[0] + rp.ambient[1] * 7 + rp.ambient[2] * 13, rp.exposure, rp.wrap, rp.response, 0.f, (int)rp.shadows, rp.density, rp.soft, rp.res, rp.fine, rp.reach);
                for (auto& L : ls) o += snprintf(lk + o, sizeof lk - o, "%d:%.3f,%.3f,%.3f:%.3f,%.3f,%.3f:%.3f,%.3f,%.3f:%.3f;", L.type, L.pos[0], L.pos[1], L.pos[2], L.dir[0], L.dir[1], L.dir[2], L.color[0], L.color[1], L.color[2], L.cone + L.blend);
                if (!I->litOK || I->litKey != lk) { I->lit = I->world; relight_apply(I->rc, I->lit, ls, rp); I->litKey = lk; I->litOK = true; }
                base = &I->lit;
            }
            // --- effect
            FxParams fp; fp.kind = getI(I, "fxkind", t);
            Splat tmp; const Splat* use = base;
            if (fp.kind) {
                fp.effect = getI(I, fp.kind == 1 ? "fxs" : "fxr", t); fp.reverse = getI(I, "reverse", t) != 0; fp.amount = (float)getD(I, "amount", t); fp.size = (float)getD(I, "size", t); fp.cells = (float)getD(I, "cells", t);
                fp.speed = (float)getD(I, "speed", t); fp.seed = getI(I, "seed", t); fp.edge = (float)getD(I, "edge", t); fp.glow = (float)getD(I, "glow", t); getRGB(I, "glowcol", t, fp.glow_color);
                int ax = getI(I, "axis", t); for (int k = 0; k < 3; k++) fp.axis[k] = AXES[std::min(std::max(ax, 0), 5)][k];
                fp.has_origin = getI(I, "useorg", t) != 0; getV3(I, "org", t, fp.origin); fp.time = (float)(t / fps); fp.progress = (float)getD(I, "progress", t);
                fp.ramp = getI(I, "ramp", t); fp.invert = getI(I, "invert", t) != 0; fp.exposure = (float)getD(I, "exposure", t); fp.contrast = (float)getD(I, "contrast", t);
                fp.hue = (float)getD(I, "hue", t); fp.sat = (float)getD(I, "sat", t); fp.keep = (float)getD(I, "keep", t); fp.min_count = getI(I, "mincount", t);
                fp.shrink = (float)getD(I, "shrink", t); fp.roundness = (float)getD(I, "round", t); fp.ease = (float)getD(I, "ease", t); fp.dist_inf = (float)getD(I, "distinf", t);
                fp.falloff = (float)getD(I, "falloff", t); fp.displace = (float)getD(I, "displace", t); fp.directional = getI(I, "directional", t) != 0;
                fp.has_clip = getI(I, "useclip", t) != 0; getV3(I, "clipc", t, fp.clip_c); getV3(I, "cliph", t, fp.clip_h);
                tmp = *base; apply_effect(tmp, fp); use = &tmp;
            }
            // --- camera and draw
            Camera cam; int cm = getI(I, "cmode", t); cam.look_at = cm < 2; getV3(I, "cpos", t, cam.pos); getV3(I, "ctgt", t, cam.target);
            if (cm == 0) { float of[3]; getV3(I, "oofs", t, of); float az = (float)getD(I, "az", t) * 3.14159265f / 180.f, el = (float)getD(I, "el", t) * 3.14159265f / 180.f, d = (float)getD(I, "dist", t) * I->rad;
                for (int k = 0; k < 3; k++) cam.target[k] = I->ctr[k] + of[k];
                cam.pos[0] = cam.target[0] + std::sin(az) * std::cos(el) * d; cam.pos[1] = cam.target[1] + std::sin(el) * d; cam.pos[2] = cam.target[2] + std::cos(az) * std::cos(el) * d; }
            if (cm == 3) { for (int k = 0; k < 3; k++) cam.pos[k] = I->eye[k]; }
            double ax_, ay_, mx_, my_; getP(I, "aimpt", t, ax_, ay_); getP(I, "movept", t, mx_, my_);
            float dyaw = (float)((ax_ - 0.5) * 360.0), dpit = (float)((ay_ - 0.5) * 180.0), mvx = (float)((mx_ - 0.5) * 20.0), mvz = (float)(-(my_ - 0.5) * 20.0);
            if (cm == 0) { cam.pos[0] += mvx; cam.pos[2] += mvz; cam.target[0] += mvx; cam.target[2] += mvz; { float dx = cam.pos[0] - cam.target[0], dy = cam.pos[1] - cam.target[1], dz = cam.pos[2] - cam.target[2]; float d = std::sqrt(dx * dx + dy * dy + dz * dz); float az = std::atan2(dx, dz) + dyaw * 3.14159265f / 180.f, el = std::asin(std::max(-1.f, std::min(1.f, dy / std::max(d, 1e-6f)))) + dpit * 3.14159265f / 180.f; el = std::max(-1.5f, std::min(1.5f, el));
                cam.pos[0] = cam.target[0] + std::sin(az) * std::cos(el) * d; cam.pos[1] = cam.target[1] + std::sin(el) * d; cam.pos[2] = cam.target[2] + std::cos(az) * std::cos(el) * d; } }
            else if (cm == 1) { cam.pos[0] += mvx; cam.pos[2] += mvz; cam.target[0] += mvx; cam.target[2] += mvz; }
            else { cam.pos[0] += mvx; cam.pos[2] += mvz; }
            cam.yaw = (float)getD(I, "yaw", t) + (cm >= 2 ? dyaw : 0.f); cam.pitch = std::max(-89.f, std::min(89.f, (float)getD(I, "pitch", t) + (cm >= 2 ? dpit : 0.f))); cam.roll = (float)getD(I, "roll", t); cam.fov = (float)getD(I, "fov", t);
            render(*use, cam, W, H, (float)getD(I, "ssize", t), img);
        }
    }
    // --- composite over the source and write (OFX rows run bottom to top)
    const float* sp = nullptr; int srb = 0; OfxRectI sb{0, 0, 0, 0};
    if (haveSrcClip && !getI(I, "splatonly", t) && gEff->clipGetImage(srcc, t, nullptr, &simg) == kOfxStatOK && simg) {
        void* p = nullptr; gProp->propGetPointer(simg, kOfxImagePropData, 0, &p); gProp->propGetInt(simg, kOfxImagePropRowBytes, 0, &srb); gProp->propGetIntN(simg, kOfxImagePropBounds, 4, &sb.x1);
        const char* sd = nullptr; gProp->propGetString(simg, kOfxImageEffectPropPixelDepth, 0, (char**)&sd); if (sd && strcmp(sd, kOfxBitDepthFloat) == 0) sp = (const float*)p;
    }
    if (isFloat && optr) {
        for (int y = win.y1; y < win.y2; y++) {
            float* d = (float*)((char*)optr + (size_t)(y - ob.y1) * orb) + 4 * (win.x1 - ob.x1);
            const float* sr = sp && y >= sb.y1 && y < sb.y2 ? (const float*)((const char*)sp + (size_t)(y - sb.y1) * srb) : nullptr;
            int iy = H - 1 - (y - ob.y1);
            for (int x = win.x1; x < win.x2; x++, d += 4) {
                const float* c = &img[((size_t)iy * W + (x - ob.x1)) * 4]; float a = c[3];
                const float* s = sr && x >= sb.x1 && x < sb.x2 ? sr + 4 * (x - sb.x1) : nullptr;
                if (s) { d[0] = c[0] + s[0] * (1 - a); d[1] = c[1] + s[1] * (1 - a); d[2] = c[2] + s[2] * (1 - a); d[3] = a + s[3] * (1 - a); }
                else { d[0] = c[0]; d[1] = c[1]; d[2] = c[2]; d[3] = a; }
            }
        }
    } else status = kOfxStatFailed;
    if (simg) gEff->clipReleaseImage(simg);
    if (oimg) gEff->clipReleaseImage(oimg);
    return status;
}

static OfxStatus describe(OfxImageEffectHandle effect) {
    OfxPropertySetHandle p; gEff->getPropertySet(effect, &p);
    gProp->propSetString(p, kOfxPropLabel, 0, "Viztus Splats");
    gProp->propSetString(p, kOfxImageEffectPluginPropGrouping, 0, "Viztus");
    gProp->propSetString(p, kOfxImageEffectPropSupportedContexts, 0, kOfxImageEffectContextFilter);
    gProp->propSetString(p, kOfxImageEffectPropSupportedContexts, 1, kOfxImageEffectContextGenerator);
    gProp->propSetString(p, kOfxImageEffectPropSupportedContexts, 2, kOfxImageEffectContextGeneral);
    gProp->propSetString(p, kOfxImageEffectPropSupportedPixelDepths, 0, kOfxBitDepthFloat);
    gProp->propSetInt(p, kOfxImageEffectPluginPropSingleInstance, 0, 0);
    gProp->propSetString(p, kOfxImageEffectPluginRenderThreadSafety, 0, kOfxImageEffectRenderInstanceSafe);
    gProp->propSetInt(p, kOfxImageEffectPropSupportsTiles, 0, 0);
    gProp->propSetInt(p, kOfxImageEffectPropSupportsMultipleClipDepths, 0, 0);
    gProp->propSetInt(p, kOfxImageEffectPluginPropHostFrameThreading, 0, 0);
    return kOfxStatOK;
}

static OfxStatus describeInContext(OfxImageEffectHandle effect, OfxPropertySetHandle inArgs) {
    char* ctx = nullptr; gProp->propGetString(inArgs, kOfxImageEffectPropContext, 0, &ctx);
    OfxPropertySetHandle cp;
    gEff->clipDefine(effect, kOfxImageEffectOutputClipName, &cp); gProp->propSetString(cp, kOfxImageEffectPropSupportedComponents, 0, kOfxImageComponentRGBA);
    if (!ctx || strcmp(ctx, kOfxImageEffectContextGenerator) != 0) {
        gEff->clipDefine(effect, kOfxImageEffectSimpleSourceClipName, &cp); gProp->propSetString(cp, kOfxImageEffectPropSupportedComponents, 0, kOfxImageComponentRGBA);
        if (ctx && strcmp(ctx, kOfxImageEffectContextGeneral) == 0) gProp->propSetInt(cp, kOfxImageClipPropOptional, 0, 1);
    }
    return describeParams(effect);
}

static OfxStatus pluginMain(const char* action, const void* handle, OfxPropertySetHandle inArgs, OfxPropertySetHandle) {
    try {
        OfxImageEffectHandle effect = (OfxImageEffectHandle)handle;
        if (!strcmp(action, kOfxActionLoad)) {
            if (!gHost) return kOfxStatErrMissingHostFeature;
            gEff = (OfxImageEffectSuiteV1*)gHost->fetchSuite(gHost->host, kOfxImageEffectSuite, 1); gProp = (OfxPropertySuiteV1*)gHost->fetchSuite(gHost->host, kOfxPropertySuite, 1);
            gParam = (OfxParameterSuiteV1*)gHost->fetchSuite(gHost->host, kOfxParameterSuite, 1);
            return gEff && gProp && gParam ? kOfxStatOK : kOfxStatErrMissingHostFeature;
        }
        if (!strcmp(action, kOfxActionDescribe)) return describe(effect);
        if (!strcmp(action, kOfxImageEffectActionDescribeInContext)) return describeInContext(effect, inArgs);
        if (!strcmp(action, kOfxActionCreateInstance)) return createInstance(effect);
        if (!strcmp(action, kOfxActionDestroyInstance)) { Inst* I = inst(effect); delete I; return kOfxStatOK; }
        if (!strcmp(action, kOfxImageEffectActionRender)) return render(effect, inArgs);
    } catch (const std::exception& e) { logf_("exception: %s", e.what()); return kOfxStatErrUnknown; }
    catch (...) { logf_("unknown exception"); return kOfxStatErrUnknown; }
    return kOfxStatReplyDefault;
}
static void setHost(OfxHost* h) { gHost = h; }
static OfxPlugin plugin = {kOfxImageEffectPluginApi, 1, "com.nassau.viztus.splats", 1, 3, setHost, pluginMain};
extern "C" {
#if defined(_WIN32)
__declspec(dllexport)
#endif
OfxPlugin* OfxGetPlugin(int nth) { return nth == 0 ? &plugin : nullptr; }
#if defined(_WIN32)
__declspec(dllexport)
#endif
int OfxGetNumberOfPlugins(void) { return 1; }
}
