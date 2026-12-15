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
from bpy.props import BoolProperty, CollectionProperty, IntProperty, StringProperty
from bpy.types import AddonPreferences, Operator, Panel, PropertyGroup, UIList

from . import resolve, sog, splatfx

DEFAULT_API = "https://cloud.viztus.com/app/api/addon"
STUDIO_URL = "https://probe.nassau.se/app/studio/blender"
UA = "ViztusBlender/0.4 (+https://www.viztus.com)"
bl_info = {
    "name": "Viztus",
    "author": "Nassau AB",
    "version": (0, 5, 0),
    "blender": (5, 3, 0),
    "location": "3D Viewport → Sidebar (N) → Viztus",
    "description": "Bring your Viztus tours into Blender",
    "category": "Import-Export",
}

PKG = __package__ or "viztus_blender"
LATEST_URL = "https://viztus.com/blender/latest.json"


def current_version():
    """The installed version, read from the manifest (the one place it is set)."""
    try:
        import tomllib
        with open(os.path.join(os.path.dirname(__file__), "blender_manifest.toml"), "rb") as f:
            return tuple(int(x) for x in tomllib.load(f)["version"].split("."))
    except Exception:
        return tuple(bl_info["version"])


def vstr(v):
    return ".".join(str(x) for x in v)


def parse_version(s):
    try:
        return tuple(int(x) for x in str(s).split("."))
    except Exception:
        return None


# state of the update check: idle / checking / ok / new / error / installed
UPD = {"state": "idle", "version": "", "url": "", "msg": ""}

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
def decode_webp(data):
    fd, path = tempfile.mkstemp(suffix=".webp")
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


# ---------------------------------------------------------------- updates of the add-on itself
def _redraw():
    try:
        for w in bpy.context.window_manager.windows:
            for a in w.screen.areas:
                a.tag_redraw()
    except Exception:
        pass
    return None


def _check_worker():
    try:
        with http(LATEST_URL + "?t=%d" % int(time.time()), timeout=15) as r:
            d = json.loads(r.read().decode("utf-8"))
        newest = parse_version(d.get("version"))
        if not newest or not d.get("url", "").startswith("https://viztus.com/"):
            raise ApiError("bad answer")
        UPD.update(state="new" if newest > current_version() else "ok", version=d["version"], url=d["url"], msg="")
    except Exception as e:
        UPD.update(state="error", msg=str(e))
    bpy.app.timers.register(_redraw, first_interval=0.1)


def check_update(force=False):
    if UPD["state"] == "checking" or (UPD["state"] in ("new", "installed") and not force):
        return
    UPD["state"] = "checking"
    threading.Thread(target=_check_worker, daemon=True).start()


def _auto_check():
    check_update()
    return 1800.0            # and again every half hour, so a version released while Blender is open shows up


def repo_module():
    """The extension repository this add-on lives in (for example 'user_default'), or None for a legacy install."""
    parts = PKG.split(".")
    return parts[1] if len(parts) >= 3 and parts[0] == "bl_ext" else None


def _install_step():
    """Runs on a timer, after the button's operator has finished, because the install replaces this very code."""
    try:
        path = UPD["file"]
        r = bpy.ops.extensions.package_install_files(filepath=path, repo=repo_module(), enable_on_install=True, overwrite=True)
        UPD["state"] = "installed" if "FINISHED" in r else "error"
        UPD["msg"] = "" if "FINISHED" in r else "Blender refused the install"
    except Exception as e:
        UPD.update(state="error", msg=str(e))
    return None


class VZ_OT_update(Operator):
    bl_idname = "viztus.update_addon"
    bl_label = "Update Viztus"
    bl_description = "Download the newest version of the Viztus add-on and install it, without leaving Blender"

    def execute(self, context):
        if not repo_module():
            bpy.ops.wm.url_open(url=UPD["url"])
            return {"FINISHED"}
        dest = os.path.join(tempfile.gettempdir(), os.path.basename(UPD["url"]))
        try:
            download(UPD["url"], dest)
        except Exception as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        UPD["file"] = dest
        UPD["state"] = "installing"
        bpy.app.timers.register(_install_step, first_interval=0.2)
        return {"FINISHED"}


class VZ_OT_check_update(Operator):
    bl_idname = "viztus.check_update"
    bl_label = "Check for updates"

    def execute(self, context):
        check_update(force=True)
        return {"FINISHED"}


# ---------------------------------------------------------------- panel
class VZ_PT_root(Panel):
    bl_label = "Viztus"
    bl_idname = "VZ_PT_root"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Viztus"

    def draw_header(self, context):
        self.layout.label(text="v" + vstr(current_version()))

    def draw_header_preset(self, context):
        self.layout.operator("viztus.check_update", text="", icon="FILE_REFRESH", emboss=False)

    def draw(self, context):
        lay = self.layout
        st = UPD["state"]
        if st == "new":
            box = lay.box()
            box.label(text=L("A new version is out: ", "Ny version finns: ") + UPD["version"], icon="ERROR")
            box.operator("viztus.update_addon", text=L("Update to ", "Uppdatera till ") + UPD["version"], icon="IMPORT")
        elif st == "installing":
            lay.label(text=L("Installing…", "Installerar…"), icon="TIME")
        elif st == "installed":
            box = lay.box()
            box.label(text=L("Updated to ", "Uppdaterad till ") + UPD["version"], icon="CHECKMARK")
            box.label(text=L("If the panel looks the same, restart Blender.", "Ser panelen likadan ut, starta om Blender."))
        elif st == "error" and UPD["msg"]:
            lay.label(text=L("Update check failed", "Uppdateringskollen misslyckades"), icon="CANCEL")
            lay.operator("viztus.check_update", text=L("Try again", "Försök igen"), icon="FILE_REFRESH")


class VZ_PT_main(Panel):
    bl_label = "Import from Viztus"
    bl_idname = "VZ_PT_main"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Viztus"
    bl_parent_id = "VZ_PT_root"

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


CLASSES = (VZ_Prefs, VZ_Tour, VZ_UL_tours, VZ_OT_refresh, VZ_OT_logout, VZ_OT_get, VZ_OT_wire, VZ_OT_remove, VZ_OT_update, VZ_OT_check_update, VZ_PT_root, VZ_PT_main)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)
    wm = bpy.types.WindowManager
    wm.viztus_tours = CollectionProperty(type=VZ_Tour)
    wm.viztus_index = IntProperty(default=0)
    wm.viztus_user = StringProperty()
    wm.viztus_loaded = BoolProperty(default=False)
    splatfx.register()
    resolve.register()
    bpy.app.timers.register(_auto_check, first_interval=2.0)


def unregister():
    if bpy.app.timers.is_registered(_auto_check):
        bpy.app.timers.unregister(_auto_check)
    resolve.unregister()
    splatfx.unregister()
    wm = bpy.types.WindowManager
    for a in ("viztus_tours", "viztus_index", "viztus_user", "viztus_loaded"):
        if hasattr(wm, a):
            delattr(wm, a)
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
