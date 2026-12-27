"""Pose the avatar, measure body and inter-layer poke-through, and render each pose. Nothing is saved.

Single garment:
  blender -b skinned.blend --factory-startup --python-exit-code 1 --python check_layers.py -- \
      --body Body_base --garment Shirt --out DIR [--show Shirt,Body_base] [--key-prefix Shirt_]
      [--keys Breasts_big,Waist_slim,Breasts_big+Waist_slim] [--hide Chest_2_OFF,Spine_1_OFF]
      [--bones "{}.{}"] [--separate-faces part:2,3] [--cover-range 0.06]

Multi-part layered outfit (inner to outer):
  blender -b skinned.blend --factory-startup --python-exit-code 1 --python check_layers.py -- \
      --body Body_base --garments Costume_Top,Costume_Jacket --check-layers --out DIR \
      [--key-prefixes Top_,Jacket_] [--keys Breasts_big,Breasts_big+Waist_slim] \
      [--cover-range 0.15]

--cover-range controls how far from the body (metres, default 0.06) cloth is still counted as
covering skin at rest; increase it (e.g. 0.20) for flared skirts, coats, and wide sleeves.
--keys accepts combined Shape Keys separated by '+' (e.g. Breasts_big+Waist_slim) and renders
both front_quarter and side views at rest.
--check-layers measures whether earlier (inner) garments poke outside later (outer) garments.
--separate-faces takes ATTRIBUTE:ID,ID (for a single garment) or GARMENT:ATTRIBUTE:ID,ID.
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

POKE_TOLERANCE = 0.0005
OPENING_RANGE = 0.012
MIN_FACING = 0.3
MOVED_DISTANCE = 1e-4

# bone -> (axis, degrees) symmetric (Y/Z mirrored on R), or (axis, left_deg, right_deg) raw world angles.
POSES = {
    "rest": {},
    "arms_down": {"Shoulder": ("Y", 8), "UpperArm": ("Y", 62)},
    "arms_up": {"Shoulder": ("Y", -20), "UpperArm": ("Y", -50)},
    "arms_forward": {"Shoulder": ("Z", -12), "UpperArm": ("Z", -70)},
    "elbows_bent": {"Shoulder": ("Y", 8), "UpperArm": ("Y", 65), "LowerArm": ("X", -115)},
    "squat": {"UpperLeg": ("X", -95), "LowerLeg": ("X", 110), "Spine": ("X", 20), "UpperArm": ("Y", 50)},
    "sit": {"UpperLeg": ("X", -95), "LowerLeg": ("X", 95), "Spine": ("X", 10), "UpperArm": ("Y", 58), "LowerArm": ("X", -75)},
    "twist": {"Spine": ("Z", 20), "Chest": ("Z", 20), "UpperArm": ("Y", 50)},
    "bend": {"Spine": ("X", 25), "Chest": ("X", 20), "UpperArm": ("Y", 40)},
    "arms_asym": {"Shoulder": ("Y", -20, -8), "UpperArm": ("Y", -55, -62), "Spine": ("Z", 12)},
    "head_tilt": {"Neck": ("X", 18), "Head": ("Z", 25), "UpperArm": ("Y", 55)},
}


def reset(armature):
    for bone in armature.pose.bones:
        bone.matrix_basis = Matrix.Identity(4)


def rotate(armature, name, axis, degrees):
    if name not in armature.pose.bones:
        return
    bone = armature.pose.bones[name]
    bpy.context.view_layer.update()
    world = armature.matrix_world @ bone.matrix
    pivot = Matrix.Translation(world.translation)
    turned = pivot @ Matrix.Rotation(math.radians(degrees), 4, axis) @ pivot.inverted() @ world
    bone.matrix = armature.matrix_world.inverted() @ turned
    bpy.context.view_layer.update()


def apply_pose(armature, pose, pattern):
    reset(armature)
    for name, spec in pose.items():
        if len(spec) == 3:
            axis, left_deg, right_deg = spec
            rotate(armature, pattern.format(name, "L"), axis, left_deg)
            rotate(armature, pattern.format(name, "R"), axis, right_deg)
            continue
        axis, degrees = spec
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


def outer_polygons(ref_points, ref_polys, garment):
    """Indices of cloth faces that face away from the reference surface at rest; turned-in hems do not."""
    tree = BVHTree.FromPolygons([Vector(p) for p in ref_points], ref_polys)
    cloth, _, faces = evaluated(garment)
    chosen = []
    for index, face in enumerate(faces):
        corners = [Vector(cloth[i]) for i in face]
        normal = (corners[1] - corners[0]).cross(corners[2] - corners[0])
        ref_normal = tree.find_nearest(sum(corners, Vector()) / len(corners))[1]
        if normal.length > 0 and normal.normalized().dot(ref_normal) > MIN_FACING:
            chosen.append(index)
    return chosen


def parse_separate_specs(raw_specs, garment_names):
    specs = {}
    if not raw_specs:
        return specs
    for entry in raw_specs:
        parts = entry.split(":")
        if len(parts) == 2:
            if len(garment_names) != 1:
                raise ValueError(f"Use GARMENT:ATTRIBUTE:ID,ID for --separate-faces with multiple garments: {entry!r}")
            specs[garment_names[0]] = (parts[0], parts[1])
        elif len(parts) == 3:
            specs[parts[0]] = (parts[1], parts[2])
        else:
            raise ValueError(f"Invalid --separate-faces syntax: {entry!r}")
    return specs


def separate_faces(garment, attr_name, values_text):
    attr = garment.data.attributes.get(attr_name)
    if not attr or attr.domain != "FACE" or attr.data_type != "INT":
        raise ValueError(f"Expected a FACE/INT attribute on {garment.name}: {attr_name!r}")
    wanted = {int(value) for value in values_text.split(",")}
    actual = {entry.value for entry in attr.data}
    if wanted - actual:
        raise ValueError(f"Unknown values for {attr_name} on {garment.name}: {sorted(wanted - actual)}")
    if evaluated(garment)[2] != [tuple(face.vertices) for face in garment.data.polygons]:
        raise ValueError(f"Face selection on {garment.name} requires unchanged garment topology and face order")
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


def covered_vertices(ref_points, ref_normals, garment, outer, separate, cover_range):
    cloth, _, polygons = evaluated(garment)
    tree = BVHTree.FromPolygons([Vector(p) for p in cloth], [polygons[i] for i in outer])
    covered = {"POSE": [], "SEPARATE": []}
    for index, (point, normal) in enumerate(zip(ref_points, ref_normals)):
        hit = tree.ray_cast(Vector(point) + Vector(normal) * 1e-4, Vector(normal), cover_range)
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


def report_hiding_keys(body, covered, marker, prefix=""):
    """Share of moved vertices under the main cloth. Even full coverage needs visual confirmation."""
    blocks = body.data.shape_keys.key_blocks
    inside = np.zeros(len(body.data.vertices), dtype=bool)
    inside[covered] = True
    tag = f"HIDE {prefix} " if prefix else "HIDE "
    for key in blocks[1:]:
        if marker in key.name:
            moved = moved_by(body, key)
            if moved.any() and inside[moved].any():
                print(f"{tag}{key.name} covered {round(float(inside[moved].mean()), 3)} of {int(moved.sum())}")


def resolve_garment_key(garment, key_name, key_prefix):
    if not garment.data.shape_keys:
        return None
    blocks = garment.data.shape_keys.key_blocks
    for candidate in (key_prefix + key_name, key_name):
        if candidate in blocks:
            return blocks[candidate]
    return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--body", required=True)
    parser.add_argument("--garment", help="single garment object (alias for --garments)")
    parser.add_argument("--garments", help="comma-separated garment objects, ordered inner to outer")
    parser.add_argument("--out", required=True)
    parser.add_argument("--show", default="")
    parser.add_argument("--keys", default="", help="comma-separated Shape Keys; use A+B for combinations")
    parser.add_argument("--key-prefix", default="")
    parser.add_argument("--key-prefixes", default="", help="comma-separated per-garment key prefixes")
    parser.add_argument("--hide", default="")
    parser.add_argument("--suggest-hide", default="", help="text shared by the body's hiding keys, e.g. _OFF")
    parser.add_argument("--separate-faces", action="append", default=[],
                        metavar="[GARMENT:]ATTRIBUTE:ID,ID")
    parser.add_argument("--cover-range", type=float, default=0.06,
                        help="rest-pose ray distance in metres for covered skin (increase for wide skirts/coats)")
    parser.add_argument("--check-layers", action="store_true",
                        help="also check whether inner garments poke outside outer garments")
    parser.add_argument("--bones", default="{}.{}")
    parser.add_argument("--no-render", action="store_true")
    parser.add_argument("--poses", default=",".join(POSES), help="subset, so runs can be split in parallel")
    options = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])

    garment_names = [n.strip() for n in (options.garments or options.garment or "").split(",") if n.strip()]
    if not garment_names:
        parser.error("provide --garments or --garment")
    prefixes = [p.strip() for p in options.key_prefixes.split(",") if p.strip()] if options.key_prefixes else [options.key_prefix] * len(garment_names)
    if len(prefixes) == 1 and len(garment_names) > 1:
        prefixes = prefixes * len(garment_names)
    if len(prefixes) != len(garment_names):
        parser.error("--key-prefixes count must match --garments")

    body = bpy.data.objects[options.body]
    garments = [bpy.data.objects[n] for n in garment_names]
    armature = next((g.find_armature() for g in garments if g.find_armature()), body.find_armature())
    shown = {n.strip() for n in options.show.split(",") if n.strip()} or (set(garment_names) | {body.name})
    multi = len(garments) > 1

    sep_specs = parse_separate_specs(options.separate_faces, garment_names)
    body_rest_pts, body_rest_nrm, body_rest_polys = evaluated(body)

    # Precompute rest coverage for each garment against Body_base.
    part_state = []
    for garment, key_prefix in zip(garments, prefixes):
        outer = outer_polygons(body_rest_pts, body_rest_polys, garment)
        separate = separate_faces(garment, *sep_specs[garment.name]) if garment.name in sep_specs else set()
        regions = {"POSE": [i for i in outer if i not in separate]}
        if separate:
            regions["SEPARATE"] = [i for i in outer if i in separate]
        if not all(regions.values()):
            raise ValueError(f"Each measurement region on {garment.name} needs outward-facing cloth faces")
        covered = covered_vertices(body_rest_pts, body_rest_nrm, garment, outer, separate, options.cover_range)
        tag = f"{garment.name} " if multi else ""
        print(f"COVERED {tag}{len(covered['POSE'])}")
        openings = {"POSE": opening_vertices(garment)}
        if separate:
            print(f"SEPARATE COVERED {tag}{len(covered['SEPARATE'])}")
            edges = set(openings["POSE"])
            region_vertices = {region: set() for region in regions}
            for face in garment.data.polygons:
                region = "SEPARATE" if face.index in separate else "POSE"
                region_vertices[region].update(face.vertices)
            openings = {region: sorted(edges & vertices) for region, vertices in region_vertices.items()}
        if options.suggest_hide:
            report_hiding_keys(body, covered["POSE"], options.suggest_hide, prefix=garment.name if multi else "")
        part_state.append({
            "garment": garment, "prefix": key_prefix, "outer": outer,
            "regions": regions, "covered": covered, "openings": openings,
        })

    # Precompute rest coverage between consecutive layers (inner -> outer) if --check-layers.
    layer_pairs = []
    if options.check_layers and len(garments) > 1:
        for i in range(len(garments)):
            inner = garments[i]
            in_pts, in_nrm, in_polys = evaluated(inner)
            for j in range(i + 1, len(garments)):
                outer_g = garments[j]
                outer_idx = outer_polygons(in_pts, in_polys, outer_g)
                if not outer_idx:
                    continue
                cov = covered_vertices(in_pts, in_nrm, outer_g, outer_idx, set(), options.cover_range)["POSE"]
                if cov:
                    print("LAYER_COVERED", inner.name, "under", outer_g.name, len(cov))
                    layer_pairs.append((inner, outer_g, outer_idx, cov, opening_vertices(outer_g)))

    body_keys = body.data.shape_keys.key_blocks if body.data.shape_keys else {}
    for name in (n.strip() for n in options.hide.split(",") if n.strip()):
        hidden = moved_by(body, body_keys[name])
        for st in part_state:
            for region in st["regions"]:
                st["covered"][region] = [index for index in st["covered"][region] if not hidden[index]]
        body_keys[name].value = 1

    def examine(label, view_names):
        body_pts, _, _ = evaluated(body)
        cloth_cache = {g.name: evaluated(g) for g in garments}
        for st in part_state:
            g = st["garment"]
            cloth, _, faces = cloth_cache[g.name]
            tag = f"{g.name} " if multi else ""
            for region, indices in st["regions"].items():
                if not st["covered"][region]:
                    print(region, f"{tag}{label}", "UNMEASURED: no covered vertices")
                    continue
                print(region, f"{tag}{label}", measure(body_pts, cloth, faces, indices, st["covered"][region], st["openings"][region]))
        for inner, outer_g, outer_idx, cov, openings in layer_pairs:
            in_pts, _, _ = cloth_cache[inner.name]
            out_pts, _, out_faces = cloth_cache[outer_g.name]
            print("LAYER", f"{inner.name}->{outer_g.name}", label,
                  measure(in_pts, out_pts, out_faces, outer_idx, cov, openings))
        if not options.no_render and view_names:
            render_views(garment_names, options.out, label, shown, 1.6, 600, view_names, body_name=body.name)

    for label in (n.strip() for n in options.poses.split(",") if n.strip()):
        apply_pose(armature, POSES[label], options.bones)
        views = ("front_quarter", "side", "back") if label in ("elbows_bent", "sit") else ("front_quarter", "back")
        examine(label, views)

    for combo in (n.strip() for n in options.keys.split(",") if n.strip()):
        key_parts = [k.strip() for k in combo.split("+") if k.strip()]
        active_blocks = []
        for key_name in key_parts:
            active_blocks.append(body_keys[key_name])
            found_any = False
            for st in part_state:
                kb = resolve_garment_key(st["garment"], key_name, st["prefix"])
                if kb is not None:
                    active_blocks.append(kb)
                    found_any = True
            if not found_any:
                raise KeyError(f"No garment carries Shape Key {key_name!r} (checked prefixes {prefixes})")
        for kb in active_blocks:
            kb.value = 1
        safe_label = combo.replace("+", "_")
        for label in ("rest", "arms_down", "arms_up", "bend"):
            apply_pose(armature, POSES[label], options.bones)
            # Always capture both front_quarter and side views for Shape Keys so silhouette changes are visible.
            examine(f"{safe_label}_{label}", ("front_quarter", "side") if label == "rest" else ())
        for kb in active_blocks:
            kb.value = 0


if __name__ == "__main__":
    main()
