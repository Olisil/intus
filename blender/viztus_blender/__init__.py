"""Viztus for Blender: sign in with a personal token, pick one of your tours, and bring it into the scene
(the splat, the collision model, the 360 spots), with switches for each layer and a note when the tour
has been updated online."""
import json
import os
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import bpy
import numpy as np
from bpy.props import BoolProperty, CollectionProperty, EnumProperty, FloatProperty, IntProperty, StringProperty
from bpy.types import AddonPreferences, Operator, Panel, PropertyGroup, UIList

from . import hdri, sog

DEFAULT_API = "https://cloud.viztus.com/app/api/addon"
STUDIO_URL = "https://probe.nassau.se/app/studio/blender"
UA = "ViztusBlender/0.1 (+https://www.viztus.com)"
bl_info = {
    "name": "Viztus",
    "author": "Nassau AB",
    "version": (0, 2, 0),
    "blender": (5, 3, 0),
    "location": "3D Viewport → Sidebar (N) → Viztus",
    "description": "Bring your Viztus tours into Blender",
    "category": "Import-Export",
}

PKG = __package__ or "viztus_blender"
KINDS = ("collision", "splat", "spots")


def L(en, sv):
    try:
        lang = bpy.context.preferences.view.language
    except Exception:
        lang = ""
    return sv if str(lang).startswith("sv") else en


# ---------------------------------------------------------------- settings
class VZ_Prefs(AddonPreferences):
    bl_idname = PKG

    token: StringProperty(name="Token", subtype="PASSWORD", description="Personal token from Viztus Studio → Blender")
    api: StringProperty(name="Server", default=DEFAULT_API)
    folder: StringProperty(name="Download folder", subtype="DIR_PATH", default="",
                           description="Where downloaded tours are kept. Empty = the add-on's own folder")

    def draw(self, context):
        c = self.layout.column()
        c.prop(self, "token")
        c.operator("wm.url_open", text=L("Make a token in Studio", "Skapa token i Studio"), icon="URL").url = STUDIO_URL
        c.prop(self, "folder")
        c.prop(self, "api")


def prefs():
    return bpy.context.preferences.addons[PKG].preferences


def cache_dir():
    p = prefs().folder
    if p:
        base = bpy.path.abspath(p)
    else:
        try:
            base = bpy.utils.extension_path_user(PKG, create=True)
        except Exception:
            base = os.path.join(tempfile.gettempdir(), "viztus_blender")
    os.makedirs(base, exist_ok=True)
    return base


# ---------------------------------------------------------------- network
class ApiError(Exception):
    pass


def http(url, token=None, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": UA, **({"Authorization": "Bearer " + token} if token else {})})
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode("utf-8", "replace")).get("error")
        except Exception:
            msg = None
        raise ApiError(msg or "HTTP %d" % e.code)
    except Exception as e:
        raise ApiError(L("No contact with Viztus: ", "Ingen kontakt med Viztus: ") + str(e))


def api_get(path, **q):
    p = prefs()
    if not p.token:
        raise ApiError(L("Paste your token first.", "Klistra in din token först."))
    qs = ("?" + urllib.parse.urlencode(q)) if q else ""
    with http(p.api.rstrip("/") + "/" + path + qs, p.token) as r:
        return json.loads(r.read().decode("utf-8"))


def download(url, dest, progress=None):
    tmp = dest + ".part"
    with http(url, timeout=60) as r, open(tmp, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        got = 0
        while True:
            b = r.read(1 << 20)
            if not b:
                break
            f.write(b)
            got += len(b)
            if progress:
                progress(got, total)
    os.replace(tmp, dest)



# ---------------------------------------------------------------- what is in the scene
def local_collections(tour_id):
    out = {}
    for c in bpy.data.collections:
        if c.get("viztus_id") == tour_id and c.get("viztus_kind"):
            out[c["viztus_kind"]] = c
    return out


def local_version(tour_id):
    root = local_collections(tour_id).get("root")
    return root.get("viztus_version") if root else None


def tour_state(item):
    """'none' not in this scene, 'ok' up to date, 'new' a newer version is online."""
    v = local_version(item.tour_id)
    if v is None:
        return "none"
    return "ok" if v == item.version else "new"


class VZ_Tour(PropertyGroup):
    tour_id: StringProperty()
    title: StringProperty()
    subtitle: StringProperty()
    version: StringProperty()
    updated: StringProperty()


class VZ_UL_tours(UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        st = tour_state(item)
        row = layout.row(align=True)
        row.label(text=item.title or item.tour_id, icon={"none": "IMPORT", "ok": "CHECKMARK", "new": "FILE_REFRESH"}[st])
        if st == "new":
            row.label(text=L("updated", "uppdaterad"))


# ---------------------------------------------------------------- reading images through Blender
def decode_webp(data, suffix=".webp"):
    fd, path = tempfile.mkstemp(suffix=suffix)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        img = bpy.data.images.load(path)
        try:
            img.colorspace_settings.name = "Non-Color"
            img.alpha_mode = "CHANNEL_PACKED"
            w, h = img.size
            px = np.empty(w * h * 4, np.float32)
            img.pixels.foreach_get(px)
        finally:
            bpy.data.images.remove(img)
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    px = np.rint(px.reshape(h, w, 4) * 255.0).astype(np.uint8)
    return px[::-1]                      # Blender has the bottom row first


# ---------------------------------------------------------------- import
def new_collection(name, parent, tour_id, kind, version=None, title=None):
    c = bpy.data.collections.new(name)
    parent.children.link(c)
    c["viztus_id"], c["viztus_kind"] = tour_id, kind
    if version:
        c["viztus_version"] = version
    if title:
        c["viztus_title"] = title
    return c


def remove_tour(tour_id):
    cols = local_collections(tour_id)
    for kind in KINDS + ("root",):
        c = cols.get(kind)
        if not c:
            continue
        for o in list(c.objects):
            data = o.data
            bpy.data.objects.remove(o, do_unlink=True)
            if data is not None and getattr(data, "users", 1) == 0:
                for coll in (bpy.data.meshes, bpy.data.pointclouds, bpy.data.cameras, bpy.data.lights):
                    try:
                        if data.name in coll and coll[data.name] == data:
                            coll.remove(data)
                    except Exception:
                        pass
        bpy.data.collections.remove(c)


def activate(context, coll):
    def find(lc):
        if lc.collection == coll:
            return lc
        for ch in lc.children:
            r = find(ch)
            if r:
                return r
    lc = find(context.view_layer.layer_collection)
    if lc:
        context.view_layer.active_layer_collection = lc


def import_tour(context, tour_id, info, folder):
    tj = json.load(open(os.path.join(folder, "tour.json"), encoding="utf-8"))
    title = info.get("title") or tj.get("title") or tour_id
    remove_tour(tour_id)
    root = new_collection("Viztus · %s" % title, context.scene.collection, tour_id, "root", info["version"], title)
    kids = {k: new_collection("%s · %s" % (title, label), root, tour_id, k)
            for k, label in (("collision", L("Collision", "Kollision")), ("splat", "Splat"), ("spots", L("360 spots", "360-punkter")))}
    notes = []

    # collision model (walls, floors, furniture) as ordinary meshes
    cpath = os.path.join(folder, "collision.glb")
    if os.path.exists(cpath):
        before = set(bpy.data.objects)
        activate(context, kids["collision"])
        bpy.ops.import_scene.gltf(filepath=cpath)
        for o in set(bpy.data.objects) - before:
            o.name = "%s · %s" % (title, L("collision", "kollision"))
            for c in list(o.users_collection):
                if c != kids["collision"]:
                    c.objects.unlink(o)
            if o.name not in kids["collision"].objects:
                kids["collision"].objects.link(o)
            o["viztus_id"] = tour_id
            o.display_type = "WIRE"          # wireframe by default, so you see the splat through the walls
    else:
        notes.append(L("no collision model", "ingen kollisionsmodell"))

    # the splat, turned the way Blender has its axes, then read in by Blender itself
    spath = os.path.join(folder, tj.get("splat") or "tour.sog")
    if spath.lower().endswith(".sog") and os.path.exists(spath):
        d = sog.to_blender(sog.read_sog(spath, decode_webp))
        ply = os.path.join(folder, "splat_blender.ply")
        sog.write_ply(ply, d)
        before = set(bpy.data.objects)
        activate(context, kids["splat"])
        bpy.ops.wm.ply_import(filepath=ply)
        for o in set(bpy.data.objects) - before:
            o.name = "%s · splat" % title
            o["viztus_id"] = tour_id
            for c in list(o.users_collection):
                if c != kids["splat"]:
                    c.objects.unlink(o)
            if o.name not in kids["splat"].objects:
                kids["splat"].objects.link(o)
        n = len(d["pos"])
    else:
        notes.append(L("no splat file", "ingen splatfil"))
        n = 0

    # 360 spots and the start point, as empties (tour space: x, y up, z -> Blender x, -z, y)
    def put(name, p, kind, size):
        e = bpy.data.objects.new(name, None)
        e.empty_display_type, e.empty_display_size = kind, size
        e.location = (p[0], -p[2], p[1])
        kids["spots"].objects.link(e)
        e["viztus_id"] = tour_id
        return e
    for i, s in enumerate(tj.get("spots") or []):
        if s.get("pos"):
            floor = s.get("floor")
            p = list(s["pos"])
            if floor is not None:
                p[1] = floor
            e = put("360 · %s" % (s.get("name") or s.get("label") or i + 1), p, "SPHERE", 0.2)
            if s.get("file"):
                e["viztus_file"] = s["file"]
                e["viztus_eye"] = float(s["pos"][1] - floor) if floor is not None else 1.6
                e["viztus_base"] = info.get("base", "")
    sp = tj.get("spawn") or {}
    if sp.get("position"):
        put(L("Start", "Start"), sp["position"], "ARROWS", 0.4)
    return n, notes


# ---------------------------------------------------------------- operators
def refresh_list(context):
    data = api_get("tours")
    wm = context.window_manager
    keep = wm.viztus_tours[wm.viztus_index].tour_id if 0 <= wm.viztus_index < len(wm.viztus_tours) else None
    wm.viztus_tours.clear()
    for t in data.get("tours", []):
        it = wm.viztus_tours.add()
        it.tour_id, it.title, it.subtitle = t["id"], t.get("title") or t["id"], t.get("subtitle") or ""
        it.version = t.get("version") or ""
        it.updated = time.strftime("%Y-%m-%d %H:%M", time.localtime((t.get("updated") or 0) / 1000)) if t.get("updated") else ""
    wm.viztus_user = data.get("user") or ""
    wm.viztus_loaded = True
    for i, it in enumerate(wm.viztus_tours):
        if it.tour_id == keep:
            wm.viztus_index = i


class VZ_OT_refresh(Operator):
    bl_idname = "viztus.refresh"
    bl_label = "Refresh"
    bl_description = "Fetch your tours from Viztus and see which ones have been updated"

    def execute(self, context):
        try:
            refresh_list(context)
        except ApiError as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        return {"FINISHED"}


class VZ_OT_logout(Operator):
    bl_idname = "viztus.logout"
    bl_label = "Sign out"
    bl_description = "Forget the token in this Blender"

    def execute(self, context):
        prefs().token = ""
        context.window_manager.viztus_tours.clear()
        context.window_manager.viztus_loaded = False
        return {"FINISHED"}


class VZ_OT_get(Operator):
    bl_idname = "viztus.get_tour"
    bl_label = "Download"
    bl_description = "Download the selected tour and bring it into the scene (replaces an earlier copy of the same tour)"

    tour_id: StringProperty()
    _timer = None
    _thread = None
    _state = None

    def invoke(self, context, event):
        wm = context.window_manager
        if not self.tour_id and 0 <= wm.viztus_index < len(wm.viztus_tours):
            self.tour_id = wm.viztus_tours[wm.viztus_index].tour_id
        if not self.tour_id:
            return {"CANCELLED"}
        self._state = {"msg": L("Starting", "Startar"), "done": False, "error": None, "info": None, "folder": None, "pct": 0.0}
        self._thread = threading.Thread(target=self._work, args=(prefs().token, prefs().api, cache_dir(), self.tour_id, self._state), daemon=True)
        self._thread.start()
        self._timer = wm.event_timer_add(0.15, window=context.window)
        wm.modal_handler_add(self)
        wm.progress_begin(0, 100)
        context.workspace.status_text_set(L("Viztus: downloading…", "Viztus: laddar ner…"))
        return {"RUNNING_MODAL"}

    @staticmethod
    def _work(token, api, base, tour_id, st):
        try:
            def get(path, **q):
                with http(api.rstrip("/") + "/" + path + "?" + urllib.parse.urlencode(q), token) as r:
                    return json.loads(r.read().decode())
            info = get("tour", id=tour_id)
            folder = os.path.join(base, tour_id)
            os.makedirs(folder, exist_ok=True)
            st["msg"] = "tour.json"
            download(info["base"] + "tour.json", os.path.join(folder, "tour.json"))
            tj = json.load(open(os.path.join(folder, "tour.json"), encoding="utf-8"))
            files = [f for f in (tj.get("collision"), tj.get("splat")) if f]
            for i, f in enumerate(files):
                st["msg"] = f
                download(info["base"] + f, os.path.join(folder, f), lambda g, t, i=i: st.update(pct=(i + (g / t if t else 0)) / max(1, len(files))))
            st["info"], st["folder"] = info, folder
        except Exception as e:  # noqa: BLE001 - shown to the person
            st["error"] = str(e)
        st["done"] = True

    def modal(self, context, event):
        if event.type != "TIMER":
            return {"PASS_THROUGH"}
        st = self._state
        context.window_manager.progress_update(int(st["pct"] * 80))
        context.workspace.status_text_set("Viztus: %s" % st["msg"])
        if not st["done"]:
            return {"RUNNING_MODAL"}
        self._finish(context)
        if st["error"]:
            self.report({"ERROR"}, st["error"])
            return {"CANCELLED"}
        try:
            n, notes = import_tour(context, self.tour_id, st["info"], st["folder"])
        except Exception as e:  # noqa: BLE001
            self.report({"ERROR"}, L("Import failed: ", "Importen misslyckades: ") + str(e))
            return {"CANCELLED"}
        self.report({"INFO"}, L("Imported %s (%d splats)", "Importerade %s (%d splats)") % (st["info"]["title"], n) + (" · " + ", ".join(notes) if notes else ""))
        return {"FINISHED"}

    def _finish(self, context):
        wm = context.window_manager
        wm.event_timer_remove(self._timer)
        wm.progress_end()
        context.workspace.status_text_set(None)

    def cancel(self, context):
        self._finish(context)


class VZ_OT_wire(Operator):
    bl_idname = "viztus.collision_wire"
    bl_label = "Wireframe"
    bl_description = "Show the collision model as wireframe or as solid surfaces"

    tour_id: StringProperty()

    def execute(self, context):
        c = local_collections(self.tour_id).get("collision")
        objs = [o for o in (c.objects if c else []) if o.type == "MESH"]
        solid = bool(objs) and all(o.display_type == "WIRE" for o in objs)
        for o in objs:
            o.display_type = "SOLID" if solid else "WIRE"
        return {"FINISHED"}


class VZ_OT_remove(Operator):
    bl_idname = "viztus.remove_tour"
    bl_label = "Remove from scene"
    bl_description = "Remove this tour's objects from the scene (the downloaded files stay on disk)"

    tour_id: StringProperty()

    def execute(self, context):
        remove_tour(self.tour_id)
        return {"FINISHED"}


# ---------------------------------------------------------------- HDRI from a 360 spot
def srgb_to_linear(c):
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


SRGB_LUT = srgb_to_linear(np.arange(256, dtype=np.float32) / 255.0).astype(np.float32)


def make_hdri_pixels(rgba, width, boost, exposure):
    """rgba: uint8 (h, w, 4), the spot picture, top row first. Returns float32 (h, w, 3) linear light, top row
    first, already turned so Blender's own equirectangular lookup lands on the right direction."""
    a = rgba[..., 3].astype(np.float32) / 255.0
    lin = SRGB_LUT[rgba[..., :3]]
    # the person holding the camera is transparent: fill each such pixel with the average of its row
    hole = a < 0.5
    if hole.any():
        ok = (~hole)[..., None]
        cnt = ok.sum(axis=1)
        mean_row = (lin * ok).sum(axis=1) / np.maximum(cnt, 1)
        all_mean = (lin * ok).sum(axis=(0, 1)) / max(1, ok.sum())
        mean_row = np.where(cnt > 0, mean_row, all_mean)
        lin = np.where(hole[..., None], mean_row[:, None, :], lin)
    # smaller: average in blocks (in linear light)
    h, w = lin.shape[:2]
    f = max(1, -(-w // int(width)))                # whole blocks, so the result is at most `width` wide
    if f > 1:
        lin = lin[: h // f * f, : w // f * f].reshape(h // f, f, w // f, f, 3).mean(axis=(1, 3))
    # the picture is clipped at white; lift the bright end so windows and lamps get values above 1
    lum = lin @ np.array([0.2126, 0.7152, 0.0722], np.float32)
    b = float(np.clip(boost, 0.0, 0.99))
    gain = 1.0 / np.maximum(1.0 - b * np.minimum(lum, 1.0), 1e-3)
    lin = lin * gain[..., None] * (2.0 ** exposure)
    # picture column 0 is straight ahead (+Y in Blender, turning toward +X); Blender's lookup (Cycles: u = 0.5 - atan2(y, x) / 2pi)
    # has +Y at 0.25 and +X at 0.5, turning the same way
    lin = np.roll(lin, int(round(lin.shape[1] * 0.25)), axis=1)
    return np.ascontiguousarray(lin.astype(np.float32))


def brightest_direction(lin):
    """Unit direction (Blender space) of the brightest patch above the horizon, or None.
    lin: the (h, w, 3) array from make_hdri_pixels (already in Blender's lookup layout)."""
    h, w = lin.shape[:2]
    lum = lin @ np.array([0.2126, 0.7152, 0.0722], np.float32)
    el = (0.5 - (np.arange(h) + 0.5) / h) * np.pi
    phi = (0.5 - (np.arange(w) + 0.5) / w) * 2 * np.pi          # Cycles: u = 0.5 - atan2(y, x) / 2pi
    EL, PHI = np.meshgrid(el, phi, indexing="ij")
    dx, dy, dz = np.cos(EL) * np.cos(PHI), np.cos(EL) * np.sin(PHI), np.sin(EL)
    up = EL > np.radians(3.0)
    if not up.any():
        return None
    mask = up & (lum >= 0.5 * lum[up].max())
    wgt = lum * np.cos(EL) * mask
    v = np.array([(dx * wgt).sum(), (dy * wgt).sum(), (dz * wgt).sum()])
    n = np.linalg.norm(v)
    return None if n < 1e-6 else v / n


def find_spot(context, tour_id=None):
    o = context.active_object
    if o and o.get("viztus_file"):
        return o
    for ob in context.scene.objects:
        if ob.get("viztus_file") and (not tour_id or ob.get("viztus_id") == tour_id):
            return ob
    return None


def build_world(img, name):
    w = bpy.data.worlds.get(name) or bpy.data.worlds.new(name)
    w.use_nodes = True
    nt = w.node_tree
    nt.nodes.clear()
    tex = nt.nodes.new("ShaderNodeTexEnvironment")
    tex.image = img
    tex.location = (-300, 0)
    bg = nt.nodes.new("ShaderNodeBackground")
    out = nt.nodes.new("ShaderNodeOutputWorld")
    out.location = (200, 0)
    nt.links.new(tex.outputs["Color"], bg.inputs["Color"])
    nt.links.new(bg.outputs["Background"], out.inputs["Surface"])
    return w


class VZ_OT_hdri(Operator):
    bl_idname = "viztus.make_hdri"
    bl_label = "Make HDRI"
    bl_description = ("Turn the 360 picture of the selected spot into an environment (HDRI) for the World, so the scene "
                      "is lit the way the room was lit. The bright end is lifted: an estimate, not a measurement")

    def execute(self, context):
        from mathutils import Vector
        wm = context.window_manager
        spot = find_spot(context)
        if not spot:
            self.report({"ERROR"}, L("No 360 spot in the scene. Import a tour first.", "Ingen 360-punkt i scenen. Importera en visning först."))
            return {"CANCELLED"}
        tid, fname, base = spot.get("viztus_id"), spot["viztus_file"], spot.get("viztus_base", "")
        local = os.path.join(cache_dir(), tid, fname.replace("/", os.sep))
        try:
            if not os.path.exists(local):
                if not base:
                    raise ApiError(L("Download the tour again first.", "Hämta visningen igen först."))
                os.makedirs(os.path.dirname(local), exist_ok=True)
                download(base + fname, local)
            with open(local, "rb") as f:
                rgba = decode_webp(f.read(), os.path.splitext(fname)[1] or ".webp")
            lin = make_hdri_pixels(rgba, int(wm.viztus_hdri_res), wm.viztus_hdri_boost, wm.viztus_hdri_exposure)
        except Exception as e:  # noqa: BLE001 - shown to the person
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        h, w = lin.shape[:2]
        name = "Viztus HDRI · %s" % spot.name.replace("360 · ", "")
        old = bpy.data.images.get(name)
        if old:
            bpy.data.images.remove(old)
        img = bpy.data.images.new(name, w, h, alpha=False, float_buffer=True)
        try:
            img.colorspace_settings.name = "Linear Rec.709"
        except TypeError:
            img.colorspace_settings.name = "Linear"
        out = np.empty((h, w, 4), np.float32)
        out[..., :3] = lin[::-1]                        # Blender has the bottom row first
        out[..., 3] = 1.0
        img.pixels.foreach_set(out.ravel())
        img.pack()
        context.scene.world = build_world(img, "Viztus HDRI")
        msg = L("HDRI set as World: ", "HDRI satt som World: ") + "%d×%d" % (w, h)
        if wm.viztus_hdri_sun:
            d = brightest_direction(lin)
            if d is not None:
                sun = bpy.data.objects.get("Viztus sun")
                if not sun:
                    sun = bpy.data.objects.new("Viztus sun", bpy.data.lights.new("Viztus sun", "SUN"))
                    context.scene.collection.objects.link(sun)
                sun.data.energy = wm.viztus_hdri_sun_strength
                sun.data.angle = np.radians(1.0)
                sun.location = spot.location
                # the lamp's own -Z is the way its light travels: from the bright patch toward the spot
                sun.rotation_euler = Vector((-d[0], -d[1], -d[2])).to_track_quat("-Z", "Y").to_euler()
                msg += " · " + L("sun added", "sol tillagd")
            else:
                msg += " · " + L("no bright patch for a sun", "ingen ljus fläck för en sol")
        self.report({"INFO"}, msg)
        return {"FINISHED"}


class VZ_OT_outdoor(Operator):
    bl_idname = "viztus.make_outdoor_hdri"
    bl_label = "Make outdoor HDRI"
    bl_description = ("Read the light from outside the house: the windows are found from the splat, cut out of the 360 "
                      "pictures of the selected spots (select several), and the rest of the sky is filled in. "
                      "An estimate: the level and the sun are yours to adjust")

    def execute(self, context):
        wm = context.window_manager
        spots = [o for o in context.selected_objects if o.get("viztus_file")] or ([find_spot(context)] if find_spot(context) else [])
        if not spots:
            self.report({"ERROR"}, L("Select one or more 360 spots first.", "Markera en eller flera 360-punkter först."))
            return {"CANCELLED"}
        p = {"res": int(wm.viztus_hdri_res), "boost": wm.viztus_hdri_boost, "exposure": wm.viztus_hdri_exposure,
             "sun": wm.viztus_hdri_sun, "sun_strength": wm.viztus_hdri_sun_strength}
        helpers = {"cache_dir": cache_dir, "download": download, "decode": decode_webp, "lut": SRGB_LUT,
                   "world": lambda ctx, img: setattr(ctx.scene, "world", build_world(img, "Viztus outdoor HDRI"))}
        try:
            context.window.cursor_set("WAIT")
            msg = hdri.run(context, spots, p, helpers)[0]
        except Exception as e:  # noqa: BLE001 - shown to the person
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        finally:
            context.window.cursor_set("DEFAULT")
        self.report({"INFO"}, L("Outdoor HDRI set as World: ", "Utomhus-HDRI satt som World: ") + msg)
        return {"FINISHED"}


# ---------------------------------------------------------------- panel
class VZ_PT_main(Panel):
    bl_label = "Viztus"
    bl_idname = "VZ_PT_main"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Viztus"

    def draw(self, context):
        lay = self.layout
        p = prefs()
        wm = context.window_manager
        if not p.token:
            box = lay.box()
            box.label(text=L("Sign in", "Logga in"), icon="USER")
            box.prop(p, "token", text="")
            box.label(text=L("Make a token in Studio → Blender,", "Skapa en token i Studio → Blender,"))
            box.label(text=L("paste it here.", "klistra in den här."))
            box.operator("wm.url_open", text=L("Open Studio", "Öppna Studio"), icon="URL").url = STUDIO_URL
            return
        row = lay.row(align=True)
        row.label(text=wm.viztus_user or L("Signed in", "Inloggad"), icon="USER")
        row.operator("viztus.refresh", text="", icon="FILE_REFRESH")
        row.operator("viztus.logout", text="", icon="X")
        if not wm.viztus_loaded:
            lay.operator("viztus.refresh", text=L("Fetch my tours", "Hämta mina visningar"), icon="IMPORT")
            return
        if not len(wm.viztus_tours):
            lay.label(text=L("No published tours.", "Inga publicerade visningar."))
            return
        lay.template_list("VZ_UL_tours", "", wm, "viztus_tours", wm, "viztus_index", rows=5)
        if not (0 <= wm.viztus_index < len(wm.viztus_tours)):
            return
        it = wm.viztus_tours[wm.viztus_index]
        col = lay.column(align=True)
        if it.subtitle:
            col.label(text=it.subtitle)
        st = tour_state(it)
        if st == "none":
            op = lay.operator("viztus.get_tour", text=L("Download and import", "Hämta och importera"), icon="IMPORT")
        elif st == "new":
            col.label(text=L("Updated online since you downloaded it", "Uppdaterad online sedan du hämtade den"), icon="ERROR")
            op = lay.operator("viztus.get_tour", text=L("Download again", "Ladda ner igen"), icon="FILE_REFRESH")
        else:
            col.label(text=L("Up to date", "Aktuell"), icon="CHECKMARK")
            op = lay.operator("viztus.get_tour", text=L("Download again", "Ladda ner igen"), icon="FILE_REFRESH")
        op.tour_id = it.tour_id

        cols = local_collections(it.tour_id)
        if cols:
            box = lay.box()
            box.label(text=L("Layers", "Lager"))
            for kind, label, icon in (("collision", L("Collision", "Kollision"), "MOD_PHYSICS"),
                                      ("splat", "Splat", "OUTLINER_OB_POINTCLOUD"),
                                      ("spots", L("360 spots", "360-punkter"), "EMPTY_AXIS")):
                c = cols.get(kind)
                if c:
                    r = box.row(align=True)
                    r.prop(c, "hide_viewport", text=label, icon=icon, invert_checkbox=True, toggle=True)
                    r.prop(c, "hide_render", text="", icon="RESTRICT_RENDER_OFF" if not c.hide_render else "RESTRICT_RENDER_ON", emboss=False, invert_checkbox=False)
            cc = cols.get("collision")
            if cc and any(o.type == "MESH" for o in cc.objects):
                wire = all(o.display_type == "WIRE" for o in cc.objects if o.type == "MESH")
                box.operator("viztus.collision_wire", text=L("Collision as wireframe", "Kollision som trådmodell"), icon="MOD_WIREFRAME", depress=wire).tour_id = it.tour_id
            box.operator("viztus.remove_tour", text=L("Remove from scene", "Ta bort från scenen"), icon="TRASH").tour_id = it.tour_id
            if cols.get("spots"):
                hb = lay.box()
                hb.label(text=L("Light (HDRI)", "Ljus (HDRI)"), icon="WORLD")
                spot = find_spot(context, it.tour_id)
                hb.label(text=(spot.name if spot else L("no spot", "ingen punkt")), icon="EMPTY_AXIS")
                hb.prop(wm, "viztus_hdri_res", text=L("Size", "Storlek"))
                hb.prop(wm, "viztus_hdri_boost", text=L("Highlights", "Högdagrar"), slider=True)
                hb.prop(wm, "viztus_hdri_exposure", text=L("Exposure", "Exponering"))
                r = hb.row(align=True)
                r.prop(wm, "viztus_hdri_sun", text=L("Add sun", "Lägg till sol"), toggle=True)
                if wm.viztus_hdri_sun:
                    r.prop(wm, "viztus_hdri_sun_strength", text=L("Strength", "Styrka"))
                hb.operator("viztus.make_outdoor_hdri", text=L("Outdoor light from windows", "Utomhusljus från fönster"), icon="LIGHT_SUN")
                hb.operator("viztus.make_hdri", text=L("Room panorama as HDRI", "Rummets panorama som HDRI"), icon="WORLD_DATA")
                hb.label(text=L("Select several spots by windows. An estimate.", "Markera flera punkter vid fönster. En uppskattning."))


CLASSES = (VZ_Prefs, VZ_Tour, VZ_UL_tours, VZ_OT_refresh, VZ_OT_logout, VZ_OT_get, VZ_OT_wire, VZ_OT_remove, VZ_OT_hdri, VZ_OT_outdoor, VZ_PT_main)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)
    wm = bpy.types.WindowManager
    wm.viztus_tours = CollectionProperty(type=VZ_Tour)
    wm.viztus_index = IntProperty(default=0)
    wm.viztus_user = StringProperty()
    wm.viztus_loaded = BoolProperty(default=False)
    wm.viztus_hdri_res = EnumProperty(items=[("2048", "2048", ""), ("4096", "4096", ""), ("8192", "8192", "")], default="4096")
    wm.viztus_hdri_boost = FloatProperty(default=0.9, min=0.0, max=0.99)
    wm.viztus_hdri_exposure = FloatProperty(default=0.0, min=-4.0, max=4.0)
    wm.viztus_hdri_sun = BoolProperty(default=False)
    wm.viztus_hdri_sun_strength = FloatProperty(default=3.0, min=0.0, max=100.0)


def unregister():
    wm = bpy.types.WindowManager
    for a in ("viztus_tours", "viztus_index", "viztus_user", "viztus_loaded", "viztus_hdri_res", "viztus_hdri_boost",
              "viztus_hdri_exposure", "viztus_hdri_sun", "viztus_hdri_sun_strength"):
        if hasattr(wm, a):
            delattr(wm, a)
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
