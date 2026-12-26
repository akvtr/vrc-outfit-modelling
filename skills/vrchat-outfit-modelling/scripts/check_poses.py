"""Pose the avatar, measure body poke-through and render each pose. The input file is never saved.

blender -b skinned.blend --factory-startup --python-exit-code 1 --python check_poses.py -- \
    --body Body_base --garment Shirt --out DIR [--show Shirt,Body_base] [--key-prefix Shirt_]
    [--keys Breasts_big,Waist_slim] [--hide Chest_2_OFF,Spine_1_OFF] [--bones "{}.{}"]
    [--separate-faces part:2,3] [--against Lining --against Trim] [--pose-file poses.json]
    [--poses rest,squat,reach] [--frame X Y Z WIDTH] [--report results.json] [--no-render]

--pose-file adds named poses in JSON, e.g. {"reach":{"UpperArm":["Z",-65],"LowerArm.L":["X",20]}}.
List parent bones before children. Exact names rotate one bone, otherwise --bones expands a pair.
All added poses run by default. --poses selects the normal-shape subset. --frame uses render_views units.
INTERSECTION counts evaluated polygon pairs with the entire body and each --against mesh, even near
openings. Inspect candidates visually. Peers use their current Shape Keys. --report writes rest vertex
IDs before hiding, tested IDs after hiding and all face pairs [garment, other] per sample.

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
import json
import math
import os
import re
import sys
from pathlib import Path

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


def load_poses(path):
    poses = POSES.copy()
    if path:
        extra = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        if not isinstance(extra, dict) or not extra:
            raise ValueError("Expected a nonempty object of named poses")
        for label, bones in extra.items():
            if not re.fullmatch(r"[\w-]+", label) or label in poses or label == "current":
                raise ValueError(f"Invalid or reserved pose name: {label}")
            if not isinstance(bones, dict) or not bones:
                raise ValueError(f"Expected rotations for {label}")
            for bone, rotation in bones.items():
                if not (bone and isinstance(rotation, list) and len(rotation) == 2
                        and rotation[0] in ("X", "Y", "Z") and type(rotation[1]) in (float, int)
                        and math.isfinite(rotation[1])):
                    raise ValueError(f"Invalid rotation for {label}/{bone}: {rotation}")
            poses[label] = bones
    return poses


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


def surface(points, faces):
    if not faces:
        raise ValueError("Cannot check intersections on an empty surface")
    return BVHTree.FromPolygons([Vector(p) for p in points], faces)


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
    parser.add_argument("--separate-faces", metavar="ATTRIBUTE:ID,ID")
    parser.add_argument("--bones", default="{}.{}")
    parser.add_argument("--no-render", action="store_true")
    parser.add_argument("--poses")
    parser.add_argument("--pose-file")
    parser.add_argument("--against", action="append", default=[])
    parser.add_argument("--report", type=Path)
    parser.add_argument("--frame", nargs=4, type=float)
    options = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
    body, garment = bpy.data.objects[options.body], bpy.data.objects[options.garment]
    poses = load_poses(options.pose_file)
    labels = options.poses.split(",") if options.poses is not None else list(poses)
    if set(labels) - poses.keys():
        parser.error(f"Unknown poses: {set(labels) - poses.keys()}")
    peers = [bpy.data.objects[n] for n in dict.fromkeys(options.against)]
    if garment == body or any(p.type != "MESH" or p in (body, garment) for p in peers):
        parser.error("Use distinct mesh objects for body, garment and other layers")
    armature = garment.find_armature()
    reset(armature)
    bpy.context.view_layer.update()
    shown = {n for n in options.show.split(",") if n}
    outer = outer_polygons(body, garment)
    separate = separate_faces(garment, options.separate_faces) if options.separate_faces else set()
    regions = {"POSE": [i for i in outer if i not in separate]}
    if separate:
        regions["SEPARATE"] = [i for i in outer if i in separate]
    if not all(regions.values()):
        raise ValueError("Each measurement region needs outward-facing cloth faces")
    covered = covered_vertices(body, garment, outer, separate)
    report = {"source": bpy.data.filepath, "body": body.name, "garment": garment.name,
              "poses": poses, "bones": options.bones, "frame": options.frame, "show": options.show,
              "hide": options.hide, "rest_covered": covered.copy(), "samples": []}
    print("COVERED", len(covered["POSE"]))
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
    for name in (n for n in options.hide.split(",") if n):
        # Collapsed skin sits deep inside the body, where the nearest cloth face means nothing.
        hidden = moved_by(body, body_keys[name])
        for region in regions:
            covered[region] = [index for index in covered[region] if not hidden[index]]
        body_keys[name].value = 1

    def examine(label, view_names):
        points, _, skin_faces = evaluated(body)
        cloth, _, faces = evaluated(garment)
        # A limb approaching from outside the rest coverage can cross any cloth face.
        tree = surface(cloth, faces)
        sample = {"label": label, "pairs": {}, "regions": {}}
        for other in [body, *peers]:
            if other == body:
                target = surface(points, skin_faces)
            else:
                vertices, _, polygons = evaluated(other)
                target = surface(vertices, polygons)
            pairs = sorted(set(tree.overlap(target)))
            print("INTERSECTION", label, other.name, "pairs", len(pairs), "sample", pairs[:3])
            if options.report:
                sample["pairs"][other.name] = pairs
        for region, indices in regions.items():
            if not covered[region]:
                sample["regions"][region] = None
                print(region, label, "UNMEASURED: no covered vertices")
                continue
            result = measure(points, cloth, faces, indices, covered[region], openings[region])
            sample["regions"][region] = result
            print(region, label, result)
        if options.report:
            report["samples"].append(sample)
        if not options.no_render:
            render_views(options.garment, options.out, label, shown, 1.6, 600, view_names, frame=options.frame)

    for label in labels:
        apply_pose(armature, poses[label], options.bones)
        examine(label, ("front_quarter", "back"))
    for name in (n for n in options.keys.split(",") if n):
        pairs = (body_keys[name], garment.data.shape_keys.key_blocks[options.key_prefix + name])
        for key in pairs:
            key.value = 1
        for label in ("rest", "arms_down", "bend"):
            apply_pose(armature, poses[label], options.bones)
            examine(f"{name}_{label}", ("front_quarter",) if label == "rest" else ())
        for key in pairs:
            key.value = 0
    if options.report:
        report["tested"] = covered
        options.report.parent.mkdir(parents=True, exist_ok=True)
        options.report.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
