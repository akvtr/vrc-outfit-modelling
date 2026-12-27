"""Report garment mesh, topology, polygon count and UV defects. Nothing is saved.

blender -b FILE.blend --factory-startup --python-exit-code 1 --python check_mesh.py -- --garment Shirt [--body Body_base]
    [--kind top] [--budget 20600] [--uv-image uv.png]

--body lets the avatar block the view into sleeves and hems; without it, cloth under a trim is miscounted
as turned over. --kind (top, outer, skirt, pants, socks, shoes,
fitted) picks the density range to compare with. --budget is the triangles this avatar leaves for clothing (see avatars/<avatar>.md).
"TOPOLOGY" and "POLYGONS" lines give a verdict. They are screening limits, not proof: whether edges follow
the armholes, joints and folds has to be judged in the wireframe from render_views.py --wire.
Quads, poles and long faces are reported but not judged. Good hand-made garments end folds in triangles
and leave long faces between them, while an even all-quad grid can be the worse mesh.
UV counts refer to triangles on the active layer. The texture painter expects one 0..1 tile.
Overlap is sampled at pixel centers, so inspect narrow seams even when the count is zero.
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


def check(name, uv_image, budget, body=None, kind="top"):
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
    verdicts(report, len(mesh.faces), budget, kind)
    bmesh.ops.triangulate(mesh, faces=mesh.faces[:])
    layer = mesh.loops.layers.uv.active
    if layer is None:
        report["uv"] = "missing"
        return report
    cover = np.zeros((UV_GRID, UV_GRID), dtype=np.uint16)
    ratios, flipped, collapsed, outside, invalid = [], 0, 0, 0, 0
    for face in mesh.faces:
        uv = np.array([loop[layer].uv for loop in face.loops])
        if not np.isfinite(uv).all():
            invalid += 1
            continue
        outside += int(uv.min() < 0 or uv.max() > 1)
        a, b = uv[1] - uv[0], uv[2] - uv[0]
        area = (a[0] * b[1] - a[1] * b[0]) / 2
        if abs(area) < 1e-12:
            collapsed += 1
            continue
        flipped += area < 0
        if face.calc_area() > SLIVER_AREA:
            ratios.append(abs(area) / face.calc_area())
        low = np.clip(np.floor(uv.min(0) * UV_GRID - 0.5).astype(int), 0, UV_GRID - 1)
        high = np.clip(np.ceil(uv.max(0) * UV_GRID).astype(int), 0, UV_GRID - 1)
        x, y = np.meshgrid(np.arange(low[0], high[0] + 1), np.arange(low[1], high[1] + 1))
        px, py = (x + 0.5) / UV_GRID - uv[0][0], (y + 0.5) / UV_GRID - uv[0][1]
        s, t = (px * b[1] - py * b[0]) / (2 * area), (a[0] * py - a[1] * px) / (2 * area)
        cover[y, x] += (s > 1e-6) & (t > 1e-6) & (s + t < 1 - 1e-6)
    scale = np.percentile(np.array(ratios) / np.median(ratios), [5, 95]) if ratios else []
    report.update(uv_flipped=int(flipped), uv_overlap_pixels=int((cover > 1).sum()),
                  uv_collapsed=collapsed, uv_outside=outside, uv_invalid=invalid,
                  uv_used=round(float((cover > 0).mean()), 3),
                  uv_scale_5_95=[round(float(v), 2) for v in scale])
    if uv_image:
        image = bpy.data.images.new("uv", UV_GRID, UV_GRID)
        shade = np.ones((UV_GRID, UV_GRID, 4), dtype=np.float32)
        shade[cover == 1, :3] = (0.3, 0.5, 0.8)
        shade[cover > 1, :3] = (1, 0, 0)
        image.pixels.foreach_set(shade.ravel())
        image.filepath_raw, image.file_format = uv_image, "PNG"
        image.save()
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--garment", required=True)
    parser.add_argument("--uv-image")
    parser.add_argument("--budget", type=int)
    parser.add_argument("--body")
    parser.add_argument("--kind", choices=DENSITY_RANGE, default="top")
    options = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
    skin = bpy.data.objects[options.body] if options.body else None
    for key, value in check(options.garment, options.uv_image, options.budget, skin, options.kind).items():
        print("CHECK", key, value)
