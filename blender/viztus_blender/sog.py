"""Reads a PlayCanvas SOG (version 2) file into plain arrays and writes them as a 3D Gaussian splat PLY,
which Blender 5.3 imports as a splat. Pure numpy; the WebP textures are decoded by a function the caller gives
(inside Blender that is Blender's own image loader)."""
import io
import json
import zipfile

import numpy as np

_QUAT_IDX = [(1, 2, 3), (0, 2, 3), (0, 1, 3), (0, 1, 2)]
SQRT2 = np.float32(np.sqrt(2.0))


def _inv_log(v):
    return np.sign(v) * (np.exp(np.abs(v)) - 1.0)


def read_sog(path, decode_image):
    """decode_image(bytes) -> uint8 array (height, width, 4), first row on top.
    Returns dict: pos (N,3), quat (N,4 w,x,y,z), scale (N,3 log), dc (N,3), opacity (N, logit)."""
    with zipfile.ZipFile(path) as z:
        meta = json.loads(z.read("meta.json"))
        if meta.get("version") != 2:
            raise ValueError("This tour file is in a format version this add-on does not know (%s)." % meta.get("version"))
        n = int(meta["count"])

        def tex(name):
            a = decode_image(z.read(name))
            return a.reshape(-1, 4)[:n]

        lo, hi = tex(meta["means"]["files"][0]), tex(meta["means"]["files"][1])
        quats = tex(meta["quats"]["files"][0])
        scales = tex(meta["scales"]["files"][0])
        sh0 = tex(meta["sh0"]["files"][0])

    mins = np.asarray(meta["means"]["mins"], np.float64)
    maxs = np.asarray(meta["means"]["maxs"], np.float64)
    span = np.where(maxs - mins == 0, 1.0, maxs - mins)
    q16 = lo[:, :3].astype(np.uint32) | (hi[:, :3].astype(np.uint32) << 8)
    pos = _inv_log(mins + span * (q16 / 65535.0)).astype(np.float32)

    tag = quats[:, 3].astype(np.int32)
    ab = (quats[:, :3].astype(np.float32) / 255.0 * 2.0 - 1.0) / SQRT2
    q = np.zeros((n, 4), np.float32)
    q[:, 0] = 1.0                                   # invalid tag -> identity
    for m in range(4):
        sel = tag == 252 + m
        if not sel.any():
            continue
        q[sel] = 0.0
        for k in range(3):
            q[sel, _QUAT_IDX[m][k]] = ab[sel, k]
        q[sel, m] = np.sqrt(np.maximum(0.0, 1.0 - (ab[sel] ** 2).sum(axis=1)))

    sc_code = np.asarray(meta["scales"]["codebook"], np.float32)
    scale = sc_code[scales[:, :3]]
    dc_code = np.asarray(meta["sh0"]["codebook"], np.float32)
    dc = dc_code[sh0[:, :3]]
    a = np.clip(sh0[:, 3].astype(np.float32) / 255.0, 1e-6, 1 - 1e-6)
    opacity = np.log(a / (1 - a)).astype(np.float32)
    return {"pos": pos, "quat": q, "scale": scale, "dc": dc, "opacity": opacity}


# Viztus tours are Y up with the splat stored as PLY data turned half a turn about Z in the viewer; Blender is Z up.
# Together: (x, y, z) -> (-x, -z, -y). A proper rotation (half a turn about the axis (0, 1, -1)/sqrt 2).
_M = np.array([[-1, 0, 0], [0, 0, -1], [0, -1, 0]], np.float32)
_QM = np.array([0.0, 0.0, np.sqrt(0.5), -np.sqrt(0.5)], np.float32)   # w, x, y, z of that rotation


def to_blender(d):
    pos = d["pos"] @ _M.T
    u = _QM[1:]
    w, v = d["quat"][:, :1], d["quat"][:, 1:]
    qw = -(v @ u)[:, None]
    qv = w * u + np.cross(u, v)
    q = np.concatenate([qw, qv], axis=1)
    q /= np.maximum(np.linalg.norm(q, axis=1, keepdims=True), 1e-12)
    return {**d, "pos": pos.astype(np.float32), "quat": q.astype(np.float32)}


def write_ply(path, d):
    n = len(d["pos"])
    names = ["x", "y", "z", "nx", "ny", "nz", "f_dc_0", "f_dc_1", "f_dc_2", "opacity",
             "scale_0", "scale_1", "scale_2", "rot_0", "rot_1", "rot_2", "rot_3"]
    a = np.zeros((n, len(names)), np.float32)
    a[:, 0:3] = d["pos"]
    a[:, 6:9] = d["dc"]
    a[:, 9] = d["opacity"]
    a[:, 10:13] = d["scale"]
    a[:, 13:17] = d["quat"]
    head = "ply\nformat binary_little_endian 1.0\nelement vertex %d\n%send_header\n" % (n, "".join("property float %s\n" % p for p in names))
    with open(path, "wb") as f:
        f.write(head.encode("ascii"))
        f.write(a.astype("<f4").tobytes())
