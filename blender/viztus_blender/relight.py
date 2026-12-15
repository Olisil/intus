"""Relighting a splat with the lights of the scene: pure numpy, no Blender in here.

Each splat faces the way of its shortest axis (the normal). Light that reaches it is  max(ambient, ...) built from:
  * the ambient light,
  * each light: strength x how square it hits the splat (two-sided, with a soft wrap),
  * and a shadow: the splats themselves are put in a grid of voxels, each holding how much light it absorbs
    (its opacity x the area it covers), and every lit voxel is marched towards the light through that grid.
So a wall casts a shadow, a wispy part casts a faint one, and nothing needs a proxy mesh.
Light response then crossfades from the captured colours (0) to the fully lit ones (1).

A light is a dict: type SUN (dir = towards the light), POINT / SPOT (pos, and for a spot: axis = where it points,
cone = full angle, blend), colour (rgb, already times its strength: watts for point lights, W/m2 for the sun).
"""
import numpy as np

from . import fx


def prepare(P, A, S, Q, res=112, density=1.0, soft=1):
    """The geometry of a splat that does not change when lights do: normals, and the grid of what absorbs light."""
    n = fx.normals(S, Q)
    lo, hi = np.percentile(P, 0.2, axis=0), np.percentile(P, 99.8, axis=0)
    pad = (hi - lo) * 0.01 + 1e-3
    lo, hi = lo - pad, hi + pad
    c = float(np.max(hi - lo)) / max(int(res), 8)
    dims = np.ceil((hi - lo) / c).astype(np.int64) + 1
    ijk = np.clip(np.floor((P - lo) / c).astype(np.int64), 0, dims - 1)
    flat = (ijk[:, 0] * dims[1] + ijk[:, 1]) * dims[2] + ijk[:, 2]
    ss = np.sort(S, axis=1)
    area = 2.0 * np.pi * ss[:, 2] * ss[:, 1]
    # A solid splat blocks light over its footprint (at most one voxel face); faint ones (haze, floaters) count far less (A squared)
    a = np.clip(A, 0, 1)
    tau = np.bincount(flat, weights=(a * a * np.minimum(area, c * c) / (c * c)).astype(np.float64), minlength=int(np.prod(dims)))
    tau = (tau * float(density)).astype(np.float32).reshape(tuple(dims))
    for _ in range(int(soft)):                       # a box blur: softer, less grainy shadows
        t = tau.copy()
        for ax in range(3):
            t = (np.roll(t, 1, ax) + t + np.roll(t, -1, ax)) / 3.0
        tau = t
    vox, inv = np.unique(flat, return_inverse=True)
    inv = inv.astype(np.int32)
    # what way the surface faces on average in each voxel: the mean of n x n (the sign of a normal does not matter in it).
    # Lighting with that, not each splat's own noisy normal, is what keeps a lit floor from looking like sand.
    cnt = np.bincount(inv, minlength=len(vox)).astype(np.float32)
    M = np.stack([np.bincount(inv, weights=(n[:, a] * n[:, b]).astype(np.float64), minlength=len(vox)) for a, b in ((0, 0), (1, 1), (2, 2), (0, 1), (0, 2), (1, 2))], 1)
    M = (M / np.maximum(cnt, 1)[:, None]).astype(np.float32)
    return {"n": n, "lo": lo.astype(np.float32), "c": c, "dims": dims, "tau": tau.ravel(), "vox": vox, "inv": inv, "N": len(P), "M": M, "cnt": cnt}


def transmittance(G, light, smooth=1):
    """How much of a light reaches each splat, 0 (in shadow) to 1. Computed once per occupied voxel."""
    dims, c, lo, tau = G["dims"], G["c"], G["lo"], G["tau"]
    vox = G["vox"]
    i = vox // (dims[1] * dims[2])
    j = (vox // dims[2]) % dims[1]
    k = vox % dims[2]
    Pc = lo + (np.stack([i, j, k], 1).astype(np.float32) + 0.5) * c
    if light["type"] == "SUN":
        d = np.broadcast_to(np.asarray(light["dir"], np.float32), Pc.shape)
        dist = np.full(len(Pc), 1e9, np.float32)
    else:
        v = np.asarray(light["pos"], np.float32) - Pc
        dist = np.linalg.norm(v, axis=1)
        d = v / np.maximum(dist, 1e-6)[:, None]
    acc = np.zeros(len(Pc), np.float32)
    kmax = int(np.linalg.norm(dims)) + 2
    live = np.arange(len(Pc))
    for step in range(kmax):
        t = (step + 2.5) * c
        live = live[dist[live] > t]
        if not len(live):
            break
        pos = Pc[live] + d[live] * t
        q = np.floor((pos - lo) / c).astype(np.int64)
        ok = np.all((q >= 0) & (q < dims), axis=1)
        live = live[ok]
        if not len(live):
            break
        q = q[ok]
        acc[live] += tau[(q[:, 0] * dims[1] + q[:, 1]) * dims[2] + q[:, 2]]
    Tv = np.exp(-acc).astype(np.float32)
    # smooth over the neighbouring occupied voxels: a hard edge between two voxels shows as speckle
    Tg = np.zeros(int(np.prod(dims)), np.float32)
    Wg = np.zeros_like(Tg)
    Tg[vox], Wg[vox] = Tv, 1.0
    Tg, Wg = Tg.reshape(tuple(dims)), Wg.reshape(tuple(dims))
    for _ in range(int(smooth)):
        for ax in range(3):
            Tg = (np.roll(Tg, 1, ax) + Tg + np.roll(Tg, -1, ax))
            Wg = (np.roll(Wg, 1, ax) + Wg + np.roll(Wg, -1, ax))
    Tv = (Tg.ravel()[vox] / np.maximum(Wg.ravel()[vox], 1e-6)).astype(np.float32)
    return Tv[G["inv"]]


def irradiance(G, P, light, T, wrap):
    """What one light adds to each splat: colour x how square it hits x the share that arrives."""
    n = G["n"]
    inv, M, cnt = G["inv"], G["M"], G["cnt"]
    col = np.asarray(light["color"], np.float32)

    def smooth_cos(l):
        """sqrt of the mean of (n.l)^2 over the voxel's splats: a steady, sign-free 'how square it hits'."""
        l = np.broadcast_to(l, (len(inv), 3))
        q = (l[:, 0] ** 2 * M[inv, 0] + l[:, 1] ** 2 * M[inv, 1] + l[:, 2] ** 2 * M[inv, 2]
             + 2 * l[:, 0] * l[:, 1] * M[inv, 3] + 2 * l[:, 0] * l[:, 2] * M[inv, 4] + 2 * l[:, 1] * l[:, 2] * M[inv, 5])
        own = np.abs(np.einsum("ij,ij->i", n, l))
        k = np.where(cnt[inv] >= 4, 0.85, 0.0).astype(np.float32)
        return own * (1 - k) + np.sqrt(np.maximum(q, 0.0)) * k
    if light["type"] == "SUN":
        l = np.asarray(light["dir"], np.float32)[None, :]
        e = np.ones((len(P), 1), np.float32)
        cosn = smooth_cos(l[0])
    else:
        v = np.asarray(light["pos"], np.float32) - P
        r2 = np.maximum(np.einsum("ij,ij->i", v, v), 1e-4)
        l = v / np.sqrt(r2)[:, None]
        e = (1.0 / (4.0 * np.pi * np.pi * r2))[:, None]            # Blender: watts to radiance of a white diffuse surface
        cosn = smooth_cos(l)
        if light["type"] == "SPOT":
            ax = np.asarray(light["axis"], np.float32)
            cs = -(l @ ax)                                         # 1 straight in the beam
            half = np.cos(light["cone"] * 0.5)
            blend = max(float(light.get("blend", 0.15)), 1e-3)
            e = e * np.clip((cs - half) / (blend * (1.0 - half) + 1e-6), 0.0, 1.0)[:, None]
    lam = cosn * (1.0 - wrap) + wrap
    w = e[:, 0] * lam * (T if T is not None else 1.0)
    return w[:, None] * col[None, :]


def relight(P, C, A, S, Q, lights, prm, G=None, T_cache=None):
    """Returns the new colours (n, 3). P, S, Q are in world space. G is `prepare(...)`; T_cache {light key: transmittance} is filled in."""
    if G is None:
        G = prepare(P, A, S, Q, prm.get("res", 112), prm.get("density", 1.0), prm.get("soft", 1))
    lit = np.broadcast_to(np.asarray(prm.get("ambient", (0.3, 0.3, 0.3)), np.float32), C.shape).copy()
    for L in lights:
        T = None
        if prm.get("shadows", True):
            key = (L["type"], tuple(np.round(L.get("dir", L.get("pos", (0, 0, 0))), 3)))
            if T_cache is not None and key in T_cache:
                T = T_cache[key]
            else:
                T = transmittance(G, L, max(1, int(prm.get("soft", 1))))
                if T_cache is not None:
                    T_cache[key] = T
        lit += irradiance(G, P, L, T, float(prm.get("wrap", 0.15)))
    lit *= np.float32(2.0 ** float(prm.get("exposure", 0.0)))
    k = float(np.clip(prm.get("response", 1.0), 0.0, 1.0))
    return (C * (1.0 - k) + C * lit * k).astype(np.float32)
