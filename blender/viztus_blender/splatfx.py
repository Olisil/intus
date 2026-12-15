"""Splat effects in Blender: the glue between fx.py (numpy) and a splat object.

An effect keeps the splat's original in a hidden copy ("VZFX rest · <name>") and rewrites the live splat from it,
at every change and every frame. So it can be keyframed, scrubbed, rendered, removed (restores the original) or
baked (keeps what you see). A morph makes a new object that holds both splats and blends them.
The effects are made by this add-on while it is enabled: bake them, or render with the add-on on."""
import math
import time

import bpy
import numpy as np
from bpy.app.handlers import persistent
from bpy.props import BoolProperty, EnumProperty, FloatProperty, FloatVectorProperty, IntProperty, PointerProperty
from bpy.types import Operator, Panel, PropertyGroup

from . import fx, relight

REST = "VZFX rest · "
AXES = {"Z": (0, 0, 1), "-Z": (0, 0, -1), "X": (1, 0, 0), "-X": (-1, 0, 0), "Y": (0, 1, 0), "-Y": (0, -1, 0)}
_cache = {}
_busy = False


def L(en, sv):
    try:
        lang = bpy.context.preferences.view.language
    except Exception:
        lang = ""
    return sv if str(lang).startswith("sv") else en


# ---------------------------------------------------------------- reading and writing a splat
def is_splat(o):
    return bool(o) and o.type == "POINTCLOUD" and "radiance:base" in o.data.attributes and "scale" in o.data.attributes


SH_C0 = 0.28209479177387814


def read(pc):
    n = len(pc.points)

    def get(name, k, fld):
        a = np.empty(n * k, np.float32)
        pc.attributes[name].data.foreach_get(fld, a)
        return a.reshape(n, k)
    R = get("radiance:base", 4, "vector")
    # radiance:base holds the degree-0 spherical harmonic (what a .ply calls f_dc), about -1.77 .. +1.77; the colour is 0.5 + SH_C0 * that.
    # Everything here works on the colour, so light and grading behave like colours.
    return (get("position", 3, "vector"), np.ascontiguousarray(0.5 + SH_C0 * R[:, :3]), np.ascontiguousarray(R[:, 3]),
            get("scale", 3, "vector"), get("rotation", 4, "value"))


def write(pc, arrs):
    P, C, A, S, Q = arrs
    if len(pc.points) != len(P):
        pc.resize(len(P))
    pc.attributes["position"].data.foreach_set("vector", np.ascontiguousarray(P, np.float32).ravel())
    F = (np.maximum(C, 0.0) - 0.5) / SH_C0
    pc.attributes["radiance:base"].data.foreach_set("vector", np.concatenate([F, A[:, None]], 1).astype(np.float32).ravel())
    pc.attributes["scale"].data.foreach_set("vector", np.ascontiguousarray(S, np.float32).ravel())
    pc.attributes["rotation"].data.foreach_set("value", np.ascontiguousarray(Q, np.float32).ravel())
    pc.update_tag()


def rest_of(o):
    f = o.viztus_fx
    key = f.rest
    if key and key in _cache:
        return _cache[key]
    pc = bpy.data.pointclouds.get(key) if key else None
    if pc is None:
        return None
    _cache[key] = read(pc)
    return _cache[key]


def world_arrays(o, arrs):
    """A splat's arrays carried into world space (position, size and turn of the object)."""
    P, C, A, S, Q = arrs
    M = np.array(o.matrix_world, np.float32)
    R = M[:3, :3]
    sc = np.linalg.norm(R, axis=0)
    Rn = R / np.maximum(sc, 1e-9)
    from mathutils import Matrix
    qw = np.array(Matrix(Rn.tolist()).to_quaternion(), np.float32)[None, :]
    Pw = P @ R.T + M[:3, 3]
    Qw = fx.qmul(np.repeat(qw, len(P), 0), Q).astype(np.float32)
    return (Pw.astype(np.float32), C, A, (S * float(sc.mean())).astype(np.float32), Qw)


# ---------------------------------------------------------------- the settings of one object
def _upd(self, context):
    o = self.id_data
    try:
        evaluate(o)
    except Exception as e:  # noqa: BLE001
        print("Viztus FX:", e)


def _enum(table):
    return [(k, v[0], v[1]) for k, v in table.items()]


class VZ_FX(PropertyGroup):
    enabled: BoolProperty(default=False)
    kind: EnumProperty(items=[("STATIC", "Static", ""), ("REVEAL", "Reveal / vanish", ""), ("MORPH", "Morph", "")], default="STATIC", update=_upd)
    rest: bpy.props.StringProperty()
    static: EnumProperty(name="Effect", items=_enum(fx.STATIC), default="RIPPLE", update=_upd)
    reveal: EnumProperty(name="Effect", items=_enum(fx.REVEAL), default="RADIAL", update=_upd)
    amount: FloatProperty(name="Amount", default=0.6, min=0.0, max=3.0, update=_upd, description="How strong the effect is")
    size: FloatProperty(name="Feature size", default=1.0, min=0.01, max=1000.0, subtype="DISTANCE", update=_upd, description="The size of waves, patches and swirls, in metres")
    cells: FloatProperty(name="Block size", default=0.15, min=0.01, max=100.0, subtype="DISTANCE", update=_upd)
    speed: FloatProperty(name="Speed", default=1.0, min=0.0, max=20.0, update=_upd)
    seed: IntProperty(name="Seed", default=1, min=0, max=9999, update=_upd)
    edge: FloatProperty(name="Soft edge", default=0.25, min=0.02, max=1.0, update=_upd, description="How wide the front is, as a share of the whole run")
    glow: FloatProperty(name="Glow", default=2.0, min=0.0, max=20.0, update=_upd)
    glow_color: FloatVectorProperty(name="Glow colour", subtype="COLOR", size=3, default=(1.0, 0.45, 0.1), min=0.0, max=1.0, update=_upd)
    axis: EnumProperty(name="Direction", items=[(k, k, "") for k in AXES], default="Z", update=_upd)
    origin: PointerProperty(name="Origin", type=bpy.types.Object, update=_upd, description="Where the effect starts. Empty = the middle of the splat")
    progress: FloatProperty(name="Progress", default=1.0, min=0.0, max=1.0, update=_upd, description="0 = hidden, 1 = whole (reversed when it vanishes). Keyframe it")
    reverse: BoolProperty(name="Vanish", default=False, update=_upd, description="Run the reveal backwards: the splat disappears as progress goes up")
    # more looks (colour ramps, clip, grade, simplify, clean) and the SplatPort-style reveals
    ramp: EnumProperty(name="Colours", items=[("SPECTRUM", "Spectrum", ""), ("FIRE", "Fire", ""), ("ICE", "Ice", ""), ("MONO", "Mono", "")], default="SPECTRUM", update=_upd)
    clip_obj: PointerProperty(name="Box", type=bpy.types.Object, update=_upd, description="The object whose box cuts the splat: move, rotate and scale it")
    invert: BoolProperty(name="Keep outside", default=False, update=_upd)
    exposure: FloatProperty(name="Exposure", default=0.0, min=-6.0, max=6.0, update=_upd, description="In stops")
    contrast: FloatProperty(name="Contrast", default=1.0, min=0.0, max=3.0, update=_upd)
    hue: FloatProperty(name="Hue shift", default=0.0, min=-1.0, max=1.0, update=_upd, description="In turns of the colour wheel (0.25 = a quarter)")
    sat: FloatProperty(name="Saturation", default=0.0, min=-1.0, max=3.0, update=_upd, description="0 = unchanged, -1 = grey, more = stronger colours")
    keep: FloatProperty(name="Keep", default=0.25, min=0.005, max=1.0, subtype="FACTOR", update=_upd, description="The share of splats that stay")
    min_count: IntProperty(name="Min neighbours", default=4, min=1, max=200, update=_upd, description="A splat alone in its block (fewer than this many) is removed")
    shrink: FloatProperty(name="Shrink", default=0.5, min=0.0, max=1.0, update=_upd)
    roundness: FloatProperty(name="Roundness", default=0.6, min=0.0, max=1.0, update=_upd, description="How much flat splats turn into round points")
    ease: FloatProperty(name="Ease power", default=2.0, min=0.1, max=8.0, update=_upd, description="1 = even speed, more = starts slowly and speeds up")
    dist_inf: FloatProperty(name="Distance delay", default=0.5, min=0.0, max=2.0, update=_upd, description="Splats far from the target start later")
    falloff: FloatProperty(name="Glow falloff", default=2.0, min=0.1, max=10.0, update=_upd)
    displace: FloatProperty(name="Edge displacement", default=0.3, min=0.0, max=3.0, update=_upd)
    directional: BoolProperty(name="Directional", default=False, update=_upd, description="Grow along the direction instead of out from the origin")
    # morph
    src_a: PointerProperty(type=bpy.types.Object)
    src_b: PointerProperty(type=bpy.types.Object)
    morph_mode: EnumProperty(name="Morph", items=[("EFFECT", "With an effect", "One splat vanishes with the effect while the other appears"),
                                                   ("POINTS", "Point by point", "Every point travels from one splat to the other")], default="EFFECT", update=_upd)


# ---------------------------------------------------------------- the evaluation
def params(o, f):
    scn = bpy.context.scene
    fps = scn.render.fps / max(scn.render.fps_base, 1e-6)
    p = {"amount": f.amount, "size": f.size, "cells": f.cells, "speed": f.speed, "seed": f.seed, "edge": f.edge, "glow": f.glow,
         "glow_color": tuple(f.glow_color), "axis": np.array(AXES[f.axis], np.float32), "time": scn.frame_current / fps + (scn.frame_subframe / fps),
         "progress": f.progress, "reverse": f.reverse, "ramp": f.ramp, "invert": f.invert, "exposure": f.exposure, "contrast": f.contrast,
         "hue": f.hue, "sat": f.sat, "keep": f.keep, "min_count": f.min_count, "shrink": f.shrink, "roundness": f.roundness, "ease": f.ease,
         "dist_inf": f.dist_inf, "falloff": f.falloff, "displace": f.displace, "directional": f.directional, "clip_m": None}
    if f.clip_obj and f.kind != "MORPH":
        p["clip_m"] = box_matrix(o, f.clip_obj)
    if f.origin:
        loc = o.matrix_world.inverted() @ f.origin.matrix_world.translation if f.kind != "MORPH" else f.origin.matrix_world.translation
        p["origin"] = np.array(loc, np.float32)
    return p


def box_matrix(o, b):
    """Splat-local space -> the unit box of object b (an Empty cube, or the bounding box of a mesh)."""
    from mathutils import Matrix, Vector
    if b.type == "EMPTY":
        B = b.matrix_world @ Matrix.Diagonal(Vector((b.empty_display_size,) * 3)).to_4x4()
    else:
        bb = [Vector(v) for v in b.bound_box]
        lo = Vector((min(v.x for v in bb), min(v.y for v in bb), min(v.z for v in bb)))
        hi = Vector((max(v.x for v in bb), max(v.y for v in bb), max(v.z for v in bb)))
        c, h = (lo + hi) * 0.5, [max((hi[i] - lo[i]) * 0.5, 1e-4) for i in range(3)]
        B = b.matrix_world @ Matrix.Translation(c) @ Matrix.Diagonal(Vector(h)).to_4x4()
    try:
        return np.array(B.inverted() @ o.matrix_world, np.float32)
    except Exception:
        return None


# ---------------------------------------------------------------- relighting
_rl = {}
QUALITY = {"LOW": 64, "MEDIUM": 112, "HIGH": 192}


def _upd_rl(self, context):
    try:
        evaluate(self.id_data)
    except Exception as e:  # noqa: BLE001
        print("Viztus relight:", e)


class VZ_RL(PropertyGroup):
    enabled: BoolProperty(default=False)
    response: FloatProperty(name="Light response", default=1.0, min=0.0, max=1.0, subtype="FACTOR", update=_upd_rl,
                            description="0 = the captured look as it is, 1 = lit only by your lights")
    ambient: FloatProperty(name="Ambient", default=0.06, min=0.0, max=5.0, update=_upd_rl, description="Light from everywhere, so shadows are not black")
    ambient_color: FloatVectorProperty(name="Ambient colour", subtype="COLOR", size=3, default=(0.8, 0.88, 1.0), min=0.0, max=1.0, update=_upd_rl)
    exposure: FloatProperty(name="Exposure", default=0.0, min=-6.0, max=6.0, update=_upd_rl, description="In stops")
    wrap: FloatProperty(name="Soft light", default=0.15, min=0.0, max=1.0, subtype="FACTOR", update=_upd_rl, description="Lets light wrap round edges, so surfaces facing away are not dead dark")
    live: BoolProperty(name="Follow the lights", default=True, update=_upd_rl, description="Update the lighting when a light is moved, changed, hidden or deleted. Turns itself off if that is too slow for this splat")
    shadows: BoolProperty(name="Shadows", default=True, update=_upd_rl)
    density: FloatProperty(name="Shadow density", default=1.0, min=0.0, max=8.0, update=_upd_rl, description="How strongly splats block light. Lower it if dense scans get dark patches")
    softness: IntProperty(name="Softness", default=1, min=0, max=4, update=_upd_rl, description="Blurs the shadows. Raise it if lit splats look grainy")
    fine: FloatProperty(name="Detail near lights", default=4.0, min=0.0, max=20.0, precision=1, update=_upd_rl,
                        description="Cell size in cm of the fine shadow grid round each lamp. Smaller = more detailed shadows and shading, slower. 0 = off")
    reach: FloatProperty(name="Detail reach", default=3.0, min=0.5, max=10.0, unit="LENGTH", update=_upd_rl, description="How far from a lamp the fine detail reaches")
    quality: EnumProperty(name="Quality", items=[("LOW", "Low", "Fast"), ("MEDIUM", "Medium", ""), ("HIGH", "High", "Finer shadows, slower")], default="MEDIUM", update=_upd_rl)


def scene_lights(scn):
    """The lights of the scene as relight.py wants them."""
    out = []
    for ob in scn.objects:
        if ob.type != "LIGHT" or ob.hide_render or ob.hide_viewport or ob.hide_get():
            continue                      # a light you have hidden is off
        ld = ob.data
        M = np.array(ob.matrix_world, np.float32)
        z = M[:3, 2] / max(float(np.linalg.norm(M[:3, 2])), 1e-9)
        col = np.array(ld.color, np.float32) * float(ld.energy)
        if ld.type == "SUN":
            out.append({"type": "SUN", "dir": z, "color": col})
        elif ld.type == "SPOT":
            out.append({"type": "SPOT", "pos": M[:3, 3].copy(), "axis": -z, "cone": float(ld.spot_size), "blend": float(ld.spot_blend), "color": col})
        else:
            out.append({"type": "POINT", "pos": M[:3, 3].copy(), "color": col})
    return out


def _ckey(l, lights):
    return repr([(L_["type"], tuple(np.round(L_.get("dir", L_.get("pos", (0, 0, 0))), 3)), tuple(np.round(L_["color"], 3)),
                  round(L_.get("cone", 0), 3)) for L_ in lights]) + repr((float(l.ambient), tuple(np.round(l.ambient_color, 3)), l.exposure, l.wrap, l.shadows, l.response, round(l.fine, 2), round(l.reach, 2), round(l.density, 3), l.softness))


def _rl_dirty(o):
    """Has anything the lighting depends on changed since it was last worked out?"""
    c = _rl.get(o.name)
    if not c:
        return True
    l = o.viztus_light
    gkey = (QUALITY.get(l.quality, 112), round(l.density, 3), l.softness, len(c["Pw"]), tuple(np.round(np.array(o.matrix_world).ravel(), 4)))
    return c["gkey"] != gkey or c["ckey"] != _ckey(l, scene_lights(bpy.context.scene))


_live_pending = False
_light_sig = None
_live_msg = {}


def _live_tick():
    global _live_pending
    _live_pending = False
    for o in list(bpy.data.objects):
        if o.type == "POINTCLOUD" and o.viztus_light.enabled and o.viztus_light.live and _rl_dirty(o):
            t = time.time()
            try:
                evaluate(o)
            except Exception as e:  # noqa: BLE001
                print("Viztus relight:", e)
            if time.time() - t > 2.5:               # too heavy to follow a light while it is dragged
                _live_msg[o.name] = True
                o.viztus_light.live = False
    return None


@persistent
def on_depsgraph(scene, depsgraph):
    """A light moved, changed, was hidden or deleted? Then work the lighting out again, a moment later (so a drag is not one update per pixel)."""
    global _live_pending, _light_sig
    if _live_pending or _busy:
        return
    sig = tuple(sorted(ob.name for ob in scene.objects if ob.type == "LIGHT" and not (ob.hide_render or ob.hide_viewport or ob.hide_get())))
    if sig != _light_sig:                  # a light was hidden, shown, added or deleted
        _light_sig = sig
        _live_pending = True
        bpy.app.timers.register(_live_tick, first_interval=0.3)
        return
    for u in depsgraph.updates:
        i = u.id
        if isinstance(i, bpy.types.Light) or (isinstance(i, bpy.types.Object) and (i.type == "LIGHT" or (i.type == "POINTCLOUD" and u.is_updated_transform))):
            _live_pending = True
            bpy.app.timers.register(_live_tick, first_interval=0.3)
            return


def relight_target(context):
    """The splat the Relight panel is about: the active one, or else the one that already has relight on."""
    o = context.active_object
    if is_splat(o) and o.viztus_fx.kind != "MORPH":
        return o
    for ob in context.scene.objects:
        if ob.type == "POINTCLOUD" and ob.viztus_light.enabled:
            return ob
    return None


def relit_colours(o, rest):
    """The splat's colours lit by the scene. The geometry (normals, shadow grid) and each light's shadows are kept between calls."""
    l = o.viztus_light
    P, C, A, S, Q = rest
    res = QUALITY.get(l.quality, 112)
    gkey = (res, round(l.density, 3), l.softness, len(P), tuple(np.round(np.array(o.matrix_world).ravel(), 4)))
    c = _rl.get(o.name)
    if not c or c["gkey"] != gkey:
        W = world_arrays(o, rest)
        G = relight.prepare(W[0], W[2], W[3], W[4], res, l.density, l.softness)
        c = {"gkey": gkey, "G": G, "Pw": W[0], "T": {}, "ckey": None, "C": None}
        _rl[o.name] = c
    lights = scene_lights(bpy.context.scene)
    prm = {"ambient": np.array(l.ambient_color, np.float32) * l.ambient, "exposure": l.exposure, "wrap": l.wrap, "shadows": l.shadows,
           "response": l.response, "soft": l.softness, "density": l.density,
           "fine": l.fine / 100.0, "reach": l.reach}
    ckey = _ckey(l, lights)
    if c["ckey"] != ckey:
        if len(c["T"]) > 24:
            c["T"].clear()
        c["C"] = relight.relight(c["Pw"], C, A, S, Q, lights, prm, G=c["G"], T_cache=c["T"])
        c["ckey"] = ckey
    return c["C"]


def evaluate(o):
    global _busy
    f = o.viztus_fx
    l = o.viztus_light
    if not (f.enabled or l.enabled) or _busy:
        return
    _busy = True
    try:
        p = params(o, f)
        if f.kind == "MORPH" and f.enabled:
            a, b = f.src_a, f.src_b
            if not (is_splat(a) and is_splat(b)):
                return

            def src(x):
                return world_arrays(x, rest_of(x) if (x.viztus_fx.enabled or x.viztus_light.enabled) and rest_of(x) else read(x.data))
            ra, rb = src(a), src(b)
            if f.morph_mode == "POINTS":
                out = fx.morph_points(ra, rb, f.progress, p)
            else:
                name = f.reveal
                pa, pb = dict(p, reverse=True), dict(p, reverse=False)
                pa["keep_at_full"] = pb["keep_at_full"] = False
                out = fx.concat(fx.apply_effect("REVEAL", name, ra, pa), fx.apply_effect("REVEAL", name, rb, pb))
            write(o.data, out)
            return
        rest = rest_of(o)
        if rest is None:
            return
        base = rest
        if l.enabled:
            base = (rest[0], relit_colours(o, rest), rest[2], rest[3], rest[4])
        if f.enabled and f.kind == "STATIC":
            out = fx.apply_effect("STATIC", f.static, base, p)
        elif f.enabled:
            out = fx.apply_effect("REVEAL", f.reveal, base, p)
        else:
            out = base
        write(o.data, out)
    finally:
        _busy = False


@persistent
def on_frame(*_):
    for o in bpy.data.objects:
        if o.type == "POINTCLOUD" and (o.viztus_fx.enabled or o.viztus_light.enabled):
            try:
                evaluate(o)
            except Exception as e:  # noqa: BLE001
                print("Viztus FX:", e)


@persistent
def on_load(*_):
    _cache.clear()
    _rl.clear()
    on_frame()


# ---------------------------------------------------------------- operators
def defaults_for(P, f):
    lo, hi = np.percentile(P, 0.5, axis=0), np.percentile(P, 99.5, axis=0)
    ext = float(np.max(hi - lo))
    f.size = max(ext / 6.0, 0.05)
    f.cells = max(ext / 40.0, 0.05)


def ensure_rest(o):
    """Keep the original of a splat in a hidden copy, so everything can be taken off again."""
    f = o.viztus_fx
    if f.rest and bpy.data.pointclouds.get(f.rest):
        return
    rest = o.data.copy()
    rest.name = REST + o.name
    rest.use_fake_user = True
    f.rest = rest.name
    defaults_for(read(rest)[0], f)


def make_clip_box(o, context):
    """An Empty cube around the middle of the splat, to cut with."""
    P = world_arrays(o, read(o.data))[0]
    lo, hi = np.percentile(P, 0.5, axis=0), np.percentile(P, 99.5, axis=0)
    e = bpy.data.objects.new("Viztus clip box", None)
    e.empty_display_type = "CUBE"
    e.empty_display_size = 1.0
    e.location = tuple((lo + hi) * 0.5)
    e.scale = tuple(np.maximum((hi - lo) * 0.5 * 0.6, 0.05))
    e["viztus_auto"] = True
    context.collection.objects.link(e)
    return e


class VZ_OT_fx_add(Operator):
    bl_idname = "viztus.fx_add"
    bl_label = "Add effect"
    bl_description = "Put the chosen effect on the selected splat. The original is kept, so it can be taken off again"
    kind: EnumProperty(items=[("STATIC", "Static", ""), ("REVEAL", "Reveal", "")], default="STATIC")
    effect: bpy.props.StringProperty()

    def execute(self, context):
        o = context.active_object
        if not is_splat(o):
            self.report({"ERROR"}, L("Select a splat first.", "Markera en splat först."))
            return {"CANCELLED"}
        f = o.viztus_fx
        ensure_rest(o)
        wm = context.window_manager
        f.kind = self.kind
        if self.kind == "STATIC":
            f.static = self.effect or wm.viztus_fx_static
            f.progress = 1.0
            if f.static == "GRADE":
                f.hue, f.sat = 0.1, 0.4
            elif f.static == "CLIP" and not f.clip_obj:
                f.clip_obj = make_clip_box(o, context)
        else:
            f.reveal = self.effect or wm.viztus_fx_reveal
            f.progress = 0.5
            if f.reveal == "ATTRACT":
                f.hue, f.sat, f.shrink, f.roundness, f.edge, f.amount = 0.25, 0.5, 0.8, 0.7, 0.4, 0.3
                if not f.origin:
                    e = bpy.data.objects.new("Viztus attract target", None)
                    e.empty_display_type = "SPHERE"
                    e.empty_display_size = max(f.size * 0.3, 0.05)
                    P = world_arrays(o, read(o.data))[0]
                    e.location = tuple(np.percentile(P, 50, axis=0) + np.array([0, 0, np.ptp(P[:, 2])]) * 0.8)
                    e["viztus_auto"] = True
                    context.collection.objects.link(e)
                    f.origin = e
        f.enabled = True
        evaluate(o)
        return {"FINISHED"}


def _fcurves(o):
    """(collection, fcurve) of the object's animation, in old Blender (action.fcurves) and new (slots, layers, strips)."""
    act = o.animation_data.action if o.animation_data else None
    if not act:
        return
    if hasattr(act, "fcurves"):
        for fc in act.fcurves:
            yield act.fcurves, fc
        return
    for layer in act.layers:
        for strip in layer.strips:
            for cb in getattr(strip, "channelbags", []):
                for fc in cb.fcurves:
                    yield cb.fcurves, fc


def _drop_fcurves(o, prefix):
    for coll, fc in list(_fcurves(o)):
        if fc.data_path.startswith(prefix):
            coll.remove(fc)


def _drop_helpers(f):
    for ob in (f.clip_obj, f.origin):
        if ob and ob.get("viztus_auto"):
            bpy.data.objects.remove(ob)


def release(o, restore):
    """Take everything off a splat: its effect and its relight. restore=False keeps what is on it now (a bake)."""
    f, l = o.viztus_fx, o.viztus_light
    rest = bpy.data.pointclouds.get(f.rest)
    if restore and rest:
        write(o.data, read(rest))
    _drop_helpers(f)
    f.enabled = False
    l.enabled = False
    _drop_fcurves(o, "viztus_fx.")
    _drop_fcurves(o, "viztus_light.")
    _cache.pop(f.rest, None)
    _rl.pop(o.name, None)
    if rest:
        bpy.data.pointclouds.remove(rest)
    f.rest = ""


class VZ_OT_fx_remove(Operator):
    bl_idname = "viztus.fx_remove"
    bl_label = "Remove effect"
    bl_description = "Take the effect off and put the original splat back"
    bake: BoolProperty(default=False)

    def execute(self, context):
        o = context.active_object
        if not o or not o.viztus_fx.enabled:
            return {"CANCELLED"}
        f = o.viztus_fx
        if f.kind == "MORPH":
            for s_ in (f.src_a, f.src_b):
                if s_:
                    s_.hide_viewport = False
                    s_.hide_render = False
            bpy.data.objects.remove(o)
            return {"FINISHED"}
        if o.viztus_light.enabled and not self.bake:       # the relight stays
            _drop_helpers(f)
            f.enabled = False
            _drop_fcurves(o, "viztus_fx.")
            evaluate(o)
            return {"FINISHED"}
        release(o, restore=not self.bake)
        return {"FINISHED"}


class VZ_OT_relight_add(Operator):
    bl_idname = "viztus.relight_add"
    bl_label = "Relight"
    bl_description = "Light this splat with the lights of the scene, with shadows. The original is kept, so it can be taken off again"

    def execute(self, context):
        o = context.active_object
        if not is_splat(o) or o.viztus_fx.kind == "MORPH":
            self.report({"ERROR"}, L("Select a splat first.", "Markera en splat först."))
            return {"CANCELLED"}
        ensure_rest(o)
        o.viztus_light.enabled = True
        if not scene_lights(context.scene):
            bpy.ops.viztus.add_light()
        _rl.pop(o.name, None)
        evaluate(o)
        return {"FINISHED"}


class VZ_OT_relight_update(Operator):
    bl_idname = "viztus.relight_update"
    bl_label = "Update lighting"
    bl_description = "Work out the light again (after moving a light or the splat)"

    def execute(self, context):
        o = relight_target(context)
        if o and o.viztus_light.enabled:
            _rl.pop(o.name, None)
            evaluate(o)
        return {"FINISHED"}


class VZ_OT_relight_remove(Operator):
    bl_idname = "viztus.relight_remove"
    bl_label = "Remove relight"
    bl_description = "Take the lighting off and put the captured colours back"
    bake: BoolProperty(default=False)

    def execute(self, context):
        o = relight_target(context)
        if not o or not o.viztus_light.enabled:
            return {"CANCELLED"}
        if o.viztus_fx.enabled and not self.bake:          # the effect stays
            o.viztus_light.enabled = False
            _drop_fcurves(o, "viztus_light.")
            _rl.pop(o.name, None)
            evaluate(o)
            return {"FINISHED"}
        release(o, restore=not self.bake)
        return {"FINISHED"}


class VZ_OT_add_light(Operator):
    bl_idname = "viztus.add_light"
    bl_label = "Add a lamp"
    bl_description = "Add a lamp a metre above where you are looking (the pivot of the 3D view). Move it where the light should come from"

    def execute(self, context):
        ld = bpy.data.lights.new("Viztus lamp", "POINT")
        ld.energy = 400.0                                              # about as bright as the capture, 3 m away
        ld.shadow_soft_size = 0.1
        ob = bpy.data.objects.new("Viztus lamp", ld)
        rv = context.region_data
        tgt = relight_target(context)
        if rv is not None:
            ob.location = rv.view_location + __import__("mathutils").Vector((0, 0, 1.0))
        elif tgt is not None:
            P = world_arrays(tgt, read(tgt.data))[0]
            ob.location = tuple(np.median(P, axis=0) + np.array([0, 0, 1.0]))
        context.collection.objects.link(ob)
        return {"FINISHED"}


class VZ_OT_add_sun(Operator):
    bl_idname = "viztus.add_sun"
    bl_label = "Add a sun"
    bl_description = "Add a sun light, tilted like afternoon light. Turn it with R and watch the shadows move"

    def execute(self, context):
        ld = bpy.data.lights.new("Viztus sun", "SUN")
        ld.energy = 2.5
        ob = bpy.data.objects.new("Viztus sun", ld)
        ob.rotation_euler = (math.radians(50), math.radians(10), math.radians(35))
        context.collection.objects.link(ob)
        ob.location = (0, 0, 5)
        return {"FINISHED"}


class VZ_OT_fx_animate(Operator):
    bl_idname = "viztus.fx_animate"
    bl_label = "Animate progress"
    bl_description = "Keyframe the progress from 0 to 1 starting at the current frame"
    frames: IntProperty(name="Frames", default=60, min=2, max=5000)

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self)

    def execute(self, context):
        o = context.active_object
        if not o or not o.viztus_fx.enabled:
            return {"CANCELLED"}
        f = o.viztus_fx
        s = context.scene.frame_current
        f.progress = 0.0
        o.keyframe_insert(data_path="viztus_fx.progress", frame=s)
        f.progress = 1.0
        o.keyframe_insert(data_path="viztus_fx.progress", frame=s + self.frames)
        if context.scene.frame_end < s + self.frames:
            context.scene.frame_end = s + self.frames
        context.scene.frame_set(s)
        return {"FINISHED"}


class VZ_OT_morph(Operator):
    bl_idname = "viztus.morph_create"
    bl_label = "Create morph"
    bl_description = "Make a new splat that morphs from the active splat to the chosen one. The two originals are hidden"

    def execute(self, context):
        wm = context.window_manager
        a, b = context.active_object, wm.viztus_morph_b
        if not (is_splat(a) and is_splat(b)) or a == b:
            self.report({"ERROR"}, L("Pick two different splats.", "Välj två olika splats."))
            return {"CANCELLED"}
        pc = a.data.copy()
        pc.name = "Viztus morph"
        o = bpy.data.objects.new("Viztus morph · %s → %s" % (a.name.split(" · ")[0], b.name.split(" · ")[0]), pc)
        context.collection.objects.link(o)
        f = o.viztus_fx
        f.kind, f.src_a, f.src_b = "MORPH", a, b
        f.morph_mode = wm.viztus_morph_mode
        f.reveal = wm.viztus_morph_effect
        P = np.concatenate([read(a.data)[0], read(b.data)[0]])
        defaults_for(P, f)
        f.progress = 0.0
        f.enabled = True
        a.hide_viewport = b.hide_viewport = True
        a.hide_render = b.hide_render = True
        for x in context.selected_objects:
            x.select_set(False)
        o.select_set(True)
        context.view_layer.objects.active = o
        evaluate(o)
        return {"FINISHED"}


# ---------------------------------------------------------------- the panels
STATIC_UI = {
    "RIPPLE": ("amount", "size", "speed", "axis", "origin", "seed"),
    "GLITCH": ("amount", "size", "speed", "axis", "seed"),
    "VOXELS": ("amount", "size", "speed", "cells", "seed"),
    "TWIST": ("amount", "size", "speed", "axis", "seed"),
    "PULSE": ("amount", "size", "speed", "origin", "seed"),
    "NEON": ("amount", "size", "speed", "glow", "axis", "seed"),
    "HOLOGRAM": ("amount", "size", "speed", "axis", "seed"),
    "HEIGHT": ("ramp", "amount", "speed", "axis"),
    "DEPTH": ("ramp", "amount", "speed", "origin"),
    "NORMALS": ("amount",),
    "CLIP": ("clip_obj", "invert", "edge", "glow", "glow_color"),
    "GRADE": ("exposure", "contrast", "hue", "sat"),
    "SIMPLIFY": ("keep", "seed"),
    "CLEANUP": ("min_count", "cells", "size"),
}
REVEAL_UI = {
    "BLOCKS": ("edge", "amount", "size", "cells", "glow", "glow_color", "axis", "origin", "speed", "seed"),
    "GROW": ("edge", "amount", "size", "directional", "axis", "origin", "glow", "glow_color", "falloff", "displace", "shrink", "roundness", "hue", "sat", "speed", "seed"),
    "ATTRACT": ("origin", "edge", "dist_inf", "ease", "amount", "size", "shrink", "roundness", "hue", "sat", "glow", "glow_color", "speed", "seed"),
}
LABELS = {("ATTRACT", "origin"): "Target", ("ATTRACT", "edge"): "Spread", ("ATTRACT", "amount"): "Wobble", ("GROW", "amount"): "Edge noise",
          ("GROW", "origin"): "Origin", ("CLEANUP", "cells"): "Block size", ("CLEANUP", "size"): "Max splat size", ("CLIP", "edge"): "Soft edge"}


class VZ_PT_relight(Panel):
    bl_label = "Relight"
    bl_idname = "VZ_PT_relight"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Viztus"
    bl_parent_id = "VZ_PT_root"

    def draw(self, context):
        lay = self.layout
        o = relight_target(context)
        if o is None:
            lay.label(text=L("Select a splat to light it.", "Markera en splat för att ljussätta den."), icon="INFO")
            return
        l = o.viztus_light
        if l.enabled and o != context.active_object:
            lay.label(text=o.name, icon="POINTCLOUD_DATA")
        n = len(scene_lights(context.scene))
        if not l.enabled:
            lay.label(text=L("Lights and shadows on a scan.", "Ljus och skuggor på en skanning."))
            lay.operator("viztus.relight_add", text=L("Relight this splat", "Ljussätt den här splatten"), icon="LIGHT_SUN")
            return
        col = lay.column()
        col.prop(l, "response", slider=True)
        col.label(text=(L("%d light(s) in the scene", "%d ljus i scenen") % n) if n else L("No lights: add one", "Inga ljus: lägg till ett"), icon="LIGHT" if n else "ERROR")
        r = col.row(align=True)
        r.operator("viztus.add_light", icon="LIGHT_POINT")
        r.operator("viztus.add_sun", icon="LIGHT_SUN")
        col.separator()
        col.prop(l, "ambient")
        col.prop(l, "ambient_color", text="")
        col.prop(l, "exposure")
        col.prop(l, "wrap")
        col.separator()
        col.prop(l, "shadows", toggle=True)
        if l.shadows:
            col.prop(l, "density")
            col.prop(l, "softness")
            col.prop(l, "quality")
            col.prop(l, "fine")
            if l.fine > 0:
                col.prop(l, "reach")
        col.prop(l, "live", toggle=True)
        if _live_msg.pop(o.name, False):
            col.label(text=L("Too heavy to follow live: use Update.", "För tungt för live: använd Update."), icon="ERROR")
        col.operator("viztus.relight_update", icon="FILE_REFRESH")
        row = lay.row(align=True)
        row.operator("viztus.relight_remove", text=L("Remove", "Ta bort"), icon="X").bake = False
        row.operator("viztus.relight_remove", text=L("Bake", "Baka in"), icon="CHECKMARK").bake = True


class VZ_PT_fx(Panel):
    bl_label = "Splat FX"
    bl_idname = "VZ_PT_fx"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Viztus"
    bl_parent_id = "VZ_PT_root"

    def draw(self, context):
        lay = self.layout
        wm = context.window_manager
        o = context.active_object
        if not is_splat(o):
            lay.label(text=L("Select a splat to give it effects.", "Markera en splat för att ge den effekter."), icon="INFO")
            self.morph_box(lay, wm, None)
            return
        f = o.viztus_fx
        if not f.enabled:
            box = lay.box()
            box.label(text=L("Still splat", "Stillastående splat"), icon="MOD_WAVE")
            box.prop(wm, "viztus_fx_static", text="")
            box.operator("viztus.fx_add", text=L("Add effect", "Lägg till effekt"), icon="PLUS").kind = "STATIC"
            box2 = lay.box()
            box2.label(text=L("Reveal / vanish", "Visa / försvinn"), icon="HIDE_OFF")
            box2.prop(wm, "viztus_fx_reveal", text="")
            op = box2.operator("viztus.fx_add", text=L("Add reveal", "Lägg till reveal"), icon="PLUS")
            op.kind = "REVEAL"
            self.morph_box(lay, wm, o)
            return
        if f.kind == "MORPH":
            self.draw_morph(lay, o, f)
            return
        col = lay.column()
        if f.kind == "STATIC":
            col.prop(f, "static", text="")
            names = STATIC_UI.get(f.static, ("amount", "size", "speed", "seed"))
        else:
            col.prop(f, "reveal", text="")
            r = col.row(align=True)
            r.prop(f, "progress", slider=True)
            r.prop(f, "reverse", toggle=True, text=L("Vanish", "Försvinn"))
            col.operator("viztus.fx_animate", text=L("Animate 0 → 1", "Animera 0 → 1"), icon="KEYFRAME")
            col.separator()
            names = REVEAL_UI.get(f.reveal, ("edge", "amount", "size", "glow", "glow_color", "axis", "origin", "speed", "seed"))
        key = f.static if f.kind == "STATIC" else f.reveal
        for nm in names:
            lab = LABELS.get((key, nm))
            if nm == "glow_color":
                col.prop(f, nm, text="")
            elif lab:
                col.prop(f, nm, text=lab)
            else:
                col.prop(f, nm)
        row = lay.row(align=True)
        row.operator("viztus.fx_remove", text=L("Remove", "Ta bort"), icon="X").bake = False
        row.operator("viztus.fx_remove", text=L("Bake", "Baka in"), icon="CHECKMARK").bake = True
        self.morph_box(lay, wm, o)

    def morph_box(self, lay, wm, o):
        box = lay.box()
        box.label(text=L("Morph to another splat", "Morfa till en annan splat"), icon="MOD_SHRINKWRAP")
        box.prop(wm, "viztus_morph_b", text=L("Into", "Till"))
        box.prop(wm, "viztus_morph_mode", text="")
        if wm.viztus_morph_mode == "EFFECT":
            box.prop(wm, "viztus_morph_effect", text="")
        box.operator("viztus.morph_create", text=L("Create morph", "Skapa morf"), icon="PLUS")

    def draw_morph(self, lay, o, f):
        col = lay.column()
        col.label(text="%s → %s" % (f.src_a.name if f.src_a else "?", f.src_b.name if f.src_b else "?"), icon="MOD_SHRINKWRAP")
        col.prop(f, "morph_mode", text="")
        if f.morph_mode == "EFFECT":
            col.prop(f, "reveal", text="")
        col.prop(f, "progress", text=L("Morph", "Morf"), slider=True)
        col.operator("viztus.fx_animate", text=L("Animate 0 → 1", "Animera 0 → 1"), icon="KEYFRAME")
        col.separator()
        col.prop(f, "edge")
        col.prop(f, "amount")
        col.prop(f, "size")
        col.prop(f, "glow")
        col.prop(f, "glow_color", text="")
        col.prop(f, "axis")
        col.prop(f, "origin")
        col.prop(f, "speed")
        col.prop(f, "seed")
        lay.operator("viztus.fx_remove", text=L("Remove morph (show the originals)", "Ta bort morf (visa originalen)"), icon="X")


CLASSES = (VZ_FX, VZ_RL, VZ_OT_fx_add, VZ_OT_fx_remove, VZ_OT_relight_add, VZ_OT_relight_update, VZ_OT_relight_remove, VZ_OT_add_sun, VZ_OT_add_light, VZ_OT_fx_animate, VZ_OT_morph, VZ_PT_fx, VZ_PT_relight)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)
    bpy.types.Object.viztus_fx = PointerProperty(type=VZ_FX)
    bpy.types.Object.viztus_light = PointerProperty(type=VZ_RL)
    wm = bpy.types.WindowManager
    wm.viztus_fx_static = EnumProperty(items=_enum(fx.STATIC), default="RIPPLE")
    wm.viztus_fx_reveal = EnumProperty(items=_enum(fx.REVEAL), default="RADIAL")
    wm.viztus_morph_b = PointerProperty(type=bpy.types.Object, poll=lambda self, o: is_splat(o))
    wm.viztus_morph_mode = EnumProperty(items=[("EFFECT", "With an effect", ""), ("POINTS", "Point by point", "")], default="EFFECT")
    wm.viztus_morph_effect = EnumProperty(items=_enum(fx.REVEAL), default="DISSOLVE")
    for h in (bpy.app.handlers.frame_change_post, bpy.app.handlers.render_pre):
        if on_frame not in h:
            h.append(on_frame)
    if on_load not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(on_load)
    if on_depsgraph not in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.append(on_depsgraph)


def unregister():
    if on_depsgraph in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.remove(on_depsgraph)
    for h in (bpy.app.handlers.frame_change_post, bpy.app.handlers.render_pre, bpy.app.handlers.load_post):
        for fn in (on_frame, on_load):
            if fn in h:
                h.remove(fn)
    wm = bpy.types.WindowManager
    for a in ("viztus_fx_static", "viztus_fx_reveal", "viztus_morph_b", "viztus_morph_mode", "viztus_morph_effect"):
        if hasattr(wm, a):
            delattr(wm, a)
    for a_ in ("viztus_fx", "viztus_light"):
        if hasattr(bpy.types.Object, a_):
            delattr(bpy.types.Object, a_)
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
