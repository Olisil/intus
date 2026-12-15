"""Send the animation to DaVinci Resolve: render the scene (splat effects and relighting included) to an image sequence and
put it on a new timeline in Resolve, with its alpha. Needs Resolve running, with Preferences > System > General >
External scripting using = Local."""
import os
import sys

import bpy
from bpy.props import BoolProperty, EnumProperty, StringProperty
from bpy.types import Operator, Panel, PropertyGroup


def _module_dirs():
    if sys.platform == "darwin":
        return ["/Library/Application Support/Blackmagic Design/DaVinci Resolve/Developer/Scripting/Modules"]
    if sys.platform.startswith("win"):
        return [os.path.join(os.environ.get("PROGRAMDATA", r"C:\ProgramData"), "Blackmagic Design", "DaVinci Resolve", "Support", "Developer", "Scripting", "Modules")]
    return ["/opt/resolve/Developer/Scripting/Modules"]


def _lib():
    if sys.platform == "darwin":
        return "/Applications/DaVinci Resolve/DaVinci Resolve.app/Contents/Libraries/Fusion/fusionscript.so"
    if sys.platform.startswith("win"):
        return r"C:\Program Files\Blackmagic Design\DaVinci Resolve\fusionscript.dll"
    return "/opt/resolve/libs/Fusion/fusionscript.so"


def connect():
    """The running Resolve, or (None, why)."""
    os.environ.setdefault("RESOLVE_SCRIPT_API", os.path.dirname(os.path.dirname(_module_dirs()[0])))
    os.environ.setdefault("RESOLVE_SCRIPT_LIB", _lib())
    for d in _module_dirs():
        if os.path.isdir(d) and d not in sys.path:
            sys.path.append(d)
    try:
        import DaVinciResolveScript as dvr
    except Exception as e:  # noqa: BLE001
        return None, "Could not find Resolve's scripting module (%s). Is DaVinci Resolve installed?" % e
    r = dvr.scriptapp("Resolve")
    if not r:
        return None, "Resolve did not answer. Start it, and set Preferences > System > General > External scripting using = Local."
    return r, ""


def import_sequence(pattern, name, fps, f0, f1, width=0, height=0):
    """Puts the image sequence (pattern like C:/x/shot_%04d.exr, frames f0..f1) on a new timeline of the open Resolve project.
    Resolve will not import into its unsaved 'Untitled Project', so then a project of its own is made. Returns (ok, message)."""
    r, why = connect()
    if not r:
        return False, why
    pm = r.GetProjectManager()
    clip = {"FilePath": pattern, "StartIndex": int(f0), "EndIndex": int(f1)}
    proj = pm.GetCurrentProject()
    made = False
    items = proj.GetMediaPool().ImportMedia([clip]) if proj else None
    if not items:
        proj = pm.CreateProject(name) or pm.GetCurrentProject()
        made = True
        if not proj:
            return False, "Resolve could not make a project."
        if fps:
            proj.SetSetting("timelineFrameRate", str(round(fps, 3)).rstrip("0").rstrip("."))
        if width and height:
            proj.SetSetting("timelineResolutionWidth", str(int(width)))
            proj.SetSetting("timelineResolutionHeight", str(int(height)))
        items = proj.GetMediaPool().ImportMedia([clip])
    if not items:
        return False, "Resolve did not take the frames (%s)." % pattern
    tl = proj.GetMediaPool().CreateTimelineFromClips(name, items)
    if not tl:
        return False, "Resolve took the frames but could not make a timeline."
    return True, "Timeline '%s' made in Resolve%s." % (name, " (new project)" if made else "")


class VZ_Resolve(PropertyGroup):
    folder: StringProperty(name="Folder", subtype="DIR_PATH", default="//viztus_resolve/", description="Where the frames are rendered")
    fmt: EnumProperty(name="Format", items=[("OPEN_EXR", "EXR (half, with alpha)", ""), ("PNG", "PNG 16-bit (with alpha)", "")], default="OPEN_EXR")
    alpha: BoolProperty(name="Transparent background", default=True, description="Render without a background so Resolve gets an alpha channel")
    send: BoolProperty(name="Send to Resolve when done", default=True)


_state = {}


def _done(scene, *a):
    if not _state.pop("pending", False):
        return
    for h, lst in ((_done, bpy.app.handlers.render_complete), (_cancel, bpy.app.handlers.render_cancel)):
        if h in lst:
            lst.remove(h)
    st = _state.get("job")
    if not st or not st["send"]:
        return
    ok, msg = import_sequence(st["pattern"], st["name"], st["fps"], st["f0"], st["f1"], st["w"], st["h"])
    print("Viztus Resolve:", msg)
    _state["msg"] = (ok, msg)


def _cancel(scene, *a):
    _state.pop("pending", None)
    for h, lst in ((_done, bpy.app.handlers.render_complete), (_cancel, bpy.app.handlers.render_cancel)):
        if h in lst:
            lst.remove(h)


class VZ_OT_resolve(Operator):
    bl_idname = "viztus.send_to_resolve"
    bl_label = "Render to DaVinci Resolve"
    bl_description = "Renders the animation with the scene camera, splat effects and relighting included, then puts it on a new timeline in Resolve"

    def execute(self, context):
        sc = context.scene
        s = sc.viztus_resolve
        if not sc.camera:
            self.report({"ERROR"}, "The scene has no camera.")
            return {"CANCELLED"}
        if s.send:
            r, why = connect()
            if not r:
                self.report({"ERROR"}, why)
                return {"CANCELLED"}
        folder = bpy.path.abspath(s.folder)
        os.makedirs(folder, exist_ok=True)
        base = os.path.splitext(os.path.basename(bpy.data.filepath))[0] or "viztus"
        rd = sc.render
        rd.image_settings.file_format = s.fmt
        rd.image_settings.color_mode = "RGBA" if s.alpha else "RGB"
        if s.fmt == "OPEN_EXR":
            rd.image_settings.color_depth = "16"
            rd.image_settings.exr_codec = "DWAA"
        else:
            rd.image_settings.color_depth = "16"
        rd.film_transparent = s.alpha
        rd.filepath = os.path.join(folder, base + "_")
        ext = ".exr" if s.fmt == "OPEN_EXR" else ".png"
        pattern = os.path.join(folder, base + "_%04d" + ext)
        _state["job"] = {"pattern": pattern, "f1": sc.frame_end, "name": base + " (Viztus)", "fps": sc.render.fps / sc.render.fps_base, "w": rd.resolution_x * rd.resolution_percentage // 100,
                         "h": rd.resolution_y * rd.resolution_percentage // 100, "f0": sc.frame_start, "send": s.send}
        _state["pending"] = True
        bpy.app.handlers.render_complete.append(_done)
        bpy.app.handlers.render_cancel.append(_cancel)
        bpy.ops.render.render("INVOKE_DEFAULT", animation=True)
        self.report({"INFO"}, "Rendering %d frames to %s" % (sc.frame_end - sc.frame_start + 1, folder))
        return {"FINISHED"}


class VZ_OT_resolve_import(Operator):
    bl_idname = "viztus.import_to_resolve"
    bl_label = "Put the last render in Resolve"
    bl_description = "Imports the frames already rendered in the folder"

    def execute(self, context):
        sc = context.scene
        s = sc.viztus_resolve
        folder = bpy.path.abspath(s.folder)
        ext = ".exr" if s.fmt == "OPEN_EXR" else ".png"
        base = os.path.splitext(os.path.basename(bpy.data.filepath))[0] or "viztus"
        pattern = os.path.join(folder, base + "_%04d" + ext)
        rd = sc.render
        ok, msg = import_sequence(pattern, "Viztus", sc.render.fps / sc.render.fps_base, sc.frame_start, sc.frame_end,
                                  rd.resolution_x * rd.resolution_percentage // 100, rd.resolution_y * rd.resolution_percentage // 100)
        self.report({"INFO" if ok else "ERROR"}, msg)
        return {"FINISHED" if ok else "CANCELLED"}


class VZ_PT_resolve(Panel):
    bl_label = "DaVinci Resolve"
    bl_idname = "VZ_PT_resolve"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Viztus"
    bl_parent_id = "VZ_PT_root"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        lay = self.layout
        sc = context.scene
        s = sc.viztus_resolve
        col = lay.column(align=True)
        col.prop(s, "folder")
        col.prop(s, "fmt", text="")
        col.prop(s, "alpha", toggle=True)
        col.prop(s, "send", toggle=True)
        lay.operator("viztus.send_to_resolve", icon="RENDER_ANIMATION")
        lay.operator("viztus.import_to_resolve", icon="IMPORT")
        lay.label(text="Uses the scene camera and frame range, effects and relight included.")
        m = _state.get("msg")
        if m:
            lay.label(text=m[1][:60], icon="CHECKMARK" if m[0] else "ERROR")


CLASSES = (VZ_Resolve, VZ_OT_resolve, VZ_OT_resolve_import, VZ_PT_resolve)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)
    bpy.types.Scene.viztus_resolve = bpy.props.PointerProperty(type=VZ_Resolve)


def unregister():
    del bpy.types.Scene.viztus_resolve
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
