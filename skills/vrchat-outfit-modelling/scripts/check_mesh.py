"""Report mesh topology, shading/normal health, polygon budget, UV quality, optional weight health,
and multi-part interference. Nothing in the .blend is saved.

Single mesh:
  blender -b FILE.blend --factory-startup --disable-autoexec --python-exit-code 1 --python check_mesh.py -- \
      --garment Shirt [--body Body_base] [--kind top] [--budget 20600] [--uv-image uv.png] \
      [--tex-size 2048] [--atlas-with Inner Collar] [--uv-slot Shirt 0 --uv-slot Collar 1] \
      [--allow-uv-reuse] [--check-weights] [--json-out report.json] [--strict]

Multiple separated parts (absorbs legacy check_parts.py):
  blender -b FILE.blend --factory-startup --disable-autoexec --python-exit-code 1 --python check_mesh.py -- \
      --garments Costume_Top,Costume_Jacket,Costume_Ribbon --body Body_base \
      --kinds top,outer,trim --budget 20600 [--shared-uv] [--uv-image uv.png]

--kind / --kinds accepts: top, outer, skirt, pants, socks, shoes, fitted, trim, accessory,
hard_surface, prop. Density thresholds automatically scale with avatar height (referenced to 1.30 m)
when --body or --height is provided so tall or chibi models are evaluated fairly.
--check-weights validates deform-only 4-bone limits, Preserve Volume (LBS parity), normalization,
dust weights, non-deform remnants, L/R mirror symmetry, and opposite-side bone bleed.
--strict-symmetry promotes opposite-side bleed and L/R asymmetry to Hard Fail (for symmetric garments).
--strict exits with code 2 if any Hard Fail (topology, UV, over-budget, or hard weight defect) occurs,
or if a requested check is UNMEASURED (e.g. --check-weights on a mesh without an Armature).
It reads the stored mesh, so an unapplied non-Armature modifier is also a Hard Fail.
The last line is RESULT check_mesh PASS|FAIL|UNMEASURED.
"""
import argparse
import math
import os
import sys
from pathlib import Path

import bmesh
import bpy
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree
from mathutils.kdtree import KDTree

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import (  # noqa: E402
    FAIL,
    PASS,
    UNMEASURED,
    configure_utf8_stdout,
    ensure_object_mode,
    find_armature,
    is_stretched,
    parse_list_arg,
    part_numbers,
    world_height,
    write_json,
)
from _rig import mirror_bone_name  # noqa: E402

DUPLICATE_DISTANCE = 1e-5
SLIVER_AREA = 1e-9
UV_GRID = 1024
UV_WELD_EPS = 1e-5
UV_BOUNDS_EPS = 1e-5
# Below 0.002 UV (~4 px at 2048), mipmaps pull neighboring islands across borders.
MIN_UV_MARGIN_UV = 0.002
TARGET_UV_MARGIN_UV = 0.004
LOW_PACK_EFFICIENCY = 0.70
# A drawn circle turns into an ellipse longer than this ratio; part of the area may, at closing edges.
UV_STRETCH_RATIO = 2.0
UV_STRETCH_AREA_SHARE = 0.10
REFERENCE_HEIGHT_M = 1.30
# Triangles per cm2 of the largest connected part at 1.30 m reference height: (median, upper quartile).
# None skips cloth surface-area density checks (rigid props/accessories/hard-surface).
DENSITY_RANGE = {
    "top": (2.2, 3.3),
    "outer": (2.8, 4.8),
    "skirt": (1.6, 2.9),
    "pants": (2.7, 7.3),
    "socks": (1.9, 2.7),
    "shoes": (3.2, 5.4),
    "fitted": (14.5, 20.6),
    "trim": (4.5, 8.0),
    "accessory": None,
    "hard_surface": None,
    "prop": None,
}
EXEMPT_EVEN_GRID = {"trim", "accessory", "hard_surface", "prop"}
MIN_EDGE_SPREAD = 2.5
MAX_TURNED_SHARE = 0.01
HIGH_POLE = 6
HEAVY_BUDGET_SHARE = 0.6
VIEW_RAYS = 48
VIEW_OFFSET = 1e-4
OPEN_SHARE = 0.4
BLOCKED_SHARE = 0.1
ATLAS_COLORS = [
    (0.30, 0.50, 0.80), (0.32, 0.68, 0.48), (0.85, 0.65, 0.28), (0.78, 0.38, 0.58),
    (0.55, 0.42, 0.80), (0.28, 0.72, 0.75), (0.85, 0.48, 0.30), (0.58, 0.70, 0.32),
]


def intersections(mesh, sample_limit=8):
    """Crossing face pairs that share no vertex: (within_part, between_parts, tree, sample_coords)."""
    tree = BVHTree.FromBMesh(mesh)
    mesh.faces.ensure_lookup_table()
    vertices = [{v.index for v in f.verts} for f in mesh.faces]
    numbers = part_numbers(mesh)
    owner = [numbers[f.verts[0].index] for f in mesh.faces]
    inside_pairs, between_count = [], 0
    for a, b in tree.overlap(tree):
        if a >= b or (vertices[a] & vertices[b]):
            continue
        if owner[a] == owner[b]:
            inside_pairs.append((a, b))
        else:
            between_count += 1
    samples = []
    for a, b in inside_pairs[:sample_limit]:
        mid = (mesh.faces[a].calc_center_median() + mesh.faces[b].calc_center_median()) * 0.5
        samples.append({"faces": [a, b], "world": [round(float(c), 4) for c in mid]})
    return len(inside_pairs), between_count, tree, samples


def turned_over_faces(mesh, body=None, tree=None):
    """Faces whose back is what people see, such as a cuff rolled outward."""
    tree = tree or BVHTree.FromBMesh(mesh)
    skin = None
    if body:
        skin = BVHTree.FromPolygons([body.matrix_world @ v.co for v in body.data.vertices],
                                    [tuple(p.vertices) for p in body.data.polygons])
    index = np.arange(VIEW_RAYS) + 0.5
    polar, turn = np.arccos(1 - 2 * index / VIEW_RAYS), math.pi * (1 + 5**0.5) * index
    rays = [Vector(r) for r in np.c_[np.cos(turn) * np.sin(polar), np.sin(turn) * np.sin(polar), np.cos(polar)]]
    found = []
    for face in mesh.faces:
        center, seen = face.calc_center_median(), {1: [], -1: []}
        for ray in rays:
            side = 1 if ray.dot(face.normal) > 0 else -1
            start = center + face.normal * side * VIEW_OFFSET
            blocked = tree.ray_cast(start, ray)[0] or (skin and skin.ray_cast(start, ray)[0])
            seen[side].append(blocked is None)
        if np.mean(seen[-1]) > OPEN_SHARE and np.mean(seen[1]) < BLOCKED_SHARE:
            found.append(face)
    return found


def duplicate_faces(mesh):
    seen, dups = set(), 0
    for f in mesh.faces:
        key = frozenset(v.index for v in f.verts)
        if key in seen:
            dups += 1
        else:
            seen.add(key)
    return dups


def sharp_edges_without_uv_seam(mesh):
    """Hard/sharp edges whose adjacent faces stay stitched in UV cause black seams when baking normals."""
    layer = mesh.loops.layers.uv.active
    if layer is None:
        return 0
    bad = 0
    for edge in mesh.edges:
        if edge.smooth or len(edge.link_faces) != 2:
            continue
        # Compare the two loops along this edge; if UVs match on both ends, UV island is not split here.
        loops = list(edge.link_loops)
        if len(loops) != 2:
            continue
        l0, l1 = loops[0], loops[1]
        a0, b0 = l0[layer].uv, l0.link_loop_next[layer].uv
        a1, b1 = l1[layer].uv, l1.link_loop_next[layer].uv
        same_dir = _uv_close(a0, a1) and _uv_close(b0, b1)
        opp_dir = _uv_close(a0, b1) and _uv_close(b0, a1)
        if same_dir or opp_dir:
            bad += 1
    return bad


def main_density(mesh):
    """Triangles per cm2 of the largest connected part."""
    if not mesh.faces:
        return 0.0
    numbers, area, triangles = part_numbers(mesh), {}, {}
    for face in mesh.faces:
        part = numbers[face.verts[0].index]
        area[part] = area.get(part, 0.0) + face.calc_area()
        triangles[part] = triangles.get(part, 0) + len(face.verts) - 2
    largest = max(area, key=area.get)
    return round(triangles[largest] / max(area[largest] * 1e4, 1e-9), 2)


def topology(mesh, body, tree, sample_limit=8):
    face_count = len(mesh.faces)
    inner = [v for v in mesh.verts if v.link_faces and not v.is_boundary]
    high_poles = [v for v in inner if len(v.link_edges) >= HIGH_POLE]
    edges = np.percentile([e.calc_length() * 1000 for e in mesh.edges], [10, 50, 90]) if mesh.edges else [0.0, 0.0, 0.0]
    stretched = sum(is_stretched(face) for face in mesh.faces)
    turned = turned_over_faces(mesh, body, tree)
    return {
        "quad_share": round(sum(len(f.verts) == 4 for f in mesh.faces) / max(face_count, 1), 3),
        "faces_over_four_sides": sum(len(f.verts) > 4 for f in mesh.faces),
        "poles_6_plus": len(high_poles),
        "poles_6_plus_samples": [
            {"vert": v.index, "valence": len(v.link_edges), "world": [round(float(c), 4) for c in v.co]}
            for v in sorted(high_poles, key=lambda v: -len(v.link_edges))[:sample_limit]
        ],
        "stretched_faces": stretched,
        "turned_over_faces": len(turned),
        "edge_mm_10_50_90": [round(float(v), 1) for v in edges],
        "edge_spread": round(float(edges[2] / max(edges[0], 1e-9)), 1),
        "triangles_per_cm2": main_density(mesh),
    }


def analyze_weights(item, sym_tol_m=0.004, bleed_margin_m=0.012):
    """Audit deform weights, Preserve Volume (LBS parity), non-deform remnants, L/R symmetry, and bleed."""
    armature = find_armature(item)
    if armature is None:
        return {"weights": "no_armature"}
    deform = {b.name for b in armature.data.bones if b.use_deform}
    group_names = {g.index: g.name for g in item.vertex_groups}
    non_deform_groups = sorted({g.name for g in item.vertex_groups if g.name not in deform})
    preserve_volume_mods = [m.name for m in item.modifiers if m.type == "ARMATURE" and m.use_deform_preserve_volume]

    unassigned = over_four = unnormalized = dust = 0
    bleed_verts = []
    used_deform = set()
    world_pts = [item.matrix_world @ v.co for v in item.data.vertices]
    vert_weights = []

    for idx, v in enumerate(item.data.vertices):
        wmap = {}
        for g in v.groups:
            name = group_names.get(g.group)
            if name in deform and g.weight > 0.0:
                if g.weight < 0.005:
                    dust += 1
                if g.weight > 1e-4:
                    wmap[name] = g.weight
                    used_deform.add(name)
        vert_weights.append(wmap)
        if not wmap:
            unassigned += 1
        else:
            if len(wmap) > 4:
                over_four += 1
            if abs(sum(wmap.values()) - 1.0) > 0.01:
                unnormalized += 1
        x = world_pts[idx].x
        if abs(x) > bleed_margin_m:
            wrong_side = "R" if x > 0 else "L"
            for bname, val in wmap.items():
                side, _ = mirror_bone_name(bname)
                if side == wrong_side and val >= 0.02:
                    bleed_verts.append({
                        "vert": idx, "bone": bname, "weight": round(val, 3),
                        "world": [round(float(c), 4) for c in world_pts[idx]],
                    })

    # Mirror symmetry check across X = 0 for vertices that have a mirrored geometric partner.
    kd = KDTree(len(world_pts))
    for i, p in enumerate(world_pts):
        kd.insert(p, i)
    kd.balance()
    asym_count = 0
    max_asym = 0.0
    asym_samples = []
    for i, p in enumerate(world_pts):
        if p.x <= sym_tol_m:
            continue
        mirror_p = Vector((-p.x, p.y, p.z))
        _, j, dist = kd.find(mirror_p)
        if dist > sym_tol_m:
            continue
        w_left = vert_weights[i]
        w_right = vert_weights[j]
        # Map left weights to mirrored right bone names and compare L1 difference.
        mapped = {}
        for bname, val in w_left.items():
            _, mirrored = mirror_bone_name(bname)
            mapped[mirrored] = mapped.get(mirrored, 0.0) + val
        diff = 0.5 * sum(abs(mapped.get(k, 0.0) - w_right.get(k, 0.0)) for k in mapped.keys() | w_right.keys())
        if diff > 0.10:
            asym_count += 1
            if diff > max_asym:
                max_asym = diff
            if len(asym_samples) < 8:
                asym_samples.append({
                    "vert_l": i, "vert_r": j, "diff": round(diff, 3),
                    "world": [round(float(c), 4) for c in p],
                })

    return {
        "weight_unassigned": unassigned,
        "weight_over_4": over_four,
        "weight_unnormalized": unnormalized,
        "weight_dust_entries": dust,
        "preserve_volume_modifiers": preserve_volume_mods,
        "used_deform_bone_count": len(used_deform),
        "used_deform_bones": sorted(used_deform),
        "non_deform_groups": non_deform_groups,
        "opposite_side_bleed": len(bleed_verts),
        "opposite_side_bleed_samples": bleed_verts[:8],
        "weight_asymmetric_pairs": asym_count,
        "weight_max_asymmetry": round(max_asym, 3),
        "weight_asymmetry_samples": asym_samples,
    }


def _uv_close(a, b):
    return abs(a[0] - b[0]) <= UV_WELD_EPS and abs(a[1] - b[1]) <= UV_WELD_EPS


def _point_to_segment(px, py, ax, ay, bx, by):
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    if length2 <= 1e-24:
        return math.hypot(px - ax, py - ay)
    t = ((px - ax) * dx + (py - ay) * dy) / length2
    t = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _segments_cross(a0, a1, b0, b1):
    def cross(ax, ay, bx, by):
        return ax * by - ay * bx

    o1 = cross(a1[0] - a0[0], a1[1] - a0[1], b0[0] - a0[0], b0[1] - a0[1])
    o2 = cross(a1[0] - a0[0], a1[1] - a0[1], b1[0] - a0[0], b1[1] - a0[1])
    if not ((o1 < 0.0 < o2) or (o2 < 0.0 < o1)):
        return False
    o3 = cross(b1[0] - b0[0], b1[1] - b0[1], a0[0] - b0[0], a0[1] - b0[1])
    o4 = cross(b1[0] - b0[0], b1[1] - b0[1], a1[0] - b0[0], a1[1] - b0[1])
    return (o3 < 0.0 < o4) or (o4 < 0.0 < o3)


def _segment_distance(a0, a1, b0, b1):
    if _segments_cross(a0, a1, b0, b1):
        return 0.0
    return min(
        _point_to_segment(a0[0], a0[1], b0[0], b0[1], b1[0], b1[1]),
        _point_to_segment(a1[0], a1[1], b0[0], b0[1], b1[0], b1[1]),
        _point_to_segment(b0[0], b0[1], a0[0], a0[1], a1[0], a1[1]),
        _point_to_segment(b1[0], b1[1], a0[0], a0[1], a1[0], a1[1]),
    )


def uv_islands_and_boundaries(mesh, layer, island_offset):
    mesh.faces.index_update()
    parent = list(range(len(mesh.faces)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for vert in mesh.verts:
        clusters = []
        for loop in vert.link_loops:
            uv = loop[layer].uv
            uv_xy = (float(uv.x), float(uv.y))
            face_idx = loop.face.index
            for ref_xy, ref_face in clusters:
                if _uv_close(uv_xy, ref_xy):
                    union(face_idx, ref_face)
                    break
            else:
                clusters.append((uv_xy, face_idx))

    remap = {}
    island_of_face = []
    for idx in range(len(mesh.faces)):
        root = find(idx)
        if root not in remap:
            remap[root] = island_offset + len(remap)
        island_of_face.append(remap[root])

    segments = []
    for edge in mesh.edges:
        loops = list(edge.link_loops)
        loop_data = []
        for loop in loops:
            a = loop[layer].uv
            b = loop.link_loop_next[layer].uv
            loop_data.append((loop.vert.index, (float(a.x), float(a.y)), (float(b.x), float(b.y)),
                              island_of_face[loop.face.index]))
        for i, (v0, a0, b0, island_id) in enumerate(loop_data):
            matched = False
            for j, (v1, a1, b1, _) in enumerate(loop_data):
                if i == j:
                    continue
                if (v0 == v1 and _uv_close(a0, a1) and _uv_close(b0, b1)) or (
                        v0 != v1 and _uv_close(a0, b1) and _uv_close(b0, a1)):
                    matched = True
                    break
            if not matched:
                segments.append((a0, b0, island_id,
                                 min(a0[0], b0[0]), max(a0[0], b0[0]),
                                 min(a0[1], b0[1]), max(a0[1], b0[1])))
    return island_of_face, segments, island_offset + len(remap)


def min_island_margin(segments):
    if not segments:
        return None
    best = float("inf")
    for cell in (0.02, 0.08, 0.25, 1.0):
        grid = {}
        skipped = False
        for idx, (_, _, _, x0, x1, y0, y1) in enumerate(segments):
            cx0, cx1 = math.floor(x0 / cell), math.floor(x1 / cell)
            cy0, cy1 = math.floor(y0 / cell), math.floor(y1 / cell)
            if (cx1 - cx0 + 1) * (cy1 - cy0 + 1) > 256:
                skipped = True
                continue
            for cx in range(cx0, cx1 + 1):
                for cy in range(cy0, cy1 + 1):
                    grid.setdefault((cx, cy), []).append(idx)
        if skipped and cell < 1.0:
            continue
        best = float("inf")
        checked = set()
        for (cx, cy), indices in grid.items():
            neighbors = []
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    other = grid.get((cx + dx, cy + dy))
                    if other:
                        neighbors.append(other)
            for i in indices:
                a0, a1, isl_a, ax0, ax1, ay0, ay1 = segments[i]
                for bucket in neighbors:
                    for j in bucket:
                        if j <= i:
                            continue
                        b0, b1, isl_b, bx0, bx1, by0, by1 = segments[j]
                        if isl_a == isl_b:
                            continue
                        if ax1 + best < bx0 or bx1 + best < ax0 or ay1 + best < by0 or by1 + best < ay0:
                            continue
                        pair = (i, j)
                        if pair in checked:
                            continue
                        checked.add(pair)
                        dist = _segment_distance(a0, a1, b0, b1)
                        if dist < best:
                            best = dist
                            if best == 0.0:
                                return 0.0
        if best <= cell:
            return best
    return best if math.isfinite(best) else None


def material_uv_slots(item):
    groups = {}
    for index in sorted({face.material_index for face in item.data.polygons}):
        material = item.material_slots[index].material if index < len(item.material_slots) else None
        groups.setdefault(material, set()).add(index)
    return list(groups.values()) or [{0}]


def select_uv_slots(items, slot_entries):
    selections = {}
    for name, index in slot_entries:
        selections.setdefault(name, set()).add(index)
    unknown = selections.keys() - {item.name for item in items}
    if unknown:
        raise ValueError("--uv-slot object must be a checked garment or atlas peer: " + ", ".join(sorted(unknown)))
    for item in items:
        groups = material_uv_slots(item)
        if item.name not in selections:
            if len(groups) > 1:
                raise ValueError(f"Select the atlas slots for {item.name!r} with --uv-slot OBJECT INDEX")
            selections[item.name] = groups[0]
        if selections[item.name] - set().union(*groups):
            raise ValueError(f"--uv-slot for {item.name!r} must name a slot used by its faces")
    return selections


def filter_uv_faces(mesh, layer, slots, reuse_layer, reuse_counts):
    excluded = []
    for face in mesh.faces:
        if face.material_index not in slots:
            excluded.append(face)
            continue
        reuse = face[reuse_layer] if reuse_layer is not None else 0
        if reuse == 0:
            continue
        offset = 1 if reuse == 2 else 0
        if reuse in (1, 2) and all(
            -UV_BOUNDS_EPS <= loop[layer].uv.x - offset <= 1.0 + UV_BOUNDS_EPS
            and -UV_BOUNDS_EPS <= loop[layer].uv.y <= 1.0 + UV_BOUNDS_EPS
            for loop in face.loops
        ):
            excluded.append(face)
            reuse_counts[reuse] += 1
        else:
            reuse_counts["invalid"] += 1
    if excluded:
        bmesh.ops.delete(mesh, geom=excluded, context="FACES_ONLY")


def uv_stretch_ratio(points, uv):
    """Longest over shortest axis of the ellipse a UV circle becomes on this triangle."""
    first, second = points[1] - points[0], points[2] - points[0]
    x_axis = first.normalized()
    y_axis = first.cross(second).cross(first).normalized()
    surface = np.array([[first.dot(x_axis), second.dot(x_axis)], [0.0, second.dot(y_axis)]])
    flat = np.stack([uv[1] - uv[0], uv[2] - uv[0]], axis=1)
    if abs(np.linalg.det(flat)) < 1e-12:
        return float("inf")
    longest, shortest = np.linalg.svd(surface @ np.linalg.inv(flat), compute_uv=False)
    return float(longest / shortest)


def stretched_uv_parts(stretch):
    """Parts, worst first, whose stretched area share is too large to paint on comfortably."""
    shares = {part: sum(area for ratio, area in rows if ratio > UV_STRETCH_RATIO) / sum(area for _, area in rows)
              for part, rows in stretch.items()}
    return {part: round(share, 3) for part, share in sorted(shares.items(), key=lambda entry: -entry[1])
            if share > UV_STRETCH_AREA_SHARE}


def inspect_uv(inputs, tex_size, uv_image=None, allow_uv_reuse=False):
    layer_names = []
    for item, _ in inputs:
        for uv_layer in item.data.uv_layers:
            if uv_layer.name not in layer_names:
                layer_names.append(uv_layer.name)
        if item.data.uv_layers.active is None:
            return {"uv": "missing", "uv_layers": layer_names}

    cover = np.zeros((UV_GRID, UV_GRID), dtype=np.uint16)
    owner_part = np.full((UV_GRID, UV_GRID), -1, dtype=np.int16)
    owner_island = np.full((UV_GRID, UV_GRID), -1, dtype=np.int32)
    ratios = []
    stretch = {}
    flipped = 0
    out_of_bounds = 0
    cross_island_overlap = False
    all_segments = []
    island_offset = 0
    reuse_counts = {1: 0, 2: 0, "invalid": 0}
    min_u, max_u, min_v, max_v = float("inf"), float("-inf"), float("inf"), float("-inf")

    for part_idx, (item, slots) in enumerate(inputs):
        reuse_attr = item.data.attributes.get("uv_reuse") if allow_uv_reuse else None
        if reuse_attr is not None and (reuse_attr.domain != "FACE" or reuse_attr.data_type != "INT"):
            return {"uv": "invalid_reuse_attribute", "uv_layers": layer_names, "uv_object": item.name}
        mesh = bmesh.new()
        mesh.from_mesh(item.data)
        mesh.transform(item.matrix_world)
        layer = mesh.loops.layers.uv.active
        if layer is None:
            mesh.free()
            return {"uv": "missing", "uv_layers": layer_names}
        reuse_layer = mesh.faces.layers.int.get("uv_reuse") if reuse_attr is not None else None
        part_layer = mesh.faces.layers.int.get("uv_part")
        filter_uv_faces(mesh, layer, slots, reuse_layer, reuse_counts)
        bmesh.ops.triangulate(mesh, faces=mesh.faces[:])
        island_of_face, segments, island_offset = uv_islands_and_boundaries(mesh, layer, island_offset)
        all_segments.extend(segments)
        for face in mesh.faces:
            uv = np.array([loop[layer].uv for loop in face.loops], dtype=float)
            fmin, fmax = uv.min(0), uv.max(0)
            min_u, max_u = min(min_u, float(fmin[0])), max(max_u, float(fmax[0]))
            min_v, max_v = min(min_v, float(fmin[1])), max(max_v, float(fmax[1]))
            if (fmin < -UV_BOUNDS_EPS).any() or (fmax > 1.0 + UV_BOUNDS_EPS).any():
                out_of_bounds += 1
            a, b = uv[1] - uv[0], uv[2] - uv[0]
            area = (a[0] * b[1] - a[1] * b[0]) / 2.0
            flipped += int(area < 0.0)
            if face.calc_area() > SLIVER_AREA:
                ratios.append(abs(area) / face.calc_area())
                part = f"{item.name}/{face[part_layer] if part_layer is not None else 'all'}"
                stretch.setdefault(part, []).append(
                    (uv_stretch_ratio([v.co for v in face.verts], uv), face.calc_area()))
            if abs(area) < 1e-12 or fmax[0] < 0.0 or fmin[0] > 1.0 or fmax[1] < 0.0 or fmin[1] > 1.0:
                continue
            low = np.clip(np.floor(fmin * UV_GRID - 0.5).astype(int), 0, UV_GRID - 1)
            high = np.clip(np.ceil(fmax * UV_GRID).astype(int), 0, UV_GRID - 1)
            x, y = np.meshgrid(np.arange(low[0], high[0] + 1), np.arange(low[1], high[1] + 1))
            px, py = (x + 0.5) / UV_GRID - uv[0][0], (y + 0.5) / UV_GRID - uv[0][1]
            s, t = (px * b[1] - py * b[0]) / (2.0 * area), (a[0] * py - a[1] * px) / (2.0 * area)
            inside = (s > 1e-6) & (t > 1e-6) & (s + t < 1.0 - 1e-6)
            ys, xs = y[inside], x[inside]
            if len(ys):
                isl = island_of_face[face.index]
                existing = owner_island[ys, xs]
                if ((existing >= 0) & (existing != isl)).any():
                    cross_island_overlap = True
                owner_island[ys, xs] = isl
                owner_part[ys, xs] = part_idx
                cover[ys, xs] += 1
        mesh.free()

    if ratios:
        arr = np.array(ratios, dtype=float)
        median = max(float(np.median(arr)), 1e-12)
        scale_5_95 = [round(float(v), 2) for v in np.percentile(arr / median, [5, 95])]
        td = np.sqrt(arr) * tex_size
        texel_density = [round(float(v), 1) for v in np.percentile(td, [5, 50, 95])]
    else:
        scale_5_95 = [0.0, 0.0]
        texel_density = [0.0, 0.0, 0.0]

    if island_offset < 2:
        min_margin_px = None
    elif cross_island_overlap:
        min_margin_px = 0.0
    else:
        margin_uv = min_island_margin(all_segments)
        min_margin_px = round(margin_uv * tex_size, 1) if margin_uv is not None else None

    border_margin_px = (round(min(min_u, 1.0 - max_u, min_v, 1.0 - max_v) * tex_size, 1)
                        if math.isfinite(min_u) else None)

    if uv_image:
        image = bpy.data.images.new("uv", UV_GRID, UV_GRID)
        shade = np.ones((UV_GRID, UV_GRID, 4), dtype=np.float32)
        if len(inputs) == 1:
            shade[cover == 1, :3] = ATLAS_COLORS[0]
        else:
            for part_idx in range(len(inputs)):
                shade[(cover == 1) & (owner_part == part_idx), :3] = ATLAS_COLORS[part_idx % len(ATLAS_COLORS)]
        shade[cover > 1, :3] = (1.0, 0.0, 0.0)
        image.pixels.foreach_set(shade.ravel())
        image.filepath_raw, image.file_format = os.path.abspath(uv_image), "PNG"
        image.save()
        bpy.data.images.remove(image)

    stats = {
        "uv_layers": layer_names,
        "uv_islands": island_offset,
        "uv_flipped": int(flipped),
        "uv_overlap_pixels": int((cover > 1).sum()),
        "uv_out_of_bounds": int(out_of_bounds),
        "uv_used": round(float((cover > 0).mean()), 3),
        "uv_scale_5_95": scale_5_95,
        "uv_texel_density_px_m": texel_density,
        "uv_stretched_parts": stretched_uv_parts(stretch),
        "uv_min_margin_px": min_margin_px,
        "uv_border_margin_px": border_margin_px,
    }
    if allow_uv_reuse:
        stats.update(uv_reuse_faces=reuse_counts[1], uv_bake_offset_faces=reuse_counts[2],
                     uv_invalid_reuse_faces=reuse_counts["invalid"])
    return stats


def uv_verdict(label, stats, tex_size, check_efficiency=False):
    hard_fails = []
    if stats.get("uv") == "missing":
        print(label, "FIX: missing UV map")
        return ["missing UV map"]
    if stats.get("uv") == "invalid_reuse_attribute":
        msg = f"uv_reuse must be an integer Face attribute on {stats['uv_object']!r}"
        print(label, "FIX:", msg)
        return [msg]
    if stats.get("uv_invalid_reuse_faces"):
        hard_fails.append("invalid uv_reuse value or tile")
    if not stats["uv_islands"]:
        hard_fails.append("no source UV islands in this scope")
    if stats["uv_out_of_bounds"]:
        hard_fails.append("UVs outside 0-1")
    if stats["uv_overlap_pixels"]:
        hard_fails.append("overlapping UVs")
    if stats["uv_flipped"]:
        hard_fails.append("flipped UVs")
    min_floor_px = MIN_UV_MARGIN_UV * tex_size
    if (stats["uv_min_margin_px"] is not None and stats["uv_min_margin_px"] < min_floor_px
            and not (stats["uv_overlap_pixels"] and stats["uv_min_margin_px"] == 0.0)):
        hard_fails.append(f"tight island margin ({stats['uv_min_margin_px']} px < {min_floor_px:.1f} px at {tex_size}px)")
    if hard_fails:
        print(label, "FIX: " + ", ".join(hard_fails))
        return hard_fails
    notes = []
    if stats.get("uv_reuse_faces") or stats.get("uv_bake_offset_faces"):
        notes.append(f"check {stats['uv_reuse_faces']} stacked and {stats['uv_bake_offset_faces']} offset faces manually")
    target_px = TARGET_UV_MARGIN_UV * tex_size
    if stats["uv_min_margin_px"] is not None and stats["uv_min_margin_px"] < target_px:
        notes.append(f"narrow island margin ({stats['uv_min_margin_px']} px; aim {int(target_px)}-{int(target_px * 2)} px)")
    if stats["uv_border_margin_px"] is not None and stats["uv_border_margin_px"] < min_floor_px:
        notes.append(f"tight border margin ({stats['uv_border_margin_px']} px)")
    if len(stats.get("uv_layers", [])) > 1:
        notes.append(f"multiple UV layers ({stats['uv_layers']})")
    if stats["uv_stretched_parts"]:
        notes.append(f"stretched UV parts (area share over {UV_STRETCH_RATIO:g}x) {stats['uv_stretched_parts']}")
    if check_efficiency and stats["uv_used"] < LOW_PACK_EFFICIENCY:
        notes.append(f"low pack efficiency ({stats['uv_used']:.0%}; aim >= {LOW_PACK_EFFICIENCY:.0%})")
    margin_text = f", min margin {stats['uv_min_margin_px']} px" if stats["uv_min_margin_px"] is not None else ""
    island_word = "island" if stats["uv_islands"] == 1 else "islands"
    summary = (f"used {stats['uv_used']:.0%}, {stats['uv_islands']} {island_word}, "
               f"median {stats['uv_texel_density_px_m'][1]:.0f} px/m at {tex_size}px{margin_text}")
    note_text = f"; note: {', '.join(notes)}" if notes else ""
    print(label, f"ok ({summary}{note_text}), check seams and stretch in UV Grid")
    return []


def verdicts(report, face_count, budget, kind, height_scale, prefix="", strict_symmetry=False):
    tag = f"{prefix} " if prefix else ""
    hard_fails = []
    soft_notes = []
    if report["unapplied_modifiers"]:
        hard_fails.append(f"unapplied_modifiers={report['unapplied_modifiers']} (not included in this check)")
    if report["faces_over_four_sides"]:
        hard_fails.append("faces with more than four sides")
    if report["turned_over_faces"] > MAX_TURNED_SHARE * max(face_count, 1):
        hard_fails.append("faces show their back")
    for key in (
        "edges_over_two_faces", "non_manifold_vertices", "wire_edges", "duplicate_faces",
        "inconsistent_normals", "self_intersections", "duplicate_vertices", "loose_vertices",
    ):
        if report[key]:
            hard_fails.append(f"{key}={report[key]}")
    if kind not in EXEMPT_EVEN_GRID and report["edge_spread"] < MIN_EDGE_SPREAD:
        soft_notes.append("even grid, density is not spent on joints and folds")
    if report["sharp_edges_without_uv_seam"]:
        soft_notes.append(f"sharp_edges_without_uv_seam={report['sharp_edges_without_uv_seam']} (split UV seam before baking)")
    if report["has_custom_normals"]:
        soft_notes.append("has_custom_normals (verify intended shading)")

    if hard_fails:
        print(f"{tag}TOPOLOGY", "FIX: " + ", ".join(hard_fails + soft_notes))
    elif soft_notes:
        print(f"{tag}TOPOLOGY", f"ok (notes: {', '.join(soft_notes)}), now look at the wireframe")
    else:
        print(f"{tag}TOPOLOGY", "ok, now look at the wireframe")

    density = report["triangles_per_cm2"]
    bounds = DENSITY_RANGE[kind]
    if bounds is None:
        print(f"{tag}DENSITY", density, f"triangles per cm2 ({kind}: not judged): ok")
    else:
        # Surface area scales with height^2, so adjust reference cm2 density cleanly for avatar scale.
        median = round(bounds[0] / (height_scale * height_scale), 2)
        upper = round(bounds[1] / (height_scale * height_scale), 2)
        word = "TOO FINE" if density > upper else "finer than most, reduce flat areas" if density > median else "ok"
        scale_note = f", height_scale={height_scale:.2f}" if abs(height_scale - 1.0) > 0.05 else ""
        print(f"{tag}DENSITY", density, f"triangles per cm2 ({kind}: median {median}, upper {upper}{scale_note}):", word)

    if report.get("weights") == "no_armature":
        entry = f"{UNMEASURED} weights (no Armature)"
        print(f"{tag}WEIGHTS {entry}")
        hard_fails.append(entry)
    elif "weight_unassigned" in report:
        w_hard, w_soft = [], []
        if report["weight_unassigned"]:
            w_hard.append(f"unassigned={report['weight_unassigned']}")
        if report["weight_over_4"]:
            w_hard.append(f"over_4_influences={report['weight_over_4']}")
        if report["weight_unnormalized"]:
            w_hard.append(f"unnormalized={report['weight_unnormalized']}")
        if report.get("preserve_volume_modifiers"):
            # Unity/VRChat SkinnedMeshRenderer uses LBS only; Dual Quaternion masks real joint collapse.
            w_hard.append(f"preserve_volume_enabled={report['preserve_volume_modifiers']}")
        if report.get("weight_dust_entries"):
            w_soft.append(f"dust_entries={report['weight_dust_entries']}")
        if report["non_deform_groups"]:
            w_soft.append(f"non_deform_groups={report['non_deform_groups']}")
        if report["opposite_side_bleed"]:
            entry = f"opposite_side_bleed={report['opposite_side_bleed']}"
            (w_hard if strict_symmetry else w_soft).append(entry)
        if report["weight_asymmetric_pairs"]:
            entry = f"asymmetric_pairs={report['weight_asymmetric_pairs']} (max={report['weight_max_asymmetry']})"
            (w_hard if strict_symmetry else w_soft).append(entry)
        if w_hard:
            print(f"{tag}WEIGHTS FIX:", ", ".join(w_hard + w_soft))
            hard_fails.extend(w_hard)
        elif w_soft:
            print(f"{tag}WEIGHTS ok (notes: {', '.join(w_soft)})")
        else:
            print(f"{tag}WEIGHTS ok (bones={report.get('used_deform_bone_count', 0)})")

    if budget is not None:
        triangles = report["triangles"]
        share = triangles / budget
        word = "OVER BUDGET" if share > 1 else "HEAVY for one garment" if share > HEAVY_BUDGET_SHARE else "ok"
        print(f"{tag}POLYGONS", triangles, "triangles,", f"{share:.0%} of {budget}:", word)
        if share > 1:
            hard_fails.append(f"OVER BUDGET ({triangles} > {budget})")
    elif not prefix:
        print("POLYGONS", report["triangles"], "triangles; no --budget given, so not judged")
    return hard_fails


def inspect_single_mesh(name, body=None, check_weights=False):
    item = bpy.data.objects[name]
    mesh = bmesh.new()
    mesh.from_mesh(item.data)
    mesh.transform(item.matrix_world)
    if item.matrix_world.determinant() < 0:
        bmesh.ops.reverse_faces(mesh, faces=mesh.faces[:])
    # Ray directions and fold angles must use normals in the transformed space.
    mesh.normal_update()
    inside, between, tree, self_samples = intersections(mesh)
    report = {
        "triangles": sum(len(f.verts) - 2 for f in mesh.faces),
        "materials": len(item.material_slots),
        "unapplied_modifiers": [f"{m.name} ({m.type})" for m in item.modifiers if m.type != "ARMATURE"],
        "duplicate_vertices": len(bmesh.ops.find_doubles(mesh, verts=mesh.verts[:], dist=DUPLICATE_DISTANCE)["targetmap"]),
        "loose_vertices": sum(not v.link_faces for v in mesh.verts),
        "wire_edges": sum(len(e.link_faces) == 0 for e in mesh.edges),
        "edges_over_two_faces": sum(len(e.link_faces) > 2 for e in mesh.edges),
        "non_manifold_vertices": sum(not v.is_manifold for v in mesh.verts if v.link_faces),
        "duplicate_faces": duplicate_faces(mesh),
        "inconsistent_normals": sum(len(e.link_faces) == 2 and not e.is_contiguous for e in mesh.edges),
        "self_intersections": inside,
        "self_intersection_samples": self_samples,
        "crossings_between_parts": between,
        "sliver_faces": sum(f.calc_area() < SLIVER_AREA for f in mesh.faces),
        "sharp_folds": sum(e.is_manifold and e.calc_face_angle(0) > 2.6 for e in mesh.edges),
        "has_custom_normals": bool(getattr(item.data, "has_custom_normals", False)),
        "flat_shaded_faces": sum(not f.smooth for f in mesh.faces),
        "sharp_edges_without_uv_seam": sharp_edges_without_uv_seam(mesh),
    }
    report.update(topology(mesh, body, tree))
    face_count = len(mesh.faces)
    mesh.free()
    if check_weights:
        report.update(analyze_weights(item))
    mat_names = tuple(sorted({s.material.name for s in item.material_slots if s.material}))
    return item, report, face_count, tree, mat_names


def main():
    configure_utf8_stdout()
    ensure_object_mode()
    parser = argparse.ArgumentParser()
    parser.add_argument("--garment", help="Single garment/asset mesh object")
    parser.add_argument("--garments", help="Comma-separated garment/asset mesh objects")
    parser.add_argument("--uv-image", help="Save UV layout preview PNG")
    parser.add_argument("--budget", type=int, help="Total triangle budget")
    parser.add_argument("--body", help="Optional body mesh for turned-over ray blocking and height scale")
    parser.add_argument("--height", type=float, default=None,
                        help="Optional reference model height in metres (default: body height or 1.30)")
    parser.add_argument("--kind", choices=DENSITY_RANGE, default="top")
    parser.add_argument("--kinds", default="", help="Comma-separated per-garment kinds")
    parser.add_argument("--tex-size", type=int, default=2048)
    parser.add_argument("--atlas-with", nargs="+", default=[],
                        help="Peer objects sharing the same UV atlas as --garment")
    parser.add_argument("--shared-uv", action="store_true",
                        help="Check all --garments together as one shared UV atlas")
    parser.add_argument("--uv-slot", nargs=2, action="append", default=[], metavar=("OBJECT", "INDEX"))
    parser.add_argument("--allow-uv-reuse", action="store_true")
    parser.add_argument("--check-weights", action="store_true",
                        help="Audit deform weight limits, Preserve Volume, normalization, symmetry, and bleed")
    parser.add_argument("--strict-symmetry", action="store_true",
                        help="Promote opposite-side bleed and L/R asymmetry to Hard Fail (for symmetric garments)")
    parser.add_argument("--json-out", help="Optional structured JSON output path")
    parser.add_argument("--strict", action="store_true", help="Exit with code 2 on any Hard Fail or UNMEASURED check")
    options = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])

    names = parse_list_arg(options.garments or options.garment)
    if not names:
        parser.error("provide --garment or --garments")
    kinds = parse_list_arg(options.kinds) or [options.kind] * len(names)
    if len(kinds) == 1 and len(names) > 1:
        kinds = kinds * len(names)
    if len(kinds) != len(names):
        parser.error("--kinds count must match --garments")
    for k in kinds:
        if k not in DENSITY_RANGE:
            parser.error(f"unknown kind {k!r}; choose from {list(DENSITY_RANGE)}")
    try:
        slots = [(name, int(index)) for name, index in options.uv_slot]
    except ValueError:
        parser.error("--uv-slot INDEX must be a zero-based integer")

    skin = bpy.data.objects[options.body] if options.body else None
    ref_height = options.height or (world_height([skin]) if skin else REFERENCE_HEIGHT_M)
    height_scale = max(ref_height / REFERENCE_HEIGHT_M, 0.25)

    multi = len(names) > 1
    hard_failures = []
    json_payload = {"parts": {}, "atlases": [], "height_m": round(ref_height, 3), "hard_failures": []}
    results = []
    for name, kind in zip(names, kinds):
        item, report, face_count, tree, mat_names = inspect_single_mesh(name, skin, options.check_weights)
        results.append((item, kind, report, face_count, tree, mat_names))

    mat_counts = {}
    for entry in results:
        for m in entry[5]:
            mat_counts[m] = mat_counts.get(m, 0) + 1

    # Single-garment mode preserves legacy output format plus --atlas-with support.
    if not multi:
        item, kind, report, face_count, _, _ = results[0]
        peers = [bpy.data.objects[peer] for peer in dict.fromkeys(parse_list_arg(options.atlas_with)) if peer != item.name]
        selections = select_uv_slots([item, *peers], slots) if peers or slots else {}
        hard_failures.extend(verdicts(report, face_count, options.budget, kind, height_scale,
                                      strict_symmetry=options.strict_symmetry))

        groups = [selections[item.name]] if selections else material_uv_slots(item)
        if len(groups) == 1:
            uv_report = inspect_uv([(item, groups[0])], options.tex_size,
                                   None if peers else options.uv_image, options.allow_uv_reuse)
            report.update(uv_report)
            hard_failures.extend(uv_verdict("UV", uv_report, options.tex_size, check_efficiency=not peers))
        else:
            uv_atlases = []
            for idx, sl in enumerate(groups, 1):
                image = None
                if options.uv_image:
                    p = Path(options.uv_image)
                    image = str(p.with_name(f"{p.stem}_{idx}{p.suffix}"))
                print("UV_SCOPE", "slots", sorted(sl), f"image {image}" if image else "")
                uv_report = inspect_uv([(item, sl)], options.tex_size, image, options.allow_uv_reuse)
                hard_failures.extend(uv_verdict("UV", uv_report, options.tex_size, check_efficiency=True))
                uv_atlases.append({"slots": sorted(sl), **uv_report})
            report["uv_atlases"] = uv_atlases

        for key, value in report.items():
            print("CHECK", key, value)
        json_payload["parts"][item.name] = report

        if peers:
            atlas_inputs = [(obj, selections[obj.name]) for obj in [item, *peers]]
            print("ATLAS_SCOPE", {obj.name: sorted(sl) for obj, sl in atlas_inputs})
            atlas_report = inspect_uv(atlas_inputs, options.tex_size, options.uv_image, options.allow_uv_reuse)
            hard_failures.extend(uv_verdict("ATLAS", atlas_report, options.tex_size, check_efficiency=True))
            for key, value in atlas_report.items():
                print("ATLAS_CHECK", key, value)
            json_payload["atlases"].append({"scope": {o.name: sorted(sl) for o, sl in atlas_inputs}, **atlas_report})
    else:
        for item, kind, report, face_count, _, mat_names in results:
            is_shared = options.shared_uv or any(mat_counts.get(m, 0) > 1 for m in mat_names)
            hard_failures.extend(
                f"{item.name}: {f}" for f in verdicts(report, face_count, None, kind, height_scale,
                                                      prefix=item.name, strict_symmetry=options.strict_symmetry)
            )
            groups = material_uv_slots(item)
            if len(groups) == 1:
                uv_report = inspect_uv([(item, groups[0])], options.tex_size, None, options.allow_uv_reuse)
                report.update(uv_report)
                hard_failures.extend(
                    f"{item.name}: {f}" for f in uv_verdict(f"{item.name} UV", uv_report, options.tex_size,
                                                            check_efficiency=not is_shared)
                )
            else:
                uv_atlases = []
                for idx, sl in enumerate(groups, 1):
                    uv_report = inspect_uv([(item, sl)], options.tex_size, None, options.allow_uv_reuse)
                    hard_failures.extend(
                        f"{item.name}[slot {sorted(sl)}]: {f}"
                        for f in uv_verdict(f"{item.name} UV[{sorted(sl)}]", uv_report, options.tex_size,
                                            check_efficiency=not is_shared)
                    )
                    uv_atlases.append({"slots": sorted(sl), **uv_report})
                report["uv_atlases"] = uv_atlases
            for key, value in report.items():
                print("CHECK", item.name, key, value)
            json_payload["parts"][item.name] = report

        total_tris = sum(r[2]["triangles"] for r in results)
        all_mats = sorted({m for r in results for m in r[5]})
        if options.budget:
            share = total_tris / options.budget
            word = "OVER BUDGET" if share > 1 else "HEAVY for one outfit" if share > HEAVY_BUDGET_SHARE else "ok"
            print("POLYGONS", total_tris, "triangles across", len(results), "parts,",
                  f"{share:.0%} of {options.budget}:", word)
            if share > 1:
                hard_failures.append(f"OVER BUDGET ({total_tris} > {options.budget})")
        else:
            print("POLYGONS", total_tris, "triangles across", len(results), "parts; no --budget given, so not judged")
        print("MATERIALS", len(all_mats), all_mats)
        json_payload["total_triangles"] = total_tris
        json_payload["unique_materials"] = all_mats

        # Shared atlas verification across multi-part objects.
        atlas_groups = {}
        if options.shared_uv:
            atlas_groups["ALL"] = [r[0] for r in results]
        else:
            for item, _, _, _, _, mat_names in results:
                for m in mat_names:
                    atlas_groups.setdefault(m, []).append(item)
        for group_name, objs in atlas_groups.items():
            if len(objs) < 2:
                continue
            sel = select_uv_slots(objs, slots) if slots else {o.name: set().union(*material_uv_slots(o)) for o in objs}
            atlas_inputs = [(o, sel[o.name]) for o in objs]
            img_path = options.uv_image if (options.uv_image and len(atlas_groups) == 1) else None
            if options.uv_image and len(atlas_groups) > 1:
                p = Path(options.uv_image)
                img_path = str(p.with_name(f"{p.stem}_{group_name}{p.suffix}"))
            print("ATLAS_SCOPE", group_name, {o.name: sorted(sl) for o, sl in atlas_inputs})
            atlas_report = inspect_uv(atlas_inputs, options.tex_size, img_path, options.allow_uv_reuse)
            hard_failures.extend(
                f"ATLAS({group_name}): {f}" for f in uv_verdict(f"ATLAS {group_name}", atlas_report,
                                                                options.tex_size, check_efficiency=True)
            )
            for key, value in atlas_report.items():
                print("ATLAS_CHECK", group_name, key, value)
            json_payload["atlases"].append({"group": group_name, **atlas_report})

        crossings = []
        for i in range(len(results)):
            for j in range(i + 1, len(results)):
                hits = len(results[i][4].overlap(results[j][4]))
                if hits:
                    crossings.append((results[i][0].name, results[j][0].name, hits))
        print("CROSSINGS_BETWEEN_GARMENTS", crossings if crossings else "none")
        json_payload["crossings_between_garments"] = crossings

    status = (PASS if not hard_failures
              else UNMEASURED if all(UNMEASURED in entry for entry in hard_failures) else FAIL)
    print("RESULT check_mesh", status)
    json_payload["status"] = status
    json_payload["hard_failures"] = hard_failures
    if options.json_out:
        write_json(options.json_out, json_payload)
    if options.strict and hard_failures:
        sys.exit(2)


if __name__ == "__main__":
    main()
