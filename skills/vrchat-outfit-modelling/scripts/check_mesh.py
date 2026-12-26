"""Report garment mesh, topology, polygon count and UV defects. Nothing is saved.

blender -b FILE.blend --factory-startup --python-exit-code 1 --python check_mesh.py -- --garment Shirt [--body Body_base]
    [--kind top] [--budget 20600] [--uv-image uv.png] [--tex-size 2048] [--atlas-with Inner Collar]

--body lets the avatar block the view into sleeves and hems; without it, cloth under a trim is miscounted
as turned over. --kind (top, outer, skirt, pants, socks, shoes,
fitted) picks the density range to compare with. --budget is the triangles this avatar leaves for clothing (see avatars/<avatar>.md).
--tex-size sets the texture resolution (px) used to report texel density (px/m) and UV island margins (px).
--atlas-with adds sibling garment objects that share the same texture atlas, reporting cross-part overlap,
bounds, margins, pack efficiency and texel density consistency as an ATLAS verdict and combined --uv-image.
"TOPOLOGY", "POLYGONS" and "UV" lines give screening verdicts, not proof: edge flow around armholes, joints
and folds must still be judged in render_views.py --wire, and seam placement and stretch in Blender's UV Grid.
Quads, poles and long faces are reported but not judged. Good hand-made garments end folds in triangles
and leave long faces between them, while an even all-quad grid can be the worse mesh.
"""
import argparse
import math
import sys

import bmesh
import bpy
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree

DUPLICATE_DISTANCE = 1e-5
SLIVER_AREA = 1e-9
UV_GRID = 1024
UV_WELD_EPS = 1e-5
UV_BOUNDS_EPS = 1e-5
# Below 0.002 UV (~4 px at 2048), mipmaps reliably pull neighboring islands across borders.
# Target margin is 0.004-0.008 UV (8-16 px at 2048); see references/uv-workflow.md.
MIN_UV_MARGIN_UV = 0.002
TARGET_UV_MARGIN_UV = 0.004
LOW_PACK_EFFICIENCY = 0.70
# Triangles per cm2 of the largest cloth part: (median, upper quartile) of garments sold for VRChat.
# See references/topology.md for the sample. Many dense ones are merely subdivided, so aim below the median.
DENSITY_RANGE = {"top": (2.2, 3.3), "outer": (2.8, 4.8), "skirt": (1.6, 2.9), "pants": (2.7, 7.3),
                 "socks": (1.9, 2.7), "shoes": (3.2, 5.4), "fitted": (14.5, 20.6)}
MIN_EDGE_SPREAD = 2.5
STRETCHED_RATIO = 4
MAX_TURNED_SHARE = 0.01
BAND_TAPER = 1.6
HIGH_POLE = 6
# One garment should leave room for the others.
HEAVY_BUDGET_SHARE = 0.6
VIEW_RAYS = 48
VIEW_OFFSET = 1e-4
OPEN_SHARE = 0.4
BLOCKED_SHARE = 0.1
ATLAS_COLORS = [
    (0.30, 0.50, 0.80), (0.32, 0.68, 0.48), (0.85, 0.65, 0.28), (0.78, 0.38, 0.58),
    (0.55, 0.42, 0.80), (0.28, 0.72, 0.75), (0.85, 0.48, 0.30), (0.58, 0.70, 0.32),
]


def part_numbers(mesh):
    """Connected part of each vertex."""
    mesh.verts.ensure_lookup_table()
    numbers, count = {}, 0
    for start in mesh.verts:
        if start.index in numbers:
            continue
        stack, numbers[start.index] = [start], count
        while stack:
            for edge in stack.pop().link_edges:
                for vertex in edge.verts:
                    if vertex.index not in numbers:
                        numbers[vertex.index] = count
                        stack.append(vertex)
        count += 1
    return numbers


def intersections(mesh):
    """Crossing face pairs that share no vertex: (within one part, between parts).

    A lining poking through its own cloth is a defect; a button or bow sunk into it is normal.
    """
    tree = BVHTree.FromBMesh(mesh)
    mesh.faces.ensure_lookup_table()
    vertices = [{v.index for v in f.verts} for f in mesh.faces]
    numbers = part_numbers(mesh)
    owner = [numbers[f.verts[0].index] for f in mesh.faces]
    pairs = [(a, b) for a, b in tree.overlap(tree) if a < b and not vertices[a] & vertices[b]]
    inside = sum(owner[a] == owner[b] for a, b in pairs)
    return inside, len(pairs) - inside


def turned_over_faces(mesh, body=None):
    """Faces whose back is what people see, such as a cuff rolled outward. They shade and outline wrongly.

    Neighbours can agree on their direction and still all be turned over, so edge tests miss this.
    """
    tree = BVHTree.FromBMesh(mesh)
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


def is_stretched(face):
    lengths = [max(e.calc_length(), 1e-9) for e in face.edges]
    if max(lengths) <= STRETCHED_RATIO * min(lengths):
        return False
    # A narrow band around a collar or hem is made of clean rectangles and is meant to be thin.
    return len(lengths) != 4 or any(max(a, b) > BAND_TAPER * min(a, b)
                                    for a, b in (lengths[::2], lengths[1::2]))


def main_density(mesh):
    """Triangles per cm2 of the largest connected part, so buttons and bows do not hide coarse or fine cloth."""
    numbers, area, triangles = part_numbers(mesh), {}, {}
    for face in mesh.faces:
        part = numbers[face.verts[0].index]
        area[part] = area.get(part, 0) + face.calc_area()
        triangles[part] = triangles.get(part, 0) + len(face.verts) - 2
    largest = max(area, key=area.get)
    return round(triangles[largest] / (area[largest] * 1e4), 2)


def topology(mesh, body):
    inner = [v for v in mesh.verts if v.link_faces and not v.is_boundary]
    edges = np.percentile([e.calc_length() * 1000 for e in mesh.edges], [10, 50, 90])
    stretched = sum(is_stretched(face) for face in mesh.faces)
    return {
        "quad_share": round(sum(len(f.verts) == 4 for f in mesh.faces) / len(mesh.faces), 3),
        "faces_over_four_sides": sum(len(f.verts) > 4 for f in mesh.faces),
        "poles_6_plus": sum(len(v.link_edges) >= HIGH_POLE for v in inner),
        "stretched_faces": stretched,
        "turned_over_faces": len(turned_over_faces(mesh, body)),
        "edge_mm_10_50_90": [round(float(v), 1) for v in edges],
        "edge_spread": round(float(edges[2] / max(edges[0], 1e-9)), 1),
        "triangles_per_cm2": main_density(mesh),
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
    """Group faces into UV islands (matching Blender's UV Select Linked) and collect island boundary segments."""
    mesh.faces.ensure_lookup_table()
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

    # Internal triangulation diagonals share identical UVs across both incident faces, so only true UV seams emit segments.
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
    """Exact minimum 2D UV distance between boundary segments of distinct UV islands."""
    if not segments:
        return None
    # Progressive grid passes find typical margins (< 0.02 UV) in linear time without O(N^2) scans.
    for cell in (0.02, 0.08, 0.25, 1.0):
        grid = {}
        skipped = False
        for idx, (_, _, _, x0, x1, y0, y1) in enumerate(segments):
            cx0, cx1 = math.floor(x0 / cell), math.floor(x1 / cell)
            cy0, cy1 = math.floor(y0 / cell), math.floor(y1 / cell)
            # Wildly out-of-bounds UVs would explode a fine grid; defer them to a coarser pass.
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
        # All pairs closer than one cell width sit in identical or adjacent cells, so best <= cell is globally exact.
        if best <= cell:
            return best
    return best if math.isfinite(best) else None


def inspect_uv(items, tex_size, uv_image=None):
    """Inspect UV bounds, overlaps, flips, texel density, margins and pack efficiency across one or more meshes."""
    layer_names = []
    for item in items:
        for uv_layer in item.data.uv_layers:
            if uv_layer.name not in layer_names:
                layer_names.append(uv_layer.name)
        if item.data.uv_layers.active is None:
            return {"uv": "missing", "uv_layers": layer_names}

    cover = np.zeros((UV_GRID, UV_GRID), dtype=np.uint16)
    owner_part = np.full((UV_GRID, UV_GRID), -1, dtype=np.int16)
    owner_island = np.full((UV_GRID, UV_GRID), -1, dtype=np.int32)
    ratios = []
    flipped = 0
    out_of_bounds = 0
    cross_island_overlap = False
    all_segments = []
    island_offset = 0
    min_u, max_u, min_v, max_v = float("inf"), float("-inf"), float("inf"), float("-inf")

    for part_idx, item in enumerate(items):
        mesh = bmesh.new()
        mesh.from_mesh(item.data)
        mesh.transform(item.matrix_world)
        bmesh.ops.triangulate(mesh, faces=mesh.faces[:])
        layer = mesh.loops.layers.uv.active
        if layer is None:
            mesh.free()
            return {"uv": "missing", "uv_layers": layer_names}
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
        if len(items) == 1:
            shade[cover == 1, :3] = ATLAS_COLORS[0]
        else:
            for part_idx in range(len(items)):
                shade[(cover == 1) & (owner_part == part_idx), :3] = ATLAS_COLORS[part_idx % len(ATLAS_COLORS)]
        shade[cover > 1, :3] = (1.0, 0.0, 0.0)
        image.pixels.foreach_set(shade.ravel())
        image.filepath_raw, image.file_format = uv_image, "PNG"
        image.save()

    return {
        "uv_layers": layer_names,
        "uv_islands": island_offset,
        "uv_flipped": int(flipped),
        "uv_overlap_pixels": int((cover > 1).sum()),
        "uv_out_of_bounds": int(out_of_bounds),
        "uv_used": round(float((cover > 0).mean()), 3),
        "uv_scale_5_95": scale_5_95,
        "uv_texel_density_px_m": texel_density,
        "uv_min_margin_px": min_margin_px,
        "uv_border_margin_px": border_margin_px,
    }


def uv_verdict(label, stats, tex_size, check_efficiency=False):
    if stats.get("uv") == "missing":
        print(label, "FIX: missing UV map")
        return
    reasons = []
    if stats["uv_out_of_bounds"]:
        reasons.append("UVs outside 0-1")
    if stats["uv_overlap_pixels"]:
        reasons.append("overlapping UVs")
    if stats["uv_flipped"]:
        reasons.append("flipped UVs")
    min_floor_px = MIN_UV_MARGIN_UV * tex_size
    if (stats["uv_min_margin_px"] is not None and stats["uv_min_margin_px"] < min_floor_px
            and not (stats["uv_overlap_pixels"] and stats["uv_min_margin_px"] == 0.0)):
        reasons.append(f"tight island margin ({stats['uv_min_margin_px']} px < {min_floor_px:.1f} px at {tex_size}px)")
    if reasons:
        print(label, "FIX: " + ", ".join(reasons))
        return
    notes = []
    target_px = TARGET_UV_MARGIN_UV * tex_size
    if stats["uv_min_margin_px"] is not None and stats["uv_min_margin_px"] < target_px:
        notes.append(f"narrow island margin ({stats['uv_min_margin_px']} px; aim {int(target_px)}-{int(target_px * 2)} px)")
    if stats["uv_border_margin_px"] is not None and stats["uv_border_margin_px"] < min_floor_px:
        notes.append(f"tight border margin ({stats['uv_border_margin_px']} px)")
    if len(stats.get("uv_layers", [])) > 1:
        notes.append(f"multiple UV layers ({stats['uv_layers']})")
    if check_efficiency and stats["uv_used"] < LOW_PACK_EFFICIENCY:
        notes.append(f"low pack efficiency ({stats['uv_used']:.0%}; aim >= {LOW_PACK_EFFICIENCY:.0%})")
    margin_text = f", min margin {stats['uv_min_margin_px']} px" if stats["uv_min_margin_px"] is not None else ""
    island_word = "island" if stats["uv_islands"] == 1 else "islands"
    summary = (f"used {stats['uv_used']:.0%}, {stats['uv_islands']} {island_word}, "
               f"median {stats['uv_texel_density_px_m'][1]:.0f} px/m at {tex_size}px{margin_text}")
    note_text = f"; note: {', '.join(notes)}" if notes else ""
    print(label, f"ok ({summary}{note_text}), check seams and stretch in UV Grid")


def verdicts(report, face_count, budget, kind):
    reasons = []
    if report["faces_over_four_sides"]:
        reasons.append("faces with more than four sides")
    if report["edge_spread"] < MIN_EDGE_SPREAD:
        reasons.append("even grid, density is not spent on joints and folds")
    if report["turned_over_faces"] > MAX_TURNED_SHARE * face_count:
        reasons.append("faces show their back")
    for key in ("edges_over_two_faces", "inconsistent_normals", "self_intersections", "duplicate_vertices", "loose_vertices"):
        if report[key]:
            reasons.append(key)
    print("TOPOLOGY", "ok, now look at the wireframe" if not reasons else "FIX: " + ", ".join(reasons))
    triangles, density = report["triangles"], report["triangles_per_cm2"]
    median, upper = DENSITY_RANGE[kind]
    word = "TOO FINE" if density > upper else "finer than most, reduce flat areas" if density > median else "ok"
    print("DENSITY", density, f"triangles per cm2 ({kind}: median {median}, upper quartile {upper}):", word)
    if not budget:
        print("POLYGONS", triangles, "triangles; no --budget given, so not judged")
        return
    share = triangles / budget
    word = "OVER BUDGET" if share > 1 else "HEAVY for one garment" if share > HEAVY_BUDGET_SHARE else "ok"
    print("POLYGONS", triangles, "triangles,", f"{share:.0%} of {budget}:", word)


def check(name, uv_image, budget, body=None, kind="top", tex_size=2048, atlas_with=()):
    item = bpy.data.objects[name]
    mesh = bmesh.new()
    mesh.from_mesh(item.data)
    mesh.transform(item.matrix_world)
    inside, between = intersections(mesh)
    report = {
        "triangles": sum(len(f.verts) - 2 for f in mesh.faces),
        "materials": len(item.material_slots),
        "duplicate_vertices": len(bmesh.ops.find_doubles(mesh, verts=mesh.verts[:], dist=DUPLICATE_DISTANCE)["targetmap"]),
        "loose_vertices": sum(not v.link_faces for v in mesh.verts),
        "edges_over_two_faces": sum(len(e.link_faces) > 2 for e in mesh.edges),
        "inconsistent_normals": sum(len(e.link_faces) == 2 and not e.is_contiguous for e in mesh.edges),
        "self_intersections": inside,
        "crossings_between_parts": between,
        "sliver_faces": sum(f.calc_area() < SLIVER_AREA for f in mesh.faces),
        "sharp_folds": sum(e.is_manifold and e.calc_face_angle(0) > 2.6 for e in mesh.edges),
    }
    report.update(topology(mesh, body))
    face_count = len(mesh.faces)
    mesh.free()
    verdicts(report, face_count, budget, kind)

    peers = [bpy.data.objects[peer] for peer in dict.fromkeys(atlas_with) if peer != name]
    # When checking a shared atlas, --uv-image draws all parts together so cross-part overlap is visible.
    uv_report = inspect_uv([item], tex_size, uv_image=None if peers else uv_image)
    report.update(uv_report)
    uv_verdict("UV", uv_report, tex_size, check_efficiency=not peers)

    atlas_report = None
    if peers:
        atlas_items = [item, *peers]
        atlas_report = inspect_uv(atlas_items, tex_size, uv_image=uv_image)
        uv_verdict("ATLAS", atlas_report, tex_size, check_efficiency=True)
    return report, atlas_report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--garment", required=True)
    parser.add_argument("--uv-image")
    parser.add_argument("--budget", type=int)
    parser.add_argument("--body")
    parser.add_argument("--kind", choices=DENSITY_RANGE, default="top")
    parser.add_argument("--tex-size", type=int, default=2048)
    parser.add_argument("--atlas-with", nargs="+", default=[])
    options = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
    skin = bpy.data.objects[options.body] if options.body else None
    report, atlas_report = check(options.garment, options.uv_image, options.budget, skin, options.kind,
                                 options.tex_size, options.atlas_with)
    for key, value in report.items():
        print("CHECK", key, value)
    if atlas_report is not None:
        for key, value in atlas_report.items():
            print("ATLAS_CHECK", key, value)
