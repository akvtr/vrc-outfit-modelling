"""Inspect a garment or 3D mesh in isolation (boundaries, aspect distortion, folds, pose deformation,
and mesh defects), without saving the input file.

blender -b FILE.blend --factory-startup --disable-autoexec --python-exit-code 1 -P diagnose_topology.py -- \
    --garment Jacket --out DIR [--pose arms_down] [--pose-file poses.json] [--rig-profile rig.json] \
    [--bones "{}.{}"] [--part uv_part] [--resolution 1400] [--frame X Y Z WIDTH] \
    [--folds] [--compare-rest] [--highlight-defects] [--pose-key NAME VALUE] ...

--folds marks signed bends of at least 12 degrees (green convex, purple concave).
--compare-rest requires a named pose and stable evaluated indices; it highlights blue compression,
red extension, and violet for both.
--highlight-defects marks self-intersecting faces, N-gons, and non-manifold/wire edges in magenta/yellow
and records their world coordinates in POSE.json for immediate triage.
"""
import argparse
import json
import math
import os
import sys
from collections import Counter, defaultdict
from pathlib import Path

import bmesh
import bpy
from mathutils import Vector
from mathutils.bvhtree import BVHTree

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import (  # noqa: E402
    configure_utf8_stdout,
    ensure_object_mode,
    ensure_pose_mode_eval,
    find_armature,
    is_stretched,
    part_numbers,
    write_json,
)
from _rig import ALL_POSES, CORE_POSES, FRONT_TO_YAW_DEG, apply_pose, load_poses, load_rig_profile  # noqa: E402
from render_views import VIEW_ANGLES  # noqa: E402


def inspect_mesh(mesh, part, find_defects=False):
    mesh.normal_update()
    mesh.faces.ensure_lookup_table()
    mesh.verts.ensure_lookup_table()
    ids = part_numbers(mesh)
    layer = mesh.faces.layers.int.get(part)
    if layer is None and part != "uv_part":
        raise ValueError(f"Missing INT FACE attribute: {part}")
    groups = defaultdict(Counter)
    shared = defaultdict(Counter)
    stretched = set()
    ngons = set()
    for face in mesh.faces:
        group = groups[ids[face.verts[0].index]]
        group["faces"] += 1
        group["triangles"] += len(face.verts) - 2
        is_bad = is_stretched(face)
        group["stretched_faces"] += int(is_bad)
        if is_bad:
            stretched.add(face.index)
        if len(face.verts) > 4:
            ngons.add(face.index)
        group["boundary_edges"] += sum(edge.is_boundary for edge in face.edges)
        if layer is not None:
            group[f"{part}={face[layer]}"] += 1
    if layer is not None:
        for elements, key in ((mesh.verts, "vertices"), (mesh.edges, "edges")):
            for element in elements:
                labels = sorted({face[layer] for face in element.link_faces})
                for i, a in enumerate(labels):
                    for b in labels[i + 1:]:
                        shared[f"{a},{b}"][key] += 1

    defects = {}
    if find_defects:
        tree = BVHTree.FromBMesh(mesh)
        fverts = [{v.index for v in f.verts} for f in mesh.faces]
        owner = [ids[f.verts[0].index] for f in mesh.faces]
        self_faces = set()
        self_coords = []
        for a, b in tree.overlap(tree):
            if a < b and not (fverts[a] & fverts[b]) and owner[a] == owner[b]:
                self_faces.update((a, b))
                if len(self_coords) < 16:
                    mid = (mesh.faces[a].calc_center_median() + mesh.faces[b].calc_center_median()) * 0.5
                    self_coords.append({"faces": [a, b], "world": [round(float(c), 4) for c in mid]})
        non_manifold_edges = [e.index for e in mesh.edges if len(e.link_faces) == 0 or len(e.link_faces) > 2]
        non_manifold_verts = [
            {"vert": v.index, "world": [round(float(c), 4) for c in v.co]}
            for v in mesh.verts if v.link_faces and not v.is_manifold
        ]
        defects = {
            "self_intersecting_faces": sorted(self_faces),
            "self_intersection_samples": self_coords,
            "ngon_faces": sorted(ngons),
            "non_manifold_edges": len(non_manifold_edges),
            "non_manifold_vertices": len(non_manifold_verts),
            "non_manifold_vertex_samples": non_manifold_verts[:16],
        }

    return dict(
        components={str(k): dict(v) for k, v in groups.items()},
        shared={k: dict(v) for k, v in shared.items()},
        attribute=part if layer is not None else None,
        stretched_faces=sorted(stretched),
        boundary_edges=sum(e.is_boundary for e in mesh.edges),
        defects=defects,
    )


def sample(item):
    bpy.context.view_layer.update()
    evaluated = item.evaluated_get(bpy.context.evaluated_depsgraph_get())
    mesh = bmesh.new()
    mesh.from_mesh(evaluated.data)
    mesh.transform(evaluated.matrix_world)
    keys = evaluated.data.shape_keys or item.data.shape_keys
    return mesh, {k.name: round(float(k.value), 4) for k in keys.key_blocks if k.value} if keys else {}


def deformation(rest, mesh, part):
    if len(rest.faces) != len(mesh.faces) or len(rest.verts) != len(mesh.verts):
        raise ValueError("Evaluated topology changed")
    layer = mesh.faces.layers.int.get(part)
    changes, skipped = {}, []
    for a, b in zip(rest.faces, mesh.faces):
        if [v.index for v in a.verts] != [v.index for v in b.verts]:
            raise ValueError("Evaluated face order changed")
        area = a.calc_area()
        lengths = [e.calc_length() for e in a.edges]
        if not area or not all(lengths):
            skipped.append(a.index)
            continue
        ratios = [e.calc_length() / length for e, length in zip(b.edges, lengths)]
        scale = b.calc_area() / area
        compressed = min(ratios) < 0.70 or scale < 0.50
        extended = max(ratios) > 1.30
        if compressed or extended:
            changes[b.index] = dict(
                part=b[layer] if layer is not None else None,
                minimum=round(min(ratios), 4),
                maximum=round(max(ratios), 4),
                area_ratio=round(scale, 4),
                compressed=compressed,
                extended=extended,
                center=[round(float(c), 4) for c in b.calc_center_median()],
            )
    counts = {key: sum(hit[key] for hit in changes.values()) for key in ("compressed", "extended")}
    return dict(flagged=changes, unmeasured=skipped, faces=len(mesh.faces), counts=counts)


def draw(mesh, report, options, front_axis="-Y"):
    scene = bpy.data.scenes.new("Topology")
    scene.render.engine = "BLENDER_WORKBENCH"
    scene.display.shading.color_type = "MATERIAL"
    scene.display.shading.light = "FLAT"
    scene.view_settings.view_transform = "Standard"
    scene.world = bpy.data.worlds.new("Neutral")
    scene.world.color = (0.85, 0.85, 0.85)
    scene.render.resolution_x = scene.render.resolution_y = options.resolution
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    surface = bpy.data.meshes.new("Cloth")
    bad = set(report["stretched_faces"])
    defect_faces = set(report.get("defects", {}).get("self_intersecting_faces", ())) | set(
        report.get("defects", {}).get("ngon_faces", ())
    )
    for face in mesh.faces:
        if options.highlight_defects and face.index in defect_faces:
            face.material_index = 5
        elif options.compare_rest:
            hit = report["deformation"]["flagged"].get(face.index)
            face.material_index = (1 + hit["compressed"] + 2 * hit["extended"]) if hit else 0
        else:
            face.material_index = int(face.index in bad)
    mesh.to_mesh(surface)
    scene.collection.objects.link(bpy.data.objects.new("Cloth", surface))
    for name, color in [
        ("Cloth", (0.55, 0.68, 0.80)),
        ("Stretch", (1.0, 0.13, 0.01)),
        ("Compressed", (0.01, 0.18, 1.0)),
        ("Extended", (1.0, 0.02, 0.01)),
        ("Both", (0.55, 0.01, 0.90)),
        ("Defect", (1.0, 0.85, 0.0)),
    ]:
        mat = bpy.data.materials.new(name)
        mat.diffuse_color = (*color, 1)
        surface.materials.append(mat)
    center = Vector(report["frame"][:3])
    width = report["frame"][3]
    buckets = defaultdict(list)
    for edge in mesh.edges:
        kind = int(edge.is_boundary)
        if options.highlight_defects and (len(edge.link_faces) == 0 or len(edge.link_faces) > 2):
            kind = 4
        elif options.folds and edge.is_contiguous:
            angle = edge.calc_face_angle_signed(0)
            if abs(angle) >= math.radians(12):
                kind = 2 if angle > 0 else 3
        buckets[kind].append(edge)
    colors = [
        (0.02, 0.03, 0.06),
        (0.92, 0.01, 0.20),
        (0.0, 0.65, 0.42),
        (0.56, 0.02, 0.88),
        (1.0, 0.0, 0.95),
    ]
    for kind, edges in buckets.items():
        color = colors[kind]
        lines = bpy.data.curves.new("Edges", "CURVE")
        lines.dimensions = "3D"
        lines.bevel_depth = width / options.resolution * (1.8 if kind else 0.55)
        lines.bevel_resolution = 0
        mat = bpy.data.materials.new("Edges")
        mat.diffuse_color = (*color, 1)
        lines.materials.append(mat)
        for edge in edges:
            spline = lines.splines.new("POLY")
            spline.points.add(1)
            for point, vertex in zip(spline.points, edge.verts):
                point.co = (*vertex.co, 1)
        scene.collection.objects.link(bpy.data.objects.new("Lines", lines))
    camera = bpy.data.cameras.new("Camera")
    camera.type, camera.ortho_scale = "ORTHO", width
    scene.camera = bpy.data.objects.new("View", camera)
    scene.collection.objects.link(scene.camera)
    yaw_offset = FRONT_TO_YAW_DEG.get(front_axis, 0.0)
    for view, degrees in VIEW_ANGLES.items():
        a = math.radians(degrees + yaw_offset)
        scene.camera.location = center + 5 * Vector((math.sin(a), -math.cos(a), 0))
        scene.camera.rotation_euler = (math.pi / 2, 0, a)
        scene.render.filepath = str(options.out / f"{options.pose}_{view}.png")
        bpy.ops.render.render(scene=scene.name, write_still=True)


def main():
    configure_utf8_stdout()
    ensure_object_mode()
    parser = argparse.ArgumentParser()
    parser.add_argument("--garment", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--pose", default="current")
    parser.add_argument("--pose-file", help="Additional named poses in check_poses JSON format")
    parser.add_argument("--rig-profile", help="Rig profile JSON from measure_avatar.py --rig-profile-out")
    parser.add_argument("--bones", default="{}.{}")
    parser.add_argument("--part", default="uv_part")
    parser.add_argument("--resolution", type=int, default=1400)
    parser.add_argument("--frame", nargs=4, type=float)
    parser.add_argument("--folds", action="store_true")
    parser.add_argument("--compare-rest", action="store_true")
    parser.add_argument("--highlight-defects", action="store_true",
                        help="Highlight self-intersections, N-gons, and non-manifold/wire edges")
    parser.add_argument("--pose-key", nargs=2, action="append", default=[])
    options = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])

    poses = load_poses(options.pose_file, base_poses=ALL_POSES)
    if options.pose != "current" and options.pose not in poses:
        parser.error(f"Unknown pose: {options.pose}")
    if options.resolution < 64 or (options.frame and options.frame[3] <= 0):
        parser.error("Use resolution >= 64 and positive frame width")
    options.out = options.out.resolve()
    options.out.mkdir(parents=True, exist_ok=True)
    item = bpy.data.objects[options.garment]
    if options.compare_rest and options.pose == "current":
        parser.error("Choose a named pose for rest comparison")
    profile = load_rig_profile(options.rig_profile, options.bones)
    if options.pose != "current":
        rig = find_armature(item)
        if not rig:
            parser.error("Named poses require an armature")
        ensure_pose_mode_eval(rig)
        if options.compare_rest:
            apply_pose(rig, poses["rest"], options.bones, profile=profile)
            rest, rest_keys = sample(item)
        apply_pose(rig, poses[options.pose], options.bones, profile=profile)
    for name, value in options.pose_key:
        key = item.data.shape_keys.key_blocks[name]
        key.value = float(value)
    mesh, keys = sample(item)
    if not mesh.faces:
        parser.error("No garment faces")
    report = inspect_mesh(mesh, options.part, find_defects=options.highlight_defects)
    report.update(keys=keys, folds=options.folds)
    if options.compare_rest:
        report.update(rest_keys=rest_keys, deformation=deformation(rest, mesh, options.part))
        rest.free()
    low, high = (Vector(fn(v.co[i] for v in mesh.verts) for i in range(3)) for fn in (min, max))
    frame = options.frame or [*((low + high) / 2), (high - low).length * 1.05]
    report.update(garment=item.name, pose=options.pose, frame=frame)
    write_json(options.out / f"{options.pose}.json", report)
    draw(mesh, report, options, front_axis=profile["front_axis"])
    mesh.free()


if __name__ == "__main__":
    main()
