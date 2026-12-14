"""The light from outside the house, estimated from the tour.

Seen from a 360 spot, the windows are the directions in which the splat has points outside the house (the garden,
the neighbours, the trees). Those directions are cut out of the panoramas, joined from several spots, and the rest of
the sphere is filled in smoothly from them. Pure numpy; Blender-space directions (x right, y forward, z up).
All pictures here are equirectangular arrays (h, w, ...), top row first, in the *picture's own* layout: column 0 is
straight ahead (+Y), turning toward +X, as in the viewer. Blender's own layout is made last (to_blender_layout)."""
import numpy as np

LUM = np.array([0.2126, 0.7152, 0.0722], np.float32)


def window_cells(points, eye, shape, min_count=2, grow=1, near=1.5, far=60.0):
    """Which cells of an (h, w) picture look out of a window: those with points of the outside world in them.
    points: (n, 3) points outside the house, Blender space. eye: where the camera stood. Counted on a coarse grid."""
    h, w = shape
    ch, cw = max(8, h // 8), max(16, w // 8)
    d = points - np.asarray(eye, np.float32)
    r = np.linalg.norm(d, axis=1)
    ok = (r > near) & (r < far)
    d, r = d[ok] / r[ok, None], r[ok]
    az = np.arctan2(d[:, 0], d[:, 1]) % (2 * np.pi)              # 0 = +Y, toward +X
    el = np.arcsin(np.clip(d[:, 2], -1, 1))
    j = np.clip(((0.5 - el / np.pi) * ch).astype(int), 0, ch - 1)
    i = np.clip((az / (2 * np.pi) * cw).astype(int), 0, cw - 1)
    cnt = np.zeros((ch, cw), np.int32)
    np.add.at(cnt, (j, i), 1)
    m = cnt >= min_count
    for _ in range(grow):                                        # a window is more than the points that happen to be there
        g = m.copy()
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                g |= np.roll(np.roll(m, dy, 0), dx, 1)
        m = g
    return np.repeat(np.repeat(m, h // ch, axis=0), w // cw, axis=1)[:h, :w] if (h % ch == 0 and w % cw == 0) else \
        np.kron(m, np.ones((-(-h // ch), -(-w // cw)), bool))[:h, :w]


def push_pull(img, wgt):
    """Fill what is unknown (weight 0) smoothly from what is known. img (h, w, 3), wgt (h, w) in 0..1."""
    h, w = wgt.shape
    A, W = [img * wgt[..., None]], [wgt.astype(np.float32)]
    while min(A[-1].shape[:2]) > 8 and A[-1].shape[0] % 2 == 0 and A[-1].shape[1] % 2 == 0:
        a, m = A[-1], W[-1]
        A.append(0.25 * (a[0::2, 0::2] + a[1::2, 0::2] + a[0::2, 1::2] + a[1::2, 1::2]))
        W.append(0.25 * (m[0::2, 0::2] + m[1::2, 0::2] + m[0::2, 1::2] + m[1::2, 1::2]))
    tot = W[-1].sum()
    out = A[-1] / np.maximum(W[-1], 1e-6)[..., None] if tot > 0 else np.zeros_like(A[-1])
    if tot > 0 and (W[-1] < 1e-6).any():
        out = np.where((W[-1] < 1e-6)[..., None], (A[-1].sum((0, 1)) / max(W[-1].sum(), 1e-6)), out)
    for lvl in range(len(A) - 2, -1, -1):
        up = np.repeat(np.repeat(out, 2, 0), 2, 1)
        k = up.copy()                                            # soften the blocks of the coarser level
        for ax in (0, 1):
            k = (np.roll(k, 1, ax) + 2 * k + np.roll(k, -1, ax)) * 0.25
        c = np.clip(W[lvl] * 2.0, 0.0, 1.0)[..., None]
        known = A[lvl] / np.maximum(W[lvl], 1e-6)[..., None]
        out = c * known + (1 - c) * k
    return out


def combine(pieces, boost=0.9):
    """pieces: [(rgb_linear (h, w, 3), mask (h, w) bool)] from several spots, same size. Returns (rgb, weight) with the
    bright end lifted (the pictures are clipped at white)."""
    acc, wsum = None, None
    for rgb, m in pieces:
        lum = rgb @ LUM
        gain = 1.0 / np.maximum(1.0 - float(np.clip(boost, 0, 0.99)) * np.minimum(lum, 1.0), 1e-3)
        r = rgb * gain[..., None]
        mm = m.astype(np.float32)
        acc = r * mm[..., None] if acc is None else acc + r * mm[..., None]
        wsum = mm if wsum is None else wsum + mm
    known = wsum > 0
    rgb = acc / np.maximum(wsum, 1e-6)[..., None]
    return rgb.astype(np.float32), known.astype(np.float32)


def outdoor_sphere(rgb, known, exposure=0.0):
    """Fill the sphere from the known windows. The brightness is set so that the median of what was seen is 1.0
    (times 2^exposure): the camera picked its own exposure, so the absolute level is unknown and is yours to set."""
    if not (known > 0).any():
        return None
    med = float(np.median((rgb @ LUM)[known > 0]))
    full = push_pull(rgb, known)
    return (full / max(med, 1e-4) * (2.0 ** exposure)).astype(np.float32)


def sun_direction(rgb, known, top=0.002):
    """Blender-space direction of the brightest seen patch above the horizon, or None. rgb in the picture's layout."""
    h, w = known.shape
    lum = (rgb @ LUM) * (known > 0)
    el = (0.5 - (np.arange(h) + 0.5) / h) * np.pi
    az = ((np.arange(w) + 0.5) / w) * 2 * np.pi
    EL, AZ = np.meshgrid(el, az, indexing="ij")
    up = (EL > np.radians(3.0)) & (known > 0)
    if up.sum() < 20:
        return None
    thr = max(np.percentile(lum[up], 100 * (1 - top)), 0.5 * lum[up].max())
    msk = up & (lum >= thr)
    wgt = lum * np.cos(EL) * msk
    v = np.array([(np.cos(EL) * np.sin(AZ) * wgt).sum(), (np.cos(EL) * np.cos(AZ) * wgt).sum(), (np.sin(EL) * wgt).sum()])
    n = np.linalg.norm(v)
    return None if n < 1e-9 else v / n


def to_blender_layout(img):
    """From the picture's layout (column 0 = +Y, turning toward +X) to Blender's lookup (Cycles: u = 0.5 - atan2(y, x) / 2pi,
    so +Y is at 0.25, +X at 0.5)."""
    return np.ascontiguousarray(np.roll(img, int(round(img.shape[1] * 0.25)), axis=1))


# ---------------------------------------------------------------- the part that talks to Blender
def scene_points(tid):
    """The splat's points that lie outside the house (the collision model's box, plus a little), Blender world space."""
    import bpy
    coll = {c["viztus_kind"]: c for c in bpy.data.collections if c.get("viztus_id") == tid and c.get("viztus_kind")}
    spl = [o for o in (coll.get("splat").objects if coll.get("splat") else []) if o.type == "POINTCLOUD"]
    if not spl:
        raise RuntimeError("no splat")
    o = spl[0]
    n = len(o.data.points)
    P = np.empty(n * 3, np.float32)
    o.data.attributes["position"].data.foreach_get("vector", P)
    P = P.reshape(n, 3)
    M = np.array(o.matrix_world)
    P = P @ M[:3, :3].T + M[:3, 3]
    cs = [c for c in (coll.get("collision").objects if coll.get("collision") else []) if c.type == "MESH"]
    if cs:
        V = np.concatenate([np.array([(c.matrix_world @ v.co)[:] for v in c.data.vertices], np.float32) for c in cs])
        lo, hi = V.min(0), V.max(0)
    else:
        lo, hi = np.percentile(P, 5, axis=0), np.percentile(P, 95, axis=0)
    out = ((P < lo - 0.3) | (P > hi + 0.3)).any(axis=1)
    return P[out], len(P)


def run(context, spots, p, helpers):
    """spots: the 360 empties to look out from. p: res, boost, exposure, sun, sun_strength. helpers: cache_dir, download,
    decode (bytes, suffix -> uint8 rgba, top row first), lut (256 floats). Returns a message."""
    import os
    import bpy
    from mathutils import Vector
    tid = spots[0].get("viztus_id")
    Q, total = scene_points(tid)
    if len(Q) < 50:
        raise RuntimeError("The splat has no points outside the house, so there are no windows to read.")
    pieces, used = [], 0
    for s in spots:
        fname, base = s["viztus_file"], s.get("viztus_base", "")
        local = os.path.join(helpers["cache_dir"](), tid, fname.replace("/", os.sep))
        if not os.path.exists(local):
            os.makedirs(os.path.dirname(local), exist_ok=True)
            helpers["download"](base + fname, local)
        with open(local, "rb") as f:
            rgba = helpers["decode"](f.read(), os.path.splitext(fname)[1] or ".webp")
        h, w = rgba.shape[:2]
        fct = max(1, -(-w // int(p["res"])))
        h, w = h // fct // 8 * 8 * fct, w // fct // 8 * 8 * fct
        rgba = rgba[:h, :w]
        lin = helpers["lut"][rgba[..., :3]]
        ok = (rgba[..., 3] >= 128).astype(np.float32)
        if fct > 1:
            lin = lin.reshape(h // fct, fct, w // fct, fct, 3).mean(axis=(1, 3))
            ok = ok.reshape(h // fct, fct, w // fct, fct).min(axis=(1, 3))
        eye = np.array(s.matrix_world.translation) + np.array([0, 0, s.get("viztus_eye", 1.5)])
        m = window_cells(Q, eye, lin.shape[:2]) & (ok > 0.5)
        if m.any():
            pieces.append((lin, m))
            used += 1
    if not pieces:
        raise RuntimeError("None of the selected spots looks out of a window.")
    rgb, known = combine(pieces, p["boost"])
    sph = outdoor_sphere(rgb, known, p["exposure"])
    sd = sun_direction(rgb, known) if p["sun"] else None
    out_img = to_blender_layout(sph)
    h, w = out_img.shape[:2]
    name = "Viztus outdoor HDRI"
    old = bpy.data.images.get(name)
    if old:
        bpy.data.images.remove(old)
    img = bpy.data.images.new(name, w, h, alpha=False, float_buffer=True)
    try:
        img.colorspace_settings.name = "Linear Rec.709"
    except TypeError:
        img.colorspace_settings.name = "Linear"
    buf = np.ones((h, w, 4), np.float32)
    buf[..., :3] = out_img[::-1]
    img.pixels.foreach_set(buf.ravel())
    img.pack()
    helpers["world"](context, img)
    msg = "%d×%d, %d spot(s), %d%% of the sphere seen through windows" % (w, h, used, round(100 * float((known > 0).mean())))
    if sd is not None:
        sun = bpy.data.objects.get("Viztus sun")
        if not sun:
            sun = bpy.data.objects.new("Viztus sun", bpy.data.lights.new("Viztus sun", "SUN"))
            context.scene.collection.objects.link(sun)
        sun.data.energy = p["sun_strength"]
        sun.data.angle = np.radians(1.0)
        sun.location = spots[0].location
        sun.rotation_euler = Vector((-sd[0], -sd[1], -sd[2])).to_track_quat("-Z", "Y").to_euler()
        msg += ", sun added"
    return msg, rgb, known, sph
