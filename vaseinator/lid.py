"""Matching lids for vases: slip-fit (any cross-section) and screw-on (3D-printable threads).

Both lid styles are built upside down on z = 0 (their flat top cap on the bed)
so they print without supports.  For a slip-fit lid, the cross-section is
mirrored across the X axis so that flipping the printed lid 180 degrees around
X to place it on the vase aligns asymmetric, star, or drawn rims exactly.  For
a screw-on lid, a right-hand helical thread keeps its right-handedness under
any 180-degree rotation in 3D, so both the vase's external neck thread and the
lid's internal thread use the same right-hand helix with exact radial
clearance everywhere.
"""

from __future__ import annotations

import math

import numpy as np

from . import sections
from .shapes import TAU, smoothstep


# ------------------------------------------------------------------ helpers
def _grid_xy(z, P):
    """Wall mesh from rows of 2D loops P (K, N, 2) at heights z (K,).

    Returns (verts, faces, first_ring, last_ring) with outward normals for
    anticlockwise loops.
    """
    K, N = P.shape[:2]
    verts = np.concatenate([P, np.broadcast_to(z[:, None, None], (K, N, 1))], axis=2).reshape(-1, 3)
    idx = np.arange(K * N, dtype=np.int64).reshape(K, N)
    nxt = np.roll(idx, -1, axis=1)
    v00, v01, v10, v11 = idx[:-1], nxt[:-1], idx[1:], nxt[1:]
    d1 = np.linalg.norm(verts[v00] - verts[v11], axis=-1)
    d2 = np.linalg.norm(verts[v01] - verts[v10], axis=-1)
    along = (d1 <= d2)[..., None]
    t1 = np.where(along, np.stack([v00, v01, v11], -1), np.stack([v00, v01, v10], -1))
    t2 = np.where(along, np.stack([v00, v11, v10], -1), np.stack([v01, v11, v10], -1))
    faces = np.concatenate([t1.reshape(-1, 3), t2.reshape(-1, 3)])
    return verts, faces, idx[0].copy(), idx[-1].copy()


def _grid_radial(z, theta, R):
    """Wall mesh from radial grid R (K, N) at heights z (K,) and angles theta (N,)."""
    c, s = np.cos(theta)[None, :], np.sin(theta)[None, :]
    P = np.stack([R * c, R * s], axis=-1)
    return _grid_xy(z, P)


def _fan(center: int, ring, up: bool):
    ring = np.asarray(ring, dtype=np.int64)
    nxt = np.roll(ring, -1)
    c = np.full(len(ring), center, dtype=np.int64)
    return np.stack([c, ring, nxt] if up else [c, nxt, ring], axis=1)


def _annulus(outer, inner):
    o, i = np.asarray(outer, dtype=np.int64), np.asarray(inner, dtype=np.int64)
    o1, i1 = np.roll(o, -1), np.roll(i, -1)
    return np.concatenate([np.stack([o, o1, i1], axis=1), np.stack([o, i1, i], axis=1)])


def _mirror_loop(loop):
    """Reflect a CCW 2D loop across the X axis and reverse it to stay CCW.

    Flipping a printed lid 180 deg around the X axis maps (x, y) -> (x, -y),
    so mirroring the loop on the bed makes asymmetric rims match when placed
    on the vase.
    """
    p = np.asarray(loop, dtype=float)
    return np.stack([p[::-1, 0], -p[::-1, 1]], axis=-1)


def _safe_inset(loop, width: float):
    """Inset a CCW 2D loop inward by ``width`` mm without crossing itself."""
    p = np.asarray(loop, dtype=float)
    if width <= 0.0:
        return p.copy()
    return sections.inset(p, width)


def _face_lean(verts, faces):
    """Lean angle from upright (degrees) for each triangle, -1 for flat caps."""
    tri = verts[faces]
    n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    ln = np.linalg.norm(n, axis=1, keepdims=True)
    ln[ln == 0] = 1.0
    nz = np.abs((n / ln)[:, 2])
    lean = np.degrees(np.arcsin(np.clip(nz, 0.0, 1.0)))
    return np.where(nz > 0.999, -1.0, lean)


# ------------------------------------------------------------------ threads
def thread_profile(u, flat_crest: float = 0.16, flat_root: float = 0.16):
    """Symmetric trapezoidal thread profile in [0, 1] for phase u (mod 1).

    0 at the root, 1 at the crest, with flat root/crest lands for clean FDM
    printing and constant-slope flanks.
    """
    u = np.mod(u, 1.0)
    r0 = 0.5 * flat_root
    w = 0.5 * (1.0 - flat_root - flat_crest)
    c0 = r0 + w
    c1 = c0 + flat_crest
    up = np.clip((u - r0) / max(w, 1e-9), 0.0, 1.0)
    down = np.clip((1.0 - r0 - u) / max(w, 1e-9), 0.0, 1.0)
    return np.where(u < c0, up, np.where(u <= c1, 1.0, down))


def thread_envelope(z, z_lo: float, z_hi: float, fade: float):
    """Smooth lead-in / run-out envelope in [0, 1] over [z_lo, z_hi]."""
    if z_hi <= z_lo:
        return np.zeros_like(z, dtype=float)
    f = min(max(fade, 1e-6), 0.45 * (z_hi - z_lo))
    t0 = np.clip((z - z_lo) / f, 0.0, 1.0)
    t1 = np.clip((z_hi - z) / f, 0.0, 1.0)
    return smoothstep(t0) * smoothstep(t1)


def screw_spec(O_top, I_top, wall: float, p) -> dict:
    """Shared geometry numbers for a screw-on vase neck and its matching lid."""
    O_top = np.asarray(O_top, dtype=float)
    I_top = np.asarray(I_top, dtype=float)
    r_out = np.hypot(O_top[:, 0], O_top[:, 1])
    r_in = np.hypot(I_top[:, 0], I_top[:, 1])
    r_rim_min = float(r_out.min())
    r_rim_max = float(r_out.max())

    pitch = float(p.lid_thread_pitch)
    clearance = float(p.lid_clearance)
    neck_h = float(p.lid_height)
    cap_t = float(p.lid_thickness)

    # Flank angle kept safely inside the printer's overhang limit
    flank_deg = max(min(float(p.max_overhang) - 2.0, 45.0), 20.0)
    max_tan = math.tan(math.radians(flank_deg))
    flat_crest = flat_root = 0.16
    flank_w = 0.5 * (1.0 - flat_root - flat_crest)
    depth = min(0.35 * pitch, flank_w * pitch * max_tan)

    lid_wall = max(float(wall), 1.8)
    # Size the threaded neck so the lid sits flush with the vase shoulder when room allows
    r_bore_min = 3.0
    r_minor_min = r_bore_min + max(float(wall), 1.2)
    r_major_flush = r_rim_min - lid_wall - clearance
    r_minor = max(r_major_flush - depth, r_minor_min)
    r_major = r_minor + depth
    r_bore = max(r_minor - max(float(wall), 1.2), 2.0)
    r_lid_out = max(r_rim_min, r_major + clearance + lid_wall)

    # Support-free shoulder height transitioning from O_top/I_top to the circular neck
    N = len(O_top)
    ang = np.arctan2(O_top[:, 1], O_top[:, 0])
    t = np.arange(N) * (TAU / N)
    phase0 = math.atan2(float(np.sin(ang - t).sum()), float(np.cos(ang - t).sum()))
    theta_neck = t + phase0
    c, s = np.cos(theta_neck), np.sin(theta_neck)
    O_circ = np.stack([r_minor * c, r_minor * s], axis=-1)
    I_circ = np.stack([r_bore * c, r_bore * s], axis=-1)
    disp_out = float(np.linalg.norm(O_circ - O_top, axis=1).max())
    disp_in = float(np.linalg.norm(I_circ - I_top, axis=1).max())
    shoulder_h = max(max(disp_out, disp_in) / max_tan, 1.2)

    # Thread active zone inside the neck (with clean lead-in and run-out)
    lead_top = min(1.0, 0.2 * neck_h)
    lead_bot = min(0.8, 0.15 * neck_h)
    thread_span = max(neck_h - lead_top - lead_bot, 0.5 * pitch)
    fade = max(0.45 * pitch, 1.6 * depth / max_tan)
    turns = thread_span / pitch

    return dict(
        pitch=pitch,
        clearance=clearance,
        depth=depth,
        flank_deg=flank_deg,
        max_tan=max_tan,
        flat_crest=flat_crest,
        flat_root=flat_root,
        wall=float(wall),
        lid_wall=lid_wall,
        neck_h=neck_h,
        cap_t=cap_t,
        shoulder_h=shoulder_h,
        lead_top=lead_top,
        lead_bot=lead_bot,
        fade=fade,
        turns=turns,
        r_rim_min=r_rim_min,
        r_rim_max=r_rim_max,
        r_minor=r_minor,
        r_major=r_major,
        r_bore=r_bore,
        r_lid_out=r_lid_out,
        theta_neck=theta_neck,
        O_circ=O_circ,
        I_circ=I_circ,
        flush=r_lid_out <= r_rim_min + 0.05,
        grip=bool(p.lid_grip),
    )


def neck_rows(z_base: float, O_top, I_top, spec: dict, draft: bool = False):
    """Rows (z_add, O_add, I_add) to append on top of a vase for a screw-on neck.

    Smoothly transitions from (O_top, I_top) at ``z_base`` through a support-free
    shoulder into a circular neck carrying external right-hand helical threads.
    The first row at ``z_base`` is NOT included (it is already the vase's top row).
    """
    O_top = np.asarray(O_top, dtype=float)
    I_top = np.asarray(I_top, dtype=float)
    dz = 0.5 if draft else 0.22
    shoulder_h = spec["shoulder_h"]
    neck_h = spec["neck_h"]

    # 1. Shoulder transition from (O_top, I_top) to (O_circ, I_circ)
    n_sh = max(int(math.ceil(shoulder_h / dz)), 3)
    ts = np.linspace(0.0, 1.0, n_sh + 1)[1:]
    z_sh = z_base + ts * shoulder_h
    O_sh = (1.0 - ts[:, None, None]) * O_top[None] + ts[:, None, None] * spec["O_circ"][None]
    I_sh = (1.0 - ts[:, None, None]) * I_top[None] + ts[:, None, None] * spec["I_circ"][None]

    # 2. Threaded neck above the shoulder
    z0 = z_base + shoulder_h
    z1 = z0 + neck_h
    n_nk = max(int(math.ceil(neck_h / dz)), 10)
    z_nk = np.linspace(z0, z1, n_nk + 1)[1:]
    theta = spec["theta_neck"]
    c, s = np.cos(theta)[None, :], np.sin(theta)[None, :]

    z_t0 = z0 + spec["lead_bot"]
    z_t1 = z1 - spec["lead_top"]
    env = thread_envelope(z_nk, z_t0, z_t1, spec["fade"])
    u = z_nk[:, None] / spec["pitch"] - theta[None, :] / TAU
    prof = thread_profile(u, spec["flat_crest"], spec["flat_root"])
    # min(prof, env) guarantees the fade-in/out slope never adds to the thread flank slope
    r_out = spec["r_minor"] + spec["depth"] * np.minimum(prof, env[:, None])

    # Gentle lead-in bevel at the very top rim of the neck
    bevel_h = min(0.7, spec["lead_top"])
    bevel_d = min(0.5, 0.35 * spec["wall"], bevel_h * spec["max_tan"])
    top_t = np.clip((z_nk - (z1 - bevel_h)) / max(bevel_h, 1e-6), 0.0, 1.0)
    r_out = r_out - bevel_d * top_t[:, None]

    r_in = np.full_like(r_out, spec["r_bore"])
    O_nk = np.stack([r_out * c, r_out * s], axis=-1)
    I_nk = np.stack([r_in * c, r_in * s], axis=-1)

    return (
        np.concatenate([z_sh, z_nk]),
        np.concatenate([O_sh, O_nk], axis=0),
        np.concatenate([I_sh, I_nk], axis=0),
    )


# ------------------------------------------------------------------ slip-fit lid
def build_slip_lid(O_top, I_top, wall: float, p, draft: bool = False):
    """Build a watertight, support-free slip-fit lid printed upside down on z = 0.

    Matches the vase's exact outer rim shape (circle, polygon, star, flower,
    drawn outline, etc.) with an inner plug inset by ``p.lid_clearance``.
    Returns ``(verts, faces, lean)``.
    """
    O_mir = _mirror_loop(O_top)
    I_mir = _mirror_loop(I_top)

    cap_t = float(p.lid_thickness)
    plug_h = float(p.lid_height)
    clearance = float(p.lid_clearance)
    max_tan = math.tan(math.radians(max(min(float(p.max_overhang) - 2.0, 45.0), 20.0)))

    # Bottom bevel on the lid's top outer edge (at z = 0 on the bed)
    r_out_min = float(np.hypot(O_mir[:, 0], O_mir[:, 1]).min())
    chamfer = min(1.0, 0.35 * cap_t, 0.15 * r_out_min)
    chamfer_w = chamfer * max_tan
    O_ch = _safe_inset(O_mir, chamfer_w) if chamfer > 0.05 else O_mir.copy()

    # Inner plug outer profile: inset from the vase's inner wall by lid_clearance
    P_out = _safe_inset(I_mir, clearance)
    # Guard: ensure plug stays strictly inside O_mir so the resting flange never inverts
    r_o = np.hypot(O_mir[:, 0], O_mir[:, 1])
    r_p = np.hypot(P_out[:, 0], P_out[:, 1])
    too_wide = r_p > r_o - 0.3
    if too_wide.any():
        scale = np.where(too_wide, np.maximum(r_o - 0.3, 0.5) / np.maximum(r_p, 1e-6), 1.0)
        P_out = P_out * scale[:, None]

    # Lead-in bevel at the top of the plug (which enters the vase first when flipped)
    lead_h = min(1.5, 0.3 * plug_h)
    plug_wall = max(float(wall), 1.2)
    r_p_min = float(np.hypot(P_out[:, 0], P_out[:, 1]).min())
    lead_w = min(0.8, 0.4 * plug_wall, 0.25 * r_p_min, lead_h * max_tan)
    P_tip = _safe_inset(P_out, lead_w)

    # Decide hollow vs solid plug (hollow saves plastic; solid if the opening is tiny)
    P_in = _safe_inset(P_out, plug_wall)
    hollow_plug = float(np.hypot(P_in[:, 0], P_in[:, 1]).min()) >= 2.0 and float(
        np.linalg.norm(P_tip - P_in, axis=1).min()
    ) >= 0.4

    # 1. Outer cap wall: z = 0 .. cap_t
    if chamfer > 0.05:
        z_cap = np.array([0.0, chamfer, cap_t])
        P_cap = np.stack([O_ch, O_mir, O_mir], axis=0)
    else:
        z_cap = np.array([0.0, cap_t])
        P_cap = np.stack([O_mir, O_mir], axis=0)
    v_cap, f_cap, cap_bot, cap_top = _grid_xy(z_cap, P_cap)

    # 2. Plug outer wall: z = cap_t .. cap_t + plug_h
    z_plug = np.array([cap_t, cap_t + plug_h - lead_h, cap_t + plug_h])
    P_plug = np.stack([P_out, P_out, P_tip], axis=0)
    v_po, f_po, po_bot, po_top = _grid_xy(z_plug, P_plug)

    verts_list = [v_cap, v_po]
    off_po = len(v_cap)
    faces_list = [
        f_cap,
        f_po + off_po,
        _annulus(cap_top, po_bot + off_po),                        # flat upward resting flange at z = cap_t
        cap_bot[sections.triangulate(P_cap[0])][:, ::-1],          # flat bottom face on z = 0 (facing down)
    ]

    if hollow_plug:
        z_in = np.array([cap_t, cap_t + plug_h])
        P_in_rows = np.stack([P_in, P_in], axis=0)
        v_pi, f_pi, pi_bot, pi_top = _grid_xy(z_in, P_in_rows)
        off_pi = off_po + len(v_po)
        verts_list.append(v_pi)
        faces_list.append(f_pi[:, ::-1] + off_pi)                  # inward-facing plug bore
        faces_list.append((pi_bot + off_pi)[sections.triangulate(P_in)])  # cavity floor at z = cap_t (facing up)
        faces_list.append(_annulus(po_top + off_po, pi_top + off_pi))     # plug top rim (facing up)
    else:
        faces_list.append((po_top + off_po)[sections.triangulate(P_tip)]) # solid plug top (facing up)

    verts = np.concatenate(verts_list, axis=0)
    faces = np.concatenate(faces_list, axis=0)
    return verts, faces, _face_lean(verts, faces)


# ------------------------------------------------------------------ screw-on lid
def build_screw_lid(spec: dict, p, draft: bool = False):
    """Build a watertight, support-free screw-on lid printed upside down on z = 0.

    Matches the vase's threaded neck ``spec`` with exact radial clearance
    ``spec['clearance']`` throughout the engaged right-hand thread.
    Returns ``(verts, faces, lean)``.
    """
    cap_t = spec["cap_t"]
    skirt_h = spec["neck_h"] + 1.0            # 1 mm clearance so the lid seats on the shoulder
    H_lid = cap_t + skirt_h
    r_out_nom = spec["r_lid_out"]
    r_root = spec["r_major"] + spec["clearance"]
    max_tan = spec["max_tan"]

    dz = 0.5 if draft else 0.22
    step = max(float(p.facet_size), 0.15) * (2.6 if draft else 1.0)
    N = max(int(math.ceil(TAU * r_out_nom / step)), 72 if draft else 128)
    theta = np.arange(N) * (TAU / N)

    # --- Outer wall (z = 0 .. H_lid) with bottom bevel and optional grip ribs ---
    chamfer = min(1.0, 0.35 * cap_t, 0.15 * r_out_nom)
    chamfer_w = chamfer * max_tan
    z_out = np.unique(np.concatenate([
        [0.0],
        [chamfer] if chamfer > 0.05 else [],
        np.linspace(chamfer if chamfer > 0.05 else 0.0, H_lid, max(int(math.ceil(H_lid / max(dz, 0.4))), 8)),
        [H_lid],
    ]))
    R_out = np.full((len(z_out), N), r_out_nom, dtype=float)
    if chamfer > 0.05:
        R_out[0] = r_out_nom - chamfer_w
    if spec["grip"]:
        n_ribs = max(int(round(TAU * r_out_nom / 3.2)), 24)
        grip_depth = min(0.35, 0.2 * spec["lid_wall"])
        fade_g = min(1.5, 0.2 * H_lid)
        env_g = thread_envelope(z_out, chamfer + 0.3, H_lid - 0.3, fade_g)
        R_out = R_out + grip_depth * env_g[:, None] * (0.5 + 0.5 * np.cos(n_ribs * theta[None, :]))

    v_out, f_out, o_first, o_last = _grid_radial(z_out, theta, R_out)

    # --- Inner wall (z = cap_t .. H_lid) with matching right-hand female thread ---
    n_in = max(int(math.ceil(skirt_h / dz)), 12)
    z_in = np.linspace(cap_t, H_lid, n_in + 1)

    z_t0 = cap_t + spec["lead_top"]
    z_t1 = H_lid - spec["lead_bot"]
    env = thread_envelope(z_in, z_t0, z_t1, spec["fade"])
    # Right-hand helix: same handedness after 180-deg flip onto the vase
    u = z_in[:, None] / spec["pitch"] - theta[None, :] / TAU
    prof = thread_profile(u, spec["flat_crest"], spec["flat_root"])
    # min(1 - prof, env) keeps overhang <= max_overhang and clearance >= spec['clearance'] everywhere
    R_in = r_root - spec["depth"] * np.minimum(1.0 - prof, env[:, None])

    # Small entry chamfer at the open mouth of the lid (z = H_lid)
    entry_h = min(0.8, 0.2 * skirt_h)
    entry_w = min(0.45, 0.3 * spec["lid_wall"], entry_h * max_tan)
    mouth_t = np.clip((z_in - (H_lid - entry_h)) / max(entry_h, 1e-6), 0.0, 1.0)
    R_in = R_in + entry_w * mouth_t[:, None]

    v_in, f_in, i_first, i_last = _grid_radial(z_in, theta, R_in)

    no, ni = len(v_out), len(v_in)
    centers = np.array([[0.0, 0.0, 0.0], [0.0, 0.0, cap_t]], dtype=float)
    verts = np.concatenate([v_out, v_in, centers], axis=0)
    c_bot, c_ceil = no + ni, no + ni + 1
    faces = np.concatenate([
        f_out,
        f_in[:, ::-1] + no,
        _fan(c_bot, o_first, up=False),
        _fan(c_ceil, i_first + no, up=True),
        _annulus(o_last, i_last + no),
    ], axis=0)
    return verts, faces, _face_lean(verts, faces)


# ------------------------------------------------------------------ seamless lids
# The vase is designed at its full height, lid and all. The top band of its surface - pattern, twist, colour and
# shape - becomes the outside of the lid, so put on, the lid carries the vase straight on. Below the band the
# vase steps in to a neck (a plain keyed collar for a slip-fit lid, a thread for a screw-on one) that the lid's
# skirt goes over; the lid's rim sits on the step, flush with the wall underneath it.
#
# Everything is built where it is when the lid is on (the vase's own frame), then the lid is turned over -
# a half turn about the x axis, a proper rotation, so its thread stays right-handed - to print on its top.
SEAM_STEP = 0.05          # the step from the wall to the neck: this much up, so the mesh has no flat wall
SEAM_TOP_GAP = 0.4        # room between the top of the neck and the lid's ceiling (mm)
KEY_HALF = 1.5            # a slip-fit collar's alignment key: half its width (mm) ...
KEY_RAMP = 0.6            # ... and the width of its sloping sides (mm)


def _loop_angles(loop):
    """Angles round the axis for a ring of points matching ``loop``'s points one for one: the points' own
    angles, unwrapped - or None if the loop doubles back on itself round the axis (a lobe swelling out past
    its neck), where a ring round the axis can't follow it point for point."""
    loop = np.asarray(loop, dtype=float)
    a = np.unwrap(np.arctan2(loop[:, 1], loop[:, 0]))
    step = np.diff(np.concatenate([a, [a[0] + TAU]]))
    return a if (step > 0).all() else None


def _key(phi, r: float, height: float, half: float, center: float = 0.0):
    """A raised key round angle ``center``, by angle: ``height`` mm across ``half`` mm each side, sloping off over
    KEY_RAMP."""
    d = np.abs(np.mod(phi - center + math.pi, TAU) - math.pi) * r
    return height * np.clip((half + KEY_RAMP - d) / KEY_RAMP, 0.0, 1.0)


def seamless_spec(z_band, O_band, I_cut, wall: float, p, H: float, z_cut: float):
    """The sizes of a seamless lid and the neck it goes on, from the top band of the vase's outer wall
    (rows ``O_band`` at heights ``z_band``, from ``z_cut`` up to the top ``H``) and its inner wall at the cut.
    Returns (spec, None), or (None, why not)."""
    O_band = np.asarray(O_band, dtype=float)
    r_band = float(np.hypot(O_band[..., 0], O_band[..., 1]).min())     # the narrowest the lid's outside gets
    c, t = float(p.lid_clearance), float(p.lid_thickness)
    flank_deg = max(min(float(p.max_overhang) - 2.0, 45.0), 20.0)
    max_tan = math.tan(math.radians(flank_deg))
    lid_wall = max(float(wall), 1.8)
    vwall = max(float(wall), 1.2)
    z0, z_top = z_cut + SEAM_STEP, H - t - SEAM_TOP_GAP
    neck_h = z_top - z0
    if neck_h < 3.0:
        return None, "the lid is too shallow for a neck under it"
    phi = _loop_angles(O_band[0])
    if phi is None or _loop_angles(I_cut) is None:
        return None, "the outline folds back on itself round the middle where the lid would start"
    narrow = "the top is too narrow for a neck inside the lid"
    spec = dict(kind=int(p.lid), clearance=c, cap_t=t, max_tan=max_tan, flank_deg=flank_deg, lid_wall=lid_wall,
                wall=vwall, z_cut=float(z_cut), z0=z0, z_top=z_top, H=float(H), neck_h=neck_h, phi=phi,
                r_band=r_band, seamless=True)
    if int(p.lid) == 2:                                   # screw-on
        pitch = float(p.lid_thread_pitch)
        flat_crest = flat_root = 0.16
        flank_w = 0.5 * (1.0 - flat_root - flat_crest)
        depth = min(0.35 * pitch, flank_w * pitch * max_tan)
        r_major = r_band - lid_wall - c
        r_minor = r_major - depth
        r_in = r_minor - vwall
        if r_in < 2.0:
            return None, narrow
        lead_top, lead_bot = min(1.0, 0.2 * neck_h), min(0.8, 0.15 * neck_h)
        # put on and done up, the thread pulls the lid's rim down on the step: pre-compensate half the
        # radial clearance so axial play is taken up cleanly while keeping positive flank clearance at 0 deg
        shift = 0.5 * c / (depth / (flank_w * pitch))
        spec.update(pitch=pitch, flat_crest=flat_crest, flat_root=flat_root, depth=depth, r_major=r_major,
                    r_minor=r_minor, r_root=r_major + c, r_in=r_in, lead_top=lead_top, lead_bot=lead_bot,
                    fade=max(0.45 * pitch, 1.6 * depth / max_tan), shift=shift,
                    turns=(neck_h - lead_top - lead_bot) / pitch)
    else:                                                  # slip-fit: a plain collar with a key to line it up
        r_col_min = np.hypot(O_band[..., 0], O_band[..., 1]).min(axis=0)
        phi_key = float(phi[int(np.argmax(r_col_min))])
        key = min(0.8, 0.35 * lid_wall)
        r_li = r_band - lid_wall - 0.5 * key
        r_c = r_li - c
        r_in = r_c - vwall
        if r_in < 2.0:
            return None, narrow
        spec.update(r_li=r_li, r_collar=r_c, r_in=r_in, key=key, phi_key=phi_key)
    spec["Cin"] = np.stack([spec["r_in"] * np.cos(phi), spec["r_in"] * np.sin(phi)], axis=-1)
    return spec, None


def neck_profile(spec: dict, z):
    """The outside of a seamless lid's neck on the vase: radius (len(z), N) at heights z, angles spec['phi']."""
    phi = spec["phi"]
    z = np.asarray(z, dtype=float)
    if spec["kind"] == 2:
        env = thread_envelope(z, spec["z0"] + spec["lead_bot"], spec["z_top"] - spec["lead_top"], spec["fade"])
        u = z[:, None] / spec["pitch"] - phi[None, :] / TAU
        prof = thread_profile(u, spec["flat_crest"], spec["flat_root"])
        r = spec["r_minor"] + spec["depth"] * np.minimum(prof, env[:, None])
    else:
        bevel_h = min(0.7, 0.2 * spec["neck_h"])
        # the key slopes off below the bevel at the top: a gentle lead-in into the lid's slot
        ramp_top = spec["z_top"] - bevel_h
        taper = np.clip((ramp_top - z) / 1.6, 0.0, 1.0)
        r = spec["r_collar"] + _key(phi, spec["r_collar"], spec["key"], KEY_HALF, spec["phi_key"])[None, :] * taper[:, None]
    bevel_h = min(0.7, 0.2 * spec["neck_h"])
    bevel_d = min(0.5, 0.35 * spec["wall"], bevel_h * spec["max_tan"])
    return r - bevel_d * np.clip((z - (spec["z_top"] - bevel_h)) / max(bevel_h, 1e-6), 0.0, 1.0)[:, None]


def lid_inside(spec: dict, z):
    """The inside of a seamless lid's skirt, where it is when on: radius (len(z), N) at heights z."""
    phi = spec["phi"]
    z = np.asarray(z, dtype=float)
    z_cut, z_ceil = spec["z_cut"], spec["H"] - spec["cap_t"]
    if spec["kind"] == 2:
        env = thread_envelope(z, z_cut + 0.6, z_ceil - 0.3, spec["fade"])
        u = (z[:, None] - spec["shift"]) / spec["pitch"] - phi[None, :] / TAU
        prof = thread_profile(u, spec["flat_crest"], spec["flat_root"])
        r = spec["r_root"] - spec["depth"] * np.minimum(1.0 - prof, env[:, None])
    else:
        groove = _key(phi, spec["r_li"], spec["key"], KEY_HALF + spec["clearance"], spec["phi_key"])
        r = np.broadcast_to(spec["r_li"] + groove[None, :], (len(z), len(phi))).copy()
    entry_h = min(0.8, 0.2 * (z_ceil - z_cut))
    entry_w = min(0.45, 0.3 * spec["lid_wall"], entry_h * spec["max_tan"])
    return r + entry_w * np.clip((z_cut + entry_h - z) / max(entry_h, 1e-6), 0.0, 1.0)[:, None]


def seam_neck_rows(spec: dict, draft: bool = False):
    """A seamless lid's neck, to go on the vase above the step: (z, O, I) rows, from just above the cut."""
    dz = 0.5 if draft else 0.22
    z = np.linspace(spec["z0"], spec["z_top"], max(int(math.ceil(spec["neck_h"] / dz)), 10) + 1)
    r = neck_profile(spec, z)
    c, s = np.cos(spec["phi"])[None, :], np.sin(spec["phi"])[None, :]
    O = np.stack([r * c, r * s], axis=-1)
    I = np.broadcast_to(spec["Cin"][None], O.shape).copy()
    return z, O, I


def to_print(verts, H: float):
    """A lid built where it sits on the vase, turned over to print on its top: half a turn about x."""
    v = np.asarray(verts, dtype=float).copy()
    v[:, 1] = -v[:, 1]
    v[:, 2] = H - v[:, 2]
    return v


def build_seamless_lid(z_band, O_band, spec: dict, draft: bool = False):
    """A seamless lid: its outside the top band of the vase's wall (rows ``O_band`` at heights ``z_band``), its
    top the vase's top, its skirt going over the neck. Built on the vase, then turned over to print on its top
    on z = 0. Returns ``(verts, faces, lean)``."""
    z_band = np.asarray(z_band, dtype=float)
    O_band = np.asarray(O_band, dtype=float)
    H, z_cut = spec["H"], spec["z_cut"]
    z_ceil = H - spec["cap_t"]
    dz = 0.5 if draft else 0.22
    z_in = np.linspace(z_cut, z_ceil, max(int(math.ceil((z_ceil - z_cut) / dz)), 8) + 1)
    R = lid_inside(spec, z_in)
    phi = spec["phi"]
    P_in = np.stack([R * np.cos(phi)[None, :], R * np.sin(phi)[None, :]], axis=-1)

    v_out, f_out, o_first, o_last = _grid_xy(z_band, O_band)
    v_in, f_in, i_first, i_last = _grid_xy(z_in, P_in)
    no, ni = len(v_out), len(v_in)
    verts = np.concatenate([v_out, v_in, [[0.0, 0.0, z_ceil]]], axis=0)
    faces = np.concatenate([
        f_out,
        f_in[:, ::-1] + no,                                        # the skirt's inside, facing in
        _annulus(o_first, i_first + no)[:, ::-1],                  # the rim, facing down onto the step
        o_last[sections.triangulate(O_band[-1])],                  # the top: the vase's top, facing up
        _fan(no + ni, i_last + no, up=False),                      # the ceiling inside, facing down
    ], axis=0)
    verts = to_print(verts, H)
    return verts, faces, _face_lean(verts, faces)


def place_beside(lid_verts, vase_verts, gap: float = 10.0):
    """Shift ``lid_verts`` along +X so it sits cleanly beside ``vase_verts`` on z = 0."""
    v = np.asarray(lid_verts, dtype=float).copy()
    dx = float(np.asarray(vase_verts)[:, 0].max()) + gap - float(v[:, 0].min())
    v[:, 0] += dx
    return v, dx
