"""Splat effects in Blender: the glue between fx.py (numpy) and a splat object.

An effect keeps the splat's original in a hidden copy ("VZFX rest · <name>") and rewrites the live splat from it,
at every change and every frame. So it can be keyframed, scrubbed, rendered, removed (restores the original) or
baked (keeps what you see). A morph makes a new object that holds both splats and blends them.
The effects are made by this add-on while it is enabled: bake them, or render with the add-on on."""
import math

import bpy
import numpy as np
from bpy.app.handlers import persistent
from bpy.props import BoolProperty, EnumProperty, FloatProperty, FloatVectorProperty, IntProperty, PointerProperty
from bpy.types import Operator, Panel, PropertyGroup

from . import fx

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


def read(pc):
    n = len(pc.points)

    def get(name, k, fld):
        a = np.empty(n * k, np.float32)
        pc.attributes[name].data.foreach_get(fld, a)
        return a.reshape(n, k)
    R = get("radiance:base", 4, "vector")
    return (get("position", 3, "vector"), np.ascontiguousarray(R[:, :3]), np.ascontiguousarray(R[:, 3]),
            get("scale", 3, "vector"), get("rotation", 4, "value"))


def write(pc, arrs):
    P, C, A, S, Q = arrs
    if len(pc.points) != len(P):
        pc.resize(len(P))
    pc.attributes["position"].data.foreach_set("vector", np.ascontiguousarray(P, np.float32).ravel())
    pc.attributes["radiance:base"].data.foreach_set("vector", np.concatenate([C, A[:, None]], 1).astype(np.float32).ravel())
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
         "progress": f.progress, "reverse": f.reverse}
    if f.origin:
        loc = o.matrix_world.inverted() @ f.origin.matrix_world.translation if f.kind != "MORPH" else f.origin.matrix_world.translation
        p["origin"] = np.array(loc, np.float32)
    return p


def evaluate(o):
    global _busy
    f = o.viztus_fx
    if not f.enabled or _busy:
        return
    _busy = True
    try:
        p = params(o, f)
        if f.kind == "MORPH":
            a, b = f.src_a, f.src_b
            if not (is_splat(a) and is_splat(b)):
                return
            ra = world_arrays(a, rest_of(a) if a.viztus_fx.enabled and rest_of(a) else read(a.data))
            rb = world_arrays(b, rest_of(b) if b.viztus_fx.enabled and rest_of(b) else read(b.data))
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
        if f.kind == "STATIC":
            out = fx.apply_effect("STATIC", f.static, rest, p)
        else:
            out = fx.apply_effect("REVEAL", f.reveal, rest, p)
        write(o.data, out)
    finally:
        _busy = False


@persistent
def on_frame(*_):
    for o in bpy.data.objects:
        if o.type == "POINTCLOUD" and o.viztus_fx.enabled:
            try:
                evaluate(o)
            except Exception as e:  # noqa: BLE001
                print("Viztus FX:", e)


@persistent
def on_load(*_):
    _cache.clear()
    on_frame()


# ---------------------------------------------------------------- operators
def defaults_for(P, f):
    lo, hi = np.percentile(P, 0.5, axis=0), np.percentile(P, 99.5, axis=0)
    ext = float(np.max(hi - lo))
    f.size = max(ext / 6.0, 0.05)
    f.cells = max(ext / 40.0, 0.05)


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
        if not f.enabled:
            rest = o.data.copy()
            rest.name = REST + o.name
            rest.use_fake_user = True
            f.rest = rest.name
            defaults_for(read(rest)[0], f)
        wm = context.window_manager
        f.kind = self.kind
        if self.kind == "STATIC":
            f.static = self.effect or wm.viztus_fx_static
            f.progress = 1.0
        else:
            f.reveal = self.effect or wm.viztus_fx_reveal
            f.progress = 0.5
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
            for s in (f.src_a, f.src_b):
                if s:
                    s.hide_viewport = False
                    s.hide_render = False
            bpy.data.objects.remove(o)
            return {"FINISHED"}
        rest = bpy.data.pointclouds.get(f.rest)
        if not self.bake and rest:
            write(o.data, read(rest))
        f.enabled = False
        for coll, fc in list(_fcurves(o)):
            if fc.data_path.startswith("viztus_fx."):
                coll.remove(fc)
        _cache.pop(f.rest, None)
        if rest:
            bpy.data.pointclouds.remove(rest)
        f.rest = ""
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


# ---------------------------------------------------------------- the panel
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
            col.prop(f, "amount")
            col.prop(f, "size")
            col.prop(f, "speed")
            if f.static == "VOXELS":
                col.prop(f, "cells")
            if f.static == "NEON":
                col.prop(f, "glow")
            if f.static in ("RIPPLE", "TWIST", "GLITCH", "NEON", "HOLOGRAM"):
                col.prop(f, "axis")
            if f.static in ("RIPPLE", "PULSE"):
                col.prop(f, "origin")
            col.prop(f, "seed")
        else:
            col.prop(f, "reveal", text="")
            r = col.row(align=True)
            r.prop(f, "progress", slider=True)
            r.prop(f, "reverse", toggle=True, text=L("Vanish", "Försvinn"))
            col.operator("viztus.fx_animate", text=L("Animate 0 → 1", "Animera 0 → 1"), icon="KEYFRAME")
            col.separator()
            col.prop(f, "edge")
            col.prop(f, "amount")
            col.prop(f, "size")
            col.prop(f, "glow")
            col.prop(f, "glow_color", text="")
            col.prop(f, "axis")
            col.prop(f, "origin")
            if f.reveal == "BLOCKS":
                col.prop(f, "cells")
            col.prop(f, "speed")
            col.prop(f, "seed")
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


CLASSES = (VZ_FX, VZ_OT_fx_add, VZ_OT_fx_remove, VZ_OT_fx_animate, VZ_OT_morph, VZ_PT_fx)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)
    bpy.types.Object.viztus_fx = PointerProperty(type=VZ_FX)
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


def unregister():
    for h in (bpy.app.handlers.frame_change_post, bpy.app.handlers.render_pre, bpy.app.handlers.load_post):
        for fn in (on_frame, on_load):
            if fn in h:
                h.remove(fn)
    wm = bpy.types.WindowManager
    for a in ("viztus_fx_static", "viztus_fx_reveal", "viztus_morph_b", "viztus_morph_mode", "viztus_morph_effect"):
        if hasattr(wm, a):
            delattr(wm, a)
    if hasattr(bpy.types.Object, "viztus_fx"):
        del bpy.types.Object.viztus_fx
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
