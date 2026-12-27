"""Inspect a garment or 3D mesh in isolation (boundaries, aspect distortion, folds, pose deformation,
weight heatmaps/health overlays, and mesh defects), without saving the input file.

blender -b FILE.blend --factory-startup --disable-autoexec --python-exit-code 1 -P diagnose_topology.py -- \
    --garment Jacket --out DIR [--pose arms_down] [--pose-file poses.json] [--rig-profile rig.json] \
    [--bones "{}.{}"] [--part uv_part] [--resolution 1400] [--frame X Y Z WIDTH] \
    [--folds] [--compare-rest] [--highlight-defects] [--weights] [--weight-bone UpperArm.L] \
    [--pose-key NAME VALUE] ...

--folds marks signed bends of at least 12 degrees (green convex, purple concave).
--compare-rest requires a named pose and stable evaluated indices; it highlights blue compression,
red extension, and violet for both.
--highlight-defects marks self-intersecting faces, N-gons, and non-manifold/wire edges in magenta/yellow
and records their world coordinates in POSE.json for immediate triage.
--weights renders 6-angle dominant-bone color blends (POSE_weights_bones_*.png) and weight health
overlays (POSE_weights_health_*.png: red=hard defect, magenta=opposite-side bleed, orange=asymmetric,
yellow=4-bone cap, cyan=single-bone rigid).
--weight-bone NAME renders a classic blue-cyan-green-yellow-red weight heatmap for one deform bone.
"""
import argparse
import colorsys
import json
import math
import os
import re
import sys
from collections import Counter, defaultdict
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
    configure_utf8_stdout,
    ensure_object_mode,
    ensure_pose_mode_eval,
    find_armature,
    is_stretched,
    part_numbers,
    write_json,
)
from _rig import ALL_POSES, CORE_POSES, FRONT_TO_YAW_DEG, apply_pose, load_poses, load_rig_profile, mirror_bone_name  # noqa: E402
from check_mesh import analyze_weights  # noqa: E402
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


def _heatmap_rgb(weight):
    """Standard Weight Paint color ramp: 0=blue, 0.25=cyan, 0.5=green, 0.75=yellow, 1.0=red."""
    w = max(0.0, min(1.0, float(weight)))
    stops = (
        (0.00, (0.06, 0.10, 0.52)),
        (0.25, (0.04, 0.72, 0.86)),
        (0.50, (0.12, 0.84, 0.22)),
        (0.75, (0.98, 0.86, 0.08)),
        (1.00, (0.96, 0.10, 0.06)),
    )
    for (t0, c0), (t1, c1) in zip(stops, stops[1:]):
        if w <= t1:
            u = (w - t0) / max(t1 - t0, 1e-9)
            return tuple(c0[k] * (1.0 - u) + c1[k] * u for k in range(3))
    return stops[-1][1]


def _build_bone_palette(bone_names):
    """Assign maximally distinct hues (golden-angle spacing) with L/R mirror pairing."""
    keys = []
    seen = set()
    for name in sorted(bone_names):
        side, mirrored = mirror_bone_name(name)
        key = min(name, mirrored) if side else name
        if key not in seen:
            seen.add(key)
            keys.append(key)
    key_hue = {key: (idx * 0.61803398875 + 0.08) % 1.0 for idx, key in enumerate(keys)}
    palette = {}
    for name in bone_names:
        side, mirrored = mirror_bone_name(name)
        key = min(name, mirrored) if side else name
        hue = key_hue[key]
        sat = 0.78 if side != "R" else 0.58
        val = 0.90 if side != "R" else 0.74
        palette[name] = np.array(colorsys.hsv_to_rgb(hue, sat, val), dtype=np.float32)
    return palette


def compute_weight_colors(item, bone_name=None):
    """Build per-vertex RGBA arrays for weight health, dominant-bone blend, and optional single-bone heatmap."""
    armature = find_armature(item)
    if armature is None:
        raise ValueError(f"{item.name} has no Armature for weight visualization")
    deform = {b.name for b in armature.data.bones if b.use_deform}
    gnames = {g.index: g.name for g in item.vertex_groups}
    n = len(item.data.vertices)
    world_pts = [item.matrix_world @ v.co for v in item.data.vertices]
    vert_weights = []
    for v in item.data.vertices:
        wmap = {}
        for g in v.groups:
            name = gnames.get(g.group)
            if name in deform and g.weight > 1e-4:
                wmap[name] = g.weight
        vert_weights.append(wmap)

    if bone_name is not None:
        heat = np.zeros((n, 4), dtype=np.float32)
        for i, wmap in enumerate(vert_weights):
            r, g, b = _heatmap_rgb(wmap.get(bone_name, 0.0))
            heat[i] = (r, g, b, 1.0)
        return {"bone_heat": heat}

    # Build mirror partner lookup to color L/R asymmetry directly on the mesh.
    kd = KDTree(n)
    for i, p in enumerate(world_pts):
        kd.insert(p, i)
    kd.balance()
    asym_verts = set()
    for i, p in enumerate(world_pts):
        if p.x <= 0.004:
            continue
        _, j, dist = kd.find(Vector((-p.x, p.y, p.z)))
        if dist > 0.004:
            continue
        mapped = {}
        for bname, val in vert_weights[i].items():
            _, mirrored = mirror_bone_name(bname)
            mapped[mirrored] = mapped.get(mirrored, 0.0) + val
        diff = 0.5 * sum(abs(mapped.get(k, 0.0) - vert_weights[j].get(k, 0.0))
                         for k in mapped.keys() | vert_weights[j].keys())
        if diff > 0.10:
            asym_verts.add(i)
            asym_verts.add(j)

    used_bones = {b for wmap in vert_weights for b in wmap}
    bone_palette = _build_bone_palette(used_bones)
    bones_rgba = np.zeros((n, 4), dtype=np.float32)
    health_rgba = np.zeros((n, 4), dtype=np.float32)
    for i, wmap in enumerate(vert_weights):
        if not wmap:
            bones_rgba[i] = (0.98, 0.06, 0.06, 1.0)
            health_rgba[i] = (0.98, 0.06, 0.06, 1.0)
            continue
        total = sum(wmap.values())
        rgb = np.zeros(3, dtype=np.float32)
        bleed = False
        x = world_pts[i].x
        wrong_side = ("R" if x > 0 else "L") if abs(x) > 0.012 else None
        for bname, val in wmap.items():
            rgb += bone_palette[bname] * float(val / max(total, 1e-8))
            if wrong_side:
                side, _ = mirror_bone_name(bname)
                if side == wrong_side and val >= 0.02:
                    bleed = True
        bones_rgba[i] = (float(rgb[0]), float(rgb[1]), float(rgb[2]), 1.0)

        if len(wmap) > 4 or abs(total - 1.0) > 0.01:
            health_rgba[i] = (0.98, 0.06, 0.06, 1.0)  # Hard defect: >4 bones or unnormalized
        elif bleed:
            health_rgba[i] = (0.95, 0.05, 0.85, 1.0)  # Opposite-side bone bleed
        elif i in asym_verts:
            health_rgba[i] = (1.00, 0.48, 0.06, 1.0)  # L/R asymmetric pair
        elif len(wmap) == 4:
            health_rgba[i] = (0.98, 0.84, 0.12, 1.0)  # At 4-bone Unity cap
        elif len(wmap) == 1:
            health_rgba[i] = (0.15, 0.78, 0.90, 1.0)  # Rigid single-bone 1.0
        else:
            health_rgba[i] = (0.76, 0.78, 0.80, 1.0)  # Clean multi-bone blend
    return {"weights_bones": bones_rgba, "weights_health": health_rgba}


def draw_vertex_colors(mesh, rgba_by_vert, frame, out_dir, file_prefix, resolution, front_axis="-Y"):
    """Render 6-angle Workbench vertex-color diagnostic maps with subtle wireframe edges."""
    scene = bpy.data.scenes.new(f"WeightVis_{file_prefix}")
    scene.render.engine = "BLENDER_WORKBENCH"
    scene.display.shading.color_type = "VERTEX"
    scene.display.shading.light = "FLAT"
    scene.view_settings.view_transform = "Standard"
    scene.world = bpy.data.worlds.new("Neutral")
    scene.world.color = (0.85, 0.85, 0.85)
    scene.render.resolution_x = scene.render.resolution_y = resolution
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"

    surface = bpy.data.meshes.new("WeightCloth")
    mesh.to_mesh(surface)
    attr = surface.color_attributes.new(name="WeightVis", type="FLOAT_COLOR", domain="POINT")
    surface.color_attributes.active_color = attr
    surface.color_attributes.render_color_index = 0
    attr.data.foreach_set("color", rgba_by_vert.ravel())
    scene.collection.objects.link(bpy.data.objects.new("WeightCloth", surface))

    center = Vector(frame[:3])
    width = frame[3]
    lines = bpy.data.curves.new("WireEdges", "CURVE")
    lines.dimensions = "3D"
    lines.bevel_depth = width / resolution * 0.45
    lines.bevel_resolution = 0
    for edge in mesh.edges:
        spline = lines.splines.new("POLY")
        spline.points.add(1)
        for point, vertex in zip(spline.points, edge.verts):
            point.co = (*vertex.co, 1)
    # Convert beveled wire curve to a mesh with dark vertex colors so Workbench VERTEX shading draws crisp dark lines.
    tmp_curve_obj = bpy.data.objects.new("WireTmp", lines)
    scene.collection.objects.link(tmp_curve_obj)
    # Evaluate inside the target scene so curve bevel geometry is generated cleanly.
    prev_scene = bpy.context.window.scene if bpy.context.window else None
    if bpy.context.window:
        bpy.context.window.scene = scene
    wire_mesh = bpy.data.meshes.new_from_object(tmp_curve_obj.evaluated_get(bpy.context.evaluated_depsgraph_get()))
    scene.collection.objects.unlink(tmp_curve_obj)
    bpy.data.objects.remove(tmp_curve_obj)
    w_attr = wire_mesh.color_attributes.new(name="WeightVis", type="FLOAT_COLOR", domain="POINT")
    wire_mesh.color_attributes.active_color = w_attr
    wire_mesh.color_attributes.render_color_index = 0
    if len(wire_mesh.vertices):
        dark = np.tile(np.array((0.06, 0.07, 0.10, 1.0), dtype=np.float32), len(wire_mesh.vertices))
        w_attr.data.foreach_set("color", dark)
    scene.collection.objects.link(bpy.data.objects.new("WireLines", wire_mesh))
    if prev_scene is not None and bpy.context.window:
        bpy.context.window.scene = prev_scene

    camera = bpy.data.cameras.new("Camera")
    camera.type, camera.ortho_scale = "ORTHO", width
    scene.camera = bpy.data.objects.new("View", camera)
    scene.collection.objects.link(scene.camera)
    yaw_offset = FRONT_TO_YAW_DEG.get(front_axis, 0.0)
    for view, degrees in VIEW_ANGLES.items():
        a = math.radians(degrees + yaw_offset)
        scene.camera.location = center + 5 * Vector((math.sin(a), -math.cos(a), 0))
        scene.camera.rotation_euler = (math.pi / 2, 0, a)
        scene.render.filepath = str(out_dir / f"{file_prefix}_{view}.png")
        bpy.ops.render.render(scene=scene.name, write_still=True)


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
    parser.add_argument("--weights", action="store_true",
                        help="Render 6-angle dominant-bone color blend and weight health defect overlays")
    parser.add_argument("--weight-bone", default="",
                        help="Render 6-angle blue-to-red weight heatmap for one specific deform bone")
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
    if options.weights or options.weight_bone:
        if len(mesh.verts) != len(item.data.vertices):
            raise ValueError(f"Weight visualization requires unchanged vertex count on {item.name} "
                             "(apply generative modifiers before Stage 5)")
        report["weights"] = analyze_weights(item)
    write_json(options.out / f"{options.pose}.json", report)
    draw(mesh, report, options, front_axis=profile["front_axis"])
    if options.weights:
        vis_maps = compute_weight_colors(item, bone_name=None)
        for tag, rgba in vis_maps.items():
            draw_vertex_colors(mesh, rgba, frame, options.out, f"{options.pose}_{tag}",
                               options.resolution, front_axis=profile["front_axis"])
    if options.weight_bone:
        vis_bone = compute_weight_colors(item, bone_name=options.weight_bone)["bone_heat"]
        safe_bone = re.sub(r"[^A-Za-z0-9._-]+", "_", options.weight_bone)
        draw_vertex_colors(mesh, vis_bone, frame, options.out, f"{options.pose}_wbone_{safe_bone}",
                           options.resolution, front_axis=profile["front_axis"])
    mesh.free()


if __name__ == "__main__":
    main()
