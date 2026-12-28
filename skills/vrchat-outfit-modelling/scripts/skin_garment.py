"""Bind garment part(s) to the avatar using Robust Weight Transfer (distance/normal-filtered
direct copy + cotangent-Laplacian harmonic weight inpainting) and exact implicit smoothing.

Single garment:
  blender -b details.blend --factory-startup --disable-autoexec --python-exit-code 1 --python skin_garment.py -- \
      --body Body_base --garment Shirt --fit fitted --keys Breasts_big,Waist_slim --out skinned.blend \
      [--prefix Shirt_] [--exclude-bones Hair_,Skirt_] [--mirror-x] [--clean-non-deform] [--check-symmetry]

Multi-part layered outfit (inner to outer) with rigid hardware, lining sync, and inpaint mask:
  blender -b details.blend --factory-startup --disable-autoexec --python-exit-code 1 --python skin_garment.py -- \
      --body Body_base --garments Costume_Top,Costume_Jacket --layer-chain --fit standard \
      --keys Breasts_big,Waist_slim --prefixes Top_,Jacket_ --breast-dampen 1.0,0.3 \
      --rigid-groups Buttons,Buckles --rigid-mode centroid --lining-group Lining \
      --inpaint-mask InpaintMask --exclude-bones Hair_,Skirt_ --clean-non-deform --check-symmetry \
      --out skinned.blend

Proxy-based transfer (pleated skirts, frills) or separate lining sync:
  blender -b details.blend --factory-startup --disable-autoexec --python-exit-code 1 --python skin_garment.py -- \
      --body Body_base --garment PleatedSkirt --proxy-source SkirtProxy --fit fitted --out skinned.blend
  blender -b details.blend --factory-startup --disable-autoexec --python-exit-code 1 --python skin_garment.py -- \
      --body Body_base --garment JacketLining --lining-from OuterJacket --out skinned.blend

Run at Rest Pose with all body Shape Keys at 0 and all non-Armature modifiers already applied.
Forces Armature Preserve Volume = False so Blender matches Unity/VRChat Linear Blend Skinning (LBS).
Reports matched/inpainted counts, deform-only 4-bone compliance, unnormalized vertices, remaining
non-deform groups, and optional symmetry/bleed diagnostics.
"""
import argparse
import math
import os
import sys

import bpy
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree
from mathutils.interpolate import poly_3d_calc
from mathutils.kdtree import KDTree

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import configure_utf8_stdout, ensure_object_mode, find_armature, parse_list_arg  # noqa: E402
from _rig import DEFAULT_BREAST_PREFIXES, is_breast_bone, mirror_bone_name  # noqa: E402

MAX_INFLUENCES = 4
MIN_WEIGHT = 0.005
KEY_CLEARANCE_RATIO = 0.7
MIN_CLEARANCE = 0.002
CONTACT_RANGE = 0.05
INNER_WEIGHT_RANGE = 0.03
PUSH_STEPS = 12
COT_MIN = 1e-4
MASS_FLOOR = 1e-10
PCG_MAX_ITERS = 600
PCG_TOL = 1e-5
MIDLINE_VERT_MARGIN_M = 0.012
MIDLINE_HIT_MARGIN_M = 0.005
MIRROR_SYM_TOL_M = 0.003
MIRROR_PAIR_TOL_M = 0.006

# Fit presets balance exact body-weight fidelity (fitted) vs harmonic inpainting smoothness (loose).
FIT_PRESETS = {
    "fitted": {"max_distance_mm": 25.0, "max_normal_deg": 45.0, "weight_radius_mm": 0.0},
    "standard": {"max_distance_mm": 40.0, "max_normal_deg": 40.0, "weight_radius_mm": 3.0},
    "loose": {"max_distance_mm": 35.0, "max_normal_deg": 35.0, "weight_radius_mm": 8.0},
    "legacy": {"max_distance_mm": 1e6, "max_normal_deg": 180.0, "weight_radius_mm": 14.0},
}


def triangulate_polygons(polygons):
    """Fan-triangulate polygons so BVH hits and barycentric weights agree on non-planar quads."""
    tris = []
    for poly in polygons:
        n = len(poly)
        if n == 3:
            tris.append((poly[0], poly[1], poly[2]))
        elif n > 3:
            v0 = poly[0]
            for k in range(1, n - 1):
                tris.append((v0, poly[k], poly[k + 1]))
    return tris


def compute_vertex_normals(points, tris):
    """Area-weighted smooth vertex normals computed directly in world space."""
    n = len(points)
    normals = np.zeros((n, 3), dtype=np.float64)
    if not tris:
        return normals
    t = np.asarray(tris, dtype=np.int32)
    e1 = points[t[:, 1]] - points[t[:, 0]]
    e2 = points[t[:, 2]] - points[t[:, 0]]
    fn = np.cross(e1, e2)
    np.add.at(normals, t[:, 0], fn)
    np.add.at(normals, t[:, 1], fn)
    np.add.at(normals, t[:, 2], fn)
    lens = np.linalg.norm(normals, axis=1, keepdims=True)
    return normals / np.maximum(lens, 1e-12)


def build_cotangent_laplacian(points, tris, raw_edges):
    """Build clamped positive cotangent edge weights (discrete maximum principle) and area mass."""
    n = len(points)
    mass = np.zeros(n, dtype=np.float64)
    edge_w = {}

    if tris:
        t = np.asarray(tris, dtype=np.int32)
        p0, p1, p2 = points[t[:, 0]], points[t[:, 1]], points[t[:, 2]]
        e01 = p1 - p0
        e02 = p2 - p0
        e12 = p2 - p1
        cross = np.cross(e01, e02)
        dbl_area = np.linalg.norm(cross, axis=1)
        safe_area = np.maximum(dbl_area, 1e-12)

        # Cotangent at each corner: dot(u, v) / |u x v|, clamped positive so harmonic solves stay in [0, 1].
        cot0 = np.maximum(np.einsum("ij,ij->i", e01, e02) / safe_area, COT_MIN)
        cot1 = np.maximum(np.einsum("ij,ij->i", -e01, e12) / safe_area, COT_MIN)
        cot2 = np.maximum(np.einsum("ij,ij->i", -e02, -e12) / safe_area, COT_MIN)

        tri_mass = dbl_area / 6.0  # 1/3 of triangle area (0.5 * dbl_area / 3)
        np.add.at(mass, t[:, 0], tri_mass)
        np.add.at(mass, t[:, 1], tri_mass)
        np.add.at(mass, t[:, 2], tri_mass)

        for a_arr, b_arr, cot_arr in (
            (t[:, 1], t[:, 2], cot0),
            (t[:, 2], t[:, 0], cot1),
            (t[:, 0], t[:, 1], cot2),
        ):
            for a, b, c in zip(a_arr.tolist(), b_arr.tolist(), cot_arr.tolist()):
                key = (a, b) if a < b else (b, a)
                edge_w[key] = edge_w.get(key, 0.0) + 0.5 * c

    # Ensure isolated/wire edges still participate in connectivity without crashing.
    for a, b in raw_edges.tolist():
        key = (a, b) if a < b else (b, a)
        if key not in edge_w:
            edge_w[key] = COT_MIN

    if edge_w:
        eu = np.fromiter((k[0] for k in edge_w), dtype=np.int32, count=len(edge_w))
        ev = np.fromiter((k[1] for k in edge_w), dtype=np.int32, count=len(edge_w))
        ew = np.fromiter(edge_w.values(), dtype=np.float64, count=len(edge_w))
    else:
        eu = np.zeros(0, dtype=np.int32)
        ev = np.zeros(0, dtype=np.int32)
        ew = np.zeros(0, dtype=np.float64)

    diag = np.zeros(n, dtype=np.float64)
    np.add.at(diag, eu, ew)
    np.add.at(diag, ev, ew)
    mass = np.maximum(mass, MASS_FLOOR)
    return eu, ev, ew, diag, mass


def laplacian_matvec(eu, ev, ew, x):
    """Apply positive-semidefinite graph Laplacian (L @ x) in vectorized pure NumPy."""
    out = np.zeros_like(x)
    if len(eu) == 0:
        return out
    diff = (x[eu] - x[ev]) * ew[:, None]
    np.add.at(out, eu, diff)
    np.add.at(out, ev, -diff)
    return out


def solve_pcg_multi(matvec, rhs, inv_diag, x0=None, max_iters=PCG_MAX_ITERS, tol=PCG_TOL):
    """Vectorized Jacobi-Preconditioned Conjugate Gradient for multiple RHS columns simultaneously."""
    n_u, n_c = rhs.shape
    if n_u == 0 or n_c == 0:
        return np.zeros_like(rhs)
    x = np.zeros_like(rhs) if x0 is None else x0.astype(np.float64, copy=True)
    r = rhs - matvec(x)
    z = r * inv_diag[:, None]
    p = z.copy()
    rz = np.sum(r * z, axis=0)
    rhs_norm = np.maximum(np.linalg.norm(rhs, axis=0), 1.0)

    for _ in range(max_iters):
        res_norm = np.linalg.norm(r, axis=0)
        active = (res_norm > tol * rhs_norm) & (rz > 1e-24)
        if not active.any():
            break
        ap = matvec(p)
        pap = np.sum(p * ap, axis=0)
        safe = active & (pap > 1e-24)
        if not safe.any():
            break
        alpha = np.where(safe, rz / np.where(safe, pap, 1.0), 0.0)
        x += p * alpha[None, :]
        r -= ap * alpha[None, :]
        z = r * inv_diag[:, None]
        rz_new = np.sum(r * z, axis=0)
        beta = np.where(safe, rz_new / np.where(safe, rz, 1.0), 0.0)
        p = z + p * beta[None, :]
        rz = rz_new
    return x


def connected_components_from_edges(n_verts, eu, ev):
    """Return component id array of length n_verts."""
    adj = [[] for _ in range(n_verts)]
    for a, b in zip(eu.tolist(), ev.tolist()):
        adj[a].append(b)
        adj[b].append(a)
    comp = np.full(n_verts, -1, dtype=np.int32)
    cid = 0
    for start in range(n_verts):
        if comp[start] != -1:
            continue
        stack = [start]
        comp[start] = cid
        while stack:
            cur = stack.pop()
            for nxt in adj[cur]:
                if comp[nxt] == -1:
                    comp[nxt] = cid
                    stack.append(nxt)
        cid += 1
    return comp, cid


def inpaint_harmonic(values, known_mask, eu, ev, ew, diag, active_mask=None):
    """Solve L_UU W_U = -L_UK W_K on connected components that have >= 1 known boundary vertex.

    Returns (solved_values, solved_mask) where solved_mask is True for vertices that either were
    known or were successfully inpainted. Components with zero known vertices remain False.
    """
    n, cols = values.shape
    if active_mask is None:
        active_mask = np.ones(n, dtype=bool)
    known = known_mask & active_mask

    # Filter edges to active sub-mesh so excluded regions (e.g. lining) do not leak across.
    if not active_mask.all() and len(eu):
        edge_ok = active_mask[eu] & active_mask[ev]
        eu_sub, ev_sub, ew_sub = eu[edge_ok], ev[edge_ok], ew[edge_ok]
        diag_sub = np.zeros(n, dtype=np.float64)
        np.add.at(diag_sub, eu_sub, ew_sub)
        np.add.at(diag_sub, ev_sub, ew_sub)
    else:
        eu_sub, ev_sub, ew_sub, diag_sub = eu, ev, ew, diag

    comp, n_comp = connected_components_from_edges(n, eu_sub, ev_sub)
    comp_has_known = np.zeros(n_comp, dtype=bool)
    if known.any():
        comp_has_known[comp[known]] = True

    solve_mask = active_mask & (~known) & comp_has_known[comp]
    out = values.astype(np.float64, copy=True)
    solved = known.copy()
    if not solve_mask.any():
        return out, solved

    # Build RHS = -(L @ W_known)[solve_mask]
    known_buf = np.zeros((n, cols), dtype=np.float64)
    known_buf[known] = out[known]
    rhs = -laplacian_matvec(eu_sub, ev_sub, ew_sub, known_buf)[solve_mask]

    work = np.zeros((n, cols), dtype=np.float64)

    def matvec_u(x_u):
        work.fill(0.0)
        work[solve_mask] = x_u
        return laplacian_matvec(eu_sub, ev_sub, ew_sub, work)[solve_mask]

    inv_diag = 1.0 / np.maximum(diag_sub[solve_mask], 1e-12)
    sol = solve_pcg_multi(matvec_u, rhs, inv_diag)
    out[solve_mask] = sol
    solved[solve_mask] = True
    return out, solved


def diffuse_implicit(values, radius_mm, eu, ev, ew, diag, mass, fixed_mask=None, active_mask=None):
    """Unconditionally stable implicit screened-Poisson diffusion: (M + t L) X = M X_0.

    Unlike explicit Euler substeps, never suffers CFL instability or step-cap truncation on dense
    meshes, and holds fixed_mask vertices exact as Dirichlet boundary conditions.
    """
    if radius_mm <= 0 or len(eu) == 0:
        return values.astype(np.float64, copy=True)
    n, cols = values.shape
    if active_mask is None:
        active_mask = np.ones(n, dtype=bool)
    if fixed_mask is None:
        fixed_mask = np.zeros(n, dtype=bool)

    free_mask = active_mask & (~fixed_mask)
    if not free_mask.any():
        return values.astype(np.float64, copy=True)

    if not active_mask.all():
        edge_ok = active_mask[eu] & active_mask[ev]
        eu_sub, ev_sub, ew_sub = eu[edge_ok], ev[edge_ok], ew[edge_ok]
        diag_sub = np.zeros(n, dtype=np.float64)
        np.add.at(diag_sub, eu_sub, ew_sub)
        np.add.at(diag_sub, ev_sub, ew_sub)
    else:
        eu_sub, ev_sub, ew_sub, diag_sub = eu, ev, ew, diag

    t = 0.5 * (radius_mm / 1000.0) ** 2
    out = values.astype(np.float64, copy=True)
    fixed_buf = np.zeros((n, cols), dtype=np.float64)
    pin = active_mask & fixed_mask
    if pin.any():
        fixed_buf[pin] = out[pin]
    rhs = mass[free_mask, None] * out[free_mask] - t * laplacian_matvec(eu_sub, ev_sub, ew_sub, fixed_buf)[free_mask]

    work = np.zeros((n, cols), dtype=np.float64)

    def matvec_f(x_f):
        work.fill(0.0)
        work[free_mask] = x_f
        return mass[free_mask, None] * x_f + t * laplacian_matvec(eu_sub, ev_sub, ew_sub, work)[free_mask]

    inv_diag = 1.0 / np.maximum(mass[free_mask] + t * diag_sub[free_mask], 1e-12)
    out[free_mask] = solve_pcg_multi(matvec_f, rhs, inv_diag, x0=out[free_mask])
    return out


def adjacency(data):
    links = [[] for _ in data.vertices]
    for edge in data.edges:
        a, b = edge.vertices
        links[a].append(b)
        links[b].append(a)
    return links


def diffuse_hops(values, links, steps):
    for _ in range(steps):
        average = np.array([values[near].mean(axis=0) if near else values[i] for i, near in enumerate(links)])
        values = (values + average) / 2
    return values


def smooth_field(values, eu, ev, ew, diag, mass, links, radius_mm, legacy_steps,
                 fixed_mask=None, active_mask=None):
    if legacy_steps is not None:
        out = diffuse_hops(values, links, legacy_steps)
        if fixed_mask is not None and fixed_mask.any():
            out[fixed_mask] = values[fixed_mask]
        return out
    return diffuse_implicit(values, radius_mm, eu, ev, ew, diag, mass,
                            fixed_mask=fixed_mask, active_mask=active_mask)


def build_surface(points, tris):
    return BVHTree.FromPolygons([Vector(p) for p in points], tris)


def sample_surface(tree, points, normals, tris, garment_points):
    """Find nearest triangle on source surface and return (corners, bary_weights, dist, hit_loc, hit_normal)."""
    samples = []
    for point in garment_points:
        location, face_normal, index, dist = tree.find_nearest(Vector(point))
        corners = tris[index]
        factors = poly_3d_calc([Vector(points[c]) for c in corners], location)
        # Smooth interpolated vertex normal resists facet jitter on coarse body meshes.
        vn = normals[corners[0]] * factors[0] + normals[corners[1]] * factors[1] + normals[corners[2]] * factors[2]
        nlen = float(np.linalg.norm(vn))
        hit_normal = (vn / nlen) if nlen > 1e-8 else np.array(face_normal, dtype=np.float64)
        samples.append((corners, factors, float(dist), np.array(location, dtype=np.float64), hit_normal))
    return samples


def signed_distance(tree, point):
    location, normal, _, _ = tree.find_nearest(Vector(point))
    offset = Vector(point) - location
    return offset.dot(normal), normal, offset.length


def reserved_weights(garment, armature, prefixes):
    if not prefixes:
        n = len(garment.data.vertices)
        return set(), np.ones(n), np.full(n, MAX_INFLUENCES)
    kept = {g.index: g.name for g in garment.vertex_groups if g.name.startswith(prefixes)}
    for prefix in prefixes:
        if not any(name.startswith(prefix) for name in kept.values()):
            raise ValueError(f"No garment group matches --preserve-bones prefix {prefix!r} on {garment.name}")
    for name in kept.values():
        bone = armature.data.bones.get(name)
        if not bone or not bone.use_deform:
            raise ValueError(f"Preserved group {name!r} has no deform bone on {armature.name}")

    remaining = np.ones(len(garment.data.vertices))
    slots = np.full(len(remaining), MAX_INFLUENCES)
    for vertex in garment.data.vertices:
        i = vertex.index
        for group in vertex.groups:
            if group.group in kept and group.weight > 0:
                remaining[i] -= group.weight
                slots[i] -= 1
        if abs(remaining[i]) < 1e-6:
            remaining[i] = 0
        if remaining[i] < 0 or slots[i] < 0 or (slots[i] == 0 and remaining[i] > 0):
            raise ValueError(f"Invalid preserved weights at vertex {i} on {garment.name}: "
                             f"sum {1 - remaining[i]}, influences {MAX_INFLUENCES - slots[i]}")
    return set(kept.values()), remaining, slots


def read_weight_matrix(obj, names, normalize_rows=False):
    column = {obj.vertex_groups[name].index: i for i, name in enumerate(names) if name in obj.vertex_groups}
    matrix = np.zeros((len(obj.data.vertices), len(names)), dtype=np.float64)
    for vertex in obj.data.vertices:
        for group in vertex.groups:
            if group.group in column:
                matrix[vertex.index, column[group.group]] = group.weight
    if normalize_rows:
        totals = matrix.sum(axis=1)
        nz = totals > 1e-8
        matrix[nz] /= totals[nz, None]
    return matrix


def read_mask_group(obj, group_name, threshold=0.5):
    """Read a boolean vertex mask from a Vertex Group (returns all-False if group absent)."""
    n = len(obj.data.vertices)
    mask = np.zeros(n, dtype=bool)
    if not group_name or group_name not in obj.vertex_groups:
        return mask
    gid = obj.vertex_groups[group_name].index
    for v in obj.data.vertices:
        for g in v.groups:
            if g.group == gid and g.weight >= threshold:
                mask[v.index] = True
                break
    return mask


def apply_breast_dampen(weights, names, armature, prefixes, factor, garment_name):
    if factor >= 1.0 or not prefixes:
        return weights
    col_by_name = {n: i for i, n in enumerate(names)}
    out = weights.copy()
    matched = []
    for i, name in enumerate(names):
        if not is_breast_bone(name, prefixes):
            continue
        bone = armature.data.bones.get(name)
        target_col = None
        while bone and bone.parent:
            bone = bone.parent
            if not is_breast_bone(bone.name, prefixes) and bone.name in col_by_name:
                target_col = col_by_name[bone.name]
                break
        if target_col is None:
            continue
        matched.append(name)
        moved = out[:, i] * (1.0 - factor)
        out[:, i] *= factor
        out[:, target_col] += moved
    if not matched:
        print(f"WARNING --breast-dampen={factor} on {garment_name} matched 0 bones "
              f"(checked prefixes {prefixes}); pass --breast-prefixes for this avatar's bone names")
    else:
        print(f"BREAST_DAMPEN {garment_name} factor={factor} bones={matched}")
    return out


def finalize_weights(weights, remaining, slots, garment_name):
    """Enforce Unity 4-bone cap, prune dust weights AFTER scaling, and normalize to remaining."""
    w = np.maximum(weights, 0.0)
    n, cols = w.shape
    if cols == 0:
        if (remaining > 0).any():
            raise RuntimeError(f"No eligible deform bones available for {garment_name}")
        return w

    order = np.argsort(w, axis=1)[:, ::-1]
    np.put_along_axis(w, order[:, MAX_INFLUENCES:], 0.0, axis=1)
    for rank in range(min(MAX_INFLUENCES, cols)):
        full = slots <= rank
        if full.any():
            w[full, order[full, rank]] = 0.0

    # Scale to remaining first so dust pruning operates on final Unity weight magnitudes.
    total = w.sum(axis=1)
    missing = (total <= 1e-12) & (remaining > 0)
    if missing.any():
        raise RuntimeError(f"{int(missing.sum())} vertices on {garment_name} found no body weights")
    w *= (remaining / np.where(total > 1e-12, total, 1.0))[:, None]

    # Prune dust weights (< MIN_WEIGHT) while always keeping the top bone if remaining > 0.
    top_col = order[:, 0]
    row_idx = np.arange(n)
    top_val = w[row_idx, top_col].copy()
    w[w < MIN_WEIGHT] = 0.0
    need_top = (w.sum(axis=1) <= 1e-12) & (remaining > 0)
    if need_top.any():
        w[row_idx[need_top], top_col[need_top]] = top_val[need_top]

    total2 = w.sum(axis=1)
    w *= (remaining / np.where(total2 > 1e-12, total2, 1.0))[:, None]
    w[remaining <= 0] = 0.0
    return w


def apply_rigid_groups(weights, names, rest, eu, ev, rigid_masks, mode, garment_name, mirror_x=False):
    """Rigidize connected components inside each rigid mask so hardware never shears or stretches."""
    if not rigid_masks:
        return weights
    out = weights.copy()
    n = len(rest)
    adj = [[] for _ in range(n)]
    for a, b in zip(eu.tolist(), ev.tolist()):
        adj[a].append(b)
        adj[b].append(a)

    # Precompute L/R paired columns so midline-straddling rigid pieces stay strictly L/R balanced.
    paired_cols = []
    if mirror_x:
        col_by_name = {bn: i for i, bn in enumerate(names)}
        seen = set()
        for i, bn in enumerate(names):
            side, mirrored = mirror_bone_name(bn)
            if side is not None and mirrored in col_by_name:
                j = col_by_name[mirrored]
                key = (min(i, j), max(i, j))
                if key not in seen:
                    seen.add(key)
                    paired_cols.append(key)

    for gname, mask in rigid_masks:
        if not mask.any():
            continue
        visited = np.zeros(n, dtype=bool)
        island_count = 0
        for start in np.nonzero(mask)[0].tolist():
            if visited[start]:
                continue
            island = []
            stack = [start]
            visited[start] = True
            while stack:
                cur = stack.pop()
                island.append(cur)
                for nxt in adj[cur]:
                    if mask[nxt] and not visited[nxt]:
                        visited[nxt] = True
                        stack.append(nxt)
            island_count += 1
            idx = np.array(island, dtype=np.int32)
            avg = out[idx].mean(axis=0)
            if mirror_x and abs(float(rest[idx, 0].mean())) <= MIRROR_SYM_TOL_M:
                for cl, cr in paired_cols:
                    m = 0.5 * (avg[cl] + avg[cr])
                    avg[cl] = m
                    avg[cr] = m
            if mode == "single":
                best = int(np.argmax(avg))
                rigid_vec = np.zeros_like(avg)
                rigid_vec[best] = 1.0
            else:
                # Centroid rigid weighting: every vertex shares the exact same weight vector,
                # eliminating shear/oval distortion while tracking multi-bone cloth smoothly.
                # Pre-cap to MAX_INFLUENCES on the island vector so tie-breaking stays uniform across vertices.
                rigid_vec = np.maximum(avg, 0.0)
                if len(rigid_vec) > MAX_INFLUENCES:
                    keep_idx = np.argsort(rigid_vec)[::-1][:MAX_INFLUENCES]
                    capped = np.zeros_like(rigid_vec)
                    capped[keep_idx] = rigid_vec[keep_idx]
                    rigid_vec = capped
                s = float(rigid_vec.sum())
                if s > 1e-12:
                    rigid_vec /= s
            out[idx] = rigid_vec[None, :]
        print(f"RIGID {garment_name} group={gname} mode={mode} islands={island_count} verts={int(mask.sum())}")
    return out


def sync_lining_from_outer(weights, rest, tris, lining_mask, garment_name, exclude_mask=None):
    """Copy solved outer-shell weights 1:1 to interior lining vertices (ignoring normal flip)."""
    if not lining_mask.any():
        return weights
    outer_mask = ~lining_mask
    if exclude_mask is not None and (outer_mask & ~exclude_mask).any():
        outer_mask = outer_mask & ~exclude_mask
    if not outer_mask.any():
        print(f"WARNING --lining-group on {garment_name} covers 100% of vertices; skipping lining sync")
        return weights
    outer_tris = [t for t in tris if outer_mask[t[0]] and outer_mask[t[1]] and outer_mask[t[2]]]
    out = weights.copy()
    if outer_tris:
        outer_tree = build_surface(rest, outer_tris)
        for idx in np.nonzero(lining_mask)[0].tolist():
            loc, _, ti, _ = outer_tree.find_nearest(Vector(rest[idx]))
            corners = outer_tris[ti]
            factors = poly_3d_calc([Vector(rest[c]) for c in corners], loc)
            out[idx] = np.average(out[list(corners)], axis=0, weights=factors)
    else:
        outer_idx = np.nonzero(outer_mask)[0]
        kd = KDTree(len(outer_idx))
        for k, vi in enumerate(outer_idx.tolist()):
            kd.insert(Vector(rest[vi]), k)
        kd.balance()
        for idx in np.nonzero(lining_mask)[0].tolist():
            _, k, _ = kd.find(Vector(rest[idx]))
            out[idx] = out[outer_idx[k]]
    print(f"LINING_SYNC {garment_name} synced_verts={int(lining_mask.sum())} outer_tris={len(outer_tris)}")
    return out


def enforce_mirror_x(weights, names, rest, deform_bones, garment_name):
    """Mirror +X weights strictly onto -X and average midline vertices to exact 0.5:0.5 L/R pairs."""
    names = list(names)
    col_by_name = {n: i for i, n in enumerate(names)}
    # Ensure every paired bone has its mirrored column available before mirroring.
    added = []
    for n in list(names):
        side, mirrored = mirror_bone_name(n)
        if side is not None and mirrored in deform_bones and mirrored not in col_by_name:
            col_by_name[mirrored] = len(names)
            names.append(mirrored)
            added.append(mirrored)
    out = weights.copy()
    if added:
        out = np.hstack([out, np.zeros((len(rest), len(added)), dtype=np.float64)])

    mirror_col = np.arange(len(names), dtype=np.int32)
    paired_cols = []
    seen_pairs = set()
    side_of_col = []
    for i, n in enumerate(names):
        side, mirrored = mirror_bone_name(n)
        side_of_col.append(side)
        if side is not None and mirrored in col_by_name:
            j = col_by_name[mirrored]
            mirror_col[i] = j
            key = (min(i, j), max(i, j))
            if key not in seen_pairs:
                seen_pairs.add(key)
                paired_cols.append(key)

    # First remove clear opposite-side bleed on +X source vertices before mirroring.
    right_cols = [i for i, s in enumerate(side_of_col) if s == "R"]
    if right_cols:
        pos_x = rest[:, 0] > MIDLINE_VERT_MARGIN_M
        if pos_x.any():
            cleaned = out[pos_x].copy()
            cleaned[:, right_cols] = 0.0
            ok = cleaned.sum(axis=1) > 1e-8
            pos_idx = np.nonzero(pos_x)[0][ok]
            out[pos_idx] = cleaned[ok]

    kd = KDTree(len(rest))
    for i, p in enumerate(rest):
        kd.insert(Vector(p), i)
    kd.balance()

    mirrored_pairs = 0
    midline_verts = 0
    for i, p in enumerate(rest):
        x = float(p[0])
        if abs(x) <= MIRROR_SYM_TOL_M:
            for cl, cr in paired_cols:
                avg = 0.5 * (out[i, cl] + out[i, cr])
                out[i, cl] = avg
                out[i, cr] = avg
            midline_verts += 1
        elif x > MIRROR_SYM_TOL_M:
            _, j, dist = kd.find(Vector((-x, p[1], p[2])))
            if dist <= MIRROR_PAIR_TOL_M and rest[j, 0] < -MIRROR_SYM_TOL_M:
                mirrored_vec = np.zeros(len(names), dtype=np.float64)
                for c in range(len(names)):
                    val = out[i, c]
                    if val > 0.0:
                        mirrored_vec[mirror_col[c]] += val
                out[j] = mirrored_vec
                mirrored_pairs += 1
    print(f"MIRROR_X {garment_name} pairs={mirrored_pairs} midline={midline_verts}")
    return out, names


def copy_weights(body, source_obj, garment, rest, garment_normals, garment_tris, raw_edges, links,
                 samples, inner_layers, excluded, preserved, radius_mm, legacy_steps, follow_inner,
                 breast_dampen, breast_prefixes, clean_non_deform, max_distance_m, max_normal_deg,
                 use_midline_guard, inpaint_mask, lining_from_obj, lining_mask, rigid_masks,
                 rigid_mode, mirror_x, fit_mode):
    armature = find_armature(body)
    deform = {b.name for b in armature.data.bones if b.use_deform}
    kept, remaining, slots = reserved_weights(garment, armature, preserved)

    # Collect eligible deform bone names from primary weight source AND inner layers.
    sources_for_names = [lining_from_obj] if lining_from_obj is not None else [source_obj, *inner_layers]
    seen_names, names = set(), []
    for src in sources_for_names:
        for g in src.vertex_groups:
            if g.name in deform and g.name not in kept and not g.name.startswith(excluded) and g.name not in seen_names:
                seen_names.add(g.name)
                names.append(g.name)

    eu, ev, ew, diag, mass = build_cotangent_laplacian(rest, garment_tris, raw_edges)

    if lining_from_obj is not None:
        # Direct 1:1 shell-to-lining sync: ignore normal direction (linings face inward) and skip blur.
        l_pts = mesh_world_points(lining_from_obj)
        l_tris = triangulate_polygons([tuple(p.vertices) for p in lining_from_obj.data.polygons])
        l_nrm = compute_vertex_normals(l_pts, l_tris)
        l_tree = build_surface(l_pts, l_tris)
        l_samples = sample_surface(l_tree, l_pts, l_nrm, l_tris, rest)
        l_mat = read_weight_matrix(lining_from_obj, names, normalize_rows=True)
        weights = np.array([np.average(l_mat[list(c)], axis=0, weights=f) for c, f, _, _, _ in l_samples],
                           dtype=np.float64)
        print(f"LINING_FROM {garment.name} <- {lining_from_obj.name} verts={len(rest)}")
        if mirror_x:
            weights, names = enforce_mirror_x(weights, names, rest, deform, garment.name)
    else:
        # Pre-normalize source weights after --exclude-bones so excluded groups never bias diffusion.
        source_mat = read_weight_matrix(source_obj, names, normalize_rows=True)
        raw_weights = np.array([np.average(source_mat[list(c)], axis=0, weights=f) for c, f, _, _, _ in samples],
                               dtype=np.float64)
        dists = np.array([d for _, _, d, _, _ in samples], dtype=np.float64)
        hit_locs = np.array([loc for _, _, _, loc, _ in samples], dtype=np.float64)
        hit_nrms = np.array([nrm for _, _, _, _, nrm in samples], dtype=np.float64)

        cos_thresh = math.cos(math.radians(max_normal_deg))
        ndot = np.einsum("ij,ij->i", garment_normals, hit_nrms)
        matched = (dists <= max_distance_m) & (ndot >= cos_thresh) & (~inpaint_mask) & (~lining_mask)

        # Reject obvious cross-midline grabs (e.g. left thigh cloth grabbing right thigh skin).
        if use_midline_guard and fit_mode != "legacy":
            crossed = ((np.abs(rest[:, 0]) > MIDLINE_VERT_MARGIN_M)
                       & (rest[:, 0] * hit_locs[:, 0] < 0.0)
                       & (np.abs(hit_locs[:, 0]) > MIDLINE_HIT_MARGIN_M))
            matched &= ~crossed

        # Stage 1b: Prefer close, normal-aligned inner garment layers (avoiding double smoothing later).
        inner_matched = np.zeros(len(rest), dtype=bool)
        weights = raw_weights.copy()
        if inner_layers and follow_inner > 0:
            inner_points, inner_tris, inner_weights = [], [], []
            offset = 0
            for inner in inner_layers:
                pts = mesh_world_points(inner)
                polys = [tuple(vi + offset for vi in p.vertices) for p in inner.data.polygons]
                inner_points.append(pts)
                inner_tris.extend(triangulate_polygons(polys))
                inner_weights.append(read_weight_matrix(inner, names, normalize_rows=True))
                offset += len(pts)
            all_inner_pts = np.vstack(inner_points)
            all_inner_w = np.vstack(inner_weights)
            all_inner_nrm = compute_vertex_normals(all_inner_pts, inner_tris)
            inner_tree = build_surface(all_inner_pts, inner_tris)
            for idx, pt in enumerate(rest):
                if inpaint_mask[idx] or lining_mask[idx]:
                    continue
                loc, f_nrm, tri_i, dist = inner_tree.find_nearest(Vector(pt))
                if dist >= INNER_WEIGHT_RANGE:
                    continue
                if use_midline_guard and fit_mode != "legacy":
                    if abs(pt[0]) > MIDLINE_VERT_MARGIN_M and pt[0] * loc.x < 0.0 and abs(loc.x) > MIDLINE_HIT_MARGIN_M:
                        continue
                corners = inner_tris[tri_i]
                factors = poly_3d_calc([Vector(all_inner_pts[c]) for c in corners], loc)
                vn = (all_inner_nrm[corners[0]] * factors[0]
                      + all_inner_nrm[corners[1]] * factors[1]
                      + all_inner_nrm[corners[2]] * factors[2])
                vn_len = float(np.linalg.norm(vn))
                in_nrm = (vn / vn_len) if vn_len > 1e-8 else np.array(f_nrm, dtype=np.float64)
                if float(np.dot(garment_normals[idx], in_nrm)) < cos_thresh:
                    continue
                iw = np.average(all_inner_w[list(corners)], axis=0, weights=factors)
                if iw.sum() > 0.5:
                    if matched[idx]:
                        t = follow_inner * (1.0 - dist / INNER_WEIGHT_RANGE)
                        weights[idx] = (1.0 - t) * weights[idx] + t * iw
                    else:
                        weights[idx] = iw
                    matched[idx] = True
                    inner_matched[idx] = True

        # Stage 2: Cotangent-Laplacian harmonic weight inpainting for unmatched holes (armpits, crotch, hems).
        active_shell = ~lining_mask
        if fit_mode != "legacy" and (~matched & active_shell).any():
            weights, solved = inpaint_harmonic(weights, matched, eu, ev, ew, diag, active_mask=active_shell)
            unsolved = active_shell & (~solved)
            if unsolved.any():
                # Isolated shells with zero matched vertices (e.g. detached collar/brooch):
                # sample nearest already-solved vertex on the same garment if close, else keep raw body fallback.
                if solved.any():
                    solved_idx = np.nonzero(solved)[0]
                    kd_s = KDTree(len(solved_idx))
                    for k, vi in enumerate(solved_idx.tolist()):
                        kd_s.insert(Vector(rest[vi]), k)
                    kd_s.balance()
                    for vi in np.nonzero(unsolved)[0].tolist():
                        _, k, sdist = kd_s.find(Vector(rest[vi]))
                        if sdist < dists[vi]:
                            weights[vi] = weights[solved_idx[k]]
                print(f"NOTE {garment.name}: {int(unsolved.sum())} vertices in isolated shell(s) used fallback transfer")
            print(f"TRANSFER {garment.name} fit={fit_mode} matched={int(matched.sum())}/{int(active_shell.sum())} "
                  f"inpainted={int((solved & ~matched).sum())} radius_mm={radius_mm}")
        else:
            print(f"TRANSFER {garment.name} fit={fit_mode} matched={int(active_shell.sum())}/{int(active_shell.sum())} "
                  f"inpainted=0 radius_mm={radius_mm}")

        weights = apply_breast_dampen(weights, names, armature, breast_prefixes, breast_dampen, garment.name)

        # Stage 3: Implicit smoothing only if radius_mm > 0 (holds fully-preserved & inner-matched pins steady).
        if radius_mm > 0 or legacy_steps is not None:
            fixed_smooth = remaining <= 1e-6
            # Avoid double-blurring outer layers that already inherited smoothed inner-layer weights.
            eff_radius = min(radius_mm, 1.5) if (inner_matched.any() and inner_matched.mean() > 0.5) else radius_mm
            weights = smooth_field(weights, eu, ev, ew, diag, mass, links, eff_radius, legacy_steps,
                                   fixed_mask=fixed_smooth, active_mask=active_shell)

        # Mirror BEFORE rigidizing & lining sync so center-straddling hardware stays uniform and symmetric,
        # and linings inherit mirrored outer weights 1:1.
        if mirror_x:
            weights, names = enforce_mirror_x(weights, names, rest, deform, garment.name)

        rigid_any = np.zeros(len(rest), dtype=bool)
        for _, rmask in rigid_masks:
            rigid_any |= rmask
        weights = apply_rigid_groups(weights, names, rest, eu, ev, rigid_masks, rigid_mode, garment.name,
                                     mirror_x=mirror_x)
        weights = sync_lining_from_outer(weights, rest, garment_tris, lining_mask, garment.name,
                                         exclude_mask=rigid_any if rigid_any.any() else None)

    weights = finalize_weights(weights, remaining, slots, garment.name)

    for group in reversed(list(garment.vertex_groups)):
        if group.name in kept:
            continue
        if clean_non_deform or group.name in deform:
            garment.vertex_groups.remove(group)
    if kept:
        print("PRESERVED", garment.name, "groups", sorted(kept), "vertices", int((slots < MAX_INFLUENCES).sum()))
    for i, name in enumerate(names):
        used = np.nonzero(weights[:, i])[0]
        if len(used):
            group = garment.vertex_groups.new(name=name)
            for index in used:
                group.add([int(index)], float(weights[index, i]), "REPLACE")
    return armature


def find_matching_key(obj, base_key_name):
    if not obj.data.shape_keys:
        return None
    blocks = obj.data.shape_keys.key_blocks
    if base_key_name in blocks:
        return blocks[base_key_name]
    for kb in blocks[1:]:
        if kb.name.endswith("_" + base_key_name) or kb.name.endswith(base_key_name):
            return kb
    return None


def mesh_world_points(obj, key_block=None):
    mat = np.array(obj.matrix_world)
    if key_block is not None:
        raw = np.array([p.co for p in key_block.data])
    elif obj.data.shape_keys:
        raw = np.array([p.co for p in obj.data.shape_keys.key_blocks[0].data])
    else:
        raw = np.array([v.co for v in obj.data.vertices])
    return raw @ mat[:3, :3].T + mat[:3, 3]


def combined_surface(body_pts, body_tris, inner_layers, key_name=None):
    all_pts = [body_pts]
    all_tris = list(body_tris)
    offset = len(body_pts)
    for inner in inner_layers:
        kb = find_matching_key(inner, key_name) if key_name else None
        pts = mesh_world_points(inner, kb)
        all_pts.append(pts)
        polys = [tuple(vi + offset for vi in p.vertices) for p in inner.data.polygons]
        all_tris.extend(triangulate_polygons(polys))
        offset += len(pts)
    return build_surface(np.vstack(all_pts), all_tris)


def key_offsets(rest, morphed_body, body_points, body_tris, inner_layers, key_name,
                samples, eu, ev, ew, diag, mass, links, rest_distance, radius_mm, legacy_steps, max_clearance_m):
    moved = morphed_body - body_points
    delta = np.array([np.average(moved[list(c)], axis=0, weights=f) for c, f, _, _, _ in samples], dtype=np.float64)
    delta = smooth_field(delta, eu, ev, ew, diag, mass, links, radius_mm, legacy_steps)
    tree = combined_surface(morphed_body, body_tris, inner_layers, key_name=key_name)
    wanted = np.maximum(np.minimum(rest_distance * KEY_CLEARANCE_RATIO, max_clearance_m), MIN_CLEARANCE)
    for step in range(PUSH_STEPS):
        push = np.zeros_like(delta)
        for index, point in enumerate(rest + delta):
            distance, normal, length = signed_distance(tree, point)
            if length < CONTACT_RANGE and distance < wanted[index]:
                push[index] = np.array(normal) * (wanted[index] - distance)
        if not push.any():
            break
        delta = delta + push
        if step < PUSH_STEPS - 3:
            delta = smooth_field(delta, eu, ev, ew, diag, mass, links, radius_mm * 0.2,
                                 1 if legacy_steps is not None else None)
    return delta


def check_unapplied_modifiers(garment, ignore):
    if ignore:
        return
    extra = [f"{m.name} ({m.type})" for m in garment.modifiers if m.type != "ARMATURE"]
    if extra:
        raise RuntimeError(
            f"{garment.name} has unapplied non-Armature modifiers {extra}; apply them before Stage 5 "
            f"(or pass --ignore-modifiers)")


def expand_per_part(raw, count, default, parser, flag_name):
    if not raw:
        return [default] * count
    items = [v.strip() for v in raw.split(",")]
    if len(items) == 1 and count > 1:
        return items * count
    if len(items) != count:
        parser.error(f"{flag_name} count ({len(items)}) must match garment count ({count})")
    return items


def main():
    configure_utf8_stdout()
    ensure_object_mode()
    parser = argparse.ArgumentParser()
    parser.add_argument("--body", required=True)
    parser.add_argument("--garment", help="Single garment object (alias for --garments)")
    parser.add_argument("--garments", help="Comma-separated garment objects, ordered inner to outer")
    parser.add_argument("--fit", choices=tuple(FIT_PRESETS), default="standard",
                        help="Transfer preset: fitted (0mm blur), standard (3mm), loose (8mm), legacy (14mm)")
    parser.add_argument("--max-distance-mm", type=float, default=None,
                        help="Max direct-copy distance in mm before harmonic inpainting (overrides --fit)")
    parser.add_argument("--max-normal-deg", type=float, default=None,
                        help="Max surface normal deviation in degrees for direct copy (overrides --fit)")
    parser.add_argument("--no-midline-guard", action="store_true",
                        help="Allow cross-midline (X=0) nearest matches (for intentionally off-center assets)")
    parser.add_argument("--inpaint-mask", default="",
                        help="Vertex group (>=0.5) forced into harmonic inpainting (e.g. armpits, crotch, skirt hem)")
    parser.add_argument("--proxy-source", default="",
                        help="Optional proxy mesh object (e.g. simple skirt cage) as weight transfer source")
    parser.add_argument("--lining-from", default="",
                        help="Copy weights 1:1 from this outer shell mesh (ignores normal flip, zero blur)")
    parser.add_argument("--lining-group", default="",
                        help="Vertex group (>=0.5) marking interior lining faces on the same mesh to sync from outer")
    parser.add_argument("--rigid-groups", default="",
                        help="Comma-separated vertex groups marking rigid hardware (buttons, buckles, heels)")
    parser.add_argument("--rigid-mode", choices=("centroid", "single"), default="centroid",
                        help="centroid: uniform island weight vector (follows cloth without shear); single: 1-bone 1.0")
    parser.add_argument("--mirror-x", action="store_true",
                        help="Enforce strict +X -> -X weight mirror symmetry and 0.5:0.5 midline balance")
    parser.add_argument("--keys", default="")
    parser.add_argument("--prefix", default="")
    parser.add_argument("--prefixes", default="", help="Comma-separated per-garment Shape Key prefixes")
    parser.add_argument("--exclude-bones", default="")
    parser.add_argument("--preserve-bones")
    parser.add_argument("--weight-radius-mm", type=float, default=None,
                        help="Implicit smoothing radius in mm (overrides --fit default)")
    parser.add_argument("--key-radius-mm", type=float, default=35.0)
    parser.add_argument("--weight-steps", type=int, default=None)
    parser.add_argument("--key-steps", type=int, default=None)
    parser.add_argument("--inner-garments", default="")
    parser.add_argument("--layer-chain", action="store_true")
    parser.add_argument("--follow-inner-weights", type=float, default=0.65)
    parser.add_argument("--breast-dampen", default="1.0")
    parser.add_argument("--breast-prefixes", default=",".join(DEFAULT_BREAST_PREFIXES))
    parser.add_argument("--max-clearance-mm", type=float, default=6.0)
    parser.add_argument("--clean-non-deform", action="store_true",
                        help="Remove non-deform vertex groups (Pin, InpaintMask, Lining, Rigid, etc.) during skinning")
    parser.add_argument("--check-symmetry", action="store_true",
                        help="Run L/R weight mirror symmetry & opposite-side bleed diagnostics after transfer")
    parser.add_argument("--ignore-modifiers", action="store_true")
    parser.add_argument("--out", required=True)
    options = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])

    garment_names = parse_list_arg(options.garments or options.garment)
    if not garment_names:
        parser.error("provide --garments or --garment")
    prefixes = expand_per_part(options.prefixes, len(garment_names), options.prefix, parser, "--prefixes")
    dampens = [float(v) for v in expand_per_part(options.breast_dampen, len(garment_names), "1.0", parser, "--breast-dampen")]
    breast_prefixes = tuple(parse_list_arg(options.breast_prefixes))
    rigid_group_names = parse_list_arg(options.rigid_groups)

    preset = FIT_PRESETS[options.fit]
    max_dist_m = (options.max_distance_mm if options.max_distance_mm is not None else preset["max_distance_mm"]) / 1000.0
    max_normal_deg = options.max_normal_deg if options.max_normal_deg is not None else preset["max_normal_deg"]
    weight_radius_mm = options.weight_radius_mm if options.weight_radius_mm is not None else preset["weight_radius_mm"]

    preserved = ()
    if options.preserve_bones is not None:
        preserved = tuple(p.strip() for p in options.preserve_bones.split(","))
        if not all(preserved):
            parser.error("--preserve-bones needs non-empty prefixes")

    body = bpy.data.objects[options.body]
    armature = find_armature(body)
    if armature is None:
        parser.error(f"Body {body.name} has no Armature")
    source_obj = bpy.data.objects[options.proxy_source] if options.proxy_source else body
    lining_from_obj = bpy.data.objects[options.lining_from] if options.lining_from else None
    deform_bones = {b.name for b in armature.data.bones if b.use_deform}
    to_world = np.array(body.matrix_world)
    inverse = np.linalg.inv(to_world)
    body_polys = [tuple(p.vertices) for p in body.data.polygons]
    body_tris = triangulate_polygons(body_polys)

    def key_points(name):
        return mesh_world_points(body, body.data.shape_keys.key_blocks[name])

    body_points = mesh_world_points(body)
    body_normals = compute_vertex_normals(body_points, body_tris)
    body_tree = build_surface(body_points, body_tris)

    if source_obj == body:
        src_points, src_normals, src_tris, src_tree = body_points, body_normals, body_tris, body_tree
    else:
        src_points = mesh_world_points(source_obj)
        src_tris = triangulate_polygons([tuple(p.vertices) for p in source_obj.data.polygons])
        src_normals = compute_vertex_normals(src_points, src_tris)
        src_tree = build_surface(src_points, src_tris)

    excluded = tuple(parse_list_arg(options.exclude_bones)) or ("\0",)
    inner_layers = [bpy.data.objects[n] for n in parse_list_arg(options.inner_garments)]
    key_names = parse_list_arg(options.keys)
    max_clearance_m = options.max_clearance_mm / 1000.0

    def local(points):
        return points @ inverse[:3, :3].T + inverse[:3, 3]

    analyze_weights = None
    if options.check_symmetry:
        from check_mesh import analyze_weights  # noqa: E402

    # An unknown name would otherwise act as an empty mask and silently skip the requested treatment.
    for flag, group_names in (("--inpaint-mask", [options.inpaint_mask]), ("--lining-group", [options.lining_group]),
                              ("--rigid-groups", rigid_group_names)):
        for group_name in filter(None, group_names):
            counts = {n: int(read_mask_group(bpy.data.objects[n], group_name).sum()) for n in garment_names}
            if not any(counts.values()):
                parser.error(f"{flag} {group_name!r} marks no vertex (weight >= 0.5) on {garment_names}")
            print("MASK", flag, group_name, counts)

    for garment_name, key_prefix, dampen in zip(garment_names, prefixes, dampens):
        garment = bpy.data.objects[garment_name]
        check_unapplied_modifiers(garment, options.ignore_modifiers)
        bindings = [mod for mod in garment.modifiers if mod.type == "ARMATURE"]
        if len(bindings) > 1 or (bindings and bindings[0].object != armature):
            parser.error(f"{garment.name} must use one modifier targeting the body armature")
        if preserved and find_armature(garment) not in (None, armature):
            parser.error(f"Painted garment {garment.name} and body must use the same working armature")
        if garment.data.shape_keys:
            if key_names:
                parser.error(f"{garment.name} already has Shape Keys; omit --keys for weight transfer only")
            if find_armature(garment) != armature or garment.matrix_world != body.matrix_world:
                parser.error("Weight-only transfer with Shape Keys requires the body's binding and mesh space")

        # Read Basis coordinates when Shape Keys already exist so world positions stay consistent.
        rest = mesh_world_points(garment)
        garment_polys = [tuple(p.vertices) for p in garment.data.polygons]
        garment_tris = triangulate_polygons(garment_polys)
        garment_normals = compute_vertex_normals(rest, garment_tris)
        raw_edges = np.array([[e.vertices[0], e.vertices[1]] for e in garment.data.edges], dtype=np.int32)
        links = adjacency(garment.data)

        # Read helper masks BEFORE copy_weights optionally strips non-deform vertex groups.
        inpaint_mask = read_mask_group(garment, options.inpaint_mask)
        lining_mask = read_mask_group(garment, options.lining_group)
        rigid_masks = [(gn, read_mask_group(garment, gn)) for gn in rigid_group_names if gn in garment.vertex_groups]

        weight_samples = sample_surface(src_tree, src_points, src_normals, src_tris, rest)
        body_samples = weight_samples if source_obj == body else sample_surface(
            body_tree, body_points, body_normals, body_tris, rest)
        rest_tree = combined_surface(body_points, body_tris, inner_layers, key_name=None)
        rest_distance = np.array([max(signed_distance(rest_tree, p)[0], 0.0) for p in rest])

        part_preserved = tuple(p for p in preserved if any(g.name.startswith(p) for g in garment.vertex_groups))
        if preserved and len(garment_names) == 1:
            part_preserved = preserved

        copy_weights(
            body, source_obj, garment, rest, garment_normals, garment_tris, raw_edges, links,
            weight_samples, inner_layers, excluded, part_preserved, weight_radius_mm, options.weight_steps,
            options.follow_inner_weights, dampen, breast_prefixes, options.clean_non_deform,
            max_dist_m, max_normal_deg, not options.no_midline_guard, inpaint_mask,
            lining_from_obj, lining_mask, rigid_masks, options.rigid_mode, options.mirror_x, options.fit,
        )

        if not garment.data.shape_keys:
            garment.data.vertices.foreach_set("co", local(rest).ravel())
            garment.parent = armature
            garment.matrix_parent_inverse = body.matrix_parent_inverse
            garment.matrix_basis = body.matrix_basis
            if not bindings:
                mod = garment.modifiers.new("Armature", "ARMATURE")
                mod.object = armature
                mod.use_deform_preserve_volume = False
                bindings = [mod]

        # Enforce Linear Blend Skinning (LBS) so Blender deformation matches Unity/VRChat.
        for mod in bindings:
            if mod.use_deform_preserve_volume:
                print(f"NOTE disabled Preserve Volume (Dual Quaternion) on {garment.name}/{mod.name} for Unity LBS parity")
                mod.use_deform_preserve_volume = False

        if key_names:
            eu, ev, ew, diag, mass = build_cotangent_laplacian(rest, garment_tris, raw_edges)
            garment.shape_key_add(name="Basis", from_mix=False)
            for name in key_names:
                delta = key_offsets(rest, key_points(name), body_points, body_tris, inner_layers, name,
                                    body_samples, eu, ev, ew, diag, mass, links, rest_distance,
                                    options.key_radius_mm, options.key_steps, max_clearance_m)
                key = garment.shape_key_add(name=key_prefix + name, from_mix=False)
                key.value = 0
                key.data.foreach_set("co", local(rest + delta).ravel())
                length = np.linalg.norm(delta, axis=1) * 1000
                print("KEY", garment.name, key.name, "moved", int((length > 0.01).sum()),
                      "max mm", round(float(length.max()), 1))

        garment.data.update()
        deform_indices = {g.index for g in garment.vertex_groups if g.name in deform_bones}
        non_deform = [g.name for g in garment.vertex_groups if g.name not in deform_bones]
        counts, unnorm = [], 0
        for v in garment.data.vertices:
            ws = [g.weight for g in v.groups if g.group in deform_indices and g.weight > 0]
            counts.append(len(ws))
            if ws and abs(sum(ws) - 1.0) > 0.01:
                unnorm += 1
        print("WEIGHTS", garment.name, "groups", [g.name for g in garment.vertex_groups if g.name in deform_bones],
              "unassigned", counts.count(0), "max influences", max(counts) if counts else 0,
              "unnormalized", unnorm)
        if non_deform:
            print(f"NOTE {garment.name} still carries non-deform vertex groups {non_deform} "
                  "(pass --clean-non-deform or remove before export)")
        if analyze_weights is not None:
            w_diag = analyze_weights(garment)
            print("SYMMETRY", garment.name, "bleed", w_diag["opposite_side_bleed"],
                  "asymmetric_pairs", w_diag["weight_asymmetric_pairs"],
                  "max_asymmetry", w_diag["weight_max_asymmetry"])

        if options.layer_chain:
            inner_layers.append(garment)

    bpy.ops.wm.save_as_mainfile(filepath=os.path.abspath(options.out))


if __name__ == "__main__":
    main()
