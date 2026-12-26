"""Inspect a garment in isolation, without saving the input file.

blender -b FILE.blend --factory-startup --python-exit-code 1 -P diagnose_topology.py -- \
    --garment Jacket --out DIR [--pose arms_down] [--pose-file poses.json] [--bones "{}.{}"] [--part uv_part] \
    [--resolution 1400] [--frame X Y Z WIDTH] [--folds] [--compare-rest] [--pose-key NAME VALUE] ...

--folds marks signed bends of at least 12 degrees. --compare-rest requires a
named pose and stable evaluated indices. It replaces orange aspect warnings
with blue compression, red extension or violet for both. Repeat --pose-key
to set garment keys after the rest sample. Start with corrections at zero.

Default: evaluate the current pose, modifiers and Shape Keys. Named check_poses
poses reset the armature only. The optional INT FACE attribute groups panels
for shared vertex/edge counts. Frame values are world metres. Outputs are
POSE.json and POSE_VIEW.png. Use separate directories for different trials.
"""
import argparse
import json
import math
import sys
from collections import Counter, defaultdict
from pathlib import Path

import bmesh
import bpy
from mathutils import Vector

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_mesh import is_stretched, part_numbers
from check_poses import apply_pose, load_poses
from render_views import VIEW_ANGLES


def inspect(mesh, part):
    mesh.normal_update()
    ids = part_numbers(mesh)
    layer = mesh.faces.layers.int.get(part)
    if layer is None and part != "uv_part":
        raise ValueError(f"Missing INT FACE attribute: {part}")
    groups = defaultdict(Counter)
    shared = defaultdict(Counter)
    stretched = set()
    for face in mesh.faces:
        group = groups[ids[face.verts[0].index]]
        group["faces"] += 1
        group["triangles"] += len(face.verts) - 2
        is_bad = is_stretched(face)
        group["stretched_faces"] += int(is_bad)
        if is_bad:
            stretched.add(face.index)
        group["boundary_edges"] += sum(edge.is_boundary for edge in face.edges)
        if layer is not None:
            group[f"{part}={face[layer]}"] += 1
    if layer is not None:
        # A point contact alone cannot hold a sewn seam together.
        for elements, key in ((mesh.verts, "vertices"), (mesh.edges, "edges")):
            for element in elements:
                labels = sorted({face[layer] for face in element.link_faces})
                for i, a in enumerate(labels):
                    for b in labels[i + 1:]:
                        shared[f"{a},{b}"][key] += 1
    return dict(components=groups, shared=shared, attribute=part if layer is not None else None,
                stretched_faces=sorted(stretched), boundary_edges=sum(e.is_boundary for e in mesh.edges))


def sample(item):
    bpy.context.view_layer.update()
    evaluated = item.evaluated_get(bpy.context.evaluated_depsgraph_get())
    mesh = bmesh.new()
    mesh.from_mesh(evaluated.data)
    mesh.transform(evaluated.matrix_world)
    keys = evaluated.data.shape_keys or item.data.shape_keys
    return mesh, {k.name: k.value for k in keys.key_blocks if k.value} if keys else {}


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
        # Screening thresholds only. Check intended pleats against the silhouette.
        compressed = min(ratios) < .70 or scale < .50
        extended = max(ratios) > 1.30
        if compressed or extended:
            changes[b.index] = dict(part=b[layer] if layer is not None else None,
                                    minimum=min(ratios), maximum=max(ratios), area_ratio=scale,
                                    compressed=compressed, extended=extended,
                                    center=list(b.calc_center_median()))
    counts = {key: sum(hit[key] for hit in changes.values()) for key in ("compressed", "extended")}
    return dict(flagged=changes, unmeasured=skipped, faces=len(mesh.faces), counts=counts)


def draw(mesh, report, options):
    # A separate scene excludes the avatar, original lights and scene compositor.
    scene = bpy.data.scenes.new("Topology")
    scene.render.engine = "BLENDER_WORKBENCH"
    scene.display.shading.color_type = "MATERIAL"
    scene.display.shading.light = "FLAT"
    scene.view_settings.view_transform = "Standard"
    scene.world = bpy.data.worlds.new("Neutral")
    scene.world.color = (.85, .85, .85)
    scene.render.resolution_x = scene.render.resolution_y = options.resolution
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    surface = bpy.data.meshes.new("Cloth")
    bad = set(report["stretched_faces"])
    for face in mesh.faces:
        face.material_index = int(face.index in bad)
        if options.compare_rest:
            hit = report["deformation"]["flagged"].get(face.index)
            face.material_index = (1 + hit["compressed"] + 2 * hit["extended"]) if hit else 0
    mesh.to_mesh(surface)
    scene.collection.objects.link(bpy.data.objects.new("Cloth", surface))
    for name, color in [("Cloth", (.55, .68, .8)), ("Stretch", (1, .13, .01)),
                        ("Compressed", (.01, .18, 1)), ("Extended", (1, .02, .01)),
                        ("Both", (.55, .01, .9))]:
        mat = bpy.data.materials.new(name)
        mat.diffuse_color = (*color, 1)
        surface.materials.append(mat)
    center = Vector(report["frame"][:3])
    width = report["frame"][3]
    buckets = defaultdict(list)
    for edge in mesh.edges:
        kind = int(edge.is_boundary)
        if options.folds and edge.is_contiguous:
            angle = edge.calc_face_angle_signed(0)
            if abs(angle) >= math.radians(12):
                kind = 2 if angle > 0 else 3
        buckets[kind].append(edge)
    colors = [(.02, .03, .06), (.92, .01, .2), (0, .65, .42), (.56, .02, .88)]
    for kind, edges in buckets.items():
        color = colors[kind]
        lines = bpy.data.curves.new("Edges", "CURVE")
        lines.dimensions = "3D"
        lines.bevel_depth = width / options.resolution * (1.6 if kind else .55)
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
    for view, degrees in VIEW_ANGLES.items():
        a = math.radians(degrees)
        scene.camera.location = center + 5 * Vector((math.sin(a), -math.cos(a), 0))
        scene.camera.rotation_euler = (math.pi / 2, 0, a)
        scene.render.filepath = str(options.out / f"{options.pose}_{view}.png")
        bpy.ops.render.render(scene=scene.name, write_still=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--garment", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--pose", default="current")
    parser.add_argument("--pose-file", help="Additional named poses in check_poses JSON format")
    parser.add_argument("--bones", default="{}.{}")
    parser.add_argument("--part", default="uv_part")
    parser.add_argument("--resolution", type=int, default=1400)
    parser.add_argument("--frame", nargs=4, type=float)
    parser.add_argument("--folds", action="store_true")
    parser.add_argument("--compare-rest", action="store_true")
    parser.add_argument("--pose-key", nargs=2, action="append", default=[])
    options = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
    poses = load_poses(options.pose_file)
    if options.pose != "current" and options.pose not in poses:
        parser.error(f"Unknown pose: {options.pose}")
    if options.resolution < 64 or (options.frame and options.frame[3] <= 0):
        parser.error("Use resolution >= 64 and positive frame width")
    options.out = options.out.resolve()
    options.out.mkdir(parents=True, exist_ok=True)
    item = bpy.data.objects[options.garment]
    if options.compare_rest and options.pose == "current":
        parser.error("Choose a named pose for rest comparison")
    if options.pose != "current":
        rig = item.find_armature()
        if not rig:
            parser.error("Named poses require an armature")
        if options.compare_rest:
            apply_pose(rig, poses["rest"], options.bones)
            rest, rest_keys = sample(item)
        apply_pose(rig, poses[options.pose], options.bones)
    for name, value in options.pose_key:
        key = item.data.shape_keys.key_blocks[name]
        key.value = float(value)
    mesh, keys = sample(item)
    if not mesh.faces:
        parser.error("No garment faces")
    report = inspect(mesh, options.part)
    report.update(keys=keys, folds=options.folds)
    if options.compare_rest:
        report.update(rest_keys=rest_keys, deformation=deformation(rest, mesh, options.part))
        rest.free()
    low, high = (Vector(fn(v.co[i] for v in mesh.verts) for i in range(3)) for fn in (min, max))
    frame = options.frame or [*((low + high) / 2), (high - low).length * 1.05]
    report.update(garment=item.name, pose=options.pose, frame=frame)
    (options.out / f"{options.pose}.json").write_text(json.dumps(report, indent=2), encoding="utf8")
    draw(mesh, report, options)
    mesh.free()


if __name__ == "__main__":
    main()
