"""Pose the avatar, measure body poke-through and render each pose. Nothing is saved.

blender -b skinned.blend --factory-startup --python-exit-code 1 --python check_poses.py -- \
    --body Body_base --garment Shirt --out DIR [--show Shirt,Body_base] [--key-prefix Shirt_]
    [--keys Breasts_big,Waist_slim] [--hide Chest_2_OFF,Spine_1_OFF] [--bones "{}.{}"]
    [--separate-faces part:2,3] [--coverage-group UnderShirt] [--show-prefix Jacket=Jacket_] [--layers Jacket,Belt]

--poses selects labels for both the baseline and each individual key at 1. An empty list skips
the baseline and runs all seven poses per key. --no-render skips front-quarter and back images.
List every visible mesh with --show. Other shown meshes follow --key-prefix, falling back to the
unprefixed key. Repeat --show-prefix OBJECT=PREFIX for different key names. Check UNSYNCED lines.
--coverage-group names a body vertex group expected to lie under this garment. Positive weights
count as expected. UNMEASURED lists sample missed indices before --hide, independent of poke counts.
INTERSECTIONS counts candidate body/garment face pairs, including hems and untracked skin but
excluding body faces touching --hide vertices. --layers tests the target against each listed mesh
from --show. LAYER pairs include intentional attachments. Inspect contact visually.

--separate-faces takes a garment INT attribute on the FACE domain and comma-separated values.
Tag the entire loose part, including trims, before posing. Keep mesh topology and face order fixed.
The first rest hit assigns each skin vertex to either POSE (main) or SEPARATE (loose) for all poses.
HIDE suggestions use only the main region. COVERED counts precede --hide. A region with no coverage
cannot be tested. Inspect both regions in Play Mode: Blender does not simulate PhysBones.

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
    points = np.array([copy.matrix_world @ v.co for v in data.vertices])
    normal_matrix = copy.matrix_world.to_3x3().inverted().transposed()
    normals = np.array([(normal_matrix @ v.normal).normalized() for v in data.vertices])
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


def separate_faces(garment, spec):
    name, _, values = spec.partition(":")
    attr = garment.data.attributes.get(name)
    if not attr or attr.domain != "FACE" or attr.data_type != "INT":
        raise ValueError(f"Expected a FACE/INT attribute on the garment: {name!r}")
    wanted = {int(value) for value in values.split(",")}
    actual = {entry.value for entry in attr.data}
    if wanted - actual:
        raise ValueError(f"Unknown values for {name}: {sorted(wanted - actual)}")
    if evaluated(garment)[2] != [tuple(face.vertices) for face in garment.data.polygons]:
        raise ValueError("Face selection requires unchanged garment topology and face order")
    return {i for i, entry in enumerate(attr.data) if entry.value in wanted}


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


def covered_vertices(body, garment, outer, separate):
    points, normals, _ = evaluated(body)
    cloth, _, polygons = evaluated(garment)
    tree = BVHTree.FromPolygons([Vector(p) for p in cloth], [polygons[i] for i in outer])
    covered = {"POSE": [], "SEPARATE": []}
    for index, (point, normal) in enumerate(zip(points, normals)):
        hit = tree.ray_cast(Vector(point) + Vector(normal) * 1e-4, Vector(normal), COVER_RANGE)
        if hit[0] is not None and hit[1].dot(Vector(normal)) > MIN_FACING:
            # A passing sleeve must not replace the torso's nearest surface when the arm lowers.
            region = "SEPARATE" if outer[hit[2]] in separate else "POSE"
            covered[region].append(index)
    return covered


def measure(points, cloth_points, polygons, outer, covered, openings):
    tree = BVHTree.FromPolygons([Vector(p) for p in cloth_points], [polygons[i] for i in outer])
    edge = cloth_points[openings]
    inner, near_edge, worst, place = 0, 0, 0.0, None
    for index in covered:
        point = Vector(points[index])
        location, normal, _, _ = tree.find_nearest(point)
        depth = (point - location).dot(normal)
        if depth <= POKE_TOLERANCE:
            continue
        if len(edge) and np.linalg.norm(edge - points[index], axis=1).min() < OPENING_RANGE:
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


def report_coverage(body, group_name, covered):
    group = body.vertex_groups[group_name]
    expected = {v.index for v in body.data.vertices
                if any(g.group == group.index and g.weight > 0 for g in v.groups)}
    if not expected:
        raise ValueError(f"Empty coverage group: {group_name}")
    missed = expected.difference(*covered.values())
    print("EXPECTED", group_name, len(expected), "UNMEASURED", len(missed), "sample", sorted(missed)[:10])


def shape_keys_for_pose(body, garment, shown, name, prefix, overrides):
    keys = [body.data.shape_keys.key_blocks[name], garment.data.shape_keys.key_blocks[prefix + name]]
    for other_name in sorted(shown - {body.name, garment.name}):
        item = bpy.data.objects[other_name]
        if item.type != "MESH":
            continue
        blocks = item.data.shape_keys.key_blocks if item.data.shape_keys else {}
        key = blocks.get(overrides.get(other_name, prefix) + name)
        if key is None and other_name not in overrides:
            key = blocks.get(name)
        if key is None:
            print("UNSYNCED", other_name, name)
        else:
            keys.append(key)
    return keys


def report_hiding_keys(body, covered, marker):
    """Share of moved vertices under the main cloth. Even full coverage needs visual confirmation."""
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
    parser.add_argument("--show-prefix", action="append", default=[], metavar="OBJECT=PREFIX")
    parser.add_argument("--coverage-group")
    parser.add_argument("--layers", default="")
    parser.add_argument("--hide", default="")
    parser.add_argument("--suggest-hide", default="", help="text shared by the body's hiding keys, e.g. _OFF")
    parser.add_argument("--separate-faces", metavar="ATTRIBUTE:ID,ID")
    parser.add_argument("--bones", default="{}.{}")
    parser.add_argument("--no-render", action="store_true")
    parser.add_argument("--poses", default=",".join(POSES), help="subset, so runs can be split in parallel")
    options = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
    body, garment = bpy.data.objects[options.body], bpy.data.objects[options.garment]
    armature = garment.find_armature()
    shown = {n for n in options.show.split(",") if n}
    layers = {n for n in options.layers.split(",") if n}
    if not layers <= shown - {body.name, garment.name} or any(bpy.data.objects[n].type != "MESH" for n in layers):
        parser.error("--layers must name other meshes listed in --show")
    overrides = {}
    for spec in options.show_prefix:
        obj, sep, prefix = spec.partition("=")
        if not sep or obj not in shown - {body.name, garment.name}:
            parser.error("--show-prefix requires another shown object and its prefix: OBJECT=PREFIX")
        overrides[obj] = prefix
    poses = [n for n in options.poses.split(",") if n]
    if set(poses) - POSES.keys():
        parser.error(f"Unknown pose. Choose from {', '.join(POSES)}")
    # Coverage must come from the neutral pose, even if the file was saved mid-preview.
    reset(armature)
    bpy.context.view_layer.update()
    for item in (body, garment):
        if evaluated(item)[2] != [tuple(face.vertices) for face in item.data.polygons]:
            raise ValueError(f"Measurement requires unchanged topology and face order: {item.name}")
    outer = outer_polygons(body, garment)
    separate = separate_faces(garment, options.separate_faces) if options.separate_faces else set()
    regions = {"POSE": [i for i in outer if i not in separate]}
    if separate:
        regions["SEPARATE"] = [i for i in outer if i in separate]
    if not all(regions.values()):
        raise ValueError("Each measurement region needs outward-facing cloth faces")
    covered = covered_vertices(body, garment, outer, separate)
    print("COVERED", len(covered["POSE"]))
    if options.coverage_group:
        report_coverage(body, options.coverage_group, covered)
    openings = {"POSE": opening_vertices(garment)}
    if separate:
        print("SEPARATE COVERED", len(covered["SEPARATE"]))
        # Use real openings only. A boundary between regions is not an opening in the cloth.
        edges = set(openings["POSE"])
        region_vertices = {region: set() for region in regions}
        for face in garment.data.polygons:
            region = "SEPARATE" if face.index in separate else "POSE"
            region_vertices[region].update(face.vertices)
        openings = {region: sorted(edges & vertices) for region, vertices in region_vertices.items()}
    if options.suggest_hide:
        report_hiding_keys(body, covered["POSE"], options.suggest_hide)
    body_keys = body.data.shape_keys.key_blocks if body.data.shape_keys else {}
    hidden = np.zeros(len(body.data.vertices), dtype=bool)
    for name in (n for n in options.hide.split(",") if n):
        # Collapsed skin sits deep inside the body, where the nearest cloth face means nothing.
        hidden |= moved_by(body, body_keys[name])
        body_keys[name].value = 1
    for region in regions:
        covered[region] = [index for index in covered[region] if not hidden[index]]
        print(region, "TRACKED", len(covered[region]))
    visible_faces = [tuple(face.vertices) for face in body.data.polygons
                     if not any(hidden[i] for i in face.vertices)]

    def examine(label):
        points, _, _ = evaluated(body)
        cloth, _, faces = evaluated(garment)
        fabric = BVHTree.FromPolygons([Vector(p) for p in cloth], faces)
        for name in sorted(layers):
            vertices, _, polygons = evaluated(bpy.data.objects[name])
            if not polygons:
                print("LAYER", label, name, "UNMEASURED: no faces")
                continue
            other = BVHTree.FromPolygons([Vector(p) for p in vertices], polygons)
            pairs = set(other.overlap(fabric))
            print("LAYER", label, name, len(pairs), "garment faces", sorted({j for _, j in pairs})[:10])
        # Face pairs catch edge crossings that nearest-face tests on covered vertices miss.
        if visible_faces:
            skin = BVHTree.FromPolygons([Vector(p) for p in points], visible_faces)
            pairs = set(skin.overlap(fabric))
            print("INTERSECTIONS", label, len(pairs), "garment faces", sorted({j for _, j in pairs})[:10])
        else:
            print("INTERSECTIONS", label, "UNMEASURED: no visible body faces")
        for region, indices in regions.items():
            if not covered[region]:
                print(region, label, "UNMEASURED: no covered vertices")
                continue
            print(region, label, measure(points, cloth, faces, indices, covered[region], openings[region]))
        if not options.no_render:
            render_views(options.garment, options.out, label, shown, 1.6, 600, ("front_quarter", "back"))

    for label in poses:
        apply_pose(armature, POSES[label], options.bones)
        examine(label)
    for name in (n for n in options.keys.split(",") if n):
        keys = shape_keys_for_pose(body, garment, shown, name, options.key_prefix, overrides)
        for key in keys:
            key.value = 1
        for label in poses or POSES:
            apply_pose(armature, POSES[label], options.bones)
            examine(f"{name}_{label}")
        for key in keys:
            key.value = 0


if __name__ == "__main__":
    main()
