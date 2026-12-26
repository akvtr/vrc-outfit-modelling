"""Report garment mesh and UV defects. Nothing is saved.

blender -b FILE.blend --factory-startup --python-exit-code 1 --python check_mesh.py -- --garment Shirt [--uv-image uv.png]
"""
import argparse
import sys

import bmesh
import bpy
import numpy as np
from mathutils.bvhtree import BVHTree

DUPLICATE_DISTANCE = 1e-5
SLIVER_AREA = 1e-9
UV_GRID = 1024


def self_intersections(mesh):
    """Face pairs that cross without sharing a vertex, such as a hem lining poking through."""
    tree = BVHTree.FromBMesh(mesh)
    mesh.faces.ensure_lookup_table()
    vertices = [{v.index for v in f.verts} for f in mesh.faces]
    return sum(a < b and not vertices[a] & vertices[b] for a, b in tree.overlap(tree))


def check(name, uv_image):
    item = bpy.data.objects[name]
    mesh = bmesh.new()
    mesh.from_mesh(item.data)
    mesh.transform(item.matrix_world)
    report = {
        "triangles": sum(len(f.verts) - 2 for f in mesh.faces),
        "materials": len(item.material_slots),
        "duplicate_vertices": len(bmesh.ops.find_doubles(mesh, verts=mesh.verts[:], dist=DUPLICATE_DISTANCE)["targetmap"]),
        "loose_vertices": sum(not v.link_faces for v in mesh.verts),
        "edges_over_two_faces": sum(len(e.link_faces) > 2 for e in mesh.edges),
        "inconsistent_normals": sum(len(e.link_faces) == 2 and not e.is_contiguous for e in mesh.edges),
        "self_intersections": self_intersections(mesh),
        "sliver_faces": sum(f.calc_area() < SLIVER_AREA for f in mesh.faces),
        "sharp_folds": sum(e.is_manifold and e.calc_face_angle(0) > 2.6 for e in mesh.edges),
    }
    bmesh.ops.triangulate(mesh, faces=mesh.faces[:])
    layer = mesh.loops.layers.uv.active
    if layer is None:
        report["uv"] = "missing"
        return report
    cover = np.zeros((UV_GRID, UV_GRID), dtype=np.uint16)
    ratios, flipped = [], 0
    for face in mesh.faces:
        uv = np.array([loop[layer].uv for loop in face.loops])
        a, b = uv[1] - uv[0], uv[2] - uv[0]
        area = (a[0] * b[1] - a[1] * b[0]) / 2
        flipped += area < 0
        if face.calc_area() > SLIVER_AREA:
            ratios.append(abs(area) / face.calc_area())
        if abs(area) < 1e-12:
            continue
        low = np.clip(np.floor(uv.min(0) * UV_GRID - 0.5).astype(int), 0, UV_GRID - 1)
        high = np.clip(np.ceil(uv.max(0) * UV_GRID).astype(int), 0, UV_GRID - 1)
        x, y = np.meshgrid(np.arange(low[0], high[0] + 1), np.arange(low[1], high[1] + 1))
        px, py = (x + 0.5) / UV_GRID - uv[0][0], (y + 0.5) / UV_GRID - uv[0][1]
        s, t = (px * b[1] - py * b[0]) / (2 * area), (a[0] * py - a[1] * px) / (2 * area)
        cover[y, x] += (s > 1e-6) & (t > 1e-6) & (s + t < 1 - 1e-6)
    ratios = np.array(ratios) / np.median(ratios)
    report.update(uv_flipped=int(flipped), uv_overlap_pixels=int((cover > 1).sum()),
                  uv_used=round(float((cover > 0).mean()), 3),
                  uv_scale_5_95=[round(float(v), 2) for v in np.percentile(ratios, [5, 95])])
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
    options = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
    for key, value in check(options.garment, options.uv_image).items():
        print("CHECK", key, value)
