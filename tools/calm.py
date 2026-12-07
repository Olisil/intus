"""
Calmer plain surfaces.

A painted wall or a ceiling has nothing for the training to hold on to. It is built from fairly large, soft
gaussians, and each of them is free to take a slightly different hue from every side it was filmed from: the
camera's white balance and exposure drift as it turns to a window and away, and nothing in a plain surface pins
the colour down. In the tour this shows as pastel blotches (pink, green, blue) that also shift as you move.
Textured things (a wooden floor, a picture, a rug) are built from many small gaussians and do not have the problem.

So this works on the larger gaussians only:
- each one is looked at from the camera positions that could really see it (a line of sight through the splat's
  own density; the cameras in the next room do not count), with every position's own exposure and white balance
  taken out first;
- its hue is evened out with the gaussians lying in the same surface around it, but only with those of nearly the
  same colour, so the edge between a wall and a moulding, a picture or a stove stays sharp;
- from then on it shows that one hue from every side. Its brightness is left exactly as trained, from every side:
  the light and shade of the room, the shadow behind a sofa and the gleam of a window in a glossy surface stay
  (a gleam without hue, as the light's own).

A thin wall between two rooms is often one sheet of gaussians, mint from one room and white from the other. The two
faces are therefore kept apart all the way: seen, evened out and written back as two hues, one per side.

numpy and scipy only. Works on the PLY's own fields, in any frame (cams and up in the same frame as the splat).
"""
from __future__ import annotations

import time

import numpy as np
from scipy.spatial import cKDTree

C0 = 0.2820948
C1 = 0.4886025119029199
C2 = (1.0925484305920792, -1.0925484305920792, 0.31539156525252005, -1.0925484305920792, 0.5462742152960396)
C3 = (-0.5900435899266435, 2.890611442640554, -0.4570457994644658, 0.3731763325901154, -0.4570457994644658,
      1.445305721320277, -0.5900435899266435)
YW = np.array([0.299, 0.587, 0.114])        # brightness of a colour


def basis(d: np.ndarray, n: int) -> np.ndarray:
    """the view-dependent part's basis (spherical harmonics, degrees 1 to 3) for unit directions d (..., 3), first n"""
    x, y, z = d[..., 0], d[..., 1], d[..., 2]
    xx, yy, zz, xy, yz, xz = x * x, y * y, z * z, x * y, y * z, x * z
    b = [-C1 * y, C1 * z, -C1 * x,
         C2[0] * xy, C2[1] * yz, C2[2] * (2 * zz - xx - yy), C2[3] * xz, C2[4] * (xx - yy),
         C3[0] * y * (3 * xx - yy), C3[1] * xy * z, C3[2] * y * (4 * zz - xx - yy), C3[3] * z * (2 * zz - 3 * xx - 3 * yy),
         C3[4] * x * (4 * zz - xx - yy), C3[5] * z * (xx - yy), C3[6] * x * (xx - 3 * yy)]
    return np.stack(b[:n], -1)


def mats(q: np.ndarray) -> np.ndarray:
    """rotation matrices of quaternions (w, x, y, z)"""
    q = q / np.maximum(np.linalg.norm(q, axis=1, keepdims=True), 1e-12)
    w, x, y, z = q.T
    return np.stack([np.stack([1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)], 1),
                     np.stack([2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)], 1),
                     np.stack([2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)], 1)], 1)


def density(P, op, S, Q, cell: float = 0.04, seed: int = 0):
    """How many opaque sheets a line crosses per metre, in a grid over the whole splat. Every gaussian is spread
    over the cells it covers, weighted by its opacity times its area."""
    lo = P.min(0) - 0.2
    n = np.ceil((P.max(0) + 0.2 - lo) / cell).astype(int)
    grid = np.zeros(n, np.float32)
    ss = np.sort(S, 1)
    mass = (op * 2 * np.pi * ss[:, 1] * ss[:, 2]).astype(np.float32)
    k = np.clip(np.ceil(4 * ss[:, 1] * ss[:, 2] / cell ** 2).astype(int), 1, 32)
    one = k == 1
    np.add.at(grid, tuple(np.floor((P[one] - lo) / cell).astype(int).T), mass[one])
    big = np.nonzero(~one)[0]
    if len(big):
        rng = np.random.default_rng(seed)
        R = mats(Q[big])
        for j in range(1, 33):                                       # the j-th sample of every gaussian that has one
            m = k[big] >= j
            if not m.any():
                break
            b = big[m]
            p = P[b] + np.einsum("nij,nj->ni", R[m], rng.standard_normal((len(b), 3)) * S[b])
            i3 = np.floor((p - lo) / cell).astype(int)
            ok = np.all((i3 >= 0) & (i3 < n), 1)
            np.add.at(grid, tuple(i3[ok].T), (mass[b] / k[b])[ok])
    grid /= cell ** 3
    return grid, lo, cell


def seen(P, N, dc, rest, cams, grid, lo, cell, *, up, far=5.5, storey=1.3, pick=32, skip=0.08, clear=0.6, face=0.3,
         deep=3.0, chunk=20000):
    """Each gaussian as the cameras saw it. Of the camera positions within `far` metres on its own storey that look
    at it at least a little from the front or the back (`face`), `pick` are tried, and a line is walked from the
    gaussian to each through the density grid. On each side, the positions with the clearest line count (within
    `clear` sheets of the clearest; never through more than `deep`).
    Returns per pair: the camera (n, pick), whether it saw (n, pick), from the side the normal points to (n, pick),
    the colour it saw (n, pick, 3)."""
    tree = cKDTree(cams)
    per = rest.shape[2]
    K = min(240, len(cams))
    shape = np.array(grid.shape)
    rng = np.random.default_rng(3)
    pc = np.zeros((len(P), pick), np.int32)
    pv = np.zeros((len(P), pick), bool)
    pside = np.zeros((len(P), pick), bool)
    pcol = np.zeros((len(P), pick, 3), np.float32)
    for a in range(0, len(P), chunk):
        p = P[a:a + chunk]
        m = len(p)
        dist, j = tree.query(p, k=K, distance_upper_bound=far)
        if K == 1:
            dist, j = dist[:, None], j[:, None]
        ok = np.isfinite(dist) & (dist > 0.5)
        j[~np.isfinite(dist)] = 0
        to = cams[j] - p[:, None, :]
        ok &= np.abs(to @ up) < storey
        u = to / np.where(ok, dist, 1.0)[:, :, None]
        mu = np.einsum("mkc,mc->mk", u, N[a:a + chunk])
        ok &= np.abs(mu) >= face
        sel = np.argsort(np.where(ok, rng.random((m, K)), 2.0), axis=1)[:, :pick]
        w_ = sel.shape[1]
        dd = np.take_along_axis(np.where(ok, dist, 1.0), sel, 1)
        oo = np.take_along_axis(ok, sel, 1)
        u = np.take_along_axis(u, sel[:, :, None], 1)
        mu = np.take_along_axis(mu, sel, 1)
        tau = np.zeros((m, w_), np.float32)
        live = oo.copy()
        for s in range(int(np.ceil((far - skip) / cell))):
            t = skip + (s + 0.5) * cell
            live &= (t < dd - 0.1) & (tau < deep)
            if not live.any():
                break
            r, k2 = np.nonzero(live)
            i3 = np.floor((p[r] + u[r, k2] * t - lo) / cell).astype(int)
            inside = np.all((i3 >= 0) & (i3 < shape), 1)
            r, k2, i3 = r[inside], k2[inside], i3[inside]
            tau[r, k2] += grid[i3[:, 0], i3[:, 1], i3[:, 2]] * cell
        front = mu > 0
        vis = np.zeros((m, w_), bool)
        for side in (front, ~front):
            best = np.where(oo & side, tau, np.inf).min(1)
            vis |= oo & side & (tau < deep) & (tau <= best[:, None] + clear)
        col = 0.5 + C0 * dc[a:a + chunk][:, None, :] + np.einsum("mkn,mcn->mkc", basis(-u, per), rest[a:a + chunk])
        pc[a:a + chunk, :w_] = np.take_along_axis(j, sel, 1)
        pv[a:a + chunk, :w_] = vis
        pside[a:a + chunk, :w_] = front
        pcol[a:a + chunk, :w_] = np.clip(col, 0.004, 1)
    return pc, pv, pside, pcol


def exposures(pc, pv, pcol, ncam, weight, rounds=8):
    """Each camera position's own exposure and white balance, found from the gaussians that several positions saw:
    a gaussian has one colour, and what is left over, the same for everything one position saw, is that position's.
    Returns the gains as logarithms (ncam, 3) and which positions saw anything."""
    L = np.log(pcol.astype(np.float64))
    v = pv.astype(np.float64)[:, :, None]
    wi = weight[:, None, None] * v
    den = np.zeros((ncam, 1))
    np.add.at(den, pc.ravel(), wi.reshape(-1, 1))
    g = np.zeros((ncam, 3))
    for _ in range(rounds):
        a = ((L - g[pc]) * v).sum(1) / np.maximum(v.sum(1), 1e-9)
        num = np.zeros((ncam, 3))
        np.add.at(num, pc.ravel(), (np.clip(L - a[:, None, :], -0.5, 0.5) * wi).reshape(-1, 3))
        g = num / np.maximum(den, 1e-12)
        g -= (g * den).sum(0) / np.maximum(den.sum(), 1e-12)             # the film as a whole keeps its exposure
    return g, den[:, 0] > 0


def calm(data: np.ndarray, *, cams: np.ndarray, up, large: float = 0.02, reach: float = 0.6, plane: float = 0.05,
         tint: float = 0.06, rounds: int = 40, strength: float = 0.8, shine: float = 0.2, glossy: float = 0.35, agree: float = 0.12, log=print) -> np.ndarray:
    """data: the splat's structured array (x y z, scale_*, rot_*, opacity, f_dc_*, f_rest_*). Returns a changed copy.
    cams: (M, 3) where the cameras stood; up: the direction of up (both in the splat's frame)
    large: a gaussian is worked on when its second largest radius is at least this (metres)
    reach: how far around itself a gaussian looks for others in the same surface
    plane: how far off its own plane another may lie and still be the same surface (the other face of a wall is not)
    tint: how different a colour (0..1) may be and still be evened out; well beyond it is another surface
    shine: how much of the hue's change with the viewing angle is kept (1 = untouched); brightness is always kept"""
    t0 = time.time()
    names = data.dtype.names
    rest_names = sorted((x for x in names if x.startswith("f_rest_")), key=lambda x: int(x.split("_")[2]))
    per = len(rest_names) // 3
    if per not in (3, 8, 15) or cams is None or len(cams) < 8:
        log("  nothing to do (the splat has no view-dependent colour, or the camera positions are missing)")
        return data
    out = data.copy()
    up = np.asarray(up, float) / np.linalg.norm(up)
    S = np.exp(np.stack([data["scale_0"], data["scale_1"], data["scale_2"]], 1).astype(np.float64))
    sc = np.sort(S, 1)
    op = 1 / (1 + np.exp(-data["opacity"].astype(np.float64)))
    Pall = np.stack([data["x"], data["y"], data["z"]], 1).astype(np.float64)
    Q = np.stack([data["rot_0"], data["rot_1"], data["rot_2"], data["rot_3"]], 1).astype(np.float64)
    idx = np.nonzero(sc[:, 1] >= large)[0]
    n = len(idx)
    if n < 200:
        return data
    P = Pall[idx]
    dc = np.stack([data["f_dc_0"][idx], data["f_dc_1"][idx], data["f_dc_2"][idx]], 1).astype(np.float64)
    rest = np.stack([data[x][idx] for x in rest_names], 1).astype(np.float32).reshape(n, 3, per)
    weight = op[idx] * sc[idx, 1] * sc[idx, 2]                  # what a gaussian has to say: how opaque x how big
    grid, lo, cell = density(Pall, op, S, Q)
    del Pall
    cams = np.unique(np.round(np.asarray(cams, float) / 0.05).astype(int), axis=0) * 0.05   # the lenses of a rig stand in one place

    # which way each one faces: a flat gaussian knows; a round one takes the lie of the gaussians around it
    N = mats(Q[idx])[np.arange(n), :, np.argmin(S[idx], 1)]
    tree = cKDTree(P)
    K1 = min(12, n - 1)
    _, n1 = tree.query(P, k=K1 + 1)
    n1 = n1[:, 1:]
    round_ = sc[idx, 0] > 0.5 * sc[idx, 1]
    if round_.any():
        o = P[n1[round_]] - P[round_][:, None, :]
        cov = np.einsum("nki,nkj->nij", o, o)
        N[round_] = np.linalg.eigh(cov)[1][:, :, 0]

    # ---- as the cameras saw it, one exposure for the whole film
    pc, pv, pside, pcol = seen(P, N, dc, rest, cams, grid, lo, cell, up=up)
    del grid
    g, used = exposures(pc, pv, pcol, len(cams), weight)
    if used.any():
        log(f"  exposure and white balance drift along the film: x{np.exp(np.percentile(g[used], 2)):.2f} to x{np.exp(np.percentile(g[used], 98)):.2f}")
    lev = np.clip(pcol * np.exp(-g[pc]).astype(np.float32), 0, 1)
    X = np.zeros((n, 2, 3))                                   # the colour of each face: [the normal's side, the other]
    known = np.zeros((n, 2), bool)
    spreads = []
    for s, side in enumerate((pside, ~pside)):
        v = pv & side
        has = v.sum(1) >= 2
        if has.any():
            c = np.where(v[has][:, :, None], lev[has], np.nan)
            X[has, s] = np.nanmedian(c, axis=1)
            # the cameras must agree: where they saw quite different colours (a reflection in a screen or a window
            # pane), there is no one colour to speak of, and the face is treated as not seen
            spread = np.linalg.norm(np.nanstd(c, axis=1), axis=1)
            spreads.append(spread)
            known[has, s] = spread < agree
    del pc, pv, pside, pcol, lev
    if spreads:
        log(f"  how far the cameras disagree about one gaussian's colour: {(np.percentile(np.concatenate(spreads), [50, 90, 99]) * 255).round().tolist()} of 255 (median, 90%, 99%)")
    log(f"  {n:,} of {len(data):,} gaussians are large; cameras saw {np.mean(known.any(1)):.0%} of them, {np.mean(known.all(1)):.0%} from both sides")

    # ---- the others in the same surface: the nearest, and some further off
    rng = np.random.default_rng(1)
    KF = min(160, n - 1)
    dF, nF = tree.query(P, k=KF + 1, distance_upper_bound=reach)
    pk = rng.integers(1, KF + 1, (n, 20))
    nb = np.concatenate([n1[:, :10], np.take_along_axis(nF, pk, 1)], 1)
    ok = np.concatenate([np.ones((n, min(10, K1)), bool), np.isfinite(np.take_along_axis(dF, pk, 1))], 1)
    del dF, nF
    nb[~ok] = 0
    link = np.zeros(nb.shape, np.float32)
    flip = np.zeros(nb.shape, bool)
    step = 100000
    for a in range(0, n, step):
        b = slice(a, a + step)
        off = np.abs(np.einsum("nkc,nc->nk", P[nb[b]] - P[b][:, None, :], N[b]))
        dot = np.einsum("nkc,nc->nk", N[nb[b]], N[b])
        link[b] = np.where(ok[b] & (off < plane) & (np.abs(dot) > 0.7), 1.0, 0.0) * weight[nb[b]]
        flip[b] = dot < 0

    def around(A, b):                   # the neighbours' two faces, each turned the way this gaussian faces
        B = A[nb[b]]
        return np.where(flip[b].reshape(flip[b].shape + (1,) * (B.ndim - 2)), B[:, :, ::-1], B)

    have = known.copy()
    for _ in range(4):                  # a face no camera saw takes the colour of the same face around it
        newX, newH = X.copy(), have.copy()
        for a in range(0, n, step):
            b = slice(a, a + step)
            w = link[b][:, :, None] * around(have, b)
            tot = w.sum(1)
            got = ~have[b] & (tot > 0.02 * link[b].sum(1)[:, None])
            val = (w[..., None] * around(X, b)).sum(1) / np.maximum(tot, 1e-12)[..., None]
            newX[b] = np.where(got[..., None], val, X[b])
            newH[b] = have[b] | got
        X, have = newX, newH
    one = have.any(1) & ~have.all(1)    # still only one face: the other is taken to look the same
    X[one] = np.where(have[one][:, :, None], X[one], X[one][:, ::-1])
    can = have.any(1)

    # ---- evened out along the surface; after the first rounds only the hue moves
    src = np.where(known, 1.0, 0.3)
    before = X.copy()
    for r in range(rounds):
        new = X.copy()
        for a in range(0, n, step):
            b = slice(a, a + step)
            Xn = around(X, b)
            diff = np.linalg.norm(Xn - X[b][:, None], axis=3)
            w = link[b][:, :, None] * around(src, b) * np.exp(-0.5 * (diff / tint) ** 2)
            tot = w.sum(1)
            mean = (w[..., None] * Xn).sum(1) / np.maximum(tot, 1e-12)[..., None]
            m = (1 - strength) * X[b] + strength * mean
            if r >= 4:
                m = m + ((X[b] @ YW) - (m @ YW))[..., None]
            new[b] = np.where(tot[..., None] > 0, np.clip(m, 0, 1), X[b])
        X = new

    # ---- written back: brightness as trained from every side, one hue per face
    y = X @ YW
    can &= (y > 0.12).all(1)                                  # the hue of something dark means little; it is left alone
    if not can.any():
        return data
    # nor is one whose brightness swings widely with the viewing angle (a screen, a glossy table top, a lamp): its hue
    # from the cameras' side says little about how it looks from elsewhere
    swing = np.sqrt((np.einsum("c,nck->nk", YW, rest.astype(np.float64)) ** 2).sum(1) / (4 * np.pi)) / np.maximum(y.mean(1), 1e-6)
    log(f"  brightness swing with the viewing angle: {np.percentile(swing[can], [50, 90, 99]).round(2).tolist()} (median, 90%, 99%)")
    can &= swing < glossy
    hue = np.clip(X[can] / y[can][:, :, None], 0.4, 2.0)
    mid, dif = hue.mean(1), (hue[:, 0] - hue[:, 1]) / 2
    did = idx[can]
    # colour(side) = hue x the brightness the cameras saw + (brightness from that side - the brightness they saw),
    # the last part without hue: a gleam is the colour of the light, not of the surface, and a gaussian that is dark
    # to the cameras but bright from where nobody filmed must not light up in its own hue
    ref = y[can].mean(1)
    newdc = (ref[:, None] * mid + (((0.5 + C0 * dc[can]) @ YW) - ref)[:, None] - 0.5) / C0
    rs = rest[can].astype(np.float64)
    yk = np.einsum("c,nck->nk", YW, rs)
    new_rest = yk[:, None, :] + shine * (rs - yk[:, None, :])
    # the step from one face's hue to the other's, along the normal (as far as degrees 1 and 3 can draw a step)
    B = basis(N[can], per)
    z = np.zeros((len(did), per))
    z[:, :3] = -1.3 * (4 * np.pi / 3) * B[:, :3]
    if per >= 15:
        z[:, 8:15] = 0.6 * (4 * np.pi / 7) * B[:, 8:15]
    new_rest += ref[:, None, None] * dif[:, :, None] * z[:, None, :]
    for c in range(3):
        out[f"f_dc_{c}"][did] = newdc[:, c].astype(out[f"f_dc_{c}"].dtype)
        for kk in range(per):
            name = rest_names[c * per + kk]
            out[name][did] = new_rest[:, c, kk].astype(out[name].dtype)
    moved = np.linalg.norm(X - before, axis=2)[can]
    log(f"  {len(did):,} evened out: the hue moved {np.median(moved) * 255:.0f} of 255 at the median, {np.percentile(moved, 95) * 255:.0f} for the most blotchy ({time.time() - t0:.0f}s)")
    return out
