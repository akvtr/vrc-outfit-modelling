"""Add designed folds to a finished, unwrapped garment and export what paint_garment.py needs.

blender -b details.blend --factory-startup --python-exit-code 1 --python sculpt_folds.py -- \
    --garment Shirt --body Body_base --design design.json --out folded.blend --data paint.npz

The mesh needs an integer face attribute "uv_part" that tells the cloth panels from trims.
design.json:
  "shell_parts": [0, 1]          parts that form the outer cloth; trims follow them
  "spaces": {"torso": {"origin": [x,y,z], "axis": [0,0,1], "zero": [0,-1,0], "reach": 0.5}}
  "folds": [{"space": "torso", "points": [[degrees, along], ...], "width": m, "depth": m,
             "side": 1 or -1, "fade": [start, end]}]
  "curves": {"name": {"point": [x,y,z], "normal": [x,y,z], "min": [..], "max": [..]}}
Instead of "space" and "points", a fold may give "path": [[x,y,z], ...], for a ridge that must run exactly
along existing edges. That is the better way for a mesh laid out by references/topology.md.
A point is where a ray from outside, aimed at the axis, meets the cloth; it
starts "reach" away, which must clear the part itself but no neighbour. Degrees turn from "zero"
around the axis. "side" picks the steep flank. "curves" are plane cuts, painted as seams later.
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
        open_sky = sum(facing[r] for r in chosen if tree.ray_cast(start, Vector(rays[r]), OCCLUSION_RANGE)[0] is None)
        values[i] = open_sky / facing[chosen].sum()
    return values


def main():
    parser = argparse.ArgumentParser()
    for name in ("garment", "body", "design", "out", "data"):
        parser.add_argument("--" + name, required=True)
    options = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
    with open(options.design, encoding="utf-8") as file:
        design = json.load(file)
    garment, body = bpy.data.objects[options.garment], bpy.data.objects[options.body]
    data = garment.data
    data.transform(garment.matrix_world)
    garment.matrix_world.identity()
    # Tangents need triangles or quads, and larger faces would be split differently by every program.
    mesh = bmesh.new()
    mesh.from_mesh(data)
    bmesh.ops.triangulate(mesh, faces=[f for f in mesh.faces if len(f.verts) > 4])
    mesh.to_mesh(data)
    mesh.free()
    rest = np.array([v.co for v in data.vertices])
    rest_normals = np.array([v.normal for v in data.vertices])
    parts = np.array([a.value for a in data.attributes["uv_part"].data])
    shell = [tuple(p.vertices) for p in data.polygons if parts[p.index] in design["shell_parts"]]
    tree = surface(rest, shell)
    folds = [trace(fold, design.get("spaces", {}), tree) for fold in design["folds"]]

    # Linings and trims move with the cloth they sit on, not along their own normals.
    cloth_normals = shell_normals(rest, shell)
    on_shell = np.zeros(len(rest), bool)
    on_shell[list({v for face in shell for v in face})] = True
    anchors, outward = rest.copy(), cloth_normals.copy()
    for index in np.nonzero(~on_shell)[0]:
        location, _, face, _ = tree.find_nearest(Vector(rest[index]))
        near = min(shell[face], key=lambda v: np.linalg.norm(rest[v] - rest[index]))
        anchors[index], outward[index] = location, cloth_normals[near]
    lift = height(anchors, folds)
    moved = rest + outward * lift[:, None]
    data.vertices.foreach_set("co", moved.ravel())
    data.update()

    body_points = np.array([body.matrix_world @ v.co for v in body.data.vertices])
    polygons = [tuple(p.vertices) for p in data.polygons]
    shift = len(moved)
    scene_tree = surface(np.vstack([moved, body_points]),
                         polygons + [tuple(i + shift for i in p.vertices) for p in body.data.polygons])
    data.calc_loop_triangles()
    loops = np.array([t.loops for t in data.loop_triangles])
    corner = np.array([loop.vertex_index for loop in data.loops])
    loop_part = parts[[t.polygon_index for t in data.loop_triangles]]
    base_normal = np.where(np.isin(loop_part, design["shell_parts"])[:, None, None],
                           cloth_normals[corner[loops]], rest_normals[corner[loops]])
    curves = {"curve_" + n: plane_cut(c, rest, shell) for n, c in design.get("curves", {}).items()}
    # Borders between parts are where trims meet cloth.
    owners = {}
    for polygon in data.polygons:
        for key in polygon.edge_keys:
            owners.setdefault(key, set()).add(int(parts[polygon.index]))
    borders = {}
    for key, found in owners.items():
        if len(found) == 2:
            name = "curve_{}|{}".format(*sorted(found))
            borders.setdefault(name, []).extend(rest[key[0]] + (rest[key[1]] - rest[key[0]]) * t for t in np.linspace(0, 1, 12))
    # The frame Unity shades with, so painted normals add only what the mesh does not already show.
    data.calc_tangents(uvmap=data.uv_layers.active.name)
    frame = {"shading_normal": np.array([l.normal for l in data.loops])[loops],
             "tangent": np.array([l.tangent for l in data.loops])[loops],
             "tangent_sign": np.array([l.bitangent_sign for l in data.loops])[loops]}
    np.savez(options.data, **frame, position=rest[corner[loops]], normal=base_normal,
             uv=np.array([l.uv for l in data.uv_layers.active.data])[loops],
             part=loop_part,
             occlusion=occlusion(moved, np.array([v.normal for v in data.vertices]), scene_tree)[corner[loops]],
             folds=np.array(folds, dtype=object), **curves, **{n: np.array(p) for n, p in borders.items()})
    print("FOLDS", len(folds), "max lift mm", round(float(lift.max()) * 1000, 1), "triangles", len(loops),
          "curves", {n: len(p) for n, p in {**curves, **borders}.items()})
    bpy.ops.wm.save_as_mainfile(filepath=options.out)


if __name__ == "__main__":
    main()
