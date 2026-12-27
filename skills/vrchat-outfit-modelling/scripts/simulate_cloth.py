"""Run headless Cloth Simulation in world metre scale and optionally preview Stage 3-A in a pose.

blender -b FILE.blend --factory-startup --disable-autoexec --python-exit-code 1 --python simulate_cloth.py -- \
    --body Body_base --garments Top,Jacket --out sim_3a.blend \
    [--colliders InnerMesh] [--preset cotton] [--presets cotton,denim] \
    [--sewing] [--sewing-force 5.0] [--pin-group Pin] [--frames 60] [--substeps 8] \
    [--collision-mm 2.0] [--no-self-collision] [--skip-sim] \
    [--pose-preview-dir DIR] [--preview-pose arms_down] [--preview-closeup none|armpit|hem|waist|x,y,z:scale] \
    [--rig-profile rig.json] [--bones "{}.{}"]

Avatars imported from Unity FBX often carry a 0.01 Armature scale, which breaks Blender's Cloth
physics. This script duplicates meshes into temporary metre-scale copies for simulation, simulates
--garments sequentially from inner to outer layer (freezing each simulated layer as a collider for
the next), and writes the settled geometry back to the Rest Pose objects without altering Rest Pose.

Uses the unified _rig.py pose library (fixing elbows_bent X-axis rotation and adding A-pose /
bone-mapping support via --rig-profile). Remember to remove temporary Pin groups before Stage 7
or rely on export_garment.py's non-deform cleanup.
"""
import argparse
import os
import sys

import bmesh
import bpy
import numpy as np
from mathutils import Matrix, Vector
from mathutils.bvhtree import BVHTree
from mathutils.interpolate import poly_3d_calc

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import configure_utf8_stdout, ensure_object_mode, find_armature, parse_list_arg  # noqa: E402
from _rig import ALL_POSES, apply_pose, load_rig_profile  # noqa: E402
from render_views import render_views  # noqa: E402

PRESETS = {
    "cotton": {"mass": 0.30, "tension": 15.0, "compression": 15.0, "shear": 5.0, "bending": 0.5,
               "tension_damp": 5.0, "compression_damp": 5.0, "shear_damp": 5.0, "bending_damp": 0.5},
    "denim": {"mass": 0.65, "tension": 40.0, "compression": 40.0, "shear": 20.0, "bending": 12.0,
              "tension_damp": 10.0, "compression_damp": 10.0, "shear_damp": 10.0, "bending_damp": 2.0},
    "silk": {"mass": 0.15, "tension": 8.0, "compression": 8.0, "shear": 2.0, "bending": 0.05,
             "tension_damp": 2.0, "compression_damp": 2.0, "shear_damp": 2.0, "bending_damp": 0.1},
    "pleat": {"mass": 0.35, "tension": 25.0, "compression": 25.0, "shear": 12.0, "bending": 8.0,
              "tension_damp": 8.0, "compression_damp": 8.0, "shear_damp": 8.0, "bending_damp": 1.5},
    "knit": {"mass": 0.35, "tension": 6.0, "compression": 6.0, "shear": 3.0, "bending": 0.3,
             "tension_damp": 5.0, "compression_damp": 5.0, "shear_damp": 5.0, "bending_damp": 0.5},
    "leather": {"mass": 0.80, "tension": 55.0, "compression": 55.0, "shear": 30.0, "bending": 20.0,
                "tension_damp": 15.0, "compression_damp": 15.0, "shear_damp": 15.0, "bending_damp": 4.0},
}

PREVIEW_POSES = {
    "arms_down": ALL_POSES["arms_down"],
    "a_pose": {"Shoulder": ("Y", 4), "UpperArm": ("Y", 35)},
    "elbows_bent": ALL_POSES["elbows_bent"],
    "squat": ALL_POSES["squat"],
    "sit": ALL_POSES["sit"],
}


def make_world_collider(source, collision_distance):
    """Build a metre-scale temporary collider so physics ignores a 0.01 Armature scale."""
    graph = bpy.context.evaluated_depsgraph_get()
    evaluated = source.evaluated_get(graph)
    mesh_data = bpy.data.meshes.new_from_object(evaluated)
    mesh_data.transform(source.matrix_world)
    obj = bpy.data.objects.new(f"__sim_col_{source.name}", mesh_data)
    bpy.context.scene.collection.objects.link(obj)
    obj.modifiers.new("Collision", "COLLISION")
    obj.collision.thickness_outer = collision_distance
    obj.collision.thickness_inner = collision_distance
    obj.collision.damping = 0.25
    obj.collision.cloth_friction = 15.0
    return obj


def count_self_intersections(item):
    mesh = bmesh.new()
    mesh.from_mesh(item.data)
    mesh.transform(item.matrix_world)
    tree = BVHTree.FromBMesh(mesh)
    verts = [{v.index for v in f.verts} for f in mesh.faces]
    hits = sum(1 for a, b in tree.overlap(tree) if a < b and not (verts[a] & verts[b]))
    mesh.free()
    return hits


def simulate_one(garment, preset_name, options, collision_distance):
    scene = bpy.context.scene
    preset = PRESETS[preset_name]
    sim = garment.copy()
    sim.data = garment.data.copy()
    sim.name = f"__sim_cloth_{garment.name}"
    sim.parent = None
    sim.modifiers.clear()
    sim.data.transform(garment.matrix_world)
    sim.matrix_world = Matrix.Identity(4)
    scene.collection.objects.link(sim)

    cloth = sim.modifiers.new("Cloth", "CLOTH")
    settings = cloth.settings
    settings.quality = options.substeps
    settings.mass = preset["mass"]
    settings.air_damping = 1.2
    settings.tension_stiffness = preset["tension"]
    settings.compression_stiffness = preset["compression"]
    settings.shear_stiffness = preset["shear"]
    settings.bending_stiffness = preset["bending"]
    settings.tension_damping = preset["tension_damp"]
    settings.compression_damping = preset["compression_damp"]
    settings.shear_damping = preset["shear_damp"]
    settings.bending_damping = preset["bending_damp"]
    if options.pin_group and options.pin_group in sim.vertex_groups:
        settings.vertex_group_mass = options.pin_group
        settings.pin_stiffness = 1.0
    if options.sewing:
        settings.use_sewing_springs = True
        settings.sewing_force_max = options.sewing_force

    col = cloth.collision_settings
    col.collision_quality = max(4, options.substeps // 2)
    col.use_collision = True
    col.distance_min = collision_distance
    col.use_self_collision = not options.no_self_collision
    col.self_distance_min = max(0.001, collision_distance * 0.75)
    col.self_friction = 5.0

    cloth.point_cache.frame_start = 1
    cloth.point_cache.frame_end = options.frames
    scene.frame_start = 1
    scene.frame_end = options.frames
    before = np.array([v.co for v in sim.data.vertices])

    for frame in range(1, options.frames + 1):
        scene.frame_set(frame)

    graph = bpy.context.evaluated_depsgraph_get()
    eval_obj = sim.evaluated_get(graph)
    eval_mesh = eval_obj.to_mesh()
    after = np.array([v.co for v in eval_mesh.vertices])
    eval_obj.to_mesh_clear()

    if len(after) != len(garment.data.vertices):
        raise RuntimeError(f"Simulated vertex count changed on {garment.name}: {len(after)} vs {len(garment.data.vertices)}")
    inverse = np.array(garment.matrix_world.inverted())
    local = after @ inverse[:3, :3].T + inverse[:3, 3]
    if garment.data.shape_keys:
        garment.data.shape_keys.key_blocks[0].data.foreach_set("co", local.ravel())
    garment.data.vertices.foreach_set("co", local.ravel())
    garment.data.update()

    moved_mm = float(np.linalg.norm(after - before, axis=1).max()) * 1000.0 if len(after) else 0.0
    self_hits = count_self_intersections(garment)
    bpy.data.objects.remove(sim, do_unlink=True)
    return moved_mm, self_hits


def quick_bind_preview(body, garments):
    """Temporary proximity skinning in memory only, so Stage 3-A can inspect posed drape."""
    armature = find_armature(body)
    if armature is None:
        raise RuntimeError(f"{body.name} has no Armature for pose preview")
    body_points = np.array([body.matrix_world @ v.co for v in body.data.vertices])
    body_polys = [tuple(p.vertices) for p in body.data.polygons]
    tree = BVHTree.FromPolygons([Vector(p) for p in body_points], body_polys)

    names = [g.name for g in body.vertex_groups
             if g.name in armature.data.bones and armature.data.bones[g.name].use_deform]
    column = {body.vertex_groups[name].index: i for i, name in enumerate(names)}
    source = np.zeros((len(body.data.vertices), len(names)))
    for vertex in body.data.vertices:
        for group in vertex.groups:
            if group.group in column:
                source[vertex.index, column[group.group]] = group.weight

    to_world = np.array(body.matrix_world)
    inverse = np.linalg.inv(to_world)
    for garment in garments:
        rest = np.array([garment.matrix_world @ v.co for v in garment.data.vertices])
        weights = np.zeros((len(rest), len(names)))
        for idx, pt in enumerate(rest):
            location, _, poly_idx, _ = tree.find_nearest(Vector(pt))
            corners = body_polys[poly_idx]
            factors = poly_3d_calc([Vector(body_points[c]) for c in corners], location)
            weights[idx] = np.average(source[list(corners)], axis=0, weights=factors)
        order = np.argsort(weights, axis=1)[:, ::-1]
        np.put_along_axis(weights, order[:, 4:], 0, axis=1)
        total = weights.sum(axis=1, keepdims=True)
        weights = np.divide(weights, total, out=np.zeros_like(weights), where=total > 0)

        local = rest @ inverse[:3, :3].T + inverse[:3, 3]
        garment.data.vertices.foreach_set("co", local.ravel())
        garment.data.update()
        garment.parent = armature
        garment.matrix_parent_inverse = body.matrix_parent_inverse
        garment.matrix_basis = body.matrix_basis
        garment.vertex_groups.clear()
        for col_idx, name in enumerate(names):
            used = np.nonzero(weights[:, col_idx] > 0.01)[0]
            if len(used):
                group = garment.vertex_groups.new(name=name)
                for vi in used:
                    group.add([int(vi)], float(weights[vi, col_idx]), "REPLACE")
        garment.modifiers.clear()
        garment.modifiers.new("Armature", "ARMATURE").object = armature
    return armature


def main():
    configure_utf8_stdout()
    ensure_object_mode()
    parser = argparse.ArgumentParser()
    parser.add_argument("--body", required=True)
    parser.add_argument("--garment", help="Single garment object (alias for --garments)")
    parser.add_argument("--garments", help="Comma-separated garment objects, ordered inner to outer")
    parser.add_argument("--out", help="Output .blend path (required unless --skip-sim)")
    parser.add_argument("--colliders", default="", help="Extra static collider meshes")
    parser.add_argument("--preset", choices=PRESETS, default="cotton")
    parser.add_argument("--presets", default="", help="Comma-separated per-garment presets")
    parser.add_argument("--sewing", action="store_true", help="Enable Blender sewing springs on loose edges")
    parser.add_argument("--sewing-force", type=float, default=5.0)
    parser.add_argument("--pin-group", default="Pin")
    parser.add_argument("--frames", type=int, default=60)
    parser.add_argument("--substeps", type=int, default=8)
    parser.add_argument("--collision-mm", type=float, default=2.0)
    parser.add_argument("--no-self-collision", action="store_true")
    parser.add_argument("--skip-sim", action="store_true", help="Skip cloth sim and only render --pose-preview-dir")
    parser.add_argument("--pose-preview-dir", help="Render a temporary quick-bound posed clay preview into DIR")
    parser.add_argument("--preview-pose", choices=PREVIEW_POSES, default="arms_down")
    parser.add_argument("--preview-closeup", default="none",
                        help="Optional closeup preset (collar|chest|armpit|waist|hem|x,y,z:scale) or 'none'")
    parser.add_argument("--rig-profile", help="Rig profile JSON from measure_avatar.py --rig-profile-out")
    parser.add_argument("--bones", default="{}.{}")
    options = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])

    names = parse_list_arg(options.garments or options.garment)
    if not names:
        parser.error("provide --garments or --garment")
    if not options.skip_sim and not options.out:
        parser.error("--out is required unless --skip-sim is set")

    body = bpy.data.objects[options.body]
    garments = [bpy.data.objects[n] for n in names]
    preset_list = parse_list_arg(options.presets) or [options.preset] * len(garments)
    if len(preset_list) == 1 and len(garments) > 1:
        preset_list = preset_list * len(garments)
    if len(preset_list) != len(garments):
        parser.error("--presets count must match --garments")
    for p in preset_list:
        if p not in PRESETS:
            parser.error(f"unknown preset {p!r}; choose from {list(PRESETS)}")

    if not options.skip_sim:
        collision_distance = options.collision_mm / 1000.0
        extra_cols = [bpy.data.objects[n] for n in parse_list_arg(options.colliders)]
        temp_colliders = [make_world_collider(obj, collision_distance) for obj in [body] + extra_cols]
        try:
            for garment, preset_name in zip(garments, preset_list):
                moved_mm, self_hits = simulate_one(garment, preset_name, options, collision_distance)
                print("SIM", garment.name, "preset", preset_name, "max_move_mm", round(moved_mm, 1),
                      "self_intersections", self_hits)
                temp_colliders.append(make_world_collider(garment, collision_distance))
        finally:
            for obj in temp_colliders:
                bpy.data.objects.remove(obj, do_unlink=True)
            bpy.context.scene.frame_set(1)
        out_path = os.path.abspath(options.out)
        bpy.ops.wm.save_as_mainfile(filepath=out_path)
        print("SAVED", out_path)

    if options.pose_preview_dir:
        preview_dir = os.path.abspath(options.pose_preview_dir)
        os.makedirs(preview_dir, exist_ok=True)
        profile = load_rig_profile(options.rig_profile, options.bones)
        armature = quick_bind_preview(body, garments)
        missing = apply_pose(armature, PREVIEW_POSES[options.preview_pose], options.bones, profile=profile)
        if missing:
            print("POSE_MISSING_BONES", options.preview_pose, sorted(set(missing)))
        shown = set(names) | {body.name}
        paths = render_views(names, preview_dir, f"preview3a_{options.preview_pose}",
                             shown, 1.45, 900, ("front", "front_quarter", "side", "back"),
                             body_name=body.name, front_axis=profile["front_axis"])
        close = []
        if options.preview_closeup and options.preview_closeup.lower() != "none":
            close = render_views(names, preview_dir, f"preview3a_{options.preview_pose}_{options.preview_closeup.split(':')[0]}",
                                 shown, 1.35, 900, ("front_quarter", "side"),
                                 closeup=options.preview_closeup, body_name=body.name,
                                 front_axis=profile["front_axis"])
        print("POSE_PREVIEW", options.preview_pose, paths + close)


if __name__ == "__main__":
    main()
