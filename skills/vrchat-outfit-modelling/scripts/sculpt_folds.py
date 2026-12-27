"""Export mesh data for paint_garment.py, and optionally add designed auxiliary folds.

Export only (recommended after Stage 3-A/3-B sculpting/baking, supports multiple separated parts):
  blender -b retopo.blend --factory-startup --python-exit-code 1 --python sculpt_folds.py -- \
      --garments Top,Jacket --body Body_base --export-only --data paint.npz

Add auxiliary folds and export (single or multiple parts):
  blender -b details.blend --factory-startup --python-exit-code 1 --python sculpt_folds.py -- \
      --garment Shirt --body Body_base --design design.json --out folded.blend --data paint.npz

Each mesh may carry an integer face attribute "uv_part" telling cloth panels from trims; if
omitted, each garment object gets its index (0, 1, ...) as its part id.
design.json:
  "shell_parts": [0, 1]          parts that form the outer cloth; trims follow them
  "spaces": {"torso": {"origin": [x,y,z], "axis": [0,0,1], "zero": [0,-1,0], "reach": 0.5}}
  "folds": [{"space": "torso", "points": [[degrees, along], ...], "width": m, "depth": m,
             "side": 1 or -1, "fade": [start, end]}]
  "curves": {"name": {"point": [x,y,z], "normal": [x,y,z], "min": [..], "max": [..]}}
Instead of "space" and "points", a fold may give "path": [[x,y,z], ...], for a ridge that must run
exactly along existing edges.

When exporting multiple removable parts, occlusion is ray-cast per part against itself plus --body
only, so removable outer parts do not bake dark drop shadows onto lower garments.
"""
import argparse
import json
import math
import os
import sys

import bmesh
import bpy
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fold_field import height, smooth_curve  # noqa: E402

CURVE_SAMPLES = 16
OCCLUSION_RAYS = 96
OCCLUSION_RANGE = 0.12


def surface(points, polygons):
    return BVHTree.FromPolygons([Vector(p) for p in points], polygons)


def follow(fold, tree):
    line = smooth_curve(fold["path"])
    normals = np.array([tree.find_nearest(Vector(p))[1] for p in line])
    return {"line": line, "normals": normals, "width": fold["width"], "depth": fold["depth"],
            "side": fold.get("side", 1), "fade": fold.get("fade", [0.35, 0.5])}


def trace(fold, spaces, tree):
    if "path" in fold:
        return follow(fold, tree)
    space = spaces[fold["space"]]
    origin, axis, zero = (Vector(space[k]) for k in ("origin", "axis", "zero"))
    quarter = axis.cross(zero)
    line, normals = [], []
    for degrees, along in smooth_curve(fold["points"]):
        angle = math.radians(degrees)
        outward = zero * math.cos(angle) + quarter * math.sin(angle)
        hit = tree.ray_cast(origin + axis * along + outward * space["reach"], -outward)
        if hit[0] is None:
            raise RuntimeError(f"fold point {degrees:.0f} deg, {along:.3f} misses the cloth: {fold}")
        line.append(hit[0])
        normals.append(hit[1])
    jump = max((a - b).length for a, b in zip(line, line[1:]))
    if jump > 0.03:
        raise RuntimeError(f"fold jumps {jump * 1000:.0f} mm between parts of the garment: {fold}")
    return {"line": np.array(line), "normals": np.array(normals), "width": fold["width"], "depth": fold["depth"],
            "side": fold.get("side", 1), "fade": fold.get("fade", [0.35, 0.5])}


def plane_cut(curve, points, faces):
    """Dense points where a plane crosses the cloth; gaps would show as a beaded seam."""
    normal, origin = np.array(curve["normal"], float), np.array(curve["point"], float)
    side = (points - origin) @ normal
    cut = []
    for face in faces:
        ends = []
        for a, b in zip(face, face[1:] + face[:1]):
            if side[a] * side[b] < 0:
                ends.append(points[a] + (points[b] - points[a]) * side[a] / (side[a] - side[b]))
        if len(ends) == 2:
            cut.extend(ends[0] + (ends[1] - ends[0]) * t for t in np.linspace(0, 1, CURVE_SAMPLES))
    if not cut:
        return np.zeros((0, 3), dtype=float)
    cut = np.array(cut)
    return cut[((cut >= curve.get("min", [-9] * 3)) & (cut <= curve.get("max", [9] * 3))).all(1)]


def shell_normals(points, faces):
    """Vertex normals from the outer cloth only; a lining behind the hem would tilt them down."""
    normals = np.zeros_like(points)
    for face in faces:
        corners = points[list(face)]
        area = np.cross(corners[2] - corners[0], corners[-1] - corners[1])
        normals[list(face)] += area
    length = np.linalg.norm(normals, axis=1, keepdims=True)
    return np.divide(normals, length, out=np.zeros_like(normals), where=length > 0)


def occlusion(points, normals, tree):
    """Share of nearby sky each point sees; corners such as armpits come out dark."""
    index = np.arange(OCCLUSION_RAYS) + 0.5
    polar, turn = np.arccos(1 - 2 * index / OCCLUSION_RAYS), math.pi * (1 + 5**0.5) * index
    rays = np.c_[np.cos(turn) * np.sin(polar), np.sin(turn) * np.sin(polar), np.cos(polar)]
    values = np.ones(len(points))
    for i, (point, normal) in enumerate(zip(points, normals)):
        facing = rays @ normal
        start = Vector(point + normal * 0.002)
        chosen = np.nonzero(facing > 0.1)[0]
        if len(chosen) == 0:
            continue
        open_sky = sum(facing[r] for r in chosen if tree.ray_cast(start, Vector(rays[r]), OCCLUSION_RANGE)[0] is None)
        values[i] = open_sky / facing[chosen].sum()
    return values


def make_world_mesh(garment, default_part):
    """Copy garment into a world-space mesh with <=4-gon faces so calc_tangents never fails or alters parents."""
    data = garment.data.copy()
    data.transform(garment.matrix_world)
    mesh = bmesh.new()
    mesh.from_mesh(data)
    ngons = [f for f in mesh.faces if len(f.verts) > 4]
    if ngons:
        bmesh.ops.triangulate(mesh, faces=ngons)
    mesh.to_mesh(data)
    mesh.free()
    data.update()
    if "uv_part" in data.attributes:
        parts = np.array([a.value for a in data.attributes["uv_part"].data], dtype=int)
    else:
        parts = np.full(len(data.polygons), default_part, dtype=int)
    return data, parts


def process_garment(garment, default_part, body_points, body_polys, design, export_only):
    if not garment.data.uv_layers.active:
        raise RuntimeError(f"{garment.name} has no active UV layer")
    data, parts = make_world_mesh(garment, default_part)
    try:
        rest = np.array([v.co for v in data.vertices])
        rest_normals = np.array([v.normal for v in data.vertices])
        shell_parts = design.get("shell_parts") if design else None
        if shell_parts is None:
            shell_parts = sorted(set(parts.tolist()))
        shell = [tuple(p.vertices) for p in data.polygons if parts[p.index] in shell_parts]
        if not shell:
            shell = [tuple(p.vertices) for p in data.polygons]
        tree = surface(rest, shell)
        cloth_normals = shell_normals(rest, shell)

        folds = []
        max_lift_mm = 0.0
        moved = rest.copy()
        if not export_only and design and design.get("folds"):
            folds = [trace(fold, design.get("spaces", {}), tree) for fold in design["folds"]]
            on_shell = np.zeros(len(rest), bool)
            on_shell[list({v for face in shell for v in face})] = True
            anchors, outward = rest.copy(), cloth_normals.copy()
            for index in np.nonzero(~on_shell)[0]:
                location, _, face, _ = tree.find_nearest(Vector(rest[index]))
                near = min(shell[face], key=lambda v: np.linalg.norm(rest[v] - rest[index]))
                anchors[index], outward[index] = location, cloth_normals[near]
            lift = height(anchors, folds)
            max_lift_mm = float(lift.max()) * 1000.0 if len(lift) else 0.0
            moved = rest + outward * lift[:, None]
            data.vertices.foreach_set("co", moved.ravel())
            data.update()
            # Write deformed positions back in local space so parented Armature transforms remain intact.
            if len(moved) == len(garment.data.vertices):
                inverse = np.linalg.inv(np.array(garment.matrix_world))
                local = moved @ inverse[:3, :3].T + inverse[:3, 3]
                garment.data.vertices.foreach_set("co", local.ravel())
                garment.data.update()
            else:
                # N-gons were triangulated on the copy; persist the triangulated local mesh.
                local_copy = data.copy()
                local_copy.transform(garment.matrix_world.inverted())
                garment.data = local_copy

        polygons = [tuple(p.vertices) for p in data.polygons]
        shift = len(moved)
        # Cast occlusion against this part + body only so removable outer layers do not stain inner parts.
        scene_tree = surface(np.vstack([moved, body_points]),
                             polygons + [tuple(i + shift for i in p) for p in body_polys])
        data.calc_loop_triangles()
        loops = np.array([t.loops for t in data.loop_triangles])
        corner = np.array([loop.vertex_index for loop in data.loops])
        loop_part = parts[[t.polygon_index for t in data.loop_triangles]]
        base_normal = np.where(np.isin(loop_part, shell_parts)[:, None, None],
                               cloth_normals[corner[loops]], rest_normals[corner[loops]])

        curves = {}
        if design:
            for name, spec in design.get("curves", {}).items():
                pts = plane_cut(spec, rest, shell)
                if len(pts):
                    curves["curve_" + name] = pts
        owners = {}
        for polygon in data.polygons:
            for key in polygon.edge_keys:
                owners.setdefault(key, set()).add(int(parts[polygon.index]))
        borders = {}
        for key, found in owners.items():
            if len(found) == 2:
                name = "curve_{}|{}".format(*sorted(found))
                borders.setdefault(name, []).extend(
                    rest[key[0]] + (rest[key[1]] - rest[key[0]]) * t for t in np.linspace(0, 1, 12))
        borders = {n: np.array(p) for n, p in borders.items()}

        data.calc_tangents(uvmap=data.uv_layers.active.name)
        vert_occ = occlusion(moved, np.array([v.normal for v in data.vertices]), scene_tree)
        record = {
            "shading_normal": np.array([l.normal for l in data.loops])[loops],
            "tangent": np.array([l.tangent for l in data.loops])[loops],
            "tangent_sign": np.array([l.bitangent_sign for l in data.loops])[loops],
            "position": rest[corner[loops]],
            "normal": base_normal,
            "uv": np.array([l.uv for l in data.uv_layers.active.data])[loops],
            "part": loop_part,
            "occlusion": vert_occ[corner[loops]],
            "folds": folds,
            "curves": {**curves, **borders},
            "max_lift_mm": max_lift_mm,
        }
        return record
    finally:
        bpy.data.meshes.remove(data)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--garment", help="single garment object (alias for --garments)")
    parser.add_argument("--garments", help="comma-separated garment objects sharing a texture/paint pipeline")
    parser.add_argument("--body", required=True)
    parser.add_argument("--design", help="fold/curve JSON (optional when --export-only)")
    parser.add_argument("--out", help="output .blend path (required unless --export-only)")
    parser.add_argument("--data", required=True, help="output .npz path for paint_garment.py")
    parser.add_argument("--export-only", action="store_true",
                        help="export paint.npz without modifying meshes or saving a .blend")
    options = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])

    names = [n.strip() for n in (options.garments or options.garment or "").split(",") if n.strip()]
    if not names:
        parser.error("provide --garments or --garment")
    if not options.export_only and (not options.design or not options.out):
        parser.error("--design and --out are required unless --export-only is set")

    design = None
    if options.design:
        with open(options.design, encoding="utf-8-sig") as file:
            design = json.load(file)

    body = bpy.data.objects[options.body]
    body_points = np.array([body.matrix_world @ v.co for v in body.data.vertices])
    body_polys = [tuple(p.vertices) for p in body.data.polygons]

    records = [process_garment(bpy.data.objects[name], i, body_points, body_polys, design, options.export_only)
               for i, name in enumerate(names)]

    merged = {}
    for key in ("shading_normal", "tangent", "tangent_sign", "position", "normal", "uv", "part", "occlusion"):
        merged[key] = np.concatenate([r[key] for r in records], axis=0)
    all_folds = [f for r in records for f in r["folds"]]
    merged["folds"] = np.array(all_folds, dtype=object)

    curve_buckets = {}
    for r in records:
        for cname, pts in r["curves"].items():
            curve_buckets.setdefault(cname, []).append(pts)
    curves = {cname: np.concatenate(chunks, axis=0) for cname, chunks in curve_buckets.items() if chunks}
    np.savez(options.data, **merged, **curves)

    max_lift = max((r["max_lift_mm"] for r in records), default=0.0)
    print("FOLDS", len(all_folds), "parts", len(records), "max lift mm", round(max_lift, 1),
          "triangles", len(merged["part"]), "curves", {n: len(p) for n, p in curves.items()})
    if not options.export_only:
        bpy.ops.wm.save_as_mainfile(filepath=os.path.abspath(options.out))


if __name__ == "__main__":
    main()
