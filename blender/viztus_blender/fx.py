"""Splat effects: pure numpy, no Blender in here, so they can be tested alone.

A splat is five arrays: P (n, 3) centres, C (n, 3) colour (linear, may go above 1 = glows), A (n,) opacity,
S (n, 3) size of each ellipsoid, Q (n, 4) rotation (w, x, y, z). An effect takes the rest state and returns a new one.

  STATIC effects  : a splat that stays where it is, but lives (waves, glitch, neon ...). Animated by time.
  REVEAL effects  : `progress` 0 = nothing, 1 = all there. Run it backwards (reverse) to make the splat vanish.
  MORPH           : from one splat to another, either with a reveal effect (one vanishes while the other appears)
                    or point by point.

`prm` is a dict: amount, size (feature size in metres), speed, seed, edge (softness 0..1), glow, glow_color (rgb),
axis (unit vector), origin (3), time (seconds), progress (0..1), cells (block size in metres).
"""
import numpy as np

TAU = 2.0 * np.pi


# ---------------------------------------------------------------- helpers
def smooth(x):
    x = np.clip(x, 0.0, 1.0)
    return x * x * (3.0 - 2.0 * x)


def rnd(n, seed, k=0):
    return np.random.default_rng(int(seed) * 7919 + k).random(n, dtype=np.float32)


def sinnoise(P, f, t, seed=0):
    """A smooth, cheap vector field in -1..1 (sums of sines, moving with t). P (n, 3), f = frequency in 1/metre."""
    s = float(seed) * 1.618
    x, y, z = P[:, 0] * f, P[:, 1] * f, P[:, 2] * f
    v0 = np.sin(y * 1.3 + z * 0.7 + t * 1.1 + s) + 0.5 * np.sin(z * 2.9 - x * 1.7 - t * 1.7 + s * 2)
    v1 = np.sin(z * 1.1 + x * 0.9 - t * 0.9 + s * 3) + 0.5 * np.sin(x * 2.7 + y * 1.9 + t * 1.3 + s)
    v2 = np.sin(x * 1.2 + y * 0.8 + t * 1.3 + s * 5) + 0.5 * np.sin(y * 3.1 - z * 1.5 - t * 1.9 + s * 4)
    return np.stack([v0, v1, v2], 1).astype(np.float32) / 1.5


def noise1(P, f, seed=0):
    """A scalar noise in 0..1, still in time."""
    return 0.5 + 0.5 * sinnoise(P, f, 0.0, seed)[:, 0]


def qmul(a, b):
    w1, x1, y1, z1 = a[:, 0], a[:, 1], a[:, 2], a[:, 3]
    w2, x2, y2, z2 = b[:, 0], b[:, 1], b[:, 2], b[:, 3]
    return np.stack([w1 * w2 - x1 * x2 - y1 * y2 - z1 * z2, w1 * x2 + x1 * w2 + y1 * z2 - z1 * y2,
                     w1 * y2 - x1 * z2 + y1 * w2 + z1 * x2, w1 * z2 + x1 * y2 - y1 * x2 + z1 * w2], 1)


def rotate_about(P, centre, axis, angle):
    """Turn points about an axis through `centre`. angle: scalar or (n,). Returns (P', q) with q the same turn as quaternion."""
    axis = np.asarray(axis, np.float32)
    axis = axis / max(np.linalg.norm(axis), 1e-9)
    a = np.broadcast_to(np.asarray(angle, np.float32), (len(P),))
    c, s = np.cos(a)[:, None], np.sin(a)[:, None]
    d = P - centre
    out = d * c + np.cross(axis, d) * s + axis * (d @ axis)[:, None] * (1 - c)
    h = a * 0.5
    q = np.concatenate([np.cos(h)[:, None], np.sin(h)[:, None] * axis[None, :]], 1).astype(np.float32)
    return (out + centre).astype(np.float32), q


def frame(P, prm):
    """Useful numbers about the splat: centre, size, the position along the axis (0..1) and distance from the origin (0..1)."""
    lo, hi = np.percentile(P, 0.5, axis=0), np.percentile(P, 99.5, axis=0)
    size = np.maximum(hi - lo, 1e-3)
    ax = np.asarray(prm.get("axis", (0, 0, 1)), np.float32)
    ax = ax / max(np.linalg.norm(ax), 1e-9)
    along = P @ ax
    a0, a1 = np.percentile(along, [0.5, 99.5])
    u = np.clip((along - a0) / max(a1 - a0, 1e-6), 0, 1)
    org = np.asarray(prm.get("origin", (lo + hi) * 0.5), np.float32)
    dist = np.linalg.norm(P - org, axis=1)
    d1 = np.percentile(dist, 99.5)
    return {"lo": lo, "hi": hi, "size": size, "centre": (lo + hi) * 0.5, "u": u, "ax": ax, "org": org,
            "d": np.clip(dist / max(d1, 1e-6), 0, 1), "diag": float(np.linalg.norm(size))}


def glow_add(C, mask, prm, tint=None):
    col = np.asarray(tint if tint is not None else prm.get("glow_color", (1.0, 0.5, 0.1)), np.float32)
    return C + (mask * float(prm.get("glow", 2.0)))[:, None] * col[None, :]


def stage(prm, f):
    """Per-point appearance 0..1 from the front order f (0..1) and the progress: the soft edge is prm['edge']."""
    w = max(float(prm.get("edge", 0.25)), 0.02)
    p = float(np.clip(prm.get("progress", 1.0), 0, 1))
    return np.clip((p * (1.0 + w) - f) / w, 0.0, 1.0)



# ---------------------------------------------------------------- colour and normal helpers
def hue_sat(C, hue, sat):
    """Turn the hue (in turns; scalar or (n,)) and scale the saturation of linear colours."""
    h = np.broadcast_to(np.asarray(hue, np.float32), (len(C),)) * TAU
    c, s = np.cos(h)[:, None], np.sin(h)[:, None]
    k = np.float32(1.0 / np.sqrt(3.0)) * np.ones(3, np.float32)
    out = C * c + np.cross(k, C) * s + k[None, :] * (C @ k)[:, None] * (1 - c)
    y = (C @ np.array([0.2126, 0.7152, 0.0722], np.float32))[:, None]
    sat = np.asarray(sat, np.float32)
    sat = sat[:, None] if sat.ndim else sat
    return np.maximum(y + (out - y) * sat, 0.0).astype(np.float32)


RAMPS = {
    "SPECTRUM": [(0.0, (0.02, 0.05, 0.6)), (0.25, (0.02, 0.6, 0.8)), (0.5, (0.1, 0.8, 0.1)), (0.75, (0.9, 0.7, 0.02)), (1.0, (0.85, 0.05, 0.02))],
    "FIRE": [(0.0, (0.02, 0.0, 0.0)), (0.35, (0.7, 0.05, 0.0)), (0.7, (1.0, 0.45, 0.02)), (1.0, (1.0, 0.95, 0.6))],
    "ICE": [(0.0, (0.02, 0.03, 0.2)), (0.5, (0.1, 0.4, 0.9)), (1.0, (0.85, 0.95, 1.0))],
    "MONO": [(0.0, (0.02, 0.02, 0.02)), (1.0, (1.0, 1.0, 1.0))],
}


def ramp(t, name):
    pts = RAMPS.get(name, RAMPS["SPECTRUM"])
    xs = [p[0] for p in pts]
    return np.stack([np.interp(t, xs, [p[1][i] for p in pts]) for i in range(3)], 1).astype(np.float32)


def tri(x):
    """A triangle wave 0..1..0, so a scrolling ramp has no seam."""
    return 1.0 - np.abs(2.0 * (x - np.floor(x)) - 1.0)


def normals(S, Q):
    """The direction a splat faces: its shortest axis, as a unit vector (n, 3). The sign is arbitrary."""
    q = Q / np.maximum(np.linalg.norm(Q, axis=1, keepdims=True), 1e-9)
    w, x, y, z = q[:, 0], q[:, 1], q[:, 2], q[:, 3]
    c0 = np.stack([1 - 2 * (y * y + z * z), 2 * (x * y + w * z), 2 * (x * z - w * y)], 1)
    c1 = np.stack([2 * (x * y - w * z), 1 - 2 * (x * x + z * z), 2 * (y * z + w * x)], 1)
    c2 = np.stack([2 * (x * z + w * y), 2 * (y * z - w * x), 1 - 2 * (x * x + y * y)], 1)
    i = np.argmin(S, axis=1)[:, None]
    n = np.where(i == 0, c0, np.where(i == 1, c1, c2))
    return n.astype(np.float32)


def _mix(C, target, k):
    k = float(np.clip(k, 0.0, 1.0))
    return (C * (1 - k) + target * k).astype(np.float32)


# ---------------------------------------------------------------- STATIC effects
def s_ripple(P, C, A, S, Q, prm):
    """Rings run out from the origin and lift the splat."""
    F = frame(P, prm)
    k, t = float(prm["amount"]), float(prm["time"])
    ph = F["d"] * F["diag"] / max(prm["size"], 1e-3) * TAU - t * prm["speed"] * TAU
    off = np.sin(ph) * k * 0.15 * prm["size"] * np.exp(-F["d"] * 1.5)
    return P + off[:, None] * F["ax"][None, :], C, A, S, Q


def s_turbulence(P, C, A, S, Q, prm):
    """The whole scene trembles and flows like heat haze."""
    v = sinnoise(P, 1.0 / max(prm["size"], 1e-3), prm["time"] * prm["speed"], prm["seed"])
    return P + v * float(prm["amount"]) * 0.25 * prm["size"], C, A, S, Q


def s_glitch(P, C, A, S, Q, prm):
    """Bands of the scene slip sideways, flicker and split in colour, in bursts."""
    F = frame(P, prm)
    n = len(P)
    bands = np.floor(F["u"] * (12 + 40 * prm["size"] / max(prm["size"], 1e-3)))
    tick = np.floor(prm["time"] * prm["speed"] * 8.0)
    h = (np.sin(bands * 12.9898 + tick * 78.233 + prm["seed"]) * 43758.5453) % 1.0
    on = h > (1.0 - 0.35 * float(prm["amount"]) - 0.05)
    side = np.cross(F["ax"], (0, 0, 1) if abs(F["ax"][2]) < 0.9 else (1, 0, 0)).astype(np.float32)
    side /= np.linalg.norm(side)
    sh = (h * 2 - 1) * prm["size"] * 0.4 * float(prm["amount"]) * on
    P2 = P + sh[:, None] * side[None, :]
    C2 = C.copy()
    C2[on, 0] *= 1.0 + 2.0 * float(prm["amount"])
    C2[on, 2] *= 0.6
    A2 = np.where(on & (h > 0.97), 0.0, A)
    return P2.astype(np.float32), C2, A2.astype(np.float32), S, Q


def s_points(P, C, A, S, Q, prm):
    """Every splat shrinks to a bright dot: the scene as a point cloud."""
    k = float(np.clip(prm["amount"], 0, 1))
    dot = float(np.median(S.max(axis=1))) * 0.3
    S2 = S * (1 - k) + np.full_like(S, dot) * k
    return P, C * (1 + 0.5 * k), np.maximum(A, k * 0.9), S2, Q


def s_voxels(P, C, A, S, Q, prm):
    """Positions snap to a grid and every splat becomes a round block."""
    cell = max(prm["cells"], 1e-3)
    k = float(np.clip(prm["amount"], 0, 1))
    G = (np.floor(P / cell) + 0.5) * cell
    P2 = P * (1 - k) + G * k
    S2 = S * (1 - k) + np.full_like(S, cell * 0.28) * k
    return P2.astype(np.float32), C, A, S2.astype(np.float32), Q


def s_twist(P, C, A, S, Q, prm):
    """The splat is wrung around its axis, more the higher up it is, and slowly swings."""
    F = frame(P, prm)
    ang = (F["u"] - 0.5) * TAU * float(prm["amount"]) * 0.5 * (1 + 0.5 * np.sin(prm["time"] * prm["speed"]))
    P2, q = rotate_about(P, F["centre"], F["ax"], ang)
    return P2, C, A, S, qmul(q, Q).astype(np.float32)


def s_pulse(P, C, A, S, Q, prm):
    """The splat breathes: it swells and falls back from the origin, in waves."""
    F = frame(P, prm)
    ph = np.sin(prm["time"] * prm["speed"] * TAU * 0.5 - F["d"] * 2.0)
    k = 1.0 + float(prm["amount"]) * 0.15 * ph
    return (F["org"] + (P - F["org"]) * k[:, None]).astype(np.float32), C, A, S * (1 + 0.2 * float(prm["amount"]) * ph)[:, None], Q


def s_float(P, C, A, S, Q, prm):
    """Each splat drifts on its own, like dust in a sunbeam."""
    n = len(P)
    r1, r2, r3 = rnd(n, prm["seed"], 1), rnd(n, prm["seed"], 2), rnd(n, prm["seed"], 3)
    t = prm["time"] * prm["speed"]
    a = float(prm["amount"]) * 0.12 * prm["size"]
    d = np.stack([np.sin(t * (0.6 + r1) + r2 * TAU), np.cos(t * (0.5 + r2) + r3 * TAU), np.sin(t * (0.8 + r3) + r1 * TAU)], 1)
    return (P + d * a).astype(np.float32), C, A, S, Q


def s_neon(P, C, A, S, Q, prm):
    """The scene turns to neon: a colour sweep along the axis, glowing, with a bright band that travels."""
    F = frame(P, prm)
    k = float(np.clip(prm["amount"], 0, 1))
    t = prm["time"] * prm["speed"] * 0.25
    ph = (F["u"] + t) % 1.0
    ramp = np.stack([0.5 + 0.5 * np.cos(TAU * (ph + 0.00)), 0.5 + 0.5 * np.cos(TAU * (ph + 0.33)), 0.5 + 0.5 * np.cos(TAU * (ph + 0.67))], 1).astype(np.float32)
    lum = (C @ np.array([0.2126, 0.7152, 0.0722], np.float32))[:, None]
    band = np.exp(-(((F["u"] - (t % 1.0) + 0.5) % 1.0 - 0.5) / 0.06) ** 2)
    C2 = C * (1 - k) + (ramp * (0.3 + 1.7 * lum) * (1.0 + float(prm["glow"]) * band[:, None])) * k
    return P, C2.astype(np.float32), A, S, Q


def s_hologram(P, C, A, S, Q, prm):
    """A blue hologram: scanlines run up the scene, it flickers and shivers sideways."""
    F = frame(P, prm)
    k = float(np.clip(prm["amount"], 0, 1))
    t = prm["time"] * prm["speed"]
    lines = 0.5 + 0.5 * np.sin((F["u"] * F["diag"] / max(prm["size"], 1e-3) * 8.0 - t * 2.0) * TAU)
    flick = 0.85 + 0.15 * np.sin(t * 37.0) * np.sin(t * 11.0)
    lum = (C @ np.array([0.2126, 0.7152, 0.0722], np.float32))[:, None]
    tint = np.array([0.15, 0.75, 1.0], np.float32)[None, :] * (0.4 + 1.6 * lum)
    C2 = C * (1 - k) + tint * (0.5 + 0.8 * lines[:, None]) * flick * k
    A2 = A * (1 - k) + A * (0.35 + 0.65 * lines) * k
    shiver = (np.floor(F["u"] * 60.0 + np.floor(t * 10.0) * 7.0) % 7 == 0) * 0.02 * prm["size"] * k
    side = np.cross(F["ax"], (0, 0, 1) if abs(F["ax"][2]) < 0.9 else (1, 0, 0)).astype(np.float32)
    side /= np.linalg.norm(side)
    return (P + shiver[:, None] * side[None, :]).astype(np.float32), C2.astype(np.float32), A2.astype(np.float32), S, Q



# --- the "look" effects (what a point cloud viewer shows: colour by height, distance, normals; clip; grade; simplify; clean)
def s_height(P, C, A, S, Q, prm):
    """Colour by height (or along the chosen direction), like a scalar shader in a point cloud viewer."""
    F = frame(P, prm)
    t = tri(F["u"] + float(prm["time"]) * float(prm["speed"]) * 0.05)
    return P, _mix(C, ramp(t, prm.get("ramp", "SPECTRUM")), prm["amount"]), A, S, Q


def s_depth(P, C, A, S, Q, prm):
    """Colour by distance from the origin: rings of colour that can travel."""
    F = frame(P, prm)
    t = tri(F["d"] * 1.0 + float(prm["time"]) * float(prm["speed"]) * 0.05)
    return P, _mix(C, ramp(t, prm.get("ramp", "SPECTRUM")), prm["amount"]), A, S, Q


def s_normals(P, C, A, S, Q, prm):
    """Colour by which way each splat faces (the normal map look)."""
    n = np.abs(normals(S, Q))
    return P, _mix(C, np.clip(n * 0.9 + 0.1, 0, 1), prm["amount"]), A, S, Q


def s_clip(P, C, A, S, Q, prm):
    """Cut the splat with a box (an object you move and scale), keeping what is inside - or outside. The cut can glow."""
    m = prm.get("clip_m")
    if m is None:
        F = frame(P, prm)
        half = np.maximum(F["size"] * 0.5 * max(float(prm["amount"]), 0.05), 1e-4)
        u = (P - F["centre"]) / half
    else:
        m = np.asarray(m, np.float32)
        u = P @ m[:3, :3].T + m[:3, 3]
    r = np.max(np.abs(u), axis=1)
    w = max(float(prm.get("edge", 0.25)), 0.02) * 0.25
    inside = 1.0 - smooth((r - 1.0) / w + 0.5) if not prm.get("invert") else smooth((r - 1.0) / w + 0.5)
    rim = np.exp(-(((r - 1.0) / (w * 1.5)) ** 2))
    keep = inside > 0.002
    C = glow_add(C, rim * (inside > 0.01), prm) if float(prm.get("glow", 0)) > 0 else C
    return P[keep], C[keep], (A * inside)[keep], (S * (0.3 + 0.7 * inside)[:, None])[keep], Q[keep]


def s_grade(P, C, A, S, Q, prm):
    """Colour grade: exposure, contrast, hue and saturation."""
    C = C * np.float32(2.0 ** float(prm.get("exposure", 0.0)))
    k = float(prm.get("contrast", 1.0))
    C = np.maximum((C - 0.18) * k + 0.18, 0.0)
    return P, hue_sat(C, float(prm.get("hue", 0.0)), 1.0 + float(prm.get("sat", 0.0))), A, S, Q


def s_simplify(P, C, A, S, Q, prm):
    """Keep only a share of the splats and make those bigger: a light version for fast work."""
    keep = float(np.clip(prm.get("keep", 0.25), 0.005, 1.0))
    m = rnd(len(P), prm["seed"], 3) < keep
    f = np.float32((1.0 / keep) ** (1.0 / 3.0))
    return P[m], C[m], A[m], S[m] * f, Q[m]


def s_cleanup(P, C, A, S, Q, prm):
    """Remove floaters: splats alone in space (fewer than `min_count` neighbours in their cell), too big, or almost invisible."""
    cell = max(float(prm["cells"]), 1e-3)
    ijk = np.floor((P - P.min(0)) / cell).astype(np.int64)
    dims = ijk.max(0) + 1
    flat = (ijk[:, 0] * dims[1] + ijk[:, 1]) * dims[2] + ijk[:, 2]
    _, inv, cnt = np.unique(flat, return_inverse=True, return_counts=True)
    keep = (cnt[inv] >= int(prm.get("min_count", 4))) & (S.max(1) <= float(prm["size"])) & (A > 0.02)
    return P[keep], C[keep], A[keep], S[keep], Q[keep]


# ---------------------------------------------------------------- REVEAL effects (progress 0 -> 1)
def r_radial(P, C, A, S, Q, prm):
    """A sphere grows out of the origin; the splat is there inside it. A glowing edge runs along the front."""
    F = frame(P, prm)
    q = stage(prm, F["d"])
    edge = np.sin(q * np.pi) * ((q > 0) & (q < 1))
    return P, glow_add(C, edge, prm), A * smooth(q * 3.0), S * smooth(q)[:, None] ** 0.5, Q


def r_wipe(P, C, A, S, Q, prm):
    """A flat front sweeps along the axis. Behind it, the splat pops into being."""
    F = frame(P, prm)
    q = stage(prm, F["u"])
    edge = np.sin(q * np.pi) * ((q > 0) & (q < 1))
    pop = smooth(q) * (1 + 0.4 * np.sin(q * np.pi))
    return P, glow_add(C, edge, prm), A * smooth(q * 4.0), S * pop[:, None], Q


def r_dissolve(P, C, A, S, Q, prm):
    """The splat appears in random patches, like a dissolve. Embers glow where it is turning on."""
    n = len(P)
    F = frame(P, prm)
    f = 0.65 * noise1(P, 1.0 / max(prm["size"], 1e-3), prm["seed"]) + 0.35 * rnd(n, prm["seed"])
    f = (f - f.min()) / max(np.ptp(f), 1e-6)
    q = stage(prm, f)
    edge = np.sin(q * np.pi) * ((q > 0) & (q < 1))
    return P, glow_add(C, edge, prm), A * (q > 0.02), S * smooth(q)[:, None], Q


def r_points(P, C, A, S, Q, prm):
    """First the front shows a cloud of bright points, then each point swells into its full splat."""
    F = frame(P, prm)
    q = stage(prm, F["d"] ** 0.9)
    dot = float(np.median(S.max(axis=1))) * 0.3
    grow = smooth((q - 0.35) / 0.65)
    S2 = np.full_like(S, dot) * (1 - grow)[:, None] + S * grow[:, None]
    bright = 1.0 + 0.5 * float(prm["glow"]) * (1 - grow) * (q > 0)
    return P, C * bright[:, None], A * (q > 0.01), S2 * (q > 0)[:, None], Q


def r_assemble(P, C, A, S, Q, prm):
    """The splat is built from scattered particles that fly home from every direction."""
    n = len(P)
    F = frame(P, prm)
    q = stage(prm, 0.7 * F["u"] + 0.3 * rnd(n, prm["seed"], 5))
    v = np.stack([rnd(n, prm["seed"], 7), rnd(n, prm["seed"], 8), rnd(n, prm["seed"], 9)], 1) * 2 - 1
    far = float(prm["amount"]) * 1.2 * prm["size"] * (0.4 + rnd(n, prm["seed"], 10))
    e = (1 - smooth(q)) ** 2
    P2 = P + v * far[:, None] * e[:, None]
    return P2.astype(np.float32), C, A * smooth(q * 5.0), S * (0.3 + 0.7 * smooth(q))[:, None], Q


def r_dust(P, C, A, S, Q, prm):
    """The splat is carried off, or arrives, as dust on the wind: top first along the axis, shrinking as it goes."""
    n = len(P)
    F = frame(P, prm)
    q = stage(prm, 1.0 - F["u"] + 0.05 * rnd(n, prm["seed"]))
    wind = (-F["ax"] * 0.6 + np.array([1.0, 0.3, 0.0], np.float32) * 0.8)
    turb = sinnoise(P, 1.0 / max(prm["size"], 1e-3), prm["time"] * prm["speed"], prm["seed"])
    k = (1 - q) ** 1.5
    P2 = P + (wind[None, :] + turb) * (float(prm["amount"]) * 1.5 * prm["size"]) * k[:, None] * (0.5 + rnd(n, prm["seed"], 3))[:, None]
    return P2.astype(np.float32), C, A * smooth(q * 2.0), S * (0.15 + 0.85 * smooth(q))[:, None], Q


def r_rain(P, C, A, S, Q, prm):
    """The splat falls into place from above, floor first, with a little bounce."""
    n = len(P)
    F = frame(P, prm)
    q = stage(prm, 0.6 * F["u"] + 0.4 * rnd(n, prm["seed"], 11))
    e = 1 - q
    bounce = np.where(q < 1, e * e * (1 - 0.25 * np.sin(q * 9.0) * (q > 0.6)), 0.0)
    drop = float(prm["amount"]) * 1.5 * F["size"][2] * bounce
    P2 = P + F["ax"][None, :] * drop[:, None]
    return P2.astype(np.float32), C, A * (q > 0.0), S * smooth(q * 2.0)[:, None], Q


def r_vortex(P, C, A, S, Q, prm):
    """The splat spins in from a whirlwind around the axis, tightening as it settles."""
    F = frame(P, prm)
    q = stage(prm, F["d"] * 0.7 + 0.3 * F["u"])
    e = (1 - smooth(q)) ** 1.5
    ang = e * TAU * 1.5 * float(prm["amount"]) * 2.0
    P2, rq = rotate_about(P, F["org"], F["ax"], ang)
    P2 = F["org"] + (P2 - F["org"]) * (1 + 0.6 * e)[:, None]
    return P2.astype(np.float32), C, A * smooth(q * 3.0), S * (0.2 + 0.8 * smooth(q))[:, None], qmul(rq, Q).astype(np.float32)


def r_plasma(P, C, A, S, Q, prm):
    """A burning front: the splat comes out of white-hot plasma that cools through yellow and red into its own colours."""
    n = len(P)
    F = frame(P, prm)
    f = 0.75 * F["u"] + 0.25 * noise1(P, 1.0 / max(prm["size"], 1e-3), prm["seed"])
    f = (f - f.min()) / max(np.ptp(f), 1e-6)
    q = stage(prm, f)
    heat = 1.0 - smooth(q)
    ramp = np.stack([np.clip(heat * 3.0, 0, 1.5), np.clip(heat * 3.0 - 0.7, 0, 1.2), np.clip(heat * 3.0 - 1.9, 0, 1.0)], 1)
    hot = ramp * (1.0 + 6.0 * heat[:, None]) * float(prm["glow"]) * 0.5
    mix = smooth((q - 0.5) / 0.5)[:, None]
    C2 = hot * (1 - mix) + C * mix
    live = (q > 0)
    return P, np.where(live[:, None], C2, C).astype(np.float32), A * (q > 0.01), S * (1 + 0.8 * heat * live)[:, None] * smooth(q * 4.0)[:, None], Q


def r_blocks(P, C, A, S, Q, prm):
    """The splat is switched on block by block, in a digital flicker, with cyan glitch before each block settles."""
    cell = max(prm["cells"], 1e-3)
    g = np.floor(P / cell).astype(np.int64)
    h = (np.sin(g[:, 0] * 12.9898 + g[:, 1] * 78.233 + g[:, 2] * 37.719 + prm["seed"]) * 43758.5453) % 1.0
    q = stage(prm, h.astype(np.float32))
    tick = np.floor(prm["time"] * prm["speed"] * 12.0)
    flick = ((np.sin(g[:, 0] * 3.1 + g[:, 1] * 5.3 + tick) * 9973.1) % 1.0) > 0.5
    ing = (q > 0) & (q < 1)
    C2 = np.where(ing[:, None], np.array([0.1, 1.0, 1.0], np.float32)[None, :] * (1 + float(prm["glow"])), C)
    vis = (q >= 1) | (ing & flick)
    return P, C2.astype(np.float32), A * vis, S, Q


def _roundish(S, k):
    """k = 0 leaves the shape, 1 makes every splat a round point of the same volume (k may be (n,))."""
    k = np.asarray(k, np.float32)
    k = k[:, None] if k.ndim else k
    m = np.cbrt(np.prod(np.maximum(S, 1e-9), axis=1, keepdims=True))
    return (S * (1 - k) + m * k).astype(np.float32)


def r_grow(P, C, A, S, Q, prm):
    """The splat grows out of the origin (or along a direction) behind a ragged, glowing front. Splats at the front are small and round."""
    F = frame(P, prm)
    f = F["u"] if prm.get("directional") else F["d"]
    nz = noise1(P, 1.0 / max(prm["size"], 1e-3), prm["seed"])
    f = np.clip(f + (nz - 0.5) * float(prm["amount"]) * 0.35, 0, 1)
    q = stage(prm, f)
    front = np.sin(q * np.pi) * ((q > 0) & (q < 1))
    near = (1.0 - smooth(q)) * (q > 0)
    sh = 1.0 - float(prm.get("shrink", 0.5)) * near
    S2 = _roundish(S, float(prm.get("roundness", 0.6)) * near) * sh[:, None]
    disp = sinnoise(P, 1.0 / max(prm["size"], 1e-3), float(prm["time"]) * float(prm["speed"]), prm["seed"]) * (front * float(prm.get("displace", 0.3)) * prm["size"] * 0.3)[:, None]
    g = front ** max(float(prm.get("falloff", 2.0)), 0.1)
    C2 = hue_sat(C, float(prm.get("hue", 0.0)) * front, 1.0 + float(prm.get("sat", 0.0)) * front) if (prm.get("hue") or prm.get("sat")) else C
    return (P + disp).astype(np.float32), glow_add(C2, g, prm), A * smooth(q * 4.0), S2, Q


def r_attract(P, C, A, S, Q, prm):
    """Every splat is pulled into the origin object, one after the other: a wave. They shrink, turn into round points and change hue on the way.
    (Run forward the splat appears out of the origin; with Vanish it is sucked in.)"""
    n = len(P)
    F = frame(P, prm)
    a = 1.0 - float(np.clip(prm.get("progress", 1.0), 0, 1))
    spread, dinf = max(float(prm.get("edge", 0.4)), 0.02), float(prm.get("dist_inf", 0.5))
    delay = 0.7 * (spread * rnd(n, prm["seed"], 5) + dinf * F["d"]) / (spread + dinf + 1e-6)
    lp = np.clip((a - delay) / 0.3, 0.0, 1.0)
    e = lp ** max(float(prm.get("ease", 2.0)), 0.1)
    org = F["org"]
    wob = sinnoise(P, 1.0 / max(prm["size"], 1e-3), float(prm["time"]) * float(prm["speed"]), prm["seed"]) * (np.sin(lp * np.pi) * float(prm["amount"]) * prm["size"] * 0.5)[:, None]
    P2 = P + (org - P) * e[:, None] + wob
    S2 = _roundish(S, float(prm.get("roundness", 0.7)) * lp) * (1.0 - float(prm.get("shrink", 0.8)) * e)[:, None]
    C2 = hue_sat(C, float(prm.get("hue", 0.25)) * e, 1.0 + float(prm.get("sat", 0.5)) * e)
    C2 = glow_add(C2, smooth(lp) * (lp < 1.0), prm)
    return P2.astype(np.float32), C2, A * (lp < 0.999), S2, Q


STATIC = {
    "RIPPLE": ("Ripple", "Ringar rinner ut från mitten", s_ripple),
    "TURBULENCE": ("Turbulence", "Hela scenen darrar som värmedis", s_turbulence),
    "GLITCH": ("Glitch", "Band glider i sidled och splittras i färg", s_glitch),
    "POINTS": ("Point cloud", "Varje splat blir en liten punkt", s_points),
    "VOXELS": ("Voxel blocks", "Allt snäpps till ett rutnät av block", s_voxels),
    "TWIST": ("Twist", "Scenen vrids runt sin axel", s_twist),
    "PULSE": ("Breathe", "Scenen andas ut och in i vågor", s_pulse),
    "FLOAT": ("Dust motes", "Varje splat svävar för sig", s_float),
    "NEON": ("Neon", "Neonfärger som sveper, med ett glödande band", s_neon),
    "HOLOGRAM": ("Hologram", "Blått hologram med scanlines och flimmer", s_hologram),
    "HEIGHT": ("Height colours", "Färg efter höjd (eller vald riktning), som en punktmolnsvisare", s_height),
    "DEPTH": ("Distance colours", "Färgringar efter avstånd från mitten, kan vandra", s_depth),
    "NORMALS": ("Normals", "Färg efter vilket håll varje splat vetter åt", s_normals),
    "CLIP": ("Clip box", "Klipp med en låda du flyttar och skalar, med glödande snitt", s_clip),
    "GRADE": ("Colour grade", "Exponering, kontrast, nyans och mättnad", s_grade),
    "SIMPLIFY": ("Simplify", "Färre men större splats för snabbt arbete", s_simplify),
    "CLEANUP": ("Remove floaters", "Tar bort lösa fläckar, jättesplats och nästan osynliga", s_cleanup),
}
REVEAL = {
    "RADIAL": ("Radial sweep", "En sfär växer ut från mitten", r_radial),
    "WIPE": ("Directional wipe", "En front sveper längs en axel", r_wipe),
    "DISSOLVE": ("Dissolve", "Splatten tänds i slumpmässiga fläckar", r_dissolve),
    "POINTS": ("Points to splat", "Punkter som sväller till splats", r_points),
    "ASSEMBLE": ("Assemble", "Byggs av spridda partiklar", r_assemble),
    "DUST": ("Dust", "Blåser bort eller in som damm", r_dust),
    "RAIN": ("Rain down", "Faller på plats ovanifrån", r_rain),
    "VORTEX": ("Vortex", "Virvlar in runt en axel", r_vortex),
    "PLASMA": ("Plasma burn", "Glödhet front som svalnar", r_plasma),
    "BLOCKS": ("Digital blocks", "Block för block med glitch", r_blocks),
    "GROW": ("Grow (ragged front)", "Växer fram bakom en ojämn glödkant, strålformad eller längs en riktning", r_grow),
    "ATTRACT": ("Attract to target", "Varje splat sugs in i ett mål, en efter en, med nyansskifte", r_attract),
}


# ---------------------------------------------------------------- the entry points
def apply_effect(kind, name, rest, prm):
    """rest = (P, C, A, S, Q). Returns the same five arrays. For REVEAL, prm['reverse'] runs it backwards (a vanish)."""
    P, C, A, S, Q = rest
    p = dict(prm)
    if kind == "REVEAL":
        pr = float(np.clip(p.get("progress", 1.0), 0, 1))
        p["progress"] = 1.0 - pr if p.get("reverse") else pr
        if p["progress"] >= 1.0 and not p.get("keep_at_full"):
            return rest
        fn = REVEAL[name][2]
    else:
        fn = STATIC[name][2]
    out = fn(P, C, A, S, Q, p)
    return tuple(np.ascontiguousarray(x, dtype=np.float32) for x in out)


def morton(P, lo, hi):
    """A 3D Z-order key: points close in space get close keys. 10 bits per axis."""
    u = np.clip((P - lo) / np.maximum(hi - lo, 1e-9), 0, 0.999999)
    i = (u * 1023).astype(np.uint32)

    def spread(v):
        v = (v | (v << 16)) & 0x030000FF
        v = (v | (v << 8)) & 0x0300F00F
        v = (v | (v << 4)) & 0x030C30C3
        v = (v | (v << 2)) & 0x09249249
        return v
    return spread(i[:, 0]) | (spread(i[:, 1]) << 1) | (spread(i[:, 2]) << 2)


def morph_points(a, b, t, prm):
    """Point by point from splat a to splat b, both (P, C, A, S, Q) in the same space. Points are paired in Z-order,
    so neighbours travel together. t: 0 = a, 1 = b. A little swirl and noise in the middle keep it alive."""
    n = max(len(a[0]), len(b[0]))
    allp = np.concatenate([a[0], b[0]])
    lo, hi = np.percentile(allp, 0.5, axis=0), np.percentile(allp, 99.5, axis=0)

    def ordered(s):
        o = np.argsort(morton(s[0], lo, hi), kind="stable")
        idx = o[np.minimum((np.arange(n) * len(o)) // n, len(o) - 1)]
        return tuple(x[idx] for x in s)
    A_, B_ = ordered(a), ordered(b)
    t = float(np.clip(t, 0, 1))
    e = smooth(t)
    r = rnd(n, prm.get("seed", 0), 21)
    # the points leave at slightly different times
    loc = np.clip((e * 1.3 - r * 0.3), 0, 1)
    loc = smooth(loc)[:, None]
    mid = np.sin(loc[:, 0] * np.pi)[:, None]
    P = A_[0] * (1 - loc) + B_[0] * loc
    sw = sinnoise(P, 1.0 / max(prm.get("size", 1.0), 1e-3), prm.get("time", 0.0) * prm.get("speed", 1.0), prm.get("seed", 0))
    P = P + sw * mid * float(prm.get("amount", 0.5)) * 0.4 * prm.get("size", 1.0)
    C = A_[1] * (1 - loc) + B_[1] * loc + mid * float(prm.get("glow", 2.0)) * 0.1
    Op = A_[2] * (1 - loc[:, 0]) + B_[2] * loc[:, 0]
    S = A_[3] * (1 - loc) + B_[3] * loc
    # rotations: shortest way, then blend and normalise
    qa, qb = A_[4], B_[4]
    sgn = np.sign(np.sum(qa * qb, axis=1, keepdims=True))
    sgn[sgn == 0] = 1
    Qm = qa * (1 - loc) + qb * sgn * loc
    Qm /= np.maximum(np.linalg.norm(Qm, axis=1, keepdims=True), 1e-9)
    return tuple(np.ascontiguousarray(x, dtype=np.float32) for x in (P, C, Op, S, Qm))


def concat(a, b):
    return tuple(np.concatenate([x, y]) for x, y in zip(a, b))
