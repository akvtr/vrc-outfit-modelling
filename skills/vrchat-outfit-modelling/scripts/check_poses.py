"""Pose the avatar, measure body poke-through and render each pose. Nothing is saved.

blender -b skinned.blend --factory-startup --python-exit-code 1 --python check_poses.py -- \
    --body Body_base --garment Shirt --out DIR [--show Shirt,Body_base] [--key-prefix Shirt_]
    [--keys Breasts_big,Waist_slim] [--hide Chest_2_OFF,Spine_1_OFF] [--bones "{}.{}"]

A body vertex counts as covered when cloth lies outside it at rest. In a pose it pokes through
when it is outside the nearest cloth face. Vertices near an opening are reported separately,
because skin leaving a sleeve or hem is not a defect. The test is approximate: read it with the images.
Rotations are about world axes, so bone roll does not matter. Avatars are assumed to be in T-pose, facing -Y.
"""
import argparse
import math
import os
import sys

import bpy
import numpy as np
from mathutils import Matrix, Vector
from mathutils.bvhtree import BVHTree

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from render_views import render_views  # noqa: E402

COVER_RANGE = 0.06
POKE_TOLERANCE = 0.0005
OPENING_RANGE = 0.012
MIN_FACING = 0.3
MOVED_DISTANCE = 1e-4

# bone -> (axis, degrees for the left side); paired bones mirror Y and Z rotations on the right.
POSES = {
    "rest": {},
    "arms_down": {"Shoulder": ("Y", 8), "UpperArm": ("Y", 62)},
    "arms_up": {"Shoulder": ("Y", -20), "UpperArm": ("Y", -50)},
    "arms_forward": {"Shoulder": ("Z", -12), "UpperArm": ("Z", -70)},
    "squat": {"UpperLeg": ("X", -95), "LowerLeg": ("X", 110), "Spine": ("X", 20), "UpperArm": ("Y", 50)},
    "twist": {"Spine": ("Z", 20), "Chest": ("Z", 20), "UpperArm": ("Y", 50)},
    "bend": {"Spine": ("X", 25), "Chest": ("X", 20), "UpperArm": ("Y", 40)},
}


def reset(armature):
    for bone in armature.pose.bones:
        bone.matrix_basis = Matrix.Identity(4)


def rotate(armature, name, axis, degrees):
    bone = armature.pose.bones[name]
    bpy.context.view_layer.update()
    world = armature.matrix_world @ bone.matrix
    pivot = Matrix.Translation(world.translation)
    turned = pivot @ Matrix.Rotation(math.radians(degrees), 4, axis) @ pivot.inverted() @ world
    bone.matrix = armature.matrix_world.inverted() @ turned
    bpy.context.view_layer.update()


def apply_pose(armature, pose, pattern):
    reset(armature)
    for name, (axis, degrees) in pose.items():
        if name in armature.pose.bones:
            rotate(armature, name, axis, degrees)
            continue
        for side, sign in (("L", 1), ("R", -1)):
            rotate(armature, pattern.format(name, side), axis, degrees if axis == "X" else degrees * sign)


def evaluated(item):
    graph = bpy.context.evaluated_depsgraph_get()
    copy = item.evaluated_get(graph)
    data = copy.to_mesh()
    points = np.array([item.matrix_world @ v.co for v in data.vertices])
    normals = np.array([(item.matrix_world.to_3x3() @ v.normal).normalized() for v in data.vertices])
    polygons = [tuple(p.vertices) for p in data.polygons]
    copy.to_mesh_clear()
    return points, normals, polygons


def outer_polygons(body, garment):
    """Indices of cloth faces that face away from the body at rest; turned-in hems do not."""
    points, _, polygons = evaluated(body)
    tree = BVHTree.FromPolygons([Vector(p) for p in points], polygons)
    cloth, _, faces = evaluated(garment)
    chosen = []
    for index, face in enumerate(faces):
        corners = [Vector(cloth[i]) for i in face]
        normal = (corners[1] - corners[0]).cross(corners[2] - corners[0])
        skin_normal = tree.find_nearest(sum(corners, Vector()) / len(corners))[1]
        if normal.length > 0 and normal.normalized().dot(skin_normal) > MIN_FACING:
            chosen.append(index)
    return chosen


def cloth_tree(item, outer):
    points, _, polygons = evaluated(item)
    return points, BVHTree.FromPolygons([Vector(p) for p in points], [polygons[i] for i in outer])


def opening_vertices(item):
    """Vertices where cloth turns under: the garment's open edges, plus the fold next to them."""
    count = {}
    for polygon in item.data.polygons:
        for key in polygon.edge_keys:
            count[key] = count.get(key, 0) + 1
    chosen = {v for key, n in count.items() if n == 1 for v in key}
    for _ in range(2):
        chosen |= {v for key in count if chosen & set(key) for v in key}
    return sorted(chosen)


def covered_vertices(body, garment, outer):
    points, normals, _ = evaluated(body)
    _, tree = cloth_tree(garment, outer)
    covered = []
    for index, (point, normal) in enumerate(zip(points, normals)):
        hit = tree.ray_cast(Vector(point) + Vector(normal) * 1e-4, Vector(normal), COVER_RANGE)
        if hit[0] is not None and hit[1].dot(Vector(normal)) > MIN_FACING:
            covered.append(index)
    return covered


def measure(body, garment, outer, covered, openings):
    points, _, _ = evaluated(body)
    cloth_points, tree = cloth_tree(garment, outer)
    edge = cloth_points[openings]
    inner, near_edge, worst, place = 0, 0, 0.0, None
    for index in covered:
        point = Vector(points[index])
        location, normal, _, _ = tree.find_nearest(point)
        depth = (point - location).dot(normal)
        if depth <= POKE_TOLERANCE:
            continue
        if np.linalg.norm(edge - points[index], axis=1).min() < OPENING_RANGE:
            near_edge += 1
            continue
        inner += 1
        if depth > worst:
            worst, place = depth, [round(c, 3) for c in point]
    return {"poke": inner, "near_opening": near_edge, "worst_mm": round(worst * 1000, 1), "at": place}


def moved_by(body, key):
    base = np.array([p.co for p in body.data.shape_keys.key_blocks[0].data])
    offset = np.linalg.norm(np.array([p.co for p in key.data]) - base, axis=1) * body.matrix_world.to_scale().x
    return offset > MOVED_DISTANCE


def report_hiding_keys(body, covered, marker):
    """Share of each hiding key's moved vertices that sit under cloth; 1.0 means safe to switch on."""
    blocks = body.data.shape_keys.key_blocks
    inside = np.zeros(len(body.data.vertices), dtype=bool)
    inside[covered] = True
    for key in blocks[1:]:
        if marker in key.name:
            moved = moved_by(body, key)
            if moved.any() and inside[moved].any():
                print("HIDE", key.name, "covered", round(float(inside[moved].mean()), 3), "of", int(moved.sum()))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--body", required=True)
    parser.add_argument("--garment", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--show", default="")
    parser.add_argument("--keys", default="")
    parser.add_argument("--key-prefix", default="")
    parser.add_argument("--hide", default="")
    parser.add_argument("--suggest-hide", default="", help="text shared by the body's hiding keys, e.g. _OFF")
    parser.add_argument("--bones", default="{}.{}")
    parser.add_argument("--no-render", action="store_true")
    parser.add_argument("--poses", default=",".join(POSES), help="subset, so runs can be split in parallel")
    options = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
    body, garment = bpy.data.objects[options.body], bpy.data.objects[options.garment]
    armature = garment.find_armature()
    shown = {n for n in options.show.split(",") if n}
    outer = outer_polygons(body, garment)
    covered, openings = covered_vertices(body, garment, outer), opening_vertices(garment)
    print("COVERED", len(covered))
    if options.suggest_hide:
        report_hiding_keys(body, covered, options.suggest_hide)
    body_keys = body.data.shape_keys.key_blocks if body.data.shape_keys else {}
    for name in (n for n in options.hide.split(",") if n):
        # Collapsed skin sits deep inside the body, where the nearest cloth face means nothing.
        hidden = moved_by(body, body_keys[name])
        covered = [index for index in covered if not hidden[index]]
        body_keys[name].value = 1

    def examine(label, view_names):
        print("POSE", label, measure(body, garment, outer, covered, openings))
        if not options.no_render:
            render_views(options.garment, options.out, label, shown, 1.6, 600, view_names)

    for label in (n for n in options.poses.split(",") if n):
        apply_pose(armature, POSES[label], options.bones)
        examine(label, ("front_quarter", "back"))
    for name in (n for n in options.keys.split(",") if n):
        pairs = (body_keys[name], garment.data.shape_keys.key_blocks[options.key_prefix + name])
        for key in pairs:
            key.value = 1
        for label in ("rest", "arms_down", "bend"):
            apply_pose(armature, POSES[label], options.bones)
            examine(f"{name}_{label}", ("front_quarter",) if label == "rest" else ())
        for key in pairs:
            key.value = 0


if __name__ == "__main__":
    main()
