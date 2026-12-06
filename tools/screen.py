"""
What hides a 360 spot's ring from where the visitor stands: the walls.

A splat keeps no record of depth, so a ring drawn over the picture shows through every wall. The collision model
cannot stand in for the building here: a plain painted wall is a few large, faint gaussians, and the collision
builder leaves those out (they would block walking where there is only haze). This builds a second, simpler model
for sight only: on each storey, a plan of everything that stands from knee to head height (walls, doors, tall
cupboards; not tables, sofas or lamps), pulled up into upright sheets. The viewer draws it unseen into the depth
buffer before the rings, and asks it whether a ring can be aimed at.

All coordinates are tour space: metres, +Y up. numpy and scipy only.
"""
from __future__ import annotations

import numpy as np
from scipy import ndimage

from collision import _quat_to_mats, write_glb  # noqa: F401  (write_glb is used by callers)


def plan(xyz, opacity, scales, quats, floor_y, bounds, *, cell=0.04, lo=0.4, hi=1.9, slices=6, need=4,
         layers=0.06, total=0.5, min_opacity=0.04, max_size=2.0, seed=0):
    """The plan of one storey: True where something opaque stands through nearly the whole height between `lo` and
    `hi` metres above the floor. bounds = (x0, z0, x1, z1). Returns (map[nz, nx], x0, z0).

    Every gaussian is spread over the voxels it covers, weighted by how much it would dim a level sight line
    passing through (its opacity times its area). A wall is then a cell that dims the line in at least `need` of
    `slices` heights; a table top or a chair back dims it at one or two and is left out."""
    x0, z0, x1, z1 = bounds
    nx, nz = int(np.ceil((x1 - x0) / cell)), int(np.ceil((z1 - z0) / cell))
    h = (hi - lo) / slices
    y = xyz[:, 1] - floor_y
    reach = scales.max(1)
    sel = (opacity >= min_opacity) & (reach <= max_size) & (y > lo - reach) & (y < hi + reach) \
        & (xyz[:, 0] > x0) & (xyz[:, 0] < x1) & (xyz[:, 2] > z0) & (xyz[:, 2] < z1)
    P, O, S, Q = xyz[sel], opacity[sel], scales[sel], quats[sel]
    grid = np.zeros((slices, nz, nx), np.float32)
    if not len(P):
        return grid[0] > 0, x0, z0
    ss = np.sort(S, 1)
    mass = O * 2 * np.pi * ss[:, 1] * ss[:, 2]                       # opacity x area of the sheet a gaussian is
    n = np.clip(np.ceil(4 * ss[:, 1] * ss[:, 2] / cell ** 2).astype(int), 1, 48)
    R = _quat_to_mats(Q)
    rng = np.random.default_rng(seed)
    for k in range(1, 49):                                           # the k-th sample of every gaussian that has one
        m = n >= k
        if not m.any():
            break
        local = rng.standard_normal((int(m.sum()), 3)) * S[m]
        p = P[m] + np.einsum("nij,nj->ni", R[m], local)
        i = np.floor((p[:, 0] - x0) / cell).astype(int)
        j = np.floor((p[:, 2] - z0) / cell).astype(int)
        s = np.floor((p[:, 1] - floor_y - lo) / h).astype(int)
        ok = (i >= 0) & (i < nx) & (j >= 0) & (j < nz) & (s >= 0) & (s < slices)
        np.add.at(grid, (s[ok], j[ok], i[ok]), (mass[m] / n[m])[ok])
    grid /= cell * h                                                 # how many opaque sheets a level line crosses there
    wall = ((grid >= layers).sum(0) >= need) & (grid.sum(0) >= total)
    wall = ndimage.binary_closing(wall, structure=np.ones((5, 5)))       # pinholes shut; a door stays open
    lab, nlab = ndimage.label(wall, structure=np.ones((3, 3)))
    if nlab:
        size = np.bincount(lab.ravel())
        keep = size >= 12                                            # a speck is not a wall
        keep[0] = False
        wall = keep[lab]
    return wall, x0, z0


def sheets(wall, x0, z0, cell, y0, y1, verts, tris):
    """upright rectangles along every edge between a wall cell and a free one, runs merged"""
    nz, nx = wall.shape
    pad = np.pad(wall, 1)

    def quad(a, b):
        k = len(verts)
        verts.extend([(a[0], y0, a[1]), (b[0], y0, b[1]), (b[0], y1, b[1]), (a[0], y1, a[1])])
        tris.extend([(k, k + 1, k + 2), (k, k + 2, k + 3)])

    for dj, di in ((0, 1), (0, -1), (1, 0), (-1, 0)):
        edge = wall & ~pad[1 + dj:1 + dj + nz, 1 + di:1 + di + nx]
        along_x = di == 0                                            # the edge runs along x when the free cell is up or down in z
        lines = edge if along_x else edge.T
        for r, row in enumerate(lines):
            c = 0
            while c < len(row):
                if not row[c]:
                    c += 1
                    continue
                e = c
                while e < len(row) and row[e]:
                    e += 1
                if along_x:
                    z = z0 + (r + (1 if dj > 0 else 0)) * cell
                    quad((x0 + c * cell, z), (x0 + e * cell, z))
                else:
                    x = x0 + (r + (1 if di > 0 else 0)) * cell
                    quad((x, z0 + c * cell), (x, z0 + e * cell))
                c = e


def build(xyz, opacity, scales, quats, levels, feet, *, cell=0.04, margin=6.0, tunnel=0.35, log=print, debug=None):
    """levels: [{"y", "height"}] of the tour; feet (M,3): floor points where the camera went (the walked path, the
    360 spots). Nothing within `tunnel` metres of those is a wall: a person stood there, and the faint ghost the
    camera's carrier leaves along the walk must not hide anything. Returns (vertices, triangles)."""
    feet = np.asarray(feet, float)
    bounds = (feet[:, 0].min() - margin, feet[:, 2].min() - margin, feet[:, 0].max() + margin, feet[:, 2].max() + margin)
    verts, tris = [], []
    for li, lv in enumerate(levels):
        wall, x0, z0 = plan(xyz, opacity, scales, quats, lv["y"], bounds, cell=cell)
        here = feet[np.abs(feet[:, 1] - lv["y"]) < 1.2]
        if len(here):
            walked = np.zeros_like(wall)
            i = np.clip(((here[:, 0] - x0) / cell).astype(int), 0, wall.shape[1] - 1)
            j = np.clip(((here[:, 2] - z0) / cell).astype(int), 0, wall.shape[0] - 1)
            walked[j, i] = True
            wall &= ndimage.distance_transform_edt(~walked) * cell > tunnel
        top = lv["y"] + min(max(lv.get("height") or 2.4, 2.0), 2.6)
        sheets(wall, x0, z0, cell, lv["y"], top, verts, tris)
        log(f"  storey {li}: {wall.sum() * cell * cell:.1f} m2 of wall on the plan")
        if debug is not None:
            debug[li] = (wall, x0, z0)
    V = np.array(verts, np.float32).reshape(-1, 3)
    T = np.array(tris, np.uint32).reshape(-1, 3)
    log(f"  sight model {len(T):,} triangles")
    return V, T
