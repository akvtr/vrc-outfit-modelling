"""Report garment mesh, topology, polygon count, UV defects and multi-part interference. Nothing is saved.

Single garment:
  blender -b FILE.blend --factory-startup --python-exit-code 1 --python check_parts.py -- \
      --garment Shirt [--body Body_base] [--kind top] [--budget 20600] [--uv-image uv.png]

Multiple separated parts:
  blender -b FILE.blend --factory-startup --python-exit-code 1 --python check_parts.py -- \
      --garments Costume_Top,Costume_Jacket,Costume_Ribbon --body Body_base \
      --kinds top,outer,trim --budget 20600 [--shared-uv] [--uv-image uv.png]

--body lets the avatar block the view into sleeves and hems; without it, cloth under a trim is
miscounted as turned over. --kind / --kinds (top, outer, skirt, pants, socks, shoes, fitted, trim,
accessory) picks the density range. Small bands/ribbons/collars (trim) and rigid fasteners
(accessory) are exempt from the even-grid check so narrow strips are not falsely flagged.
--budget is the total triangles this avatar leaves for all outfit parts combined.
"TOPOLOGY", "DENSITY", "UV", and "POLYGONS" lines give verdicts; edge flow around armholes, joints
and folds must still be judged in the wireframe from render_views.py --wire.
"""
import argparse
import math
import os
import sys

import bmesh
import bpy
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree

DUPLICATE_DISTANCE = 1e-5
SLIVER_AREA = 1e-9
UV_GRID = 1024
UV_MARGIN_GRID = 512
# 2px half-dilation on a 512 grid flags islands closer than ~4px at 1024 (~8px at 2048).
UV_MARGIN_HALF_STEPS = 2
UV_MIN_USED = 0.35
UV_MAX_SCALE_RATIO = 4.0
# Triangles per cm2 of the largest cloth part: (median, upper quartile) of garments sold for VRChat.
# See references/topology.md for the sample. "trim" uses measured frill/collar benchmarks; "accessory"
# skips cloth density limits.
DENSITY_RANGE = {
    "top": (2.2, 3.3), "outer": (2.8, 4.8), "skirt": (1.6, 2.9), "pants": (2.7, 7.3),
    "socks": (1.9, 2.7), "shoes": (3.2, 5.4), "fitted": (14.5, 20.6),
    "trim": (4.5, 8.0), "accessory": None,
}
EXEMPT_EVEN_GRID = {"trim", "accessory"}
MIN_EDGE_SPREAD = 2.5
STRETCHED_RATIO = 4
MAX_TURNED_SHARE = 0.01
BAND_TAPER = 1.6
HIGH_POLE = 6
HEAVY_BUDGET_SHARE = 0.6
VIEW_RAYS = 48
VIEW_OFFSET = 1e-4
OPEN_SHARE = 0.4
BLOCKED_SHARE = 0.1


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
    return inside, len(pairs) - inside, tree


def turned_over_faces(mesh, body=None, tree=None):
    """Faces whose back is what people see, such as a cuff rolled outward. They shade and outline wrongly."""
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
    return round(triangles[largest] / max(area[largest] * 1e4, 1e-9), 2)


def topology(mesh, body, tree):
    inner = [v for v in mesh.verts if v.link_faces and not v.is_boundary]
    edges = np.percentile([e.calc_length() * 1000 for e in mesh.edges], [10, 50, 90]) if mesh.edges else [0, 0, 0]
    stretched = sum(is_stretched(face) for face in mesh.faces)
    return {
        "quad_share": round(sum(len(f.verts) == 4 for f in mesh.faces) / max(len(mesh.faces), 1), 3),
        "faces_over_four_sides": sum(len(f.verts) > 4 for f in mesh.faces),
        "poles_6_plus": sum(len(v.link_edges) >= HIGH_POLE for v in inner),
        "stretched_faces": stretched,
        "turned_over_faces": len(turned_over_faces(mesh, body, tree)),
        "edge_mm_10_50_90": [round(float(v), 1) for v in edges],
        "edge_spread": round(float(edges[2] / max(edges[0], 1e-9)), 1),
        "triangles_per_cm2": main_density(mesh),
    }


def uv_island_ids(mesh, layer):
    """Assign each triangulated face an integer UV island id (1..N) by shared UV coordinates."""
    parent = list(range(len(mesh.faces)))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    seen = {}
    for i, face in enumerate(mesh.faces):
        for loop in face.loops:
            key = (round(float(loop[layer].uv[0]), 5), round(float(loop[layer].uv[1]), 5))
            if key in seen:
                union(i, seen[key])
            else:
                seen[key] = i

    roots, remap = {}, []
    for i in range(len(mesh.faces)):
        r = find(i)
        if r not in roots:
            roots[r] = len(roots) + 1
        remap.append(roots[r])
    return remap


def tight_margin_pixels(island_grid):
    """Count pixels where distinct UV islands come within 2 * UV_MARGIN_HALF_STEPS on UV_MARGIN_GRID."""
    owners = island_grid.copy()
    collisions = np.zeros(owners.shape, dtype=bool)
    for _ in range(UV_MARGIN_HALF_STEPS):
        next_owners = owners.copy()
        for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (-1, 1), (1, -1), (1, 1)):
            shifted = np.roll(np.roll(owners, dy, axis=0), dx, axis=1)
            if dy > 0:
                shifted[:dy, :] = 0
            elif dy < 0:
                shifted[dy:, :] = 0
            if dx > 0:
                shifted[:, :dx] = 0
            elif dx < 0:
                shifted[:, dx:] = 0
            clash = (shifted > 0) & (next_owners > 0) & (shifted != next_owners)
            collisions |= clash
            claim = (next_owners == 0) & (shifted > 0)
            next_owners[claim] = shifted[claim]
        owners = next_owners
    return int(collisions.sum())


def analyze_uv(mesh):
    bmesh.ops.triangulate(mesh, faces=mesh.faces[:])
    layer = mesh.loops.layers.uv.active
    if layer is None:
        return {"uv": "missing"}, None, None
    islands = uv_island_ids(mesh, layer)
    cover = np.zeros((UV_GRID, UV_GRID), dtype=np.uint16)
    island_grid = np.zeros((UV_MARGIN_GRID, UV_MARGIN_GRID), dtype=np.int32)
    ratios, flipped, out_of_bounds = [], 0, 0
    for idx, face in enumerate(mesh.faces):
        uv = np.array([loop[layer].uv for loop in face.loops])
        if (uv < -1e-4).any() or (uv > 1.0 + 1e-4).any():
            out_of_bounds += 1
        a, b = uv[1] - uv[0], uv[2] - uv[0]
        area = (a[0] * b[1] - a[1] * b[0]) / 2
        flipped += area < 0
        if face.calc_area() > SLIVER_AREA and abs(area) > 1e-12:
            ratios.append(abs(area) / face.calc_area())
        if abs(area) < 1e-12:
            continue
        for grid_size, target, val in ((UV_GRID, cover, 1), (UV_MARGIN_GRID, island_grid, islands[idx])):
            low = np.clip(np.floor(uv.min(0) * grid_size - 0.5).astype(int), 0, grid_size - 1)
            high = np.clip(np.ceil(uv.max(0) * grid_size).astype(int), 0, grid_size - 1)
            x, y = np.meshgrid(np.arange(low[0], high[0] + 1), np.arange(low[1], high[1] + 1))
            px, py = (x + 0.5) / grid_size - uv[0][0], (y + 0.5) / grid_size - uv[0][1]
            s, t = (px * b[1] - py * b[0]) / (2 * area), (a[0] * py - a[1] * px) / (2 * area)
            inside = (s > 1e-6) & (t > 1e-6) & (s + t < 1 - 1e-6)
            if grid_size == UV_GRID:
                target[y, x] += inside
            else:
                target[y[inside], x[inside]] = val

    if ratios:
        norm = np.array(ratios) / max(float(np.median(ratios)), 1e-12)
        scale_5_95 = [round(float(v), 2) for v in np.percentile(norm, [5, 95])]
    else:
        scale_5_95 = [0.0, 0.0]

    info = {
        "uv_flipped": int(flipped),
        "uv_out_of_bounds": int(out_of_bounds),
        "uv_overlap_pixels": int((cover > 1).sum()),
        "uv_tight_margin_pixels": tight_margin_pixels(island_grid),
        "uv_used": round(float((cover > 0).mean()), 3),
        "uv_scale_5_95": scale_5_95,
    }
    return info, cover, island_grid


def verdicts(report, face_count, budget, kind, prefix="", shared_atlas=False):
    tag = f"{prefix} " if prefix else ""
    reasons = []
    if report["faces_over_four_sides"]:
        reasons.append("faces with more than four sides")
    if kind not in EXEMPT_EVEN_GRID and report["edge_spread"] < MIN_EDGE_SPREAD:
        reasons.append("even grid, density is not spent on joints and folds")
    if report["turned_over_faces"] > MAX_TURNED_SHARE * max(face_count, 1):
        reasons.append("faces show their back")
    for key in ("edges_over_two_faces", "inconsistent_normals", "self_intersections", "duplicate_vertices", "loose_vertices"):
        if report[key]:
            reasons.append(key)
    print(f"{tag}TOPOLOGY", "ok, now look at the wireframe" if not reasons else "FIX: " + ", ".join(reasons))

    density = report["triangles_per_cm2"]
    bounds = DENSITY_RANGE[kind]
    if bounds is None:
        print(f"{tag}DENSITY", density, f"triangles per cm2 ({kind}: not judged): ok")
    else:
        median, upper = bounds
        word = "TOO FINE" if density > upper else "finer than most, reduce flat areas" if density > median else "ok"
        print(f"{tag}DENSITY", density, f"triangles per cm2 ({kind}: median {median}, upper quartile {upper}):", word)

    uv_fix, uv_notes = [], []
    if report.get("uv") == "missing":
        uv_fix.append("missing UV map")
    else:
        if report["uv_flipped"]:
            uv_fix.append(f"uv_flipped={report['uv_flipped']}")
        if report["uv_overlap_pixels"]:
            uv_fix.append(f"uv_overlap_pixels={report['uv_overlap_pixels']}")
        if report["uv_out_of_bounds"]:
            uv_fix.append(f"uv_out_of_bounds={report['uv_out_of_bounds']}")
        if not shared_atlas and report["uv_used"] < UV_MIN_USED:
            uv_notes.append(f"low uv_used={report['uv_used']}")
        lo, hi = report["uv_scale_5_95"]
        if lo > 0 and hi / lo > UV_MAX_SCALE_RATIO:
            uv_notes.append(f"uneven texel density {lo}..{hi}")
        if report["uv_tight_margin_pixels"]:
            uv_notes.append(f"tight island margins ({report['uv_tight_margin_pixels']} px)")
    if uv_fix:
        print(f"{tag}UV FIX:", ", ".join(uv_fix + uv_notes))
    elif uv_notes:
        print(f"{tag}UV ok (notes: {', '.join(uv_notes)})")
    else:
        print(f"{tag}UV ok")

    if budget is not None:
        triangles = report["triangles"]
        share = triangles / budget
        word = "OVER BUDGET" if share > 1 else "HEAVY for one garment" if share > HEAVY_BUDGET_SHARE else "ok"
        print(f"{tag}POLYGONS", triangles, "triangles,", f"{share:.0%} of {budget}:", word)
    elif not prefix:
        print("POLYGONS", report["triangles"], "triangles; no --budget given, so not judged")


def save_uv_image(path, cover):
    path = os.path.abspath(path)
    image = bpy.data.images.new("uv", UV_GRID, UV_GRID)
    shade = np.ones((UV_GRID, UV_GRID, 4), dtype=np.float32)
    shade[cover == 1, :3] = (0.3, 0.5, 0.8)
    shade[cover > 1, :3] = (1, 0, 0)
    image.pixels.foreach_set(shade.ravel())
    image.filepath_raw, image.file_format = path, "PNG"
    image.save()


def check_one(name, body=None):
    item = bpy.data.objects[name]
    mesh = bmesh.new()
    mesh.from_mesh(item.data)
    mesh.transform(item.matrix_world)
    inside, between, tree = intersections(mesh)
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
    report.update(topology(mesh, body, tree))
    face_count = len(mesh.faces)
    uv_info, cover, island_grid = analyze_uv(mesh)
    report.update(uv_info)
    mesh.free()
    mat_names = tuple(sorted({s.material.name for s in item.material_slots if s.material}))
    return report, face_count, cover, island_grid, tree, mat_names


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--garment", help="single garment object (alias for --garments)")
    parser.add_argument("--garments", help="comma-separated garment objects")
    parser.add_argument("--uv-image")
    parser.add_argument("--budget", type=int)
    parser.add_argument("--body")
    parser.add_argument("--kind", choices=DENSITY_RANGE, default="top")
    parser.add_argument("--kinds", default="", help="comma-separated per-garment kinds")
    parser.add_argument("--shared-uv", action="store_true",
                        help="check cross-mesh UV overlap across all --garments even without shared materials")
    options = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])

    names = [n.strip() for n in (options.garments or options.garment or "").split(",") if n.strip()]
    if not names:
        parser.error("provide --garments or --garment")
    kinds = [k.strip() for k in options.kinds.split(",") if k.strip()] or [options.kind] * len(names)
    if len(kinds) == 1 and len(names) > 1:
        kinds = kinds * len(names)
    if len(kinds) != len(names):
        parser.error("--kinds count must match --garments")
    for k in kinds:
        if k not in DENSITY_RANGE:
            parser.error(f"unknown kind {k!r}; choose from {list(DENSITY_RANGE)}")

    skin = bpy.data.objects[options.body] if options.body else None
    multi = len(names) > 1
    results = []
    combined_cover = np.zeros((UV_GRID, UV_GRID), dtype=np.uint16)

    for name, kind in zip(names, kinds):
        report, face_count, cover, island_grid, tree, mat_names = check_one(name, skin)
        results.append((name, kind, report, face_count, cover, island_grid, tree, mat_names))
        if cover is not None:
            combined_cover += (cover > 0).astype(np.uint16)

    mat_counts = {}
    for entry in results:
        for m in entry[7]:
            mat_counts[m] = mat_counts.get(m, 0) + 1

    for name, kind, report, face_count, _, _, _, mat_names in results:
        is_shared = options.shared_uv or any(mat_counts.get(m, 0) > 1 for m in mat_names)
        verdicts(report, face_count, None if multi else options.budget, kind,
                 prefix=name if multi else "", shared_atlas=multi and is_shared)
        for key, value in report.items():
            if multi:
                print("CHECK", name, key, value)
            else:
                print("CHECK", key, value)

    if multi:
        total_tris = sum(r[2]["triangles"] for r in results)
        all_mats = sorted({m for r in results for m in r[7]})
        if options.budget:
            share = total_tris / options.budget
            word = "OVER BUDGET" if share > 1 else "HEAVY for one outfit" if share > HEAVY_BUDGET_SHARE else "ok"
            print("POLYGONS", total_tris, "triangles across", len(results), "parts,",
                  f"{share:.0%} of {options.budget}:", word)
        else:
            print("POLYGONS", total_tris, "triangles across", len(results), "parts; no --budget given, so not judged")
        print("MATERIALS", len(all_mats), all_mats)

        # Cross-mesh UV overlap check grouped by shared material (or all together with --shared-uv).
        groups = {}
        if options.shared_uv:
            groups["ALL"] = results
        else:
            for entry in results:
                for m in entry[7]:
                    groups.setdefault(m, []).append(entry)
        for group_name, entries in groups.items():
            if len(entries) < 2:
                continue
            valid = [e for e in entries if e[4] is not None]
            if len(valid) < 2:
                continue
            union_cover = sum((e[4] > 0).astype(np.uint16) for e in valid)
            cross_overlap = int((union_cover > 1).sum())
            used = round(float((union_cover > 0).mean()), 3)
            # Also check inter-part UV margin by offsetting island ids per mesh.
            merged_islands = np.zeros((UV_MARGIN_GRID, UV_MARGIN_GRID), dtype=np.int32)
            offset = 0
            for e in valid:
                ig = e[5]
                nz = ig > 0
                merged_islands[nz] = ig[nz] + offset
                offset += int(ig.max())
            cross_margin = tight_margin_pixels(merged_islands)
            verdict = "FIX: cross-mesh UV overlap" if cross_overlap else "ok"
            print("SHARED_UV", group_name, "parts", [e[0] for e in valid], "overlap_pixels", cross_overlap,
                  "tight_margin_pixels", cross_margin, "uv_used", used, verdict)

        # Inter-garment clipping check between separated mesh objects.
        crossings = []
        for i in range(len(results)):
            for j in range(i + 1, len(results)):
                hits = len(results[i][6].overlap(results[j][6]))
                if hits:
                    crossings.append((results[i][0], results[j][0], hits))
        print("CROSSINGS_BETWEEN_GARMENTS", crossings if crossings else "none")

    if options.uv_image:
        if multi:
            save_uv_image(options.uv_image, combined_cover)
        elif results[0][4] is not None:
            save_uv_image(options.uv_image, results[0][4])
