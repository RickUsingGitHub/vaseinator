"""The vase itself: its surface, made printable, as closed watertight meshes.

The surface is a radial height map r(theta, z) on a grid of heights and
angles.  Because every height has exactly one radius in each direction,
each layer is one simple closed loop round the axis - just what a spiral
vase slicer needs - and the mesh can never cross itself: every triangle
lies in its own wedge of angle between two heights.

Overhangs are measured on the real surface normal.  A wall leaning out *or
in* overhangs the single printed line beneath it, so both count.  Where the
wall leans too far, the radius is limited column by column (a Lipschitz
envelope from above and below, averaged), with the allowed change per layer
worked out from how the wall faces there - a flank that faces sideways may
move a long way sideways.  The finished triangles are then checked, and the
limit tightened until every one of them is within it.
"""

from __future__ import annotations

import math

import numpy as np

from .expr import ExprError, compile_expression
from . import hollow, lid as lid_mod, sections
from .params import (ALMOND_EYES, BANDS, BY_FUNCTION, CHIN_MOUTH, DIAMOND, DRAWN, EVENLY, FAKE_VASE, GRADIENT, GRILLE_MOUTH,
                     MAX_BANDS, NO_EYES, NO_HOLES, NO_LID, NO_MOUTH, NO_NOSE, NO_TISSUE, ONE_COLOUR, OPEN_MOUTH, OWN,
                     RAISED_NOSE, REAL_VASE, RECTANGLE, ROUND, SAME, SCREW_LID, SLIP_LID, SLOTS, STRIPES, TISSUE_OVAL,
                     TISSUE_ROUND, VORONOI, VaseParams, colour_style_of, face_holes, needs_normal)
from .shapes import (TABLE, TAU, blur, change, lobes_needed, organic, pchip, progress, rounded_rectangle, sample,
                     shape_table, smooth_max, smoothstep, strength)

TOLERANCE = 0.3          # degrees over the overhang limit still counted as within it
HOLE_WORDS = {VORONOI: "Voronoi", ROUND: "round holes", DIAMOND: "diamonds", SLOTS: "slots"}
VORONOI_BRIDGE = 0.7     # a Voronoi oval's round top is bridged once it is this share of the cells' size across
VORONOI_LONGEST = 14.0   # ... and never more than this (mm): a round top that size bridges on most printers
HEAD_ROOM = 10.0         # mm more round the inside of a mask or helmet than round the head it fits
SIMPLIFY_ERROR = 1e-3    # how far saving may simplify the mesh: pyfqmr's lossless error, a few hundredths of a mm
SIMPLIFY_MM = 0.02       # ... and in the web version, meshoptimizer's (mm)
BOX_ROOM = 2.0           # mm to spare each side between a tissue box cover and the box of tissues inside it
BOX_TOP_ROOM = 3.0       # ... and over the box's top
TISSUE_MARGIN = 8.0      # the tissue hole keeps at least this much of the cover's top round it (mm)
TISSUE_EDGE = 1.2        # ... and its edge is rounded this much (mm): the top thickens round it to twice that
TISSUE_WORDS = {1: "a slot", 2: "an oval", 3: "a round hole"}
# what grows with a design sized for a head: its height and the face, in mm
HEAD_SCALED = ("height", "eye_width", "eye_height", "eye_apart", "eye_up", "nose_width", "nose_length",
               "nose_depth", "nose_up", "mouth_width", "mouth_height", "mouth_up", "mouth_smile", "strap_up")


def require_exportable(design):
    """One export gate for desktop and browser."""
    if design.errors:
        raise ValueError("; ".join(design.errors))
    if not design.closed:
        raise ValueError("The mesh is not closed. Please report this design before printing it.")
    return design


# ===================================================================== meshes
def grid_side(z, theta, R):
    """The wall from a grid: rows of radii at shared angles.

    Returns (verts, faces, band of each face, first ring, last ring).  Each
    cell is split along the diagonal whose ends are closer in radius, so
    ridges that spiral up the vase stay smooth.
    """
    K, N = R.shape
    c, s = np.cos(theta)[None, :], np.sin(theta)[None, :]
    verts = np.stack([R * c, R * s, np.broadcast_to(z[:, None], R.shape)], -1).reshape(-1, 3)
    idx = np.arange(K * N).reshape(K, N)
    nxt = np.roll(idx, -1, axis=1)
    v00, v01, v10, v11 = idx[:-1], nxt[:-1], idx[1:], nxt[1:]
    Rn = np.roll(R, -1, axis=1)
    along = (np.abs(R[:-1] - Rn[1:]) <= np.abs(Rn[:-1] - R[1:]))[..., None]
    t1 = np.where(along, np.stack([v00, v01, v11], -1), np.stack([v00, v01, v10], -1))
    t2 = np.where(along, np.stack([v00, v11, v10], -1), np.stack([v01, v11, v10], -1))
    faces = np.concatenate([t1.reshape(-1, 3), t2.reshape(-1, 3)])
    band = np.tile(np.repeat(np.arange(K - 1), N), 2)
    return verts, faces, band, idx[0].copy(), idx[-1].copy()


def loft_side(rows):
    """The wall from rings with angles of their own: (z, angles ascending, radii) each.

    Neighbouring rings are joined by walking round both at once, always
    stepping on along the one whose next point comes first.
    """
    verts, starts, o = [], [], 0
    for z, a, r in rows:
        verts.append(np.stack([r * np.cos(a), r * np.sin(a), np.full(len(a), z)], 1))
        starts.append(o)
        o += len(a)
    faces, band = [], []
    for k in range(len(rows) - 1):
        A, B = rows[k][1], rows[k + 1][1]
        na, nb, sa, sb = len(A), len(B), starts[k], starts[k + 1]
        d = np.mod(B - A[0] + math.pi, TAU) - math.pi
        j0 = int(np.argmin(np.abs(d)))
        b0 = A[0] + d[j0]
        au = A[0] + np.append(np.mod(A - A[0], TAU), TAU)
        bu = b0 + np.append(np.mod(np.roll(B, -j0) - B[j0], TAU), TAU)
        i = j = 0
        while i < na or j < nb:
            if j >= nb or (i < na and au[i + 1] <= bu[j + 1]):
                faces.append((sa + i % na, sa + (i + 1) % na, sb + (j0 + j) % nb))
                i += 1
            else:
                faces.append((sa + i % na, sb + (j0 + j + 1) % nb, sb + (j0 + j) % nb))
                j += 1
            band.append(k)
    verts = np.concatenate(verts)
    first = np.arange(starts[0], starts[0] + len(rows[0][1]))
    last = np.arange(starts[-1], starts[-1] + len(rows[-1][1]))
    return verts, np.array(faces, dtype=np.int64), np.array(band), first, last


def grid_side_xy(z, P):
    """The wall from rows of outline points (K, N, 2), point i of each row joined to point i of the next.

    Returns (verts, faces, band of each face, first ring, last ring).  Each cell
    is split along its shorter diagonal.
    """
    K, N = P.shape[:2]
    verts = np.concatenate([P, np.broadcast_to(z[:, None, None], (K, N, 1))], axis=2).reshape(-1, 3)
    idx = np.arange(K * N).reshape(K, N)
    nxt = np.roll(idx, -1, axis=1)
    v00, v01, v10, v11 = idx[:-1], nxt[:-1], idx[1:], nxt[1:]
    d1 = np.linalg.norm(verts[v00] - verts[v11], axis=-1)
    d2 = np.linalg.norm(verts[v01] - verts[v10], axis=-1)
    along = (d1 <= d2)[..., None]
    t1 = np.where(along, np.stack([v00, v01, v11], -1), np.stack([v00, v01, v10], -1))
    t2 = np.where(along, np.stack([v00, v11, v10], -1), np.stack([v01, v11, v10], -1))
    faces = np.concatenate([t1.reshape(-1, 3), t2.reshape(-1, 3)])
    band = np.tile(np.repeat(np.arange(K - 1), N), 2)
    return verts, faces, band, idx[0].copy(), idx[-1].copy()


def limit_slope(v, step):
    """A 1D curve kept within a most change per step (step[i] between v[i] and v[i+1]).

    The largest curve under it and the smallest over it that keep within the
    limit, averaged - as the columns of a radial vase are softened.
    """
    lo, hi = v.copy(), v.copy()
    for i in range(1, len(v)):
        lo[i] = min(lo[i], lo[i - 1] + step[i - 1])
        hi[i] = max(hi[i], hi[i - 1] - step[i - 1])
    for i in range(len(v) - 2, -1, -1):
        lo[i] = min(lo[i], lo[i + 1] + step[i])
        hi[i] = max(hi[i], hi[i + 1] - step[i])
    return 0.5 * (lo + hi)


def fall_gently(v, step: float):
    """The largest curve under v that changes by at most step from one value to the next."""
    lo = v.copy()
    for i in range(1, len(v)):
        lo[i] = min(lo[i], lo[i - 1] + step)
    for i in range(len(v) - 2, -1, -1):
        lo[i] = min(lo[i], lo[i + 1] + step)
    return lo


def fan(center: int, ring, up: bool):
    """A flat cap: triangles from the centre to each side of a ring."""
    ring = np.asarray(ring)
    nxt = np.roll(ring, -1)
    c = np.full(len(ring), center)
    return np.stack([c, ring, nxt] if up else [c, nxt, ring], 1)


def annulus(outer, inner):
    """A flat, upward-facing ring between two rings of the same angles."""
    o, i = np.asarray(outer), np.asarray(inner)
    o1, i1 = np.roll(o, -1), np.roll(i, -1)
    return np.concatenate([np.stack([o, o1, i1], 1), np.stack([o, i1, i], 1)])


def lighter(verts, faces):
    """The mesh with its triangles merged wherever that moves the surface by no more than a few hundredths of a
    millimetre - the slicer's Simplify model, done before saving, so a fine mesh makes a file the slicer opens
    quickly: with pyfqmr in the desktop app, meshoptimizer in the web version. As it was if neither is there, or
    if the result wouldn't be closed."""
    try:
        import pyfqmr
    except ImportError:
        pyfqmr = None
    for k in range(3):                          # each time a little more careful, if it didn't stay closed
        if pyfqmr is not None:
            s = pyfqmr.Simplify()
            s.setMesh(np.asarray(verts, dtype=np.float64), np.asarray(faces, dtype=np.int32))
            s.simplify_mesh_lossless(epsilon=SIMPLIFY_ERROR / 4 ** k, verbose=False)
            v, f, _ = s.getMesh()
        else:
            try:
                import meshopt                  # the web version: given to its Python by the page
            except ImportError:
                return verts, faces
            kept = meshopt.simplify(np.asarray(verts, dtype=np.float32).tobytes(),
                                    np.asarray(faces, dtype=np.uint32).tobytes(), SIMPLIFY_MM / 2 ** k)
            f = np.frombuffer(bytes(kept.to_py()), dtype=np.uint32).reshape(-1, 3).astype(np.int64)
            used = np.unique(f)                 # only the corners still in use
            v, f = np.asarray(verts)[used], np.searchsorted(used, f)
        # a triangle and its twin facing the other way are a fin with nothing inside: neither is needed
        f = np.asarray(f, dtype=np.int64)
        _, which, count = np.unique(np.sort(f, axis=1), axis=0, return_inverse=True, return_counts=True)
        f = f[count[which.ravel()] == 1]
        if len(f) and edge_check(f)[0]:
            return np.asarray(v, dtype=np.float64), f
    return verts, faces


def face_normals(verts, faces):
    tri = verts[faces]
    n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    ln = np.linalg.norm(n, axis=1, keepdims=True)
    ln[ln == 0] = 1.0
    return n / ln


def lean_angles(verts, faces):
    """How far each face leans from upright (degrees), out or in alike."""
    n = face_normals(verts, faces)
    return np.degrees(np.arcsin(np.clip(np.abs(n[:, 2]), 0.0, 1.0)))


def mesh_volume(verts, faces) -> float:
    tri = verts[faces]
    return float(np.einsum("ij,ij->i", tri[:, 0], np.cross(tri[:, 1], tri[:, 2])).sum() / 6.0)


def edge_check(faces):
    """Whether a mesh is closed: every edge used once each way, by exactly two faces.

    Returns (closed, number of bad edges).
    """
    f = np.asarray(faces, dtype=np.int64)
    a = f.ravel()
    b = np.roll(f, -1, axis=1).ravel()
    n = int(f.max()) + 1
    fwd = np.sort(a * n + b)
    rev = np.sort(b * n + a)
    twice = int((np.diff(fwd) == 0).sum())          # an edge used twice the same way
    unmatched = int((fwd != rev).sum())             # an edge with no face the other way
    return twice == 0 and unmatched == 0, twice + unmatched


def inset(angles, radii, width):
    """Radii of a ring moved in by ``width`` square to the wall (as a radial map)."""
    a = np.asarray(angles)
    r = np.asarray(radii)
    da = np.mod(np.roll(a, -1, axis=-1) - np.roll(a, 1, axis=-1), TAU)
    da[da == 0] = 1e-9
    rth = (np.roll(r, -1, axis=-1) - np.roll(r, 1, axis=-1)) / da
    out = r - width * np.sqrt(r * r + rth * rth) / np.maximum(r, 1e-6)
    return np.maximum(out, np.maximum(0.15 * r, 0.2))


def soften(R, dth, dz, angle_deg, scale=None, rounds=4):
    """Limit the radius so that no part of the wall leans more than angle_deg from upright.

    Column by column, the largest surface under R and the smallest one over
    it that keep within the lean are found and averaged: peaks are cut back
    and hollows filled in by the same amount.  ``scale`` tightens the limit
    point by point where the finished triangles showed it was needed.
    """
    t = math.tan(math.radians(max(angle_deg, 1.0)))
    R = R.copy()
    for _ in range(rounds):
        # how far the wall faces sideways there - smoothed round the vase, so that neighbouring
        # columns are allowed much the same and a sharp tip passing across them doesn't streak
        rth = (np.roll(R, -1, axis=1) - np.roll(R, 1, axis=1)) / (2.0 * dth)
        k = np.sqrt(R * R + rth * rth) / np.maximum(R, 1e-6)
        k = t * np.exp(blur_around(np.log(k), 1.5))
        if scale is not None:
            k = k * scale
        step = np.minimum(k[:-1], k[1:]) * dz              # most each row may differ from the next
        lo, hi = R.copy(), R.copy()
        for j in range(1, len(R)):
            np.minimum(lo[j], lo[j - 1] + step[j - 1], out=lo[j])
            np.maximum(hi[j], hi[j - 1] - step[j - 1], out=hi[j])
        for j in range(len(R) - 2, -1, -1):
            np.minimum(lo[j], lo[j + 1] + step[j], out=lo[j])
            np.maximum(hi[j], hi[j + 1] - step[j], out=hi[j])
        new = 0.5 * (lo + hi)
        moved = float(np.abs(new - R).max())
        R = new
        if moved < 1e-4:
            break
    return R


def ease_twist(R, dth, omega, angle_deg, rounds=3):
    """Soften the flanks of a fast-twisting shape round the vase, layer by layer.

    A flank that faces sideways and is carried sideways by the twist leans by
    tan(lean) = r·ω·|r_θ| / sqrt(r² + r_θ²).  Where r·ω is more than the limit
    allows, only a gentler flank can keep within it, so |r_θ| is limited round
    each layer (envelopes from above and below, averaged, as for the columns).
    Every layer of a twisted shape is softened alike, so it stays one clean
    twisted shape.  A little is left in hand for the outline's own slope.
    """
    t = math.tan(math.radians(max(angle_deg, 1.0))) * 0.9
    N = R.shape[1]
    for _ in range(rounds):
        rw = R * omega[:, None]
        if not (rw > t).any():
            break
        bound = np.where(rw > t, R * t / np.sqrt(np.maximum(rw * rw - t * t, 1e-12)), np.inf)
        step = np.minimum(bound, np.roll(bound, -1, axis=1)) * dth      # between column i and i + 1
        lo, hi = R.copy(), R.copy()
        for _ in range(2):                                              # twice round, for the wrap
            for i in range(N):
                np.minimum(lo[:, i], lo[:, i - 1] + step[:, i - 1], out=lo[:, i])
                np.maximum(hi[:, i], hi[:, i - 1] - step[:, i - 1], out=hi[:, i])
            for i in range(N - 1, -1, -1):
                np.minimum(lo[:, i], lo[:, (i + 1) % N] + step[:, i], out=lo[:, i])
                np.maximum(hi[:, i], hi[:, (i + 1) % N] - step[:, i], out=hi[:, i])
        R = 0.5 * (lo + hi)
    return R


def blur_around(a, sigma_cols):
    """Smooth a grid round the vase (each row on its own), sigma in columns."""
    N = a.shape[1]
    k = np.fft.rfftfreq(N, d=1.0 / N)
    gain = np.exp(-0.5 * (k * sigma_cols * TAU / N) ** 2)
    return np.fft.irfft(np.fft.rfft(a, axis=1) * gain[None, :], n=N, axis=1)


def layer_top(z: float, layer: float, first: float | None = None) -> tuple[int, float]:
    """The first layer that starts at height z or above: (its number from 1, the height of its top).

    The first layer may be thicker than the rest, as slicers often make it.
    """
    first = layer if first is None else first
    if z <= first * 0.5:
        return 1, first
    k = max(math.ceil((z - first) / layer - 0.5), 0)         # whole layers above the first one, below z
    return k + 2, round(first + (k + 1) * layer, 4)


def duration(seconds: float) -> str:
    m = int(round(seconds / 60.0))
    return f"{m // 60} h {m % 60:02d} min" if m >= 60 else f"{max(m, 1)} min"


# ===================================================================== design
class VaseDesign:
    """A vase built from its parameters: the solid to export, the shell to show, and its sums."""

    def __init__(self, p: VaseParams, draft: bool = False):
        self.errors: list[str] = []
        self.warnings: list[str] = []
        self.notes: list[str] = []
        self.asked = p.copy()                     # the settings as given: p below is as built, a box's shape and all
        self.box_room = 0.0
        if p.box:                                 # a tissue box cover: its shape comes from the box it fits
            self.box_room = box_room(p)
            p = box_shape(p)
        if p.vase_mode == REAL_VASE and needs_normal(p):
            p = p.copy()
            p.vase_mode = FAKE_VASE
            self.notes.append("Holes, a face, a tissue box cover, a matching lid, an open bottom and a wall part way "
                              "round need a normal print, with walls (spiral vase mode prints one closed line a "
                              "layer): it is printed normally.")
        if p.closed_top and p.around < 360.0:
            p = p.copy()
            p.closed_top = False
            self.notes.append("A closed top needs the wall all the way round: the top is left open.")
        if p.lid != NO_LID and (p.closed_top or p.around < 360.0 or p.box):
            p = p.copy()
            p.lid = NO_LID
            self.notes.append("A matching lid needs an open top all the way round: the lid is turned off.")
        self.p = p
        self.draft = draft
        self.pot_rows = None
        self.lid_verts = None
        self.lid_faces = None
        self.lid_lean = None
        self.lid_spec = None
        self.lid_offset = 0.0
        self.neck_h = 0.0
        self.seam_spec = None                     # a seamless lid: its sizes, and the band of wall it takes
        self.lid_band = None
        self.neck_from = 0.0                      # the lid's neck on the vase starts here (mm up)
        self.bridge = 0.0
        self.holes_open = False
        self.pattern_open = False
        self.bridge_allowed = 0.0                 # how wide a hole's top may be bridged (mm): Voronoi ovals
        self.hole_share = 0.0
        self.head_fit = 0.0
        self.ceiling = 0.0
        self.floor_hole = None                    # a tissue box cover's hole through its top, on the bed
        self.floor_edge = None                    # ... and the shape of its rounded edge
        self.tissue = None                        # ... its length and width (mm)
        self.fn = None
        self.colour_fn = None                     # colours by a function: the formula ...
        self.colour_parts = None                  # ... and the pot cut into a part per filament
        self.frame = None                         # where the patterns are round the wall: your function's phi
        self.closed = None
        self.free = DRAWN in (self.p.shape1, self.p.shape2)    # a drawn outline: built point by point
        self.outer_rows = None
        try:
            if self._check():
                if self.free:
                    self._free_surface()
                    if self.errors:
                        return
                    self._free_printable()
                    inner = np.stack([sections.inset(row, self.wall) for row in self.P])
                    self._pot(self.P, inner)
                    self.outer_rows = [(zz, np.arctan2(r[:, 1], r[:, 0]), np.hypot(r[:, 0], r[:, 1]))
                                       for zz, r in zip(self.z, self.P)]
                else:
                    self._grid_size()
                    self._surface()
                    self._printable()
                    if self.rows is None:
                        c, s = np.cos(self.theta), np.sin(self.theta)
                        Ri = inset(self.theta, self.R, self.wall)
                        self._pot(np.stack([self.R * c, self.R * s], -1), np.stack([Ri * c, Ri * s], -1))
                    else:
                        self._shell()                 # low-poly: the facets' own shell
                self._measure()
                self._colours()
                if self.p.lid != NO_LID:
                    self._build_lid()
                self._advice()
        except ExprError as exc:
            self.errors.append(f"Your own function: {exc}")

    # ------------------------------------------------------------ checks
    def _check(self) -> bool:
        p = self.p
        if p.height < 5.0:
            self.errors.append("The vase must be at least 5 mm tall.")
        if len(p.silhouette) < 2 or min(d for _, d in p.silhouette) <= 0:
            self.errors.append("The outline needs at least two points, every one wider than nothing.")
        for key, label in (("line_width", "Line width"), ("layer_height", "Layer height"),
                           ("filament_d", "Filament diameter"), ("speed", "Print speed"),
                           ("max_flow", "Max flow"), ("density", "Filament density")):
            if getattr(p, key) <= 0:
                self.errors.append(f"{label} must be more than zero.")
        if p.facet_size <= 0:
            self.errors.append("Mesh detail must be more than zero.")
        try:
            self.fn = compile_expression(p.expression)
        except ExprError as exc:
            self.errors.append(f"Your own function: {exc}")
        if colour_style_of(p) == BY_FUNCTION:
            try:
                self.colour_fn = compile_expression(p.colour_expression)
            except ExprError as exc:
                self.errors.append(f"Your colour function: {exc}")
        return not self.errors

    def _grid_size(self):
        p = self.p
        self.H = H = float(p.height)
        sil = np.asarray(p.silhouette, dtype=float)
        tex = ((abs(p.rib_depth) if p.rib_count > 0 else 0.0) + (abs(p.ring_depth) if p.ring_count > 0 else 0.0)
               + (abs(p.bump_depth) if p.bump_around > 0 else 0.0) + 1.2 * max(p.organic_depth, 0.0))
        r_est = 0.5 * sil[:, 1].max() + tex
        step = max(p.facet_size, 0.15) * (2.6 if self.draft else 1.0)
        per = 10 if self.draft else 22                       # points round each lobe or rib
        lobes = [lobes_needed(p.shape1, p.count1)]
        if p.shape2 != SAME:
            lobes.append(lobes_needed(p.shape2, p.count2))
        if p.rib_count > 0:
            lobes.append(p.rib_count * (2 if p.rib_cross else 1))
        if p.bump_around > 0:
            lobes.append(p.bump_around)
        N = max(math.ceil(TAU * r_est / step), per * max(lobes), 96)
        M = max(math.ceil(H / step), (8 if self.draft else 16) * max(p.ring_count, 1), 24)
        if p.bump_around > 0:
            M = max(M, (8 if self.draft else 16) * p.bump_up)
        if p.organic_depth > 0:                             # a few points across every lump
            fine = max(p.organic_scale, 2.0) / (5 if self.draft else 10)
            N = max(N, math.ceil(TAU * r_est / fine))
            M = max(M, math.ceil(H / fine))
        if self.fn is not None:
            N = max(N, 180 if self.draft else 480)
        limit = 140_000 if self.draft else 1_200_000
        if N * M > limit:
            f = math.sqrt(limit / (N * M))
            N, M = max(int(N * f), 64), max(int(M * f), 16)
            spacing = step / f
            if not self.draft and spacing > 0.4:          # finer than that, nobody would see it
                self.notes.append(f"The surface detail was capped at about {spacing:.1f} mm to keep the mesh a "
                                  "manageable size.")
        self.N = (N + 3) // 4 * 4
        self.M = M

    # ----------------------------------------------------------- surface
    def twist_at(self, h):
        """How far the shape has turned at height h (radians)."""
        p = self.p
        if p.twist_style == OWN:
            deg = progress(OWN, h, p.twist_curve)
        else:
            deg = p.twist * progress(p.twist_style, h, swings=p.swings)
        return np.radians(deg)

    def _texture(self, frame, z, mean_r: float):
        """The surface patterns in mm, out (+) or in, at angles ``frame`` (rows, columns) and heights z."""
        p = self.p
        h = z / self.H
        tex = np.zeros(np.broadcast(frame, z[:, None]).shape)
        if p.rib_count > 0 and p.rib_depth != 0:
            k = 1.0 + 7.0 * p.rib_sharp ** 2
            lean = math.radians(p.rib_lean) * h[:, None]
            rib = (0.5 * (1.0 + np.cos(p.rib_count * (frame - lean)))) ** k
            if p.rib_cross:
                rib = np.maximum(rib, (0.5 * (1.0 + np.cos(p.rib_count * (frame + lean)))) ** k)
            tex += p.rib_depth * rib
        if p.ring_count > 0 and p.ring_depth != 0:
            k = 1.0 + 7.0 * p.ring_sharp ** 2
            tex += p.ring_depth * ((0.5 * (1.0 - np.cos(TAU * p.ring_count * h))) ** k)[:, None]
        if p.bump_around > 0 and p.bump_depth != 0:
            tex += p.bump_depth * (0.5 * (1.0 + np.cos(p.bump_around * frame)
                                          * np.cos(TAU * max(p.bump_up, 1) * h)[:, None])) ** 1.5
        if p.organic_depth > 0:
            tex += p.organic_depth * organic(frame, z[:, None], p.organic_scale, mean_r, p.organic_seed)
        return tex

    def _envelope(self, z):
        """How strong the surface patterns are at each height: the strength curve, faded at foot and rim."""
        p = self.p
        env = strength(p.strength, z / self.H, p.strength_curve)
        if p.fade_foot > 0:
            env = env * smoothstep(z / p.fade_foot)
        if p.fade_rim > 0:
            env = env * smoothstep((self.H - z) / p.fade_rim)
        return env

    def _surface(self):
        p, H, N, M = self.p, self.H, self.N, self.M
        self.z = z = np.linspace(0.0, H, M + 1)
        self.theta = theta = np.arange(N) * (TAU / N)
        self.dz, self.dth = H / M, TAU / N
        h = z / H
        sil = np.asarray(p.silhouette, dtype=float)
        R0, q = self._dome(z, 0.5 * pchip(sil[:, 0], sil[:, 1], h))
        self.tau = tau = self.twist_at(h)
        TH, TA = theta[None, :], tau[:, None]

        tab1 = blur(shape_table(p.shape1, p.count1, p.depth1, p.sharp1), self.dth)
        if p.shape2 != SAME:
            tab2 = blur(shape_table(p.shape2, p.count2, p.depth2, p.sharp2), self.dth)
            mix = change(p.morph, h, p.morph_curve, p.morph_swings)[:, None]
            mix = np.clip(mix, 0.0, 1.0)
        a1, a2 = math.radians(p.turn1), math.radians(p.turn2)

        def section(angle):
            s = sample(tab1, angle - a1)
            if p.shape2 != SAME:
                s = (1.0 - mix) * s + mix * sample(tab2, angle - a2)
            return s

        s = section(TH - TA)
        if p.lattice:
            # round the crossing ridges over a couple of mesh columns, so they don't alias
            steep = float(np.abs(np.diff(tab1)).max()) * TABLE / TAU
            s = smooth_max(s, section(TH + TA), 3.0 * self.dth * steep)
        r = R0[:, None] * s

        frame = TH - TA if p.texture_twist else np.broadcast_to(TH, r.shape)
        if p.even_spacing:
            frame = self._round_the_wall(r, tau if p.texture_twist else np.zeros_like(tau))
        self.frame = np.broadcast_to(frame, r.shape)
        r = r +(q * self._envelope(z))[:, None] * self._texture(frame, z, float(R0.mean()))
        if p.nose == RAISED_NOSE:
            # along the surface from the front (-y: the column a quarter turn before the start)
            front = r[:, 3 * N // 4]
            s = (np.mod(TH - 1.5 * math.pi + math.pi, TAU) - math.pi) * front[:, None]
            r = r + hollow.nose(s, z, p, 0.9 * math.tan(math.radians(p.max_overhang)))

        if self.fn is not None:
            env_vars = dict(theta=np.broadcast_to(TH, r.shape), phi=frame, z=z[:, None], h=h[:, None], r=r,
                            H=np.float64(H))
            add = self.fn(**env_vars)
            # does the function meet itself round the back?  Try it a whole turn on.
            wrap = self.fn(theta=np.full((M + 1, 1), TAU), phi=frame[:, :1] + TAU, z=z[:, None],
                           h=h[:, None], r=r[:, :1], H=np.float64(H))
            if float(np.abs(wrap[:, 0] - add[:, 0]).max()) > 0.05:
                self.warnings.append(
                    "Your own function doesn't meet itself round the vase, so there is a step "
                    "up the back. Use whole numbers with the angle, e.g. sin(5*theta), not sin(2.5*theta).")
            r = r + add
        if p.closed_top:                          # nothing sticks out past the point, patterns and all
            r = np.minimum(r, self._cone(z)[:, None])

        floor_r = max(1.5, 2.0 * self.wall)
        near = r < floor_r
        if p.closed_top:                          # a closed top's point comes in to it, as it should
            near &= (self._cone(z) > 2.0 * floor_r)[:, None]
        if near.any():
            self.notes.append(f"Where the shape came near the middle it is kept {floor_r:.1f} mm out from it.")
        self.R_design = np.maximum(r, floor_r)

    def _round_the_wall(self, r, start):
        """How far round the wall each grid point is, as an angle - 2 pi all the way round - measured along the
        wall from the direction ``start`` (each row's), rather than as the angle from the middle: patterns laid
        out by it are as close together on a box's long sides as round its ends."""
        N = self.N
        c, s = np.cos(self.theta), np.sin(self.theta)
        x, y = r * c, r * s
        step = np.hypot(np.roll(x, -1, axis=1) - x, np.roll(y, -1, axis=1) - y)
        along = np.concatenate([np.zeros((len(r), 1)), np.cumsum(step, axis=1)], axis=1)   # (rows, N + 1)
        share = along / along[:, -1:] * TAU
        f = np.mod(start, TAU) / self.dth                     # where each row starts, between two columns
        i0 = np.floor(f).astype(np.intp) % N
        t = f - np.floor(f)
        rows = np.arange(len(r))
        first = share[rows, i0] * (1.0 - t) + share[rows, i0 + 1] * t
        return share[:, :N] - first[:, None]

    def _cone(self, z):
        """A closed top's point: the widest the vase may be at each height, leaning in at a little under the
        overhang limit up to a point the width of the narrowest the wall may come to the axis."""
        tip = max(1.5, 2.0 * self.wall)
        return tip + (self.H - z) * 0.92 * math.tan(math.radians(self.p.max_overhang))

    def _dome(self, z, R0):
        """The outline's radius at each height, closed over in a point if the top is closed; and how far each
        height was narrowed (1: not at all), for the patterns to shrink with it."""
        if not self.p.closed_top:
            return R0, np.ones_like(R0)
        # the lesser of the outline and the point, rounded where they meet (never leaning more than either)
        cone = self._cone(z)
        k = 0.12 * float(R0.max())
        capped = np.minimum(R0, cone) - k * np.log1p(np.exp(-np.abs(R0 - cone) / k))
        q = capped / np.maximum(R0, 1e-9)
        narrowed = np.nonzero(q < 0.999)[0]
        self.dome_from = float(z[narrowed[0]]) if len(narrowed) else self.H
        return capped, q

    # ----------------------------------------------------- printable solid
    def _rows(self, R):
        """The low-poly rings: (z, angles, radii) for each row of facets."""
        p, H = self.p, self.H
        rng = np.random.default_rng(int(p.facet_seed))
        Nf, Mf = max(int(p.facets_around), 3), max(int(p.facets_up), 1)
        rows = []
        for j in range(Mf + 1):
            zj = H * j / Mf
            a = TAU * np.arange(Nf) / Nf + (j % 2) * math.pi / Nf + float(self.twist_at(np.array([zj / H]))[0])
            if p.facet_rough > 0:
                a = a + rng.uniform(-0.35, 0.35, Nf) * p.facet_rough * TAU / Nf
            r = self._sample(R, zj, a)
            if p.facet_rough > 0:
                r = r * (1.0 + rng.uniform(-0.05, 0.05, Nf) * p.facet_rough)
            rows.append((zj, a, r))
        return rows

    def _sample(self, R, zq, aq):
        """The radius between the grid points (bilinear, round the back too)."""
        fj = min(max(zq / self.dz, 0.0), self.M)
        j0 = min(int(fj), self.M - 1)
        tj = fj - j0
        fi = np.mod(aq, TAU) / self.dth
        i0 = np.floor(fi).astype(np.int64)
        ti = fi - i0
        i0 %= self.N
        i1 = (i0 + 1) % self.N
        lo = R[j0, i0] * (1 - ti) + R[j0, i1] * ti
        hi = R[j0 + 1, i0] * (1 - ti) + R[j0 + 1, i1] * ti
        return lo * (1 - tj) + hi * tj

    def _solid(self, R):
        """The solid to export from a surface: (verts, faces, band of each wall face, wall face count, rows)."""
        rows = self._rows(R) if self.p.facets else None
        if rows is None:
            verts, faces, band, first, last = grid_side(self.z, self.theta, R)
        else:
            verts, faces, band, first, last = loft_side(rows)
        nv = len(verts)
        verts = np.concatenate([verts, [[0.0, 0.0, 0.0], [0.0, 0.0, self.H]]])
        side = len(faces)
        faces = np.concatenate([faces, fan(nv, first, up=False), fan(nv + 1, last, up=True)])
        return verts, faces, band, side, rows

    def _soften(self, target, scale):
        """The design softened, with the correction smoothed round the vase and softened again.

        Each column is softened on its own, so on its own the correction can
        differ a little from column to column and leave fine streaks; smoothing
        it sideways and softening once more keeps the surface clean.
        """
        base = self.R_base
        R = soften(base, self.dth, self.dz, target, scale)
        for _ in range(2):
            fix = blur_around(R - base, 2.0)
            R = soften(base + fix, self.dth, self.dz, target, scale)
        return R

    def _printable(self):
        p = self.p
        target = p.max_overhang
        scale = np.ones_like(self.R_design)       # where the limit has to be tighter than it looks
        R = self.R_design
        self.R_base = self.R_design
        if p.soften:                              # a fast twist first: gentler flanks, layer by layer
            omega = np.abs(np.gradient(self.tau, self.dz))
            self.R_base = ease_twist(self.R_design, self.dth, omega, p.max_overhang)
        for attempt in range(14 if p.soften else 1):
            R = self._soften(target, scale) if p.soften else self.R_design
            verts, faces, band, side, rows = self._solid(R)
            lean = lean_angles(verts, faces[:side])
            worst = float(lean.max())
            if worst <= p.max_overhang + TOLERANCE or not p.soften:
                break
            if rows is None:
                # tighten only round the faces that still lean too far
                # by as much as each face is over, spread a little and feathered over a few columns
                # and rows, so the tightening itself leaves no crease
                over = lean > p.max_overhang + 0.5 * TOLERANCE
                cut = 1.0 - math.tan(math.radians(p.max_overhang - 0.25)) / np.tan(np.radians(lean[over]))
                cut = np.clip(cut + 0.03, 0.03, 0.6)
                corner = faces[:side][over].ravel()
                keep = corner < (self.M + 1) * self.N
                j, i = np.divmod(corner[keep], self.N)
                tight = np.zeros_like(scale)
                np.maximum.at(tight, (j, i), np.repeat(cut, 3)[keep])
                for axis in (0, 1):
                    tight = np.maximum(tight, np.maximum(np.roll(tight, 1, axis), np.roll(tight, -1, axis)))
                tight = blur_around(tight, 1.5)
                scale *= 1.0 - np.clip(tight, 0.0, 0.6)
                if attempt >= 6:                  # still not there: ask a little less everywhere too
                    target -= max(1.0, worst - p.max_overhang)
            else:
                # low-poly: the facets cut across the softened surface, so ask for less everywhere
                target -= max(0.75, worst - p.max_overhang)
                if target < 2.0:
                    break
        self.R, self.rows = R, rows
        self.verts, self.faces, self.side = verts, faces, side
        self.band, self.lean = band, lean
        self.worst = worst
        self.softened = float(np.abs(R - self.R_design).max()) if p.soften else 0.0
        self.row_moved = np.abs(R - self.R_design).max(axis=1) if rows is None else None
        if not self.draft:
            self.closed = edge_check(faces)[0]
        nb = int(band.max()) + 1
        self.band_lean = np.zeros(nb)
        np.maximum.at(self.band_lean, band, lean)
        self.triangles = len(faces)
        lo, hi = verts.min(0), verts.max(0)
        self.size = hi - lo
        self.top = self.H

    # --------------------------------------------------------- shown shell
    @property
    def wall(self) -> float:
        """How thick the printed wall is: one spiral line, or a fake vase's walls side by side."""
        p = self.p
        return p.line_width * (max(int(p.walls), 1) if p.vase_mode == FAKE_VASE else 1)

    @property
    def normal(self) -> bool:
        """Printed normally, with walls - rather than seamless, in spiral vase mode."""
        return self.p.vase_mode == FAKE_VASE

    def _pot(self, O, I):
        """What the printer makes: the hollow pot - the outer face O and inner face I (K, N, 2) at the grid's
        heights, the floor or an open bottom, the rim - with any holes cut right through. For a normal print it
        is what is exported; seamless, it is what the single line makes, for the 3D view."""
        p = self.p
        zb = 0.0 if p.open_bottom else min(max(p.bottom, p.layer_height), 0.5 * self.H)
        self.zb = zb
        f = self._holes(O, zb)
        V = self._colour_field(O)                 # colours by a function: carried along with the rows
        rows = [O, I, f] + ([] if V is None else [V])
        if p.open_bottom:
            zs, kb = self.z, None
        else:
            zs, rows, at = hollow.insert_rows(self.z, rows, [zb])
            kb = at[zb]
        Os, Is, fs = rows[:3]
        V = None if V is None else rows[3]
        b = None
        if p.hole_swell > 0 and (fs > 0).any():
            # rounded edges: the wall swells out and in round every hole, curving from outside to in
            far = max(6.0, 0.5 * p.hole_size) if p.holes != NO_HOLES else 6.0
            b = hollow.swell(fs, zs, p.hole_swell, far, 0.6 * math.tan(math.radians(p.max_overhang)))
        kr = self._roof(zs, Os, kb) if p.closed_top else None
        if p.box and p.tissue_hole != NO_TISSUE and kb is not None:
            self.floor_hole = self._tissue_hole(Is[kb])
            self.floor_edge = tissue_edge(zb, p.max_overhang)
        kn = None
        seam = None
        if p.lid != NO_LID and p.lid_seamless and kr is None:
            seam = self._seamless_rows(zs, Os, Is, fs, b, V, kb)
        if seam is not None:
            zs, Os, Is, fs, b, V, kn = seam
        elif p.lid == SCREW_LID and kr is None:
            self.lid_spec = lid_mod.screw_spec(Os[-1], Is[-1], self.wall, p)
            self.neck_from = float(zs[-1]) - 1e-6
            z_add, O_add, I_add = lid_mod.neck_rows(float(zs[-1]), Os[-1], Is[-1], self.lid_spec, draft=self.draft)
            kn = len(zs) - 1
            self.neck_h = float(z_add[-1] - zs[-1])
            zs = np.concatenate([zs, z_add])
            Os = np.concatenate([Os, O_add], axis=0)
            Is = np.concatenate([Is, I_add], axis=0)
            fs = np.concatenate([fs, np.full((len(z_add), Os.shape[1]), -1.0)], axis=0)
            if b is not None:
                b = np.concatenate([b, np.zeros((len(z_add), Os.shape[1]))], axis=0)
            if V is not None:
                V = np.concatenate([V, np.broadcast_to(V[-1:], (len(z_add), Os.shape[1])).copy()], axis=0)
            self.H = float(zs[-1])
            self.top = self.H
        if not self.draft:
            # leave out the rows and columns that lie in line with their neighbours: far fewer triangles where the
            # wall is flat or straight, every one kept where a pattern, a hole or a curve needs it
            b = np.zeros_like(fs) if b is None else b
            # colours by a function: kept as true as the wall is, in mm, where its changes of colour lie - and no
            # cell left spanning more than a fifth of a colour, its wave round each colour bending away from a line
            extra = None
            if V is not None:
                per_mm = float(np.median(_colour_rate(zs, Os, V))) or 1.0
                extra = [V / per_mm, 0.1 * np.sin(TAU * V), 0.1 * np.cos(TAU * V)]
            keep = [k for k in (kb, kr) if k is not None] + ([] if kn is None else list(np.atleast_1d(kn)))
            zs, Os, Is, fs, b, rk, *more = hollow.simplify(zs, Os, Is, fs, b, sorted(set(keep)), extra=extra)
            V = more[0][0] * per_mm if more else None
            kb = None if kb is None else int(np.searchsorted(rk, kb))
            kr = None if kr is None else int(np.searchsorted(rk, kr))
        verts, faces, kinds = hollow.pot(zs, Os, Is, fs, floor_row=kb, roof_row=kr, swell=b,
                                         floor_hole=self.floor_hole, floor_edge=self.floor_edge)
        kinds, self.bridge, side_worst = hollow.bridges(verts, faces, kinds, p.max_overhang,
                                                        longest=max(8.0, self.bridge_allowed + 1.0))
        kinds = self._seam_kinds(verts, faces, kinds)
        self.pot_rows = (zs, Os, Is, fs, kb, kr, np.zeros_like(fs) if b is None else b)
        if V is not None:
            self.colour_parts = self._colour_parts(V)
        lo, hi = (0 if kb is None else kb), (len(zs) - 1 if kr is None else kr)
        if kr is not None:
            self.ceiling = hollow.bridge_span(Is[kr])
            fs = np.where(np.arange(len(zs))[:, None] >= kr, np.minimum(fs, -1e-9), fs)
        # the head it fits: round the inside, where the head goes in - the narrowest place below the
        # widest; a mask, the widest place of the head it is shaped round
        per = hollow.row_lengths(Is[lo:hi + 1])[2]
        widest = int(np.argmax(per))
        fit = float(per.max() if p.around < 360.0 else per[:widest + 1].min())
        self.head_fit = max(fit - HEAD_ROOM, 0.0)
        self.holes_open = bool((fs > 0).any())
        self.hole_share = float((fs > 0).mean()) if self.holes_open else 0.0
        self._set_shell(verts, faces, kinds)
        if self.colour_parts is not None:         # shown as the parts it prints as, each in its colour
            vs, fs_, ks, fil, n = [], [], [], [], 0
            for k, v, fc, kd in self.colour_parts:
                vs.append(v)
                fs_.append(fc + n)
                ks.append(self._seam_kinds(v, fc, kd))
                fil.append(np.full(len(v), k))
                n += len(v)
            self.show_verts, self.show_faces = np.concatenate(vs), np.concatenate(fs_)
            self.show_lean = self._lean(self.show_verts, self.show_faces, np.concatenate(ks))
            self.show_fil = np.concatenate(fil)
        self.worst = max(self.worst, side_worst)
        if (self.lid_spec is not None or self.seam_spec is not None) and (self.shell_lean >= 0).any():
            # the neck, and the thickening under a seamless lid's step: built here, so checked here
            low = self.shell_verts[self.shell_faces][:, :, 2].min(axis=1) >= self.neck_from
            mine = self.shell_lean[low]
            if (mine >= 0).any():
                self.worst = max(self.worst, float(mine[mine >= 0].max()))
        if self.normal:                               # what is exported, and what the panel counts
            self.triangles = len(faces)
            self.size = verts.max(0) - verts.min(0)
            if not self.draft:
                self.closed = bool(self.closed) and edge_check(faces)[0]
        self.inner_rows = [(zz, np.arctan2(r[:, 1], r[:, 0]), np.hypot(r[:, 0], r[:, 1]))
                           for zz, r in zip(zs[lo:hi + 1], Is[lo:hi + 1])]

    def _tissue_hole(self, inside):
        """The hole in a tissue box cover's top for the tissues to come out of, as a loop round the middle,
        anticlockwise - kept TISSUE_MARGIN clear of the walls inside. None if there is no room for it."""
        p = self.p
        along_y = p.turn1 % 180.0 > 45.0                         # the box's length runs along y
        half = np.abs(np.asarray(inside, dtype=float)).max(axis=0) - TISSUE_MARGIN
        long_room, short_room = (half[1], half[0]) if along_y else (half[0], half[1])
        w = min(0.5 * p.tissue_width, short_room)
        length = w if p.tissue_hole == TISSUE_ROUND else max(min(0.5 * p.tissue_length, long_room), w)
        if p.tissue_hole == TISSUE_ROUND:
            w = length = min(w, long_room)
        if w < 3.0:
            self.notes.append("There is no room in the top for the tissue hole.")
            return None
        if w < 0.5 * p.tissue_width - 0.05 or (p.tissue_hole != TISSUE_ROUND and length < 0.5 * p.tissue_length - 0.05):
            self.notes.append(f"The tissue hole was made smaller, to keep {TISSUE_MARGIN:g} mm of the top round it.")
        step = max(p.facet_size, 0.3) * (2.6 if self.draft else 1.0)
        if p.tissue_hole == TISSUE_OVAL:
            n = max(int(2.0 * math.pi * max(length, w) / step), 48)
            t = np.arange(n) * (TAU / n)
            xs, ys = length * np.cos(t), w * np.sin(t)
        else:                                                    # a slot: round ends; a circle
            n = max(int((4.0 * length + 2.3 * w) / step), 48)
            xs, ys = rounded_rectangle(length, w, w, per=n)
        self.tissue = (2.0 * length, 2.0 * w)
        return np.stack([-ys, xs] if along_y else [xs, ys], axis=1)

    def _roof(self, zs, Os, kb):
        """The row a closed top's ceiling is on: as high as leaves the point above it as thick as the floor,
        where the wall still has room inside it."""
        p = self.p
        rmin = np.hypot(Os[..., 0], Os[..., 1]).min(axis=1)
        top = self.H - max(p.bottom, 2.0 * p.layer_height)
        ok = np.nonzero((rmin >= self.wall + 0.6) & (zs <= top + 1e-9) & (np.arange(len(zs)) > (kb or 0) + 1))[0]
        if not len(ok):
            self.notes.append("The vase is too small to close over at the top: it is left open.")
            return None
        return int(ok[-1])

    def _set_shell(self, verts, faces, kinds=None):
        """The shell to show, and how far each face leans."""
        lean = self._lean(verts, faces, kinds)
        self.shell_verts, self.shell_faces, self.shell_kind, self.shell_lean = verts, faces, kinds, lean
        self.show_verts, self.show_faces, self.show_lean, self.show_fil = verts, faces, lean, None

    def _lean(self, verts, faces, kinds=None):
        """How far each face leans: a hole's side only counts where it leans out over the hole (its sill faces
        up, and prints as it is); the bridge at a hole's very top is as steep as allowed."""
        lean = lean_angles(verts, faces)
        if kinds is not None:
            over = np.degrees(np.arcsin(np.clip(-face_normals(verts, faces)[:, 2], 0.0, 1.0)))
            lean = np.where(kinds == hollow.SIDE, over, lean)
            lean = np.where(kinds == hollow.TIP, np.minimum(over, self.p.max_overhang), lean)
            lean = np.where(kinds == hollow.CAP, -1.0, lean)
        return lean

    def _colour_field(self, O):
        """Colours by a function: its value at each point of the outer face O (K, N, 2) at the grid's heights,
        with the same variables as your own function's - or None."""
        if self.colour_fn is None:
            return None
        K, N = O.shape[:2]
        theta = np.mod(np.arctan2(O[..., 1], O[..., 0]), TAU)
        phi = self.frame if self.frame is not None and self.frame.shape == (K, N) else theta
        z = self.z[:, None]
        v = self.colour_fn(theta=theta, phi=phi, z=z, h=z / self.H, r=np.hypot(O[..., 0], O[..., 1]),
                           H=np.float64(self.H))
        v = np.broadcast_to(np.asarray(v, dtype=float), (K, N)).copy()
        if not np.isfinite(v).all():
            self.warnings.append("Your colour function isn't a number everywhere: filament 1 is used there.")
            v = np.where(np.isfinite(v), v, 0.0)
        return v

    def _colour_parts(self, V):
        """Colours by a function: the pot as a closed part per filament, [(filament, verts, faces, kinds)]. The
        value V at each grid point, rounded down, is the filament less one; each part is the pot with the rest
        cut away as holes are, so neighbouring parts meet along the same edge. The floor, and a closed top's
        point, are each one part, in the colour most of the wall has where it meets them."""
        zs, Os, Is, fs, kb, kr, sw = self.pot_rows
        n = max(1, min(int(self.p.colours_used), 4))
        V = np.where(np.abs(V - np.round(V)) < 1e-6, V + 2e-6, V)     # never exactly on a change of colour
        idx = np.clip(np.floor(V), 0, n - 1).astype(int)
        mm = 1.0 / np.maximum(_colour_rate(zs, Os, V), 1e-3)          # colour steps into mm, as the holes' are
        lo, hi = (0 if kb is None else kb), (len(zs) - 1 if kr is None else kr)
        wall = fs.copy()                          # the parts' ends meet the floor and the top all the way round
        for k in {lo, hi}:
            wall[k] = np.minimum(wall[k], -1e-9)
        parts = []

        def add(fil, rows, f, **ends):
            v, fc, kinds = hollow.pot(zs[rows], Os[rows], Is[rows], f[rows], swell=sw[rows], **ends)
            if len(fc):
                parts.append((fil, v, fc, kinds))

        if kb is not None:
            add(1 + int(np.bincount(idx[kb], minlength=n).argmax()), slice(0, kb + 1), fs, floor_row=kb,
                floor_hole=self.floor_hole, floor_edge=self.floor_edge)
        for c in range(n):
            # how far outside this filament's part each point is, in mm: cut away as holes are. Away from the
            # holes it is the colour alone, so the cut lands just where the colour changes, however long the
            # grid's cells; near a hole, whichever cuts more
            g = np.full(V.shape, -1e6)
            if c > 0:
                g = np.maximum(g, (c - V) * mm)
            if c < n - 1:
                g = np.maximum(g, (V - (c + 1)) * mm)
            f = np.where(wall < -0.5, g, np.maximum(wall, g))
            if (f[lo:hi + 1] <= 0).any():
                add(c + 1, slice(lo, hi + 1), f)
        if kr is not None:
            add(1 + int(np.bincount(idx[kr], minlength=n).argmax()), slice(kr, len(zs)), fs, roof_row=0)
        return parts

    def _holes(self, O, zb):
        """The hole pattern on the grid: how far inside a hole each point is (mm, below nought in the wall),
        with pointed tops that print without support."""
        p = self.p
        K, N = O.shape[:2]
        f = np.full((K, N), -1.0)
        if not self.normal:
            return f
        seg, along, L = hollow.row_lengths(O)
        slope = 0.85 * math.tan(math.radians(p.max_overhang))
        face = None
        if face_holes(p) or p.around < 360.0:
            face = hollow.openings(hollow.from_front(O, seg, along, L), self.z, L, p)
            if (face > 0).any():
                face = hollow.pointed_tops(face, self.z, O, slope)
            f = face
        bridge = None
        if p.holes != NO_HOLES:
            # a strut's width of wall round the face and along the edges
            room = None if face is None else -face - max(p.hole_strut, 2.0)
            pattern, spans = self._pattern_holes(O, zb, seg, along, L, room)
            self.pattern_open = bool((pattern > 0).any())
            f = pattern if face is None else np.maximum(face, pattern)
            if spans is not None:                 # Voronoi ovals: their round tops close over a short bridge
                bridge = np.where(pattern > 0, spans, 0.0)
                self.bridge_allowed = float(bridge.max())
        if not (f > 0).any():
            return f
        return hollow.pointed_tops(f, self.z, O, slope, bridge)

    def _pattern_holes(self, O, zb, seg, along, L, room=None):
        """The pattern of holes, Voronoi, round, diamonds or slots, as a hole field - only where room is above
        nought, if given."""
        p = self.p
        K, N = O.shape[:2]
        # the holes turn with the twist - but no faster than a wall may lean, so their sides stay printable
        turn = np.zeros(K)
        if p.texture_twist:
            r = np.maximum(L / TAU, 1.0)
            turn = limit_slope(self.tau.astype(float), 0.6 * math.tan(math.radians(p.max_overhang))
                               * np.diff(self.z) / np.minimum(r[1:], r[:-1]))
        # measured round each row from the point at that angle
        ang = np.arctan2(O[..., 1], O[..., 0])
        c0 = np.argmin(np.abs(np.mod(ang - turn[:, None] + math.pi, TAU) - math.pi), axis=1)
        start = along[np.arange(K), c0]
        t = np.mod((along - start[:, None]) / L[:, None], 1.0)
        z_lo = zb + max(p.hole_foot, 0.0)
        z_hi = (self.dome_from if p.closed_top else self.H) - p.hole_rim
        f, spans = hollow.hole_field(p.holes, t, self.z, L, p.hole_size, p.hole_strut, p.hole_jitter, p.hole_seed,
                                     z_lo, z_hi, room, 0.85 * math.tan(math.radians(p.max_overhang)),
                                     min(VORONOI_BRIDGE * p.hole_size, VORONOI_LONGEST))
        if not (f > 0).any():
            self.notes.append("There is no room for the holes between the plain foot and rim: make the vase "
                              "taller, the holes smaller, or the plain foot and rim less.")
        return f, spans

    def print_mesh(self):
        """The vase as one closed mesh for the slicer: the hollow pot for a normal print, the solid for
        spiral vase mode."""
        if self.normal:
            return self.shell_verts, self.shell_faces
        return self.verts, self.faces

    def export_mesh(self):
        """The mesh to save for the slicer: print_mesh, simplified (see ``lighter``)."""
        return lighter(*self.print_mesh())

    def export_parts(self):
        """The parts to save for the slicer: print_parts, each simplified (see ``lighter``)."""
        return [(fil, *lighter(v, f)) for fil, v, f in self.print_parts()]

    def print_parts(self):
        """The vase for the slicer as [(filament, verts, faces)]: printed normally, the hollow pot, a part for
        each band of colour; seamless, the solid. When a matching lid is enabled, it is appended as its own part."""
        if not self.normal:
            parts = self.band_parts()
        elif self.pot_rows is None:
            parts = self._loft_parts()
        elif self.colour_parts is not None:
            parts = [(fil, v, f) for fil, v, f, _ in self.colour_parts]
        else:
            zs, Os, Is, fs, kb, kr, swollen = self.pot_rows
            floor = kb is not None
            # bands start on top of the floor, and the solid point of a closed top is one with the band below it
            lowest = (zs[kb] if floor else 0.0) + 0.5 * self.p.layer_height
            highest = zs[-1] if kr is None else zs[kr] - 0.5 * self.p.layer_height
            tops = sorted({max(z, lowest) for z, _ in self.bands[1:] if z < min(self.H - 1e-6, highest)})
            z2, (O2, I2, f2, s2), at = hollow.insert_rows(zs, [Os, Is, fs, swollen], tops)
            kb2 = int(np.argmin(np.abs(z2 - zs[kb]))) if floor else None
            kr2 = None if kr is None else int(np.argmin(np.abs(z2 - zs[kr])))
            bounds = [0] + [at[t] for t in tops] + [len(z2) - 1]
            fils = [fil for _, fil in self.bands][:len(bounds) - 1]
            parts = []
            for fil, a, b in zip(fils, bounds[:-1], bounds[1:]):
                rows = slice(a, b + 1)
                verts, faces, _ = hollow.pot(z2[rows], O2[rows], I2[rows], f2[rows],
                                             floor_row=kb2 if (floor and a == 0) else None,
                                             roof_row=kr2 - a if (kr2 is not None and b == len(z2) - 1) else None,
                                             swell=s2[rows], floor_hole=self.floor_hole if a == 0 else None,
                                             floor_edge=self.floor_edge)
                parts.append((fil, verts, faces))
        if self.lid_verts is not None:
            parts.append((self._lid_fil(), self.lid_verts, self.lid_faces))
        return parts

    def bed_position(self):
        """(x, y, 0) on the printer bed that centres the exported model (vase, and lid if any)."""
        p = self.p
        if self.lid_verts is None:
            return (p.bed_x / 2.0, p.bed_y / 2.0, 0.0)
        lo, hi = self.shell_verts.min(0), self.shell_verts.max(0)
        return (p.bed_x / 2.0 - 0.5 * float(lo[0] + hi[0]),
                p.bed_y / 2.0 - 0.5 * float(lo[1] + hi[1]),
                0.0)

    def _build_lid(self):
        """Build the matching lid (slip-fit or screw-on), place it beside the vase on z = 0, and merge it into
        the displayed and exported meshes and sums."""
        p = self.p
        if self.seam_spec is not None:
            lv, lf, ll = lid_mod.build_seamless_lid(*self.lid_band, self.seam_spec, draft=self.draft)
        elif p.lid == SCREW_LID and self.lid_spec is not None:
            lv, lf, ll = lid_mod.build_screw_lid(self.lid_spec, p, draft=self.draft)
        else:
            if p.lid_seamless and self.pot_rows is None:
                self.notes.append("A lid that carries the vase on needs a smooth wall, not low-poly facets: "
                                  "it is made plain.")
            if p.lid == SCREW_LID and self.lid_spec is None:
                self.notes.append("Screw-on threads need a smooth wall, not low-poly facets: made as a slip-fit lid.")
            if self.pot_rows is not None:
                _, Os, Is, *_ = self.pot_rows
                O_top, I_top = Os[-1], Is[-1]
            else:
                _, oa, orad = self.rows[-1]
                _, ia, irad = self.inner_rows[-1]
                O_top = np.stack([orad * np.cos(oa), orad * np.sin(oa)], axis=-1)
                I_top = np.stack([irad * np.cos(ia), irad * np.sin(ia)], axis=-1)
            lv, lf, ll = lid_mod.build_slip_lid(O_top, I_top, self.wall, p, draft=self.draft)
        lv, self.lid_offset = lid_mod.place_beside(lv, self.shell_verts, gap=10.0)
        self.lid_verts, self.lid_faces, self.lid_lean = lv, lf, ll
        if not self.draft:
            self.closed = bool(self.closed) and edge_check(lf)[0]
        if (ll >= 0).any():
            self.worst = max(self.worst, float(ll[ll >= 0].max()))

        # Add lid filament and print time to the sums
        lid_vol = max(mesh_volume(lv, lf), 0.0)
        fil_area = math.pi * (p.filament_d / 2.0) ** 2
        self.grams += lid_vol / 1000.0 * p.density
        self.metres += lid_vol / fil_area / 1000.0
        v = min(p.speed, p.max_flow / max(p.line_width * p.layer_height, 1e-6))
        self.seconds += lid_vol / max(p.line_width * p.layer_height * v, 1e-3)

        # Merge into shell_* (for export_mesh, Section view, contour) and show_* (for 3D view)
        n_shell = len(self.shell_verts)
        self.shell_verts = np.concatenate([self.shell_verts, lv], axis=0)
        self.shell_faces = np.concatenate([self.shell_faces, lf + n_shell], axis=0)
        self.shell_lean = np.concatenate([self.shell_lean, ll], axis=0)
        if self.shell_kind is not None:
            lid_kind = np.where(ll < 0, hollow.CAP, hollow.OUTER)
            self.shell_kind = np.concatenate([self.shell_kind, lid_kind], axis=0)
        if self.show_fil is not None:
            n_show = len(self.show_verts)
            lid_fil = self._lid_fil()
            self.show_verts = np.concatenate([self.show_verts, lv], axis=0)
            self.show_faces = np.concatenate([self.show_faces, lf + n_show], axis=0)
            self.show_lean = np.concatenate([self.show_lean, ll], axis=0)
            self.show_fil = np.concatenate([self.show_fil, np.full(len(lv), lid_fil)], axis=0)
        else:
            self.show_verts, self.show_faces, self.show_lean = self.shell_verts, self.shell_faces, self.shell_lean
            if self.seam_spec is not None and not self.gradient and len(self.bands) > 1 and self._lid_fil() != self.bands[0][1]:
                # bands of colour: the 3D view colours by height, but the lid prints in its own band's colour
                starts = np.array([z for z, _ in self.bands])
                fils = np.array([f for _, f in self.bands])
                body = fils[np.clip(np.searchsorted(starts, self.shell_verts[:n_shell, 2], side="right") - 1,
                                    0, len(fils) - 1)]
                self.show_fil = np.concatenate([body, np.full(len(lv), self._lid_fil())])
        self.triangles = len(self.shell_faces)
        self.size = self.shell_verts.max(0) - self.shell_verts.min(0)

    def _lid_fil(self) -> int:
        """The filament the lid prints in: a seamless lid, that of the band of colour it carries on; else the
        first band's."""
        if not self.bands:
            return 1
        if self.seam_spec is None:
            return self.bands[0][1]
        z_probe = min(self.seam_spec["z_cut"] + 0.5 * self.p.layer_height, self.seam_spec["H"])
        return [f for z, f in self.bands if z <= z_probe + 1e-9][-1]

    def _seam_kinds(self, verts, faces, kinds):
        """A seamless lid's step from the wall to the neck faces up, printed like a rim: counted as one, not
        as a wall leaning over."""
        if self.seam_spec is None or kinds is None or not len(faces):
            return kinds
        z_cut = self.seam_spec["z_cut"]
        fz = verts[faces][:, :, 2]
        step = ((fz >= z_cut - 1e-6) & (fz <= z_cut + lid_mod.SEAM_STEP + 1e-6)).all(axis=1)
        up = face_normals(verts, faces)[:, 2] > 0.5
        kinds = np.asarray(kinds).copy()
        kinds[step & up & (kinds == hollow.OUTER)] = hollow.CAP
        return kinds

    def _seamless_rows(self, zs, Os, Is, fs, b, V, kb):
        """A seamless lid: the top band of the wall is cut off to be the lid's outside, and the wall steps in
        to a neck for the lid to go over - its inside sloping in below the step so nothing overhangs. Returns
        the vase's rows (zs, Os, Is, fs, b, V) and the rows to keep, or None (and a note) if there is no room."""
        p = self.p
        H = float(zs[-1])
        lh = p.layer_height
        z_cut = round((H - p.lid_thickness - p.lid_height) / lh) * lh   # on a layer, so the rim and step meet
        zb = float(zs[kb]) if kb is not None else 0.0
        fallback = " - the lid is made plain instead."
        if z_cut < zb + 4.0:
            self.notes.append("The vase is too short for a lid that carries it on" + fallback)
            return None
        n_extra = (b is not None) + (V is not None)
        rows = [Os, Is, fs] + ([b] if b is not None else []) + ([V] if V is not None else [])
        zs, rows, at = hollow.insert_rows(zs, rows, [z_cut])
        k = at[z_cut]
        spec, why = lid_mod.seamless_spec(zs[k:], rows[0][k:], rows[1][k], self.wall, p, H, z_cut)
        if spec is None:
            self.notes.append(f"The lid can't carry the vase on: {why}" + fallback)
            return None
        rows = [np.array(r, copy=True) for r in rows]
        Os, Is, fs = rows[:3]
        # under the step the inside closes in to the neck's inside, no steeper than a thread's flank, so nothing
        # overhangs: each point no further out than a cone spreading down from the neck's inside
        slope = 0.8 * spec["max_tan"]
        k_lo = k
        for j in range(k, (kb if kb is not None else -1), -1):
            r_i = np.hypot(Is[j, :, 0], Is[j, :, 1])
            cone = spec["r_in"] + (z_cut - zs[j]) * slope
            if j < k and (cone >= r_i).all():
                break
            Is[j] = Is[j] * (np.minimum(r_i, cone) / np.maximum(r_i, 1e-9))[:, None]
            k_lo = j
        if kb is not None and k_lo <= kb + 1:
            self.notes.append("The vase is too short for a lid that carries it on" + fallback)
            return None
        Is[k] = spec["Cin"]
        fs[zs >= zs[k_lo] - 2.0] = np.minimum(fs[zs >= zs[k_lo] - 2.0], -1.0)  # no holes in the thick part
        k_ch = k_lo
        self.neck_from = float(zs[k_lo]) - 1e-6
        self.lid_band = (zs[k:].copy(), Os[k:].copy())
        z_n, O_n, I_n = lid_mod.seam_neck_rows(spec, draft=self.draft)
        n, N = len(z_n), Os.shape[1]
        out = [np.concatenate([zs[:k + 1], z_n]), np.concatenate([Os[:k + 1], O_n]),
               np.concatenate([Is[:k + 1], I_n]), np.concatenate([fs[:k + 1], np.full((n, N), -1.0)])]
        more = rows[3:]
        b2 = np.concatenate([more[0][:k + 1], np.zeros((n, N))]) if b is not None else None
        V2 = None
        if V is not None:
            Vr = more[-1]
            V2 = np.concatenate([Vr[:k + 1], np.broadcast_to(Vr[k:k + 1], (n, N))])
        assert len(more) == n_extra
        self.seam_spec = spec
        if spec["kind"] == SCREW_LID:
            self.lid_spec = spec
        return (*out, b2, V2, [k_ch, k, k + 1])

    def _loft_parts(self):
        """Low-poly, printed normally: the facets' hollow shell, a part for each band of colour."""
        w, zb = self.wall, self.zb
        tops = [zs for zs, _ in self.bands[1:]] + [self.H]
        parts = []
        for (lo, fil), hi in zip(self.bands, tops):
            lo = max(lo, zb + 0.5 * self.p.layer_height) if lo > 0 else 0.0
            rings = [self._ring_at(lo)] + [r for r in self.rows if lo + 1e-6 < r[0] < hi - 1e-6] + [self._ring_at(hi)]
            if lo == 0.0:
                inner = [self._ring_at(zb)] + [r for r in rings if r[0] > zb + 1e-6]
            else:
                inner = rings
            inner = [(zz, a, inset(a, r, w)) for zz, a, r in inner]
            o_v, o_f, _, o_first, o_last = loft_side(rings)
            i_v, i_f, _, i_first, i_last = loft_side(inner)
            no, ni = len(o_v), len(i_v)
            verts = np.concatenate([o_v, i_v, [[0.0, 0.0, 0.0], [0.0, 0.0, zb]]])
            faces = [o_f, i_f[:, ::-1] + no, annulus(o_last, i_last + no)]
            if lo == 0.0:
                faces += [fan(no + ni, o_first, up=False), fan(no + ni + 1, i_first + no, up=True)]
            else:
                faces.append(annulus(o_first, i_first + no)[:, ::-1])
            parts.append((fil, verts, np.concatenate(faces)))
        return parts

    def _shell(self):
        """What the printer really makes: the wall over a solid bottom, for the 3D view."""
        p = self.p
        if needs_normal(p) or p.closed_top:
            self.notes.append("Holes, a face, open ends and a closed top work on smooth shapes, not low-poly "
                              "facets.")
        w = self.wall
        zb = min(max(p.bottom, p.layer_height), 0.5 * self.H)
        self.zb = zb
        if self.rows is None:
            z, R = self.z, self.R
            keep = z > zb + 0.3 * self.dz
            fj = zb / self.dz
            j0 = min(int(fj), self.M - 1)
            first = R[j0] + (R[j0 + 1] - R[j0]) * (fj - j0)
            zi = np.concatenate([[zb], z[keep]])
            Ri = inset(self.theta, np.vstack([first, R[keep]]), w)
            o_verts, o_faces, _, o_first, o_last = grid_side(z, self.theta, R)
            i_verts, i_faces, _, i_first, i_last = grid_side(zi, self.theta, Ri)
            self.inner_rows = [(zz, self.theta, rr) for zz, rr in zip(zi, Ri)]
        else:
            rows = self.rows
            inner = [(zb, rows[0][1], inset(rows[0][1], rows[0][2], w))]
            inner += [(zz, a, inset(a, r, w)) for zz, a, r in rows[1:] if zz > zb + 0.3]
            o_verts, o_faces, _, o_first, o_last = loft_side(rows)
            i_verts, i_faces, _, i_first, i_last = loft_side(inner)
            self.inner_rows = inner
        no, ni = len(o_verts), len(i_verts)
        verts = np.concatenate([o_verts, i_verts, [[0.0, 0.0, 0.0], [0.0, 0.0, zb]]])
        cb, cf = no + ni, no + ni + 1
        walls = np.concatenate([o_faces, i_faces[:, ::-1] + no])
        caps = np.concatenate([fan(cb, o_first, up=False), fan(cf, i_first + no, up=True),
                               annulus(o_last, i_last + no)])
        self.shell_verts = verts
        self.shell_faces = np.concatenate([walls, caps])
        self.shell_kind = None
        self.shell_lean = np.concatenate([lean_angles(verts, walls), np.full(len(caps), -1.0)])
        self.show_verts, self.show_faces, self.show_lean, self.show_fil = (self.shell_verts, self.shell_faces,
                                                                          self.shell_lean, None)
        if self.normal:                               # what is exported, and what the panel counts
            self.triangles = len(self.shell_faces)

    # ======================================================= drawn outlines
    def _outline(self, k: int):
        """Cross-section k (1 at the bottom, 2 at the top) as a loop of points, widest at radius 1."""
        p = self.p
        kind = getattr(p, f"shape{k}")
        if kind == DRAWN:
            pts = getattr(p, f"drawn{k}")
            loop = sections.spline(pts, getattr(p, f"repeat{k}"))
            hits = sections.piece_crossings(loop, 48 * len(pts))
            if hits:
                x, y = hits[0]
                where = "bottom" if k == 1 else "top"
                self.errors.append(f"The drawn {where} outline crosses itself (near {x:.2f}, {y:.2f} in the "
                                   "drawing): move its points apart so it makes one simple loop.")
        else:
            loop = sections.from_table(shape_table(kind, getattr(p, f"count{k}"), getattr(p, f"depth{k}"),
                                                   getattr(p, f"sharp{k}")))
        loop = sections.normalised(loop)
        a = math.radians(getattr(p, f"turn{k}"))
        c, s = math.cos(a), math.sin(a)
        return loop @ np.array([[c, s], [-s, c]])

    def _free_surface(self):
        """The designed surface of a vase with a drawn outline: rows of points (M + 1, N, 2)."""
        p = self.p
        self.H = H = float(p.height)
        loops = [self._outline(1)] + ([self._outline(2)] if p.shape2 != SAME else [])
        if self.errors:
            return
        sil = np.asarray(p.silhouette, dtype=float)
        tex = ((abs(p.rib_depth) if p.rib_count > 0 else 0.0) + (abs(p.ring_depth) if p.ring_count > 0 else 0.0)
               + (abs(p.bump_depth) if p.bump_around > 0 else 0.0) + 1.2 * max(p.organic_depth, 0.0))
        self.tex_depth = tex
        perimeter = max(float(np.linalg.norm(np.roll(L, -1, axis=0) - L, axis=1).sum()) for L in loops)
        step = max(p.facet_size, 0.15) * (2.6 if self.draft else 1.0)
        per = 10 if self.draft else 22
        reps = max([getattr(p, f"repeat{k}") for k in (1, 2) if getattr(p, f"shape{k}") == DRAWN] + [1])
        N = max(math.ceil(perimeter * (0.5 * sil[:, 1].max() + tex) / step),
                per * max(p.rib_count * (2 if p.rib_cross else 1), p.bump_around, reps), 160)
        M = max(math.ceil(H / step), (8 if self.draft else 16) * max(p.ring_count, 1), 24)
        if p.bump_around > 0:
            M = max(M, (8 if self.draft else 16) * p.bump_up)
        if p.organic_depth > 0:
            fine = max(p.organic_scale, 2.0) / (5 if self.draft else 10)
            N = max(N, math.ceil(perimeter * 0.5 * sil[:, 1].max() / fine))
            M = max(M, math.ceil(H / fine))
        if self.fn is not None:
            N = max(N, 180 if self.draft else 480)
        limit = 140_000 if self.draft else 1_200_000
        if N * M > limit:
            f = math.sqrt(limit / (N * M))
            N, M = max(int(N * f), 64, 8 * reps), max(int(M * f), 16)      # each repeat keeps a few points
        self.N, self.M = (N + 3) // 4 * 4, M
        self.z = z = np.linspace(0.0, H, M + 1)
        self.dz = H / M
        h = z / H
        self.C1 = sections.resample(loops[0], self.N)
        self.C2 = sections.resample(loops[1], self.N) if len(loops) > 1 else None
        self.R0_d, q = self._dome(z, 0.5 * pchip(sil[:, 0], sil[:, 1], h))
        self.tau = self.tau_d = self.twist_at(h)
        self.mix_d = (np.clip(change(p.morph, h, p.morph_curve, p.morph_swings), 0.0, 1.0) if self.C2 is not None
                      else np.zeros_like(h))
        self.env_d = self._envelope(z) * q                  # the patterns shrink with a closed top's point
        if p.lattice and (p.twist_style == OWN or abs(p.twist) > 1e-9):
            self.notes.append("Both ways (lattice) works on the built-in shapes only: a drawn outline twists one way.")
        if p.facets:
            self.notes.append("Low-poly facets work on the built-in shapes only: a drawn outline stays smooth.")
        self.P_design = self._free_points(self.R0_d, self.tau_d, self.mix_d, self.env_d)
        # a blend of two outlines, or deep patterns in a tight corner, can make a layer cross itself
        for j in np.linspace(0, M, 7).astype(int):
            if sections.crossings(self.P_design[j], limit=max(700, 12 * reps)):
                self.warnings.append(f"The outline crosses itself at about {z[j]:.0f} mm up (where the shapes "
                                     "blend, or patterns meet in a tight corner): the slicer may fill it wrongly "
                                     "there. Ease the change of shape or the patterns.")
                break

    def _free_points(self, R0, tau, mix, env):
        """The surface's points: the outline blended, sized, turned, then patterned square to the wall."""
        p = self.p
        base = (self.C1[None] if self.C2 is None
                else (1.0 - mix)[:, None, None] * self.C1 + mix[:, None, None] * self.C2)
        P = base * R0[:, None, None]
        c, s = np.cos(tau)[:, None], np.sin(tau)[:, None]
        x, y = P[..., 0], P[..., 1]
        P = np.stack([x * c - y * s, x * s + y * c], -1)
        # patterns run round the outline (turning with it), or round the axis if they shouldn't turn
        along = np.arange(self.N) * (TAU / self.N)
        frame = (np.broadcast_to(along, P.shape[:2]) if p.texture_twist
                 else np.mod(np.arctan2(P[..., 1], P[..., 0]), TAU))
        self.frame = np.broadcast_to(frame, P.shape[:2])
        out = sections.normals(P)
        tex = env[:, None] * self._texture(frame, self.z, float(R0.mean()))
        if self.fn is not None:
            tex = tex + self.fn(theta=np.mod(np.arctan2(P[..., 1], P[..., 0]), TAU), phi=frame,
                                z=self.z[:, None], h=(self.z / self.H)[:, None], r=np.hypot(P[..., 0], P[..., 1]),
                                H=np.float64(self.H))
        if p.nose == RAISED_NOSE:
            s = (np.mod(np.arctan2(P[..., 1], P[..., 0]) + 0.5 * math.pi + math.pi, TAU) - math.pi) * R0[:, None]
            tex = tex + hollow.nose(s, self.z, p, 0.9 * math.tan(math.radians(p.max_overhang)))
        return P + tex[..., None] * out

    def _free_solid(self, P):
        """The closed solid from rows of outline points: (verts, faces, band of each wall face, wall face count)."""
        verts, faces, band, first, last = grid_side_xy(self.z, P)
        side = len(faces)
        bottom = first[sections.triangulate(P[0])][:, ::-1]           # facing down, onto the bed
        top = last[sections.triangulate(P[-1])]
        return verts, np.concatenate([faces, bottom, top]), band, side

    def _free_printable(self):
        """Soften a drawn vase until no face leans past the limit.

        A drawn outline itself stands upright; only the changes up the vase
        lean it - the outline widening or narrowing, the twist, the change of
        shape and the patterns.  Where faces lean too far, those changes are
        slowed at that height (the same envelopes as for the columns of a
        radial vase) and the patterns eased, until every face is within it.
        """
        p = self.p
        R0, tau, mix, env = self.R0_d.copy(), self.tau_d.copy(), self.mix_d.copy(), self.env_d.copy()
        aim = math.tan(math.radians(max(p.max_overhang - 0.4, 1.0)))
        # patterns fade in and out over a few layers: a sudden change of depth would lean the wall itself
        fade = 0.1 * aim * self.dz / max(self.tex_depth, 1e-6)
        P = self.P_design
        for attempt in range(24 if p.soften else 1):
            if attempt:
                P = self._free_points(R0, tau, mix, env)
            verts, faces, band, side = self._free_solid(P)
            lean = lean_angles(verts, faces[:side])
            worst = float(lean.max())
            if worst <= p.max_overhang + TOLERANCE or not p.soften:
                break
            over = np.zeros(self.M)
            np.maximum.at(over, band, lean)
            f = np.where(over > p.max_overhang, aim / np.tan(np.radians(np.minimum(over, 89.0))), 1.0)
            f = np.clip(f, 0.1, 1.0)
            pad = np.concatenate([[f[0]] * 2, f, [f[-1]] * 2])
            f = np.minimum.reduce([pad[k:k + self.M] for k in range(5)])       # a little room each side
            R0 = limit_slope(R0, np.abs(np.diff(R0)) * f)
            tau = limit_slope(tau, np.abs(np.diff(tau)) * f)
            mix = limit_slope(mix, np.abs(np.diff(mix)) * f)
            env = fall_gently(env * np.minimum(np.concatenate([[f[0]], f]), np.concatenate([f, [f[-1]]])), fade)
        self.P, self.tau, self.rows = P, tau, None
        # what softening changed, in the design's own terms
        with np.errstate(divide="ignore", invalid="ignore"):
            kept = np.where(self.env_d > 1e-6, env / self.env_d, 1.0)
        self.eased = dict(twist=float(np.degrees(np.abs(tau - self.tau_d)).max()),
                          width=float(2.0 * np.abs(R0 - self.R0_d).max()),
                          change=float(np.abs(mix - self.mix_d).max()), patterns=float(np.min(kept)))
        self.verts, self.faces, self.side = verts, faces, side
        self.band, self.lean, self.worst = band, lean, worst
        moved = np.linalg.norm(P - self.P_design, axis=-1)
        self.row_moved = moved.max(axis=1)
        self.softened = float(moved.max()) if p.soften else 0.0
        if not self.draft:
            self.closed = edge_check(faces)[0]
        self.band_lean = np.zeros(self.M)
        np.maximum.at(self.band_lean, band, lean)
        self.triangles = len(faces)
        self.size = verts.max(0) - verts.min(0)
        self.top = self.H

    def _P_at(self, zq):
        """The outline's points at height zq, between the rows."""
        fj = min(max(zq / self.dz, 0.0), self.M)
        j = min(int(fj), self.M - 1)
        return self.P[j] + (fj - j) * (self.P[j + 1] - self.P[j])

    # ---------------------------------------------------------- the sums
    def _ring_stats(self, rows):
        """Perimeter and enclosed area of each ring."""
        per, area = [], []
        for _, a, r in rows:
            x, y = r * np.cos(a), r * np.sin(a)
            x1, y1 = np.roll(x, -1), np.roll(y, -1)
            per.append(float(np.hypot(x1 - x, y1 - y).sum()))
            area.append(float(0.5 * (x * y1 - x1 * y).sum()))
        return np.array(per), np.array(area)

    def _measure(self):
        p = self.p
        w, lh = self.wall, p.layer_height
        loops = max(int(p.walls), 1) if p.vase_mode == FAKE_VASE else 1      # lines round each layer
        if self.outer_rows is not None:
            outer = self.outer_rows
        elif self.rows is not None:
            outer = self.rows
        else:
            outer = [(zz, self.theta, rr) for zz, rr in zip(self.z, self.R)]
        oz = np.array([o[0] for o in outer])
        o_per, o_area = self._ring_stats(outer)
        iz = np.array([i[0] for i in self.inner_rows])
        _, i_area = self._ring_stats(self.inner_rows)
        zb = self.zb
        above = oz >= zb
        zs = np.concatenate([[zb], oz[above]])
        ps = np.concatenate([[np.interp(zb, oz, o_per)], o_per[above]])
        wall_area = float(np.sum(0.5 * (ps[1:] + ps[:-1]) * np.diff(zs)))     # mm² of wall, unrolled
        bottom_vol = float(np.interp(0.0, oz, o_area)) * zb
        self.capacity = float(np.sum(0.5 * (i_area[1:] + i_area[:-1]) * np.diff(iz))) / 1000.0  # ml
        if self.holes_open or p.open_bottom or p.closed_top or p.box:
            self.capacity = 0.0
        fil_area = math.pi * (p.filament_d / 2.0) ** 2
        vol = mesh_volume(self.shell_verts, self.shell_faces)               # the plastic, holes and all
        wall_area *= 1.0 - self.hole_share
        self.grams = vol / 1000.0 * p.density
        self.metres = vol / fil_area / 1000.0
        v = min(p.speed, p.max_flow / max(p.line_width * lh, 1e-6))
        layers_bottom = 0 if p.open_bottom else max(1, math.ceil(zb / lh - 1e-6))
        path = wall_area * loops / lh + layers_bottom * float(np.interp(0.0, oz, o_area)) / p.line_width
        self.seconds = path / max(v, 0.1) + 120.0
        self.layers = int(round(self.H / lh))
        self.bottom_layers = layers_bottom
        # filament used up to each height, for a gradient spool's colours
        cum = np.concatenate([[0.0], np.cumsum(0.5 * (o_per[1:] + o_per[:-1]) * np.diff(oz))]) * w
        cum += np.minimum(oz, zb) * float(np.interp(0.0, oz, o_area))
        self.filament_z, self.filament_at = oz, cum / fil_area                # mm of filament
        self.solid_volume = mesh_volume(self.verts, self.faces) / 1000.0     # cm³
        r0, rt = outer[0][2], self.inner_rows[-1][2]
        self.base_d = (2 * float(r0.min()), 2 * float(r0.max()))
        self.top_d = (2 * float(rt.min()), 2 * float(rt.max()))
        self.widest = 2 * float(max(o[2].max() for o in outer))
        # for the profile picture: the widest and narrowest radius at each height
        self.profile_z = oz
        self.profile_max = np.array([o[2].max() for o in outer])
        self.profile_min = np.array([o[2].min() for o in outer])

    # ----------------------------------------------------------- colours
    def _colours(self):
        """The filament for each height: [(from z, filament)], snapped to layers."""
        p = self.p
        lh, H = p.layer_height, self.H
        used = max(1, min(int(p.colours_used), 4))
        bands = [(0.0, 1)]
        if colour_style_of(p) == BANDS:
            k = max(int(p.band_count), 1)
            gamma = 2.0 ** (1.3 * p.band_spacing)
            bands = [(H * (i / k) ** gamma, 1 + i % used) for i in range(k)]
        elif colour_style_of(p) == STRIPES:
            stripe = max(p.stripe_height, lh)
            n = math.ceil(H / stripe - 1e-9)
            if n > MAX_BANDS:
                stripe = H / MAX_BANDS
                n = MAX_BANDS
                self.warnings.append(f"Stripes that thin would be more than {MAX_BANDS} colour changes: "
                                     f"they are made {stripe:.1f} mm tall.")
            bands = [(i * stripe, 1 + i % used) for i in range(n)]
        snapped = []
        for i, (zs, fil) in enumerate(bands):
            zs = 0.0 if i == 0 else round(zs / lh) * lh
            if zs >= H - 0.5 * lh:                      # starts at the very top: never printed
                continue
            if snapped and zs <= snapped[-1][0] + 0.5 * lh:
                snapped[-1] = (snapped[-1][0], fil)       # the band before has no layers: this one takes over
            else:
                snapped.append((zs, fil))
        merged = []
        for zs, fil in snapped:
            if not merged or merged[-1][1] != fil:
                merged.append((zs, fil))
        self.bands = merged or [(0.0, 1)]
        self.gradient = colour_style_of(p) == GRADIENT
        self.gradient_fils = list(range(1, used + 1))

    def colour_filaments(self) -> list:
        """Colours by a function: the filaments its parts are in."""
        return sorted({k for k, *_ in self.colour_parts or ()})

    def filament_of(self, k: int) -> str:
        return getattr(self.p, f"color{k}").upper()

    def band_parts(self):
        """The vase as one closed solid per colour band: [(filament, verts, faces)], bottom to top.

        Neighbouring bands meet on a shared flat face at the height where the
        colour changes, so together they fill the vase exactly once - the way
        a slicer wants the parts of a multi-colour object.
        """
        tops = [zs for zs, _ in self.bands[1:]] + [self.H]
        parts = []
        for (lo, fil), hi in zip(self.bands, tops):
            if self.free:
                inside = (self.z > lo + 1e-6) & (self.z < hi - 1e-6)
                zs = np.concatenate([[lo], self.z[inside], [hi]])
                Ps = np.concatenate([self._P_at(lo)[None], self.P[inside], self._P_at(hi)[None]])
                verts, faces, _, first, last = grid_side_xy(zs, Ps)
                faces = np.concatenate([faces, first[sections.triangulate(Ps[0])][:, ::-1],
                                        last[sections.triangulate(Ps[-1])]])
                parts.append((fil, verts, faces))
                continue
            if self.rows is None:
                inside = (self.z > lo + 1e-6) & (self.z < hi - 1e-6)
                zs = np.concatenate([[lo], self.z[inside], [hi]])
                Rs = np.vstack([self._row_at(lo), self.R[inside], self._row_at(hi)])
                verts, faces, _, first, last = grid_side(zs, self.theta, Rs)
            else:
                rings = [self._ring_at(lo)] + [r for r in self.rows if lo + 1e-6 < r[0] < hi - 1e-6] + [self._ring_at(hi)]
                verts, faces, _, first, last = loft_side(rings)
            n = len(verts)
            verts = np.concatenate([verts, [[0.0, 0.0, lo], [0.0, 0.0, hi]]])
            faces = np.concatenate([faces, fan(n, first, up=False), fan(n + 1, last, up=True)])
            parts.append((fil, verts, faces))
        return parts

    def _row_at(self, zq):
        """The surface's radii at height zq, between the grid's rows (straight up each column)."""
        fj = min(max(zq / self.dz, 0.0), self.M)
        j = min(int(fj), self.M - 1)
        return self.R[j] + (fj - j) * (self.R[j + 1] - self.R[j])

    def _ring_at(self, zq):
        """The low-poly wall's cross-section at height zq, as a ring (z, angles, radii)."""
        for row in self.rows:
            if abs(row[0] - zq) < 1e-6:
                return row
        j = max(k for k, row in enumerate(self.rows) if row[0] < zq)
        verts, faces, *_ = loft_side(self.rows[j:j + 2])
        tri = verts[faces]
        d = tri[:, :, 2] - zq
        pts = []
        for a, b in ((0, 1), (1, 2), (2, 0)):
            hit = d[:, a] * d[:, b] < 0
            t = d[hit, a] / (d[hit, a] - d[hit, b])
            pts.append(tri[hit, a] + (tri[hit, b] - tri[hit, a]) * t[:, None])
        pts = np.unique(np.round(np.concatenate(pts)[:, :2], 6), axis=0)
        ang = np.mod(np.arctan2(pts[:, 1], pts[:, 0]), TAU)
        order = np.argsort(ang)
        ang, rad = ang[order], np.hypot(pts[order, 0], pts[order, 1])
        keep = np.concatenate([[True], np.diff(ang) > 1e-7])
        return (zq, ang[keep], rad[keep])

    def colour_changes(self, first_layer: float | None = None):
        """[(layer number, height of that layer's top, filament)] for each change after the first.

        first_layer: the slicer's first layer height, if it differs from the rest.
        """
        lh = self.p.layer_height
        return [(*layer_top(zs, lh, first_layer), fil) for zs, fil in self.bands[1:]]

    def colour_phase(self, z):
        """Colour cycles of a gradient spool used by each height."""
        length = max(self.p.gradient_length, 0.05) * 1000.0
        return np.interp(z, self.filament_z, self.filament_at) / length

    def colour_plan(self, first_layer: float | None = None) -> str:
        p = self.p
        lines = [f"Vaseinator: {p.name} - {'a normal print' if self.normal else 'spiral vase mode'}, "
                 f"{p.layer_height:g} mm layers"]
        if self.gradient:
            lines.append(f"Print with one gradient spool (one colour cycle every {p.gradient_length:g} m).")
            return "\n".join(lines)
        if self.colour_parts is not None:
            fils = ", ".join(f"{k} ({self.filament_of(k)})" for k in self.colour_filaments())
            lines.append(f"Coloured by a function: the 3MF holds a part for each of filaments {fils}, so the slicer "
                         "changes filament itself - there are no colour changes to make by hand.")
            return "\n".join(lines)
        lines.append(f"Start with filament {self.bands[0][1]} ({self.filament_of(self.bands[0][1])})")
        for layer, ztop, fil in self.colour_changes(first_layer):
            lines.append(f"Layer {layer} ({ztop:.2f} mm): change to filament {fil} ({self.filament_of(fil)})")
        return "\n".join(lines)

    # ------------------------------------------------------------ advice
    def _advice(self):
        p = self.p
        if colour_style_of(p) == BY_FUNCTION and self.colour_parts is None:
            self.notes.append("Type a colour function to colour it by (Advanced ▸ Colours): it is one colour for now."
                              if self.rows is None else
                              "Low-poly facets are one colour: colours by a function need a smooth wall.")
        if self.worst > p.max_overhang + TOLERANCE:
            if p.soften:
                self.warnings.append(
                    f"Some of the wall still leans {self.worst:.0f}° (the limit is {p.max_overhang:g}°). "
                    "With low-poly facets, more facets round the vase or fewer up it lean less.")
            else:
                self.warnings.append(
                    f"The wall leans up to {self.worst:.0f}°, over the {p.max_overhang:g}° limit: it would "
                    "sag or fail there (red in the Overhangs view). Turn on Soften to fit, or make the "
                    "shape gentler.")
        elif self.softened > 0.05 and self.free:
            e = self.eased
            what = [f"the twist by up to {e['twist']:.0f}°" if e["twist"] > 0.5 else "",
                    f"the outline's width by up to {e['width']:.1f} mm" if e["width"] > 0.05 else "",
                    f"the change of shape by up to {100 * e['change']:.0f}%" if e["change"] > 0.005 else "",
                    f"the patterns to {100 * e['patterns']:.0f}% at the steepest place" if e["patterns"] < 0.995 else ""]
            what = [w for w in what if w]
            self.notes.append("Overhangs softened, so no part of the wall leans more than "
                              f"{p.max_overhang:g}°: " + (", ".join(what) if what else "slightly") + ".")
        elif self.softened > 0.05:
            self.notes.append(f"Overhangs softened: the surface was moved by up to {self.softened:.1f} mm so "
                              f"no part of the wall leans more than {p.max_overhang:g}°.")
        if self.H > p.printer_height:
            self.warnings.append(f"The vase is {self.H:.0f} mm tall: taller than the printer ({p.printer_height:.0f} mm).")
        sx, sy = self.size[0], self.size[1]
        if sx > p.bed_x or sy > p.bed_y:
            self.warnings.append(f"It is {sx:.0f} × {sy:.0f} mm across: bigger than the bed "
                                 f"({p.bed_x:.0f} × {p.bed_y:.0f} mm).")
        if self.H > 3.2 * self.base_d[1] and self.H > 60:
            self.warnings.append(f"The base is narrow for the height (Ø {self.base_d[1]:.0f} mm under a "
                                 f"{self.H:.0f} mm vase): it may topple, on the bed or with flowers in. "
                                 "A brim helps it print.")
        if self.top_d[0] < 8.0 and not p.closed_top and not p.box:
            self.notes.append(f"The opening at the top is only {self.top_d[0]:.0f} mm across: a bud vase.")
        changes = len(self.bands) - 1
        if changes > 20:
            self.warnings.append(f"{changes} colour changes: each one takes time and leaves a small seam. "
                                 "Fewer, taller bands print cleaner.")
        if self.pattern_open and p.hole_strut < 2.0 * p.line_width:
            self.warnings.append(f"The wall between the holes ({p.hole_strut:g} mm) is thinner than two lines "
                                 f"({2 * p.line_width:g} mm): it may print thin or break.")
        if p.line_width < 0.45:
            self.notes.append("A wider line (0.6 to 0.8 mm on a 0.4 mm nozzle) makes a stronger, more surely "
                              "watertight wall.")
        if self.closed is False:          # pragma: no cover - the construction should never allow it
            self.warnings.append("The mesh is not closed: please report this design.")

    # -------------------------------------------------------------- view
    def info(self) -> dict:
        p = self.p
        lean = f"{self.worst:.1f}° from upright (limit {p.max_overhang:g}°)"
        lean += " ✓" if self.worst <= p.max_overhang + TOLERANCE else " ✗"
        mesh = f"{self.triangles:,} triangles"
        if self.closed:
            mesh += ", closed and watertight ✓"
        d = {
            "Height": f"{self.H:.1f} mm, {self.layers} layers of {p.layer_height:g} mm",
            "Widest": f"Ø {self.widest:.1f} mm",
            "Footprint": f"{self.size[0]:.1f} × {self.size[1]:.1f} mm",
            "Base": f"Ø {self.base_d[0]:.0f}–{self.base_d[1]:.0f} mm",
            **({"Top": ("closed in a point" + (f", over a ceiling {self.ceiling:.0f} mm across" if self.ceiling else ""))
                       if self.normal else "comes in to a point (spiral vase mode prints no top: a hole a few mm "
                                           "across stays at the very top)"}
               if p.closed_top else {"Opening at the top": f"Ø {self.top_d[0]:.0f}–{self.top_d[1]:.0f} mm"}),
            **({"Goes round": f"{p.around:g}° of the way round"} if p.around < 360.0 else {}),
            **({"Fits a head": f"up to {self.head_fit / 10.0:.1f} cm round (round the forehead, above the ears)"}
               if p.worn and self.head_fit > 0 else {}),
            **({"Fits over": f"a box of tissues {p.box_length / 10.0:g} × {p.box_width / 10.0:g} × "
                             f"{p.box_height / 10.0:g} cm, with {self.box_room:.1f} mm to spare each side and "
                             f"{BOX_TOP_ROOM:g} mm over it",
                "Tissues come out of": (f"{TISSUE_WORDS[p.tissue_hole]} {self.tissue[0]:.0f}"
                                        + ("" if p.tissue_hole == TISSUE_ROUND else f" × {self.tissue[1]:.0f}")
                                        + f" mm, through its bottom layers, its edge rounded {TISSUE_EDGE:g} mm both "
                                          "sides for the tissues to slide over") if self.tissue else "nowhere: no hole",
                "Printed": "upside down, as it is shown - the hole on the bed, the open top for the box to go "
                           "in: nothing needs supports. Turn it over to put it on."} if p.box else {}),
            "Holds": ("nothing: it goes only part way round" if p.around < 360.0 else
                      "nothing: it is open at the bottom" if p.open_bottom else
                      "nothing: it has holes" if self.holes_open else
                      "nothing: it is closed at the top" if p.closed_top else
                      f"about {self.capacity:.0f} ml of water"),
            "Wall": (f"one {p.line_width:g} mm spiral line" if p.vase_mode != FAKE_VASE else
                     f"{max(int(p.walls), 1)} walls of {p.line_width:g} mm (about {self.wall:.1f} mm)")
                    + (", open at the bottom" if p.open_bottom else
                       f", on a {self.zb:g} mm solid bottom ({self.bottom_layers} layers)"),
            **({"Holes": self._hole_words()} if self.pattern_open else {}),
            **({"Face": self._face_words()} if self._face_words() else {}),
            **({"Lid": self._lid_words()} if self.lid_verts is not None else {}),
            "Steepest overhang": lean,
            "Filament": f"{self.grams:.0f} g, {self.metres:.1f} m",
            "Print time": f"about {duration(self.seconds)}",
            "Mesh": mesh,
        }
        if p.around < 360.0:                  # widths round the whole oval it is cut from would mislead
            for key in ("Widest", "Base", "Opening at the top"):
                d.pop(key, None)
        if p.box:                             # a box isn't round, and holds tissues, not water
            for key in ("Widest", "Base", "Opening at the top", "Holds"):
                d.pop(key, None)
            d["Wall"] = d["Wall"].replace("solid bottom", "solid top")
        return d

    def _hole_words(self) -> str:
        p = self.p
        if p.holes == VORONOI:
            text = (f"Voronoi ovals, {p.hole_size:g} mm apart with at least {p.hole_strut:g} mm between; round tops"
                    + (f", bridging at most {self.bridge:.1f} mm" if self.bridge > 0 else ""))
        else:
            text = (f"{HOLE_WORDS[p.holes]}, {p.hole_size:g} mm apart with {p.hole_strut:g} mm between; pointed tops"
                    + (f" ({self.bridge:.1f} mm bridges at their points)" if self.bridge > 0 else ""))
        if p.hole_swell > 0:
            text += f"; edges rounded, the wall swelling {p.hole_swell:g} mm each side round them"
        return text

    def _face_words(self) -> str:
        p = self.p
        words = [{ALMOND_EYES: "almond eyes"}.get(p.eyes, "round eyes") if p.eyes != NO_EYES else "",
                 "a raised nose" if p.nose == RAISED_NOSE else "",
                 {OPEN_MOUTH: "an open mouth", GRILLE_MOUTH: f"a grille of {p.mouth_slots} slots for a mouth",
                  CHIN_MOUTH: "open down to the chin"}.get(p.mouth, ""),
                 "slots for a strap" if p.straps else ""]
        words = [w for w in words if w]
        if not words:
            return ""
        text = ", ".join(words)
        if face_holes(p) and not self.pattern_open:
            text += "; pointed tops" + (f" ({self.bridge:.1f} mm bridges at their points)" if self.bridge > 0 else "")
        return text[:1].upper() + text[1:]

    def _lid_words(self) -> str:
        p = self.p
        seam = ""
        if self.seam_spec is not None:
            s = self.seam_spec
            seam = (f"; it carries the vase on - its outside is the top {s['H'] - s['z_cut']:.1f} mm of the vase, "
                    f"pattern and all, so on, it looks like one piece")
            if s["kind"] != SCREW_LID:
                return (f"Slip-fit lid over a {s['neck_h']:.1f} mm collar, {s['clearance']:g} mm clearance, with a key "
                        f"that lines it up{seam}; printed upside down beside the vase")
        if self.lid_spec is not None:
            s = self.lid_spec
            return (f"Screw-on lid, {s['neck_h']:.1f} mm threaded neck ({s['pitch']:g} mm pitch, "
                    f"about {s['turns']:.1f} turns), {s['clearance']:g} mm clearance{seam}"
                    + ("; done up, the patterns line up" if seam else "") + "; printed upside down beside the vase")
        return (f"Slip-fit lid, {p.lid_height:g} mm lip, {p.lid_clearance:g} mm clearance; "
                "printed upside down beside the vase")

    def contour(self, zc: float):
        """Where the wall crosses height zc: line segments (K, 2, 3), for the print animation."""
        if not hasattr(self, "_tri"):
            if self.holes_open or self.floor_hole is not None or self.lid_verts is not None:
                if self.shell_kind is not None:
                    keep = np.isin(self.shell_kind, (hollow.OUTER, hollow.INNER, hollow.SIDE, hollow.TIP))
                    tri = self.shell_verts[self.shell_faces[keep]]
                else:
                    tri = self.shell_verts[self.shell_faces]
            else:
                tri = self.verts[self.faces[:self.side]]
            self._tri = tri
            self._tz = (tri[:, :, 2].min(1), tri[:, :, 2].max(1))
        zc = float(zc) + 1e-7
        sel = self._tri[(self._tz[0] < zc) & (self._tz[1] > zc)]
        if not len(sel):
            return np.zeros((0, 2, 3))
        pts, crosses = [], []
        for a, b in ((0, 1), (1, 2), (2, 0)):
            za, zb = sel[:, a, 2], sel[:, b, 2]
            cross = (za - zc) * (zb - zc) < 0
            t = np.where(cross, (zc - za) / np.where(zb == za, 1.0, zb - za), 0.0)
            pts.append(sel[:, a] + (sel[:, b] - sel[:, a]) * t[:, None])
            crosses.append(cross)
        P, C = np.stack(pts, 1), np.stack(crosses, 1)
        first_two = np.argsort(~C, axis=1, kind="stable")[:, :2]     # the two edges each face crosses
        seg = np.take_along_axis(P, first_two[:, :, None], axis=1)
        return seg[C.sum(1) >= 2]


# ================================================================ a tissue box cover
def box_room(p: VaseParams) -> float:
    """How much bigger a tissue box cover is inside than the box of tissues, each side (mm): BOX_ROOM, more where
    rounded corners need it to clear a square-cornered box, and more for patterns and rounded hole edges that
    reach in."""
    wall = p.line_width * max(int(p.walls), 1)
    inward = ((max(-p.rib_depth, 0.0) if p.rib_count > 0 else 0.0) + (max(-p.ring_depth, 0.0) if p.ring_count > 0
              else 0.0) + (max(-p.bump_depth, 0.0) if p.bump_around > 0 else 0.0) + 1.2 * max(p.organic_depth, 0.0)
              + (p.hole_swell if p.holes != NO_HOLES else 0.0))
    corner = max(p.box_corner - wall, 1.0)                    # inside
    return max(BOX_ROOM, corner - (corner - BOX_ROOM) / math.sqrt(2.0)) + inward


def box_shape(p: VaseParams) -> VaseParams:
    """A tissue box cover's own shape, from the box of tissues it goes over: a rectangle seen from above with
    rounded corners, straight up. It is made upside down, as it prints - the top, with the hole for the tissues,
    is the floor on the bed, and the rim is the open bottom the box goes in by - so nothing needs supports."""
    q = p.copy()
    wall = q.line_width * max(int(q.walls), 1)
    room = box_room(q)
    a = 0.5 * max(q.box_length, q.box_width) + room + wall   # half its length and width, outside
    b = 0.5 * min(q.box_length, q.box_width) + room + wall
    c = min(max(q.box_corner, wall + 1.0), b)
    reach = math.hypot(a - c, b - c) + c                    # to the furthest point, round a corner
    q.shape1, q.depth1, q.sharp1, q.shape2 = RECTANGLE, min(1.0 - b / a, 0.9), c / b, SAME
    q.turn1 = 90.0 if q.box_width > q.box_length else 0.0
    q.height = round(q.box_height + BOX_TOP_ROOM + max(q.bottom, q.layer_height), 3)
    q.profile, q.silhouette = 1, [[0.0, round(2.0 * reach, 3)], [1.0, round(2.0 * reach, 3)]]
    q.twist, q.twist_style, q.lattice, q.facets = 0.0, EVENLY, False, False
    q.open_bottom, q.closed_top, q.around, q.worn = False, False, 360.0, False
    q.eyes, q.nose, q.mouth, q.straps = NO_EYES, NO_NOSE, NO_MOUTH, False
    q.vase_mode = FAKE_VASE
    return q


def _colour_rate(z, O, V):
    """Colours by a function: how fast its value V (K, N) changes at each point, per mm up and round the wall
    O (K, N, 2) at heights z."""
    across = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(O, axis=1), axis=2).mean(axis=0))])
    up = np.gradient(V, z, axis=0) if len(z) > 1 else 0.0
    round_ = np.gradient(V, across, axis=1) if len(across) > 1 else 0.0
    return np.hypot(up, round_)


def tissue_edge(floor: float, limit: float, r: float = TISSUE_EDGE, steps: int = 8):
    """The shape of a tissue box cover's tissue hole's edge, as it prints - upside down, the cover's top on the
    bed: [(how far out from the hole, how far up from the bed)], from the bed to the top of the floor.

    A round edge, both sides, for the tissues to slide over. A round's very bottom would lie flat over the hole,
    so on the bed's side it is a chamfillet: from the bed a chamfer leaning no more than the wall may, then the
    round from where it is that steep. The floor thickens round the hole to the round's height, and slopes back
    down to the floor gently, facing up."""
    lean = math.radians(max(min(limit - 2.0, 45.0), 20.0))
    top = max(2.0 * r, floor)                     # the edge's height: the round's, or the floor's if thicker
    # the round's bottom half, from the steepest it may lean to straight up, then its top half, round to flat
    low = [(r - r * math.cos(a), r - r * math.sin(a)) for a in np.linspace(lean, 0.0, steps)]
    high = [(r - r * math.cos(a), top - r + r * math.sin(a)) for a in np.linspace(0.0, 0.5 * math.pi, steps + 2)]
    s0, z0 = low[0]
    shape = [(s0 + z0 * math.tan(lean), 0.0)] + low + high[1 if top - r <= r + 1e-9 else 0:]
    if top > floor + 1e-6:                        # the thickening, back down to the floor
        shape.append((r + 3.0 * (top - floor), floor))
    return shape


# ================================================================ sizing for a head
def scaled(p: VaseParams, k: float) -> VaseParams:
    """The design k times the size: its height, outline and face (patterns and holes stay as they are)."""
    q = p.copy()
    q.silhouette = [[h, round(d * k, 2)] for h, d in p.silhouette]
    for key in HEAD_SCALED:
        setattr(q, key, round(getattr(p, key) * k, 2))
    return q


def fit_head(p: VaseParams, head: float) -> VaseParams:
    """The design sized to fit a head ``head`` mm round (round the forehead, above the ears), with a little
    room: the inside measured where the head goes in, the whole design scaled to fit."""
    q = p.copy()
    for _ in range(4):
        d = VaseDesign(q, draft=True)
        if d.errors or d.head_fit <= 0:
            return q
        if abs(d.head_fit - head) < 0.5:
            break
        extra = HEAD_ROOM + TAU * d.wall                    # the inside is this much less round than the outside
        q = scaled(q, (head + extra) / (d.head_fit + extra))
    return q
