"""360 spots for a tour: places where the camera stood, each with the photograph taken there.

The viewer draws a ring on the floor for every spot; a visitor who steps onto one (or aims at it) can snap
there and sees the real 360 photo laid over the model, the view out of the windows included.

Two ways in:
  build(...)       from the frames of a 360 recording (two fisheye lenses per moment), their masks and the
                   reconstruction's cameras: picks the spots along the walk and stitches each picture.
  from_zip(...)    from a spots.zip made earlier by pack_zip() (for a splat trained elsewhere, where the
                   frames are not uploaded): turns its pictures into the tour's axes.

A picture is equirectangular, in the TOUR's axes: column 0 looks along -Z, +X is a quarter turn to the right,
row 0 is straight up. Alpha is 0 where the person holding the camera stood (the viewer shows the model there).
Needs numpy and Pillow only.
"""
from __future__ import annotations

import json
import math
import re
import struct
import zipfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

Image.MAX_IMAGE_PIXELS = None

SIZES = (("file", 6144), ("fileS", 4096))   # the full picture, and one for phones (texture limits, data)
FISHEYE = {5, 8, 9, 10}                      # COLMAP: OPENCV_FISHEYE, SIMPLE_RADIAL_FISHEYE, RADIAL_FISHEYE, THIN_PRISM_FISHEYE
N_PARAMS = {0: 3, 1: 4, 2: 4, 3: 5, 4: 8, 5: 8, 6: 12, 7: 5, 8: 4, 9: 5, 10: 12}
IMG_EXT = (".jpg", ".jpeg", ".png", ".webp")


# ------------------------------------------------------------------ COLMAP
def read_cameras(sparse: Path) -> dict:
    """{camera id: (model id, width, height, params)} from cameras.bin or cameras.txt."""
    out = {}
    b = sparse / "cameras.bin"
    if b.exists():
        with open(b, "rb") as f:
            (n,) = struct.unpack("<Q", f.read(8))
            for _ in range(n):
                cid, model, w, h = struct.unpack("<iiQQ", f.read(24))
                k = N_PARAMS.get(model)
                if k is None:
                    raise ValueError(f"cameras.bin: unknown camera model {model}")
                out[cid] = (model, w, h, np.array(struct.unpack(f"<{k}d", f.read(8 * k))))
        return out
    names = {"SIMPLE_PINHOLE": 0, "PINHOLE": 1, "SIMPLE_RADIAL": 2, "RADIAL": 3, "OPENCV": 4, "OPENCV_FISHEYE": 5,
             "FULL_OPENCV": 6, "FOV": 7, "SIMPLE_RADIAL_FISHEYE": 8, "RADIAL_FISHEYE": 9, "THIN_PRISM_FISHEYE": 10}
    t = sparse / "cameras.txt"
    if t.exists():
        for line in t.read_text().splitlines():
            p = line.split()
            if not p or p[0].startswith("#"):
                continue
            out[int(p[0])] = (names.get(p[1], -1), int(p[2]), int(p[3]), np.array([float(x) for x in p[4:]]))
    return out


def qmat(q):
    w, x, y, z = q
    return np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                     [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                     [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])


def read_images(sparse: Path) -> list:
    """[(name, R cam<-world, centre in the world, camera id)] from images.bin or images.txt."""
    out = []
    b = sparse / "images.bin"
    if b.exists():
        with open(b, "rb") as f:
            (n,) = struct.unpack("<Q", f.read(8))
            for _ in range(n):
                _id, qw, qx, qy, qz, tx, ty, tz, cid = struct.unpack("<i7di", f.read(64))
                name = bytearray()
                while (c := f.read(1)) not in (b"\x00", b""):
                    name += c
                (npts,) = struct.unpack("<Q", f.read(8))
                f.seek(npts * 24, 1)
                q = np.array([qw, qx, qy, qz])
                R = qmat(q / np.linalg.norm(q))
                out.append((name.decode("utf-8", "replace"), R, -R.T @ np.array([tx, ty, tz]), cid))
        return out
    t = sparse / "images.txt"
    if t.exists():
        lines = [l for l in t.read_text().splitlines() if l and not l.startswith("#")]
        for l in lines[::2]:
            p = l.split()
            q = np.array([float(x) for x in p[1:5]])
            R = qmat(q / np.linalg.norm(q))
            out.append((" ".join(p[9:]), R, -R.T @ np.array([float(x) for x in p[5:8]]), int(p[8])))
    return out


def project(d, model: int, par):
    """Pixel (x, y) and the angle from the lens axis for directions d (N, 3) in the camera's frame (x right, y down, z forward)."""
    x, y, z = d[:, 0], d[:, 1], d[:, 2]
    rxy = np.sqrt(x * x + y * y) + 1e-9
    th = np.arctan2(rxy, z)
    t2 = th * th
    if model == 10:   # THIN_PRISM_FISHEYE
        fx, fy, cx, cy, k1, k2, p1, p2, k3, k4, sx1, sy1 = par
        thd = th * (1 + k1 * t2 + k2 * t2 * t2 + k3 * t2 ** 3 + k4 * t2 ** 4)
        u, v = x / rxy * thd, y / rxy * thd
        r2 = u * u + v * v
        du = 2 * p1 * u * v + p2 * (r2 + 2 * u * u) + sx1 * r2
        dv = 2 * p2 * u * v + p1 * (r2 + 2 * v * v) + sy1 * r2
        return fx * (u + du) + cx, fy * (v + dv) + cy, th
    if model == 5:    # OPENCV_FISHEYE
        fx, fy, cx, cy, k1, k2, k3, k4 = par
        thd = th * (1 + k1 * t2 + k2 * t2 * t2 + k3 * t2 ** 3 + k4 * t2 ** 4)
    elif model == 8:  # SIMPLE_RADIAL_FISHEYE
        fx, cx, cy, k = par
        fy = fx
        thd = th * (1 + k * t2)
    elif model == 9:  # RADIAL_FISHEYE
        fx, cx, cy, k1, k2 = par
        fy = fx
        thd = th * (1 + k1 * t2 + k2 * t2 * t2)
    else:
        raise ValueError(f"camera model {model} is not a fisheye")
    return fx * (x / rxy * thd) + cx, fy * (y / rxy * thd) + cy, th


# ------------------------------------------------------------------ sampling
def bilinear(img: np.ndarray, x: np.ndarray, y: np.ndarray, wrap_x: bool = False) -> np.ndarray:
    """img (H, W) or (H, W, C) sampled at float pixel positions; outside is the edge (or wraps sideways)."""
    h, w = img.shape[:2]
    x0 = np.floor(x).astype(np.int64)
    y0 = np.floor(y).astype(np.int64)
    fx = (x - x0).astype(np.float32)
    fy = (y - y0).astype(np.float32)
    if wrap_x:
        xa, xb = x0 % w, (x0 + 1) % w
    else:
        xa, xb = np.clip(x0, 0, w - 1), np.clip(x0 + 1, 0, w - 1)
    ya, yb = np.clip(y0, 0, h - 1), np.clip(y0 + 1, 0, h - 1)
    if img.ndim == 3:
        fx, fy = fx[:, None], fy[:, None]
    top = img[ya, xa] * (1 - fx) + img[ya, xb] * fx
    bot = img[yb, xa] * (1 - fx) + img[yb, xb] * fx
    return top * (1 - fy) + bot * fy


def directions(width: int, rows: slice) -> np.ndarray:
    """Unit directions of the pixels of an equirectangular picture `width` wide (and half as high), rows `rows`."""
    height = width // 2
    az = (np.arange(width) + 0.5) / width * 2 * np.pi
    el = np.pi / 2 - (np.arange(rows.start, rows.stop) + 0.5) / height * np.pi
    a, e = np.meshgrid(az, el)
    return np.stack([np.sin(a) * np.cos(e), np.sin(e), -np.cos(a) * np.cos(e)], -1).reshape(-1, 3).astype(np.float32)


def soft_mask(path: Path | None, size) -> np.ndarray | None:
    """The frame's mask (white = keep) at a quarter of the size, the masked person grown a little and feathered."""
    if not path or not path.exists():
        return None
    m = Image.open(path).convert("L").resize((size[0] // 4, size[1] // 4), Image.BILINEAR)
    if np.asarray(m).mean() < 0.3 * 255:   # mostly black: this one marks what to REMOVE in white; turn it round
        m = Image.eval(m, lambda v: 255 - v)
    m = m.filter(ImageFilter.MinFilter(11)).filter(ImageFilter.GaussianBlur(2.5))
    return np.asarray(m, np.float32) / 255


def stitch(lenses: list, width: int) -> np.ndarray:
    """One equirectangular RGBA picture from the lenses of a moment.
    lenses: [(model, params, R cam<-picture axes, image uint8 (H, W, 3), mask float (h, w) or None)]"""
    height = width // 2
    out = np.zeros((height, width, 4), np.uint8)
    for r0 in range(0, height, 192):
        rows = slice(r0, min(height, r0 + 192))
        D = directions(width, rows)
        acc = np.zeros((len(D), 3), np.float32)
        wsum = np.zeros(len(D), np.float32)
        asum = np.zeros(len(D), np.float32)
        for model, par, R, img, mask in lenses:
            px, py, th = project(D @ R.T.astype(np.float32), model, par)
            w = np.clip((math.radians(100) - th) / math.radians(16), 0, 1).astype(np.float32)   # blend where the lenses overlap
            k = w > 0
            if not k.any():
                continue
            acc[k] += bilinear(img, px[k], py[k]) * w[k, None]
            a = bilinear(mask, px[k] / 4, py[k] / 4) if mask is not None else 1.0
            inside = (px[k] >= 0) & (px[k] <= img.shape[1] - 1) & (py[k] >= 0) & (py[k] <= img.shape[0] - 1)
            asum[k] += a * inside * w[k]
            wsum[k] += w[k]
        n = np.maximum(wsum, 1e-6)
        out[rows, :, :3] = (acc / n[:, None]).clip(0, 255).reshape(-1, width, 3)
        out[rows, :, 3] = (asum / n * 255).clip(0, 255).reshape(-1, width)
    return out


def reorient(src: np.ndarray, R_src_from_dst: np.ndarray, width: int) -> np.ndarray:
    """An equirectangular RGBA picture turned into other axes: R takes a direction of the new picture into the old one's."""
    sh, sw = src.shape[:2]
    height = width // 2
    out = np.zeros((height, width, src.shape[2]), np.uint8)
    srcf = src.astype(np.float32)
    for r0 in range(0, height, 192):
        rows = slice(r0, min(height, r0 + 192))
        d = directions(width, rows) @ R_src_from_dst.T.astype(np.float32)
        az = np.arctan2(d[:, 0], -d[:, 2]) % (2 * np.pi)
        el = np.arcsin(np.clip(d[:, 1], -1, 1))
        x = az / (2 * np.pi) * sw - 0.5
        y = (np.pi / 2 - el) / np.pi * sh - 0.5
        out[rows] = bilinear(srcf, x, y, wrap_x=True).clip(0, 255).reshape(-1, width, src.shape[2])
    return out


def save_sizes(rgba: np.ndarray, out: Path, spot_id: str, quality: int = 84) -> dict:
    """Writes spot-<id>.webp and the smaller spot-<id>-s.webp; returns {"file": ..., "fileS": ...}."""
    files = {}
    full = Image.fromarray(rgba, "RGBA")
    for key, width in SIZES:
        name = f"spot-{spot_id}{'' if key == 'file' else '-s'}.webp"
        im = full if width >= full.width else full.resize((width, width // 2), Image.LANCZOS)
        im.save(out / name, "WEBP", quality=quality, method=4)
        files[key] = name
    return files


# ------------------------------------------------------------------ which moments
def moments(images: list, cams: dict) -> list:
    """The frames grouped into moments of a 360 rig: [{"id", "lenses": [(name, R, centre, camera id)], "c": centre}], in order.
    A moment is the frames that share a file name across the lens folders (cam0/00012.jpg + cam1/00012.jpg)."""
    groups: dict = {}
    for name, R, c, cid in images:
        p = Path(name.replace("\\", "/"))
        lens_dir = p.parent.name                                   # cam0, cam1, or v2-cam0 (several videos)
        video = lens_dir.rsplit("-", 1)[0] if "-" in lens_dir else ""
        groups.setdefault((video, p.stem), []).append((name, R, c, cid))
    out = []
    for (video, stem), lenses in groups.items():
        if len(lenses) < 2 or any(cams.get(l[3], (None,))[0] not in FISHEYE for l in lenses):
            continue
        num = re.findall(r"\d+", stem)
        out.append({"id": re.sub(r"[^A-Za-z0-9]", "", f"{video}{stem}")[:40], "video": video, "n": int(num[-1]) if num else 0,
                    "lenses": lenses, "c": np.mean([l[2] for l in lenses], 0)})
    out.sort(key=lambda m: (m["video"], m["n"]))
    return out


def choose(pts: np.ndarray, levels: list, spacing: float, limit: int = 80) -> list:
    """Indices of the moments to make spots of, given their positions in the tour (N, 3) and its storeys
    [{"y", "height"}]: on a storey's floor (not on the stairs), at least `spacing` apart, the steadier frame of
    its neighbours. A walk filmed at more than one height gives spots at standing height (1.3 to 2.1 m above the
    floor) where it has them; lower or higher moments only fill the places that have nothing else."""
    def storey(y):
        for i, l in enumerate(levels):
            if 0.9 <= y - l["y"] <= 2.4:
                return i
        return None
    lv = [storey(p[1]) for p in pts]
    standing = [l is not None and 1.3 <= p[1] - levels[l]["y"] <= 2.1 for p, l in zip(pts, lv)]
    step = np.linalg.norm(np.diff(pts, axis=0), axis=1) if len(pts) > 1 else np.zeros(0)
    speed = np.array([np.mean(step[max(0, i - 1):i + 1]) if len(step) else 0 for i in range(len(pts))])
    while True:
        picked = []
        for want in (True, False):
            for i in range(len(pts)):
                if lv[i] is None or standing[i] != want:
                    continue
                near = [j for j in range(max(0, i - 3), min(len(pts), i + 4))
                        if lv[j] == lv[i] and standing[j] == want and np.linalg.norm(pts[j] - pts[i]) < 0.35]
                j = min(near, key=lambda k: speed[k]) if near else i
                if all(np.linalg.norm(pts[j] - pts[k]) >= spacing for k in picked):
                    picked.append(j)
        if len(picked) <= limit:
            return [(i, lv[i]) for i in sorted(picked)]
        spacing *= 1.15


def sharpness(frame: Path, mask: Path | None = None) -> float:
    """How crisp a frame is: the strength of its fine detail against its light. A walking camera smears a frame by
    tens of pixels, so the frame is read at a quarter of its size (fast, and the sensor's grain no longer counts),
    and only the middle of the lens is looked at: the rim is soft by nature and holds whoever carries the camera."""
    with Image.open(frame) as im:
        im.draft("L", (max(1, im.width // 4), max(1, im.height // 4)))
        g = np.asarray(im.convert("L"), np.float32)
    h, w = g.shape
    yy, xx = np.ogrid[:h, :w]
    keep = (xx - w / 2) ** 2 + (yy - h / 2) ** 2 < (0.38 * min(h, w)) ** 2
    m = soft_mask(mask, (w * 4, h * 4)) if mask else None      # soft_mask works at a quarter of the size it is given
    if m is not None:
        keep = keep & (m > 0.9)
    lap = 4 * g[1:-1, 1:-1] - g[:-2, 1:-1] - g[2:, 1:-1] - g[1:-1, :-2] - g[1:-1, 2:]
    k = keep[1:-1, 1:-1]
    if k.sum() < 1000:
        return 0.0
    return float((lap[k] ** 2).mean() / (g[1:-1, 1:-1][k].mean() + 4.0) ** 2)


def sharpest(picked: list, mom: list, pts: np.ndarray, frames: Path, masks: Path | None, log=print) -> list:
    """For every chosen moment, the crispest of the moments filmed at the same place: up to four before and after,
    within 0.45 m and at the same height. The walk is seldom still, and one frame of nine is often clearly better."""
    out, moved = [], 0
    for i, level in picked:
        best, best_score, own = i, -1.0, 0.0
        for j in range(max(0, i - 4), min(len(mom), i + 5)):
            if j != i and (np.hypot(pts[j][0] - pts[i][0], pts[j][2] - pts[i][2]) > 0.45 or abs(pts[j][1] - pts[i][1]) > 0.25):
                continue
            score, n = 0.0, 0
            for name, _R, _c, _cid in mom[j]["lenses"]:
                f = find_frame(frames, name)
                if not f:
                    n = 0
                    break
                score += sharpness(f, find_mask(masks, name)); n += 1
            if not n:
                continue
            score /= n
            if j == i:
                own = score
            if score > best_score:
                best, best_score = j, score
        if best != i and best_score > own * 1.08:           # only for a real gain; otherwise the steadier moment stays
            moved += 1
            out.append((best, level))
        else:
            out.append((i, level))
    if picked:
        log(f"  crispest frames: {moved} of {len(picked)} spots took a neighbouring moment")
    return out


def room_of(pos, level: int, plan: dict | None):
    if not plan:
        return None
    a = plan.get("angle") or 0.0
    u = math.cos(a) * pos[0] - math.sin(a) * pos[2]
    v = math.sin(a) * pos[0] + math.cos(a) * pos[2]
    for r in plan.get("rooms") or []:
        if r.get("level") != level:
            continue
        for x0, z0, x1, z1 in r.get("rects") or []:
            if x0 <= u <= x1 and z0 <= v <= z1:
                return r.get("id")
    return None


def find_frame(frames: Path, name: str) -> Path | None:
    p = frames / name.replace("\\", "/")
    if p.exists():
        return p
    for ext in IMG_EXT:
        q = p.with_suffix(ext)
        if q.exists():
            return q
    return None


def find_mask(masks: Path | None, name: str) -> Path | None:
    if not masks:
        return None
    p = masks / Path(name.replace("\\", "/")).with_suffix(".png")
    return p if p.exists() else None


def _levels(plan: dict | None, pts: np.ndarray, cam_height: float) -> list:
    if plan and plan.get("levels"):
        return [{"y": float(l["y"]), "height": float(l.get("height") or 2.6)} for l in plan["levels"]]
    return [{"y": float(np.median(pts[:, 1]) - cam_height), "height": 2.6}]


def _carry(spots: list, prev: list | None) -> list:
    """A spot switched off in the studio stays off when the tour is made again."""
    off = {s.get("id") for s in (prev or []) if s.get("off")}
    for s in spots:
        if s["id"] in off:
            s["off"] = True
    return spots


# ------------------------------------------------------------------ from the frames
def build(sparse: Path, frames: Path, masks: Path | None, R_tour_from_world: np.ndarray, to_tour, plan: dict | None,
          out: Path, cam_height: float = 1.6, spacing: float = 1.7, prev: list | None = None, log=print) -> list:
    """Makes the spots of a 360 recording and writes their pictures into `out`. Returns the list for tour.json
    ([] when the recording is not a two-lens 360 one, or its frames are not there)."""
    cams = read_cameras(sparse)
    mom = moments(read_images(sparse), cams)
    if not mom:
        log("  360 spots: none (they need a 360 recording: two fisheye lenses per moment)")
        return []
    pts = np.array([to_tour(m["c"]) for m in mom])
    levels = _levels(plan, pts, cam_height)
    picked = sharpest(choose(pts, levels, spacing), mom, pts, frames, masks, log)
    spots = []
    for i, level in picked:
        m = mom[i]
        lenses = []
        for name, R, _c, cid in m["lenses"]:
            f = find_frame(frames, name)
            if not f:
                lenses = []
                break
            img = np.asarray(Image.open(f).convert("RGB"))
            model, _w, _h, par = cams[cid]
            lenses.append((model, par, R @ R_tour_from_world.T, img, soft_mask(find_mask(masks, name), (img.shape[1], img.shape[0]))))
        if not lenses:
            continue
        files = save_sizes(stitch(lenses, SIZES[0][1]), out, m["id"])
        pos = [round(float(x), 3) for x in pts[i]]
        spots.append({"id": m["id"], "pos": pos, "floor": round(levels[level]["y"], 3), "level": level,
                      "room": room_of(pos, level, plan), **files})
        log(f"  360 spot {len(spots)}: {m['id']}")
    if not spots:
        log("  360 spots: none (the frames of the chosen moments were not found)")
    else:
        log(f"  {len(spots)} 360 spots, {spacing:g} m apart or more")
    return _carry(spots, prev)


# ------------------------------------------------------------------ spots.zip
def pack_zip(sparse: Path, frames: Path, masks: Path | None, dest: Path, levels: list | None = None,
             cam_height: float = 1.6, spacing: float = 1.7, up=(0, 0, 1), log=print) -> int:
    """For a splat trained on your own computer: the spots of its dataset as one file to upload with it.
    Pictures and positions are in the reconstruction's own frame; the service turns them into the tour's.
    `up` is the reconstruction's up direction (Spirula: +Z), used only to tell floors from stairs."""
    cams = read_cameras(sparse)
    mom = moments(read_images(sparse), cams)
    if not mom:
        log("No 360 moments in this dataset (two fisheye lenses per moment are needed).")
        return 0
    up = np.asarray(up, float) / np.linalg.norm(up)
    # a frame with y up, only to choose the moments
    x = np.cross([0.0, 1.0, 0.0] if abs(up[1]) < 0.9 else [1.0, 0.0, 0.0], up)
    x /= np.linalg.norm(x)
    Ry = np.stack([x, up, np.cross(x, up)])
    pts = np.array([Ry @ m["c"] for m in mom])
    lv = levels
    if not lv:   # the storeys: the camera heights many frames share (the stairs between them have few)
        hist, edges = np.histogram(pts[:, 1], bins=np.arange(pts[:, 1].min() - 0.5, pts[:, 1].max() + 0.75, 0.25))
        sm = np.convolve(hist, [1, 2, 3, 2, 1], "same")
        lv = []
        for i in np.argsort(sm)[::-1]:
            y = (edges[i] + edges[i + 1]) / 2
            if sm[i] >= 0.2 * sm.max() and all(abs(y - (l["y"] + 1.65)) >= 2.0 for l in lv):
                lv.append({"y": float(y - 1.65), "height": 2.6})
        lv.sort(key=lambda l: l["y"])
    picked = sharpest(choose(pts, lv, spacing), mom, pts, frames, masks, log)
    manifest = {"axes": "world", "width": SIZES[0][1], "spots": []}
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_STORED) as z:
        for i, _level in picked:
            m = mom[i]
            lenses = []
            for name, R, _c, cid in m["lenses"]:
                f = find_frame(frames, name)
                if not f:
                    lenses = []
                    break
                img = np.asarray(Image.open(f).convert("RGB"))
                model, _w, _h, par = cams[cid]
                lenses.append((model, par, R, img, soft_mask(find_mask(masks, name), (img.shape[1], img.shape[0]))))
            if not lenses:
                continue
            import io
            buf = io.BytesIO()
            Image.fromarray(stitch(lenses, SIZES[0][1]), "RGBA").save(buf, "WEBP", quality=88, method=4)
            z.writestr(f"{m['id']}.webp", buf.getvalue())
            manifest["spots"].append({"id": m["id"], "pos": [round(float(v), 5) for v in m["c"]], "file": f"{m['id']}.webp"})
            log(f"  {len(manifest['spots'])}: {m['id']}")
        z.writestr("spots.json", json.dumps(manifest))
    return len(manifest["spots"])


def from_zip(zip_path: Path, R_tour_from_world: np.ndarray, to_tour, plan: dict | None, out: Path,
             cam_height: float = 1.6, prev: list | None = None, log=print) -> list:
    """The spots of an uploaded spots.zip, their pictures turned into the tour's axes and written into `out`."""
    import io
    spots = []
    with zipfile.ZipFile(zip_path) as z:
        manifest = json.loads(z.read("spots.json"))
        items = manifest.get("spots") or []
        pts = np.array([to_tour(np.array(s["pos"], float)) for s in items]) if items else np.zeros((0, 3))
        levels = _levels(plan, pts, cam_height) if len(pts) else []
        for s, p in zip(items, pts):
            sid = re.sub(r"[^A-Za-z0-9]", "", str(s.get("id", "")))[:40]
            level = next((i for i, l in enumerate(levels) if 0.9 <= p[1] - l["y"] <= 2.4), None)
            if not sid or level is None:
                continue
            src = np.asarray(Image.open(io.BytesIO(z.read(s["file"]))).convert("RGBA"))
            files = save_sizes(reorient(src, R_tour_from_world.T, SIZES[0][1]), out, sid)
            pos = [round(float(v), 3) for v in p]
            spots.append({"id": sid, "pos": pos, "floor": round(levels[level]["y"], 3), "level": level,
                          "room": room_of(pos, level, plan), **files})
            log(f"  360 spot {len(spots)}: {sid}")
    log(f"  {len(spots)} 360 spots from {zip_path.name}")
    return _carry(spots, prev)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Make spots.zip from a Spirula dataset, to upload with a finished splat.")
    ap.add_argument("dataset", type=Path, help="the dataset folder (with images/, masks/ and sparse/0)")
    ap.add_argument("--out", type=Path, default=Path("spots.zip"))
    ap.add_argument("--spacing", type=float, default=1.7)
    a = ap.parse_args()
    n = pack_zip(a.dataset / "sparse" / "0", a.dataset / "images", a.dataset / "masks" if (a.dataset / "masks").exists() else None,
                 a.out, spacing=a.spacing)
    print(f"{n} spots written to {a.out}")
