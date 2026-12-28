"""Pose the avatar, measure body and inter-layer poke-through plus face intersections, and render views.

Single garment:
  blender -b skinned.blend --factory-startup --disable-autoexec --python-exit-code 1 --python check_poses.py -- \
      --body Body_base --garment Shirt --out DIR [--show Shirt,Body_base] [--key-prefix Shirt_] \
      [--keys Breasts_big,Waist_slim,Breasts_big+Waist_slim,Foot_HighHeel@0.5] \
      [--hide Chest_2_OFF,Spine_1_OFF] [--rig-profile rig.json] [--bones "{}.{}"] \
      [--cover-range 0.06] [--outer-mode normal|all] [--separate-faces part:2,3] \
      [--against Lining --against Trim] [--pose-file poses.json] \
      [--sync-key Lining Waist_slim Lining_Waist_slim] [--probe-group IntendedCoverage] \
      [--poses rest,arms_down,squat,forearm_twist,wide_stance] [--frame X Y Z WIDTH] \
      [--report results.json] [--no-render] [--strict] [--not-applicable "breast_bounce=no breast bones"]

Multi-part layered outfit (absorbs legacy check_layers.py; ordered inner to outer):
  blender -b skinned.blend --factory-startup --disable-autoexec --python-exit-code 1 --python check_poses.py -- \
      --body Body_base --garments Costume_Top,Costume_Jacket --check-layers --out DIR \
      [--key-prefixes Top_,Jacket_] [--cover-range 0.18] [--keys Breasts_big,Breasts_big+Waist_slim]

The input .blend is never saved. Forces OBJECT mode and Armature POSE evaluation so saved REST-mode
armatures never produce false-negative zero-poke results. Supports T-pose and A-pose via --rig-profile,
twist/roll and wide-stance poses, combined Shape Keys ('A+B'), and intermediate Shape Keys ('A@0.5').

Every problem prints STATUS <verdict> <check> <reason>, and the run ends with RESULT check_poses <verdict>:
  FAIL        poke-through, constraint cycle, or Preserve Volume
  UNMEASURED  nothing was measured, or the rig lacks a bone the pose depends on
  WARN        crossing faces or pokes near an opening; poke counts vertices only, so look at the images
  N/A         excluded with --not-applicable NAME=REASON (a pose or garment), or hidden with --hide
--strict exits with code 2 on FAIL and UNMEASURED. WARN alone exits 0.
"""
import argparse
import os
import sys
from pathlib import Path

import bpy
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import (  # noqa: E402
    BLOCKING_STATUSES,
    FAIL,
    NOT_APPLICABLE,
    UNMEASURED,
    WARN,
    configure_utf8_stdout,
    ensure_object_mode,
    ensure_pose_mode_eval,
    evaluated_mesh_world,
    find_armature,
    overall_status,
    parse_list_arg,
    write_json,
)
from _rig import (  # noqa: E402
    ALL_POSES,
    CORE_POSES,
    apply_pose,
    detect_constraint_cycles,
    find_breast_roots,
    load_poses,
    load_rig_profile,
    reset_pose,
    split_missing_bones,
)
from render_views import render_views  # noqa: E402

POKE_TOLERANCE = 0.0005
OPENING_RANGE = 0.012
MIN_FACING = 0.3
MOVED_DISTANCE = 1e-4


def outer_polygons(ref_points, ref_polys, garment, outer_mode="normal"):
    """Select outward garment faces: 'normal' filters turned-in hems; 'all' keeps steep skirts/capes."""
    cloth, _, faces = evaluated_mesh_world(garment)
    if outer_mode == "all":
        return list(range(len(faces)))
    tree = BVHTree.FromPolygons([Vector(p) for p in ref_points], ref_polys)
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
    for entry in raw_specs or ():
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
    if evaluated_mesh_world(garment)[2] != [tuple(face.vertices) for face in garment.data.polygons]:
        raise ValueError(f"Face selection on {garment.name} requires unchanged garment topology and face order")
    return {i for i, entry in enumerate(attr.data) if entry.value in wanted}


def opening_vertices(item):
    count = {}
    for polygon in item.data.polygons:
        for key in polygon.edge_keys:
            count[key] = count.get(key, 0) + 1
    chosen = {v for key, n in count.items() if n == 1 for v in key}
    for _ in range(2):
        chosen |= {v for key in count if chosen & set(key) for v in key}
    return sorted(chosen)


def covered_vertices(ref_points, ref_normals, garment, outer, separate, cover_range):
    cloth, _, polygons = evaluated_mesh_world(garment)
    tree = BVHTree.FromPolygons([Vector(p) for p in cloth], [polygons[i] for i in outer])
    covered = {"POSE": [], "SEPARATE": []}
    for index, (point, normal) in enumerate(zip(ref_points, ref_normals)):
        hit = tree.ray_cast(Vector(point) + Vector(normal) * 1e-4, Vector(normal), cover_range)
        if hit[0] is not None and hit[1].dot(Vector(normal)) > MIN_FACING:
            region = "SEPARATE" if outer[hit[2]] in separate else "POSE"
            covered[region].append(index)
    return covered


def measure(points, cloth_points, polygons, outer, covered, openings, candidates=None):
    tree = BVHTree.FromPolygons([Vector(p) for p in cloth_points], [polygons[i] for i in outer])
    edge = cloth_points[openings]
    inner, near_edge, worst, place = 0, 0, 0.0, None
    for index in covered:
        point = Vector(points[index])
        location, normal, face, _ = tree.find_nearest(point)
        depth = (point - location).dot(normal)
        if depth <= POKE_TOLERANCE:
            continue
        opening = None
        if len(edge):
            distances = np.linalg.norm(edge - points[index], axis=1)
            nearest = int(distances.argmin())
            if distances[nearest] < OPENING_RANGE:
                opening = openings[nearest]
        if candidates is not None:
            candidates.append({
                "body_vertex": index,
                "garment_face": outer[face],
                "depth_mm": round(depth * 1000, 3),
                "opening_vertex": opening,
            })
        if opening is not None:
            near_edge += 1
            continue
        inner += 1
        if depth > worst:
            worst, place = depth, [round(float(c), 3) for c in point]
    return {"poke": inner, "near_opening": near_edge, "worst_mm": round(worst * 1000, 1), "at": place}


def moved_by(body, key):
    """Per-vertex displacement under full 3x3 world transform (safe under non-uniform scale)."""
    base = np.array([p.co for p in body.data.shape_keys.key_blocks[0].data], dtype=np.float64)
    delta_local = np.array([p.co for p in key.data], dtype=np.float64) - base
    mat3 = np.array(body.matrix_world.to_3x3(), dtype=np.float64)
    delta_world = delta_local @ mat3.T
    return np.linalg.norm(delta_world, axis=1) > MOVED_DISTANCE


def report_hiding_keys(body, covered, marker, prefix=""):
    blocks = body.data.shape_keys.key_blocks
    inside = np.zeros(len(body.data.vertices), dtype=bool)
    inside[covered] = True
    tag = f"HIDE {prefix} " if prefix else "HIDE "
    for key in blocks[1:]:
        if marker in key.name:
            moved = moved_by(body, key)
            if moved.any() and inside[moved].any():
                print(f"{tag}{key.name} covered {round(float(inside[moved].mean()), 3)} of {int(moved.sum())}")


def surface(points, faces):
    if not faces:
        raise ValueError("Cannot check intersections on an empty surface")
    return BVHTree.FromPolygons([Vector(p) for p in points], faces)


def pair_world_samples(pairs, cloth_points, cloth_faces, limit=5):
    out = []
    for g_idx, o_idx in pairs[:limit]:
        verts = cloth_faces[g_idx]
        center = cloth_points[list(verts)].mean(axis=0)
        out.append({"garment_face": g_idx, "other_face": o_idx, "world": [round(float(c), 4) for c in center]})
    return out


def active_keys(item):
    evaluated_item = item.evaluated_get(bpy.context.evaluated_depsgraph_get())
    keys = evaluated_item.data.shape_keys
    if not keys:
        return {}
    return {key.name: round(float(key.value), 4) for key in keys.key_blocks[1:] if key.value and not key.mute}


def report_coverage(body, group_name, covered, prefix=""):
    group = body.vertex_groups[group_name]
    expected = {v.index for v in body.data.vertices
                if any(g.group == group.index and g.weight > 0 for g in v.groups)}
    if not expected:
        raise ValueError(f"Empty coverage group: {group_name}")
    missed = expected.difference(*covered.values())
    tag = f"EXPECTED {prefix} " if prefix else "EXPECTED "
    print(f"{tag}{group_name}", len(expected), "UNMEASURED", len(missed), "sample", sorted(missed)[:10])


def parse_key_spec(combo_text):
    """Parse 'Breasts_big', 'Breasts_big+Waist_slim', or 'Foot_HighHeel@0.5' into [(name, value), ...]."""
    terms = []
    for raw in combo_text.split("+"):
        raw = raw.strip()
        if not raw:
            continue
        if "@" in raw:
            name, val_text = raw.rsplit("@", 1)
            terms.append((name.strip(), float(val_text)))
        else:
            terms.append((raw, 1.0))
    return terms


def resolve_garment_key(garment, key_name, key_prefix):
    if not garment.data.shape_keys:
        return None
    blocks = garment.data.shape_keys.key_blocks
    for candidate in (key_prefix + key_name, key_name):
        if candidate in blocks and blocks[candidate] != blocks[0]:
            return blocks[candidate]
    return None


def main():
    configure_utf8_stdout()
    ensure_object_mode()
    parser = argparse.ArgumentParser()
    parser.add_argument("--body", required=True)
    parser.add_argument("--garment", help="Single garment object (alias for --garments)")
    parser.add_argument("--garments", help="Comma-separated garment objects, ordered inner to outer")
    parser.add_argument("--out", required=True)
    parser.add_argument("--show", default="")
    parser.add_argument("--keys", default="",
                        help="Comma-separated Shape Keys; supports A+B combos and A@0.5 intermediate values")
    parser.add_argument("--key-prefix", default="")
    parser.add_argument("--key-prefixes", default="", help="Comma-separated per-garment key prefixes")
    parser.add_argument("--hide", default="")
    parser.add_argument("--suggest-hide", default="", help="Text shared by body hiding keys, e.g. _OFF")
    parser.add_argument("--coverage-group", help="Report expected body vertices missed by automatic coverage")
    parser.add_argument("--probe-group", help="Fixed body vertex group measured against all outward faces")
    parser.add_argument("--separate-faces", action="append", default=[],
                        metavar="[GARMENT:]ATTRIBUTE:ID,ID")
    parser.add_argument("--cover-range", type=float, default=0.06,
                        help="Rest-pose ray distance in metres (increase e.g. 0.18-0.25 for flared skirts/coats)")
    parser.add_argument("--outer-mode", choices=("normal", "all"), default="normal",
                        help="'normal' filters turned-in hems; 'all' keeps steep skirts/capes")
    parser.add_argument("--check-layers", action="store_true",
                        help="Check inner-to-outer garment poke-through and layer intersections")
    parser.add_argument("--rig-profile", help="Rig profile JSON from measure_avatar.py --rig-profile-out")
    parser.add_argument("--bones", default="{}.{}")
    parser.add_argument("--no-render", action="store_true")
    parser.add_argument("--poses", help="Comma-separated pose names (default: core poses + --pose-file)")
    parser.add_argument("--extended-poses", action="store_true",
                        help="Include VRC/FBT poses (arms_cross, arms_overhead, breast_bounce, forearm_twist, "
                             "upperarm_roll, walk, wide_stance, fbt_sit, back_bend, neck_turn, wrist_ankle, arms_asym, head_tilt)")
    parser.add_argument("--pose-file", help="Extra named poses in JSON format")
    parser.add_argument("--against", action="append", default=[], help="Extra peer mesh(es) for intersection checks")
    parser.add_argument("--sync-key", nargs=3, action="append", default=[],
                        metavar=("PEER", "BODY_KEY", "PEER_KEY"))
    parser.add_argument("--report", type=Path, help="Save detailed JSON report")
    parser.add_argument("--frame", nargs=4, type=float)
    parser.add_argument("--strict", action="store_true",
                        help="Exit with code 2 on any FAIL or UNMEASURED status")
    parser.add_argument("--not-applicable", action="append", default=[], metavar="NAME=REASON",
                        help="Record a pose or garment as N/A instead of UNMEASURED; never hides a FAIL")
    options = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])

    garment_names = parse_list_arg(options.garments or options.garment)
    if not garment_names:
        parser.error("provide --garment or --garments")
    prefixes = parse_list_arg(options.key_prefixes) if options.key_prefixes else [options.key_prefix] * len(garment_names)
    if len(prefixes) == 1 and len(garment_names) > 1:
        prefixes = prefixes * len(garment_names)
    if len(prefixes) != len(garment_names):
        parser.error("--key-prefixes count must match --garments")

    body = bpy.data.objects[options.body]
    garments = [bpy.data.objects[n] for n in garment_names]
    peers = [bpy.data.objects[n] for n in dict.fromkeys(parse_list_arg(options.against))]
    if body in garments or any(p.type != "MESH" or p == body or p in garments for p in peers):
        parser.error("Use distinct mesh objects for body, garment(s), and --against peers")

    base_pose_set = ALL_POSES if options.extended_poses else CORE_POSES
    poses = load_poses(options.pose_file, base_poses=base_pose_set)
    labels = parse_list_arg(options.poses) if options.poses is not None else list(poses)
    unknown_poses = set(labels) - poses.keys()
    if unknown_poses:
        # Allow referencing extended poses by name even without --extended-poses.
        for name in list(unknown_poses):
            if name in ALL_POSES:
                poses[name] = ALL_POSES[name]
                unknown_poses.remove(name)
    if unknown_poses:
        parser.error(f"Unknown poses: {sorted(unknown_poses)}")

    exempt = {}
    for entry in options.not_applicable:
        name, _, reason = entry.partition("=")
        if name not in poses and name not in ALL_POSES and name not in garment_names:
            parser.error(f"--not-applicable names no pose or garment: {name!r}")
        if not reason.strip():
            parser.error(f"--not-applicable needs a reason: {entry!r}")
        exempt[name] = reason.strip()
    statuses = []

    def record(status, check, reason, *names):
        """Log one non-PASS verdict; an exemption only covers checks that could not be measured."""
        excuse = next((exempt[n] for n in names if n in exempt), None)
        if status == UNMEASURED and excuse:
            status, reason = NOT_APPLICABLE, f"{reason}; {excuse}"
        statuses.append({"status": status, "check": check, "reason": reason})
        print("STATUS", status, check, reason)

    def pose_and_record(label, pose_name, pose):
        missing = apply_pose(armature, pose, options.bones, profile=profile)
        if missing:
            print("POSE_MISSING_BONES", label, sorted(set(missing)))
            required, optional = split_missing_bones(pose, missing)
            if required:
                record(UNMEASURED, label, f"pose incomplete, missing bones {required}", pose_name)
            if optional:
                record(NOT_APPLICABLE, label, f"rig has no optional bones {optional}")

    profile = load_rig_profile(options.rig_profile, options.bones)
    armature = next((find_armature(g) for g in garments if find_armature(g)), find_armature(body))
    if armature is None:
        parser.error("No Armature found on garment(s) or body")
    ensure_pose_mode_eval(armature)
    cycles = detect_constraint_cycles(armature)
    if cycles:
        print("RIG_CYCLE_WARNING", len(cycles), [" -> ".join(c) for c in cycles[:5]])
        record(FAIL, "rig", f"{len(cycles)} constraint cycle(s)")
    pv_warnings = []
    for g in garments:
        for mod in g.modifiers:
            if mod.type == "ARMATURE" and mod.use_deform_preserve_volume:
                pv_warnings.append(f"{g.name}/{mod.name}")
    if pv_warnings:
        print("PRESERVE_VOLUME_WARNING", pv_warnings,
              "(Unity/VRChat uses LBS only; disable Preserve Volume for accurate pose checks)")
        record(FAIL, "rig", f"Preserve Volume enabled on {pv_warnings}")
    reset_pose(armature)

    shown = set(parse_list_arg(options.show)) or (set(garment_names) | {body.name})
    multi = len(garments) > 1
    sep_specs = parse_separate_specs(options.separate_faces, garment_names)
    body_rest_pts, body_rest_nrm, body_rest_polys = evaluated_mesh_world(body)
    probe_faces = [tuple(face.vertices) for face in body.data.polygons] if options.probe_group else None
    probe_indices = None
    if options.probe_group:
        group = body.vertex_groups.get(options.probe_group)
        if group is None:
            parser.error(f"Unknown body vertex group: {options.probe_group}")
        if body_rest_polys != probe_faces:
            parser.error("--probe-group requires unchanged body topology and vertex order")
        probe_indices = [v.index for v in body.data.vertices
                         if any(g.group == group.index and g.weight > 0 for g in v.groups)]
        if not probe_indices:
            parser.error(f"Empty body vertex group: {options.probe_group}")

    part_state = []
    for garment, key_prefix in zip(garments, prefixes):
        outer = outer_polygons(body_rest_pts, body_rest_polys, garment, options.outer_mode)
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
        if options.coverage_group:
            report_coverage(body, options.coverage_group, covered, prefix=garment.name if multi else "")
        if probe_indices is not None:
            covered["PROBE"] = list(probe_indices)
            regions["PROBE"] = outer
            openings["PROBE"] = opening_vertices(garment)
            print(f"PROBE {tag}{options.probe_group} {len(probe_indices)}")
        if options.suggest_hide:
            report_hiding_keys(body, covered["POSE"], options.suggest_hide, prefix=garment.name if multi else "")
        part_state.append({
            "garment": garment, "prefix": key_prefix, "outer": outer,
            "regions": regions, "covered": covered, "rest_covered": {k: list(v) for k, v in covered.items()},
            "openings": openings,
        })

    # Precompute inner -> outer layer coverage if --check-layers is requested.
    layer_pairs = []
    if options.check_layers and len(garments) > 1:
        for i in range(len(garments)):
            inner = garments[i]
            in_pts, in_nrm, in_polys = evaluated_mesh_world(inner)
            for j in range(i + 1, len(garments)):
                outer_g = garments[j]
                outer_idx = outer_polygons(in_pts, in_polys, outer_g, options.outer_mode)
                if not outer_idx:
                    record(WARN, f"{inner.name}->{outer_g.name}", "no outward faces over the inner layer; not compared")
                    continue
                cov = covered_vertices(in_pts, in_nrm, outer_g, outer_idx, set(), options.cover_range)["POSE"]
                if not cov:
                    record(WARN, f"{inner.name}->{outer_g.name}",
                           "layers do not overlap at rest within --cover-range; not compared")
                else:
                    print("LAYER_COVERED", inner.name, "under", outer_g.name, len(cov))
                    layer_pairs.append((inner, outer_g, outer_idx, cov, opening_vertices(outer_g)))

    # Validate --sync-key mappings.
    sync_map = {}  # body_key -> [(peer_obj, peer_key_name)]
    peer_by_name = {p.name: p for p in peers}
    for peer_name, body_key, peer_key in options.sync_key:
        if peer_name not in peer_by_name:
            parser.error(f"--sync-key requires --against {peer_name}")
        peer_obj = peer_by_name[peer_name]
        pkeys = peer_obj.data.shape_keys
        if not pkeys or peer_key not in pkeys.key_blocks or pkeys.key_blocks[peer_key] == pkeys.key_blocks[0]:
            parser.error(f"Missing shape key {peer_name}/{peer_key}")
        if not pkeys.use_relative or pkeys.key_blocks[peer_key].mute:
            parser.error(f"Expected unmuted relative shape key: {peer_name}/{peer_key}")
        if pkeys.key_blocks[peer_key].value:
            parser.error(f"Start synchronized key at zero: {peer_name}/{peer_key}")
        sync_map.setdefault(body_key, []).append((peer_obj, peer_key))

    body_keys = body.data.shape_keys.key_blocks if body.data.shape_keys else {}
    for name in parse_list_arg(options.hide):
        hidden = moved_by(body, body_keys[name])
        for st in part_state:
            for region in st["regions"]:
                st["covered"][region] = [index for index in st["covered"][region] if not hidden[index]]
        body_keys[name].value = 1

    report = {
        "source": bpy.data.filepath,
        "body": body.name,
        "garments": garment_names,
        "rig_profile": profile,
        "constraint_cycles": cycles,
        "preserve_volume_warnings": pv_warnings,
        "cover_range_m": options.cover_range,
        "outer_mode": options.outer_mode,
        "hide": options.hide,
        "sync_key": options.sync_key,
        "rest_covered": {st["garment"].name: st["rest_covered"] for st in part_state},
        "samples": [],
    }

    def record_measurement(check, res, crossings):
        if res["poke"]:
            record(FAIL, check, f"poke={res['poke']} worst_mm={res['worst_mm']}")
        if res["near_opening"]:
            record(WARN, check, f"near_opening={res['near_opening']}")
        if crossings:
            record(WARN, check, f"crossing_faces={crossings}")

    def examine(label, view_names, pose_name, expected_keys=None):
        points, _, skin_faces = evaluated_mesh_world(body)
        if probe_faces is not None and skin_faces != probe_faces:
            raise ValueError(f"Body topology changed during {label}")
        cloth_cache = {g.name: evaluated_mesh_world(g) for g in garments}
        peer_cache = {p.name: evaluated_mesh_world(p) for p in peers}
        body_tree = surface(points, skin_faces)
        peer_trees = {p.name: surface(peer_cache[p.name][0], peer_cache[p.name][2]) for p in peers}

        sample = {"label": label, "parts": {}, "layers": {}}
        if options.report or options.sync_key:
            values = {item.name: active_keys(item) for item in [body, *garments, *peers]}
            sample["active_keys"] = values
            if expected_keys:
                for item_obj, kname, exp_val in expected_keys:
                    actual_val = values.get(item_obj.name, {}).get(kname, 0.0)
                    if abs(actual_val - exp_val) > 1e-3:
                        raise ValueError(
                            f"Unexpected key value at {label}: {item_obj.name}/{kname}, expected {exp_val}, got {actual_val}"
                        )

        for st in part_state:
            g = st["garment"]
            cloth, _, faces = cloth_cache[g.name]
            tag = f"{g.name} " if multi else ""
            g_tree = surface(cloth, faces)
            part_entry = {"pairs": {}, "pair_samples": {}, "regions": {}}

            for other_name, other_tree in [(body.name, body_tree), *[(p.name, peer_trees[p.name]) for p in peers]]:
                pairs = sorted(set(g_tree.overlap(other_tree)))
                print("INTERSECTION", f"{tag}{label}", other_name, "pairs", len(pairs), "sample", pairs[:3])
                if pairs:
                    record(WARN, f"{g.name}x{other_name}/{label}", f"crossing_faces={len(pairs)}")
                if options.report:
                    part_entry["pairs"][other_name] = pairs
                    part_entry["pair_samples"][other_name] = pair_world_samples(pairs, cloth, faces)

            for region, indices in st["regions"].items():
                if not st["covered"][region]:
                    part_entry["regions"][region] = None
                    print(region, f"{tag}{label}", "UNMEASURED: no covered vertices")
                    check = f"{g.name}/{region}/{label}"
                    if st["rest_covered"][region]:
                        record(NOT_APPLICABLE, check, "all covered vertices are hidden by --hide")
                    else:
                        record(UNMEASURED, check, "no covered vertices; raise --cover-range or use --outer-mode all",
                               g.name, pose_name)
                    continue
                candidates = [] if options.report else None
                res = measure(points, cloth, faces, indices, st["covered"][region], st["openings"][region], candidates)
                record_measurement(f"{g.name}/{region}/{label}", res, 0)
                if options.report:
                    part_entry.setdefault("candidates", {})[region] = candidates
                part_entry["regions"][region] = res
                print(region, f"{tag}{label}", res)
            sample["parts"][g.name] = part_entry

        for inner, outer_g, outer_idx, cov, openings in layer_pairs:
            in_pts, _, in_faces = cloth_cache[inner.name]
            out_pts, _, out_faces = cloth_cache[outer_g.name]
            res = measure(in_pts, out_pts, out_faces, outer_idx, cov, openings)
            layer_pairs_hit = sorted(set(surface(in_pts, in_faces).overlap(surface(out_pts, out_faces))))
            record_measurement(f"{inner.name}->{outer_g.name}/{label}", res, len(layer_pairs_hit))
            print("LAYER", f"{inner.name}->{outer_g.name}", label, res, "intersections", len(layer_pairs_hit))
            sample["layers"][f"{inner.name}->{outer_g.name}"] = {**res, "intersection_pairs": len(layer_pairs_hit)}

        if options.report:
            report["samples"].append(sample)
        if not options.no_render and view_names:
            render_views(garment_names, options.out, label, shown, 1.6, 600, view_names,
                         frame=options.frame, body_name=body.name, front_axis=profile["front_axis"])

    for label in labels:
        pose_and_record(label, label, poses[label])
        views = ("front_quarter", "side", "back") if label in ("elbows_bent", "sit") else ("front_quarter", "back")
        examine(label, views, label)

    for combo in parse_list_arg(options.keys):
        terms = parse_key_spec(combo)
        active_blocks = []
        expected_list = []
        for key_name, val in terms:
            if key_name not in body_keys:
                parser.error(f"Missing body shape key: {key_name}")
            active_blocks.append((body_keys[key_name], val))
            expected_list.append((body, key_name, val))
            found_any = False
            for st in part_state:
                kb = resolve_garment_key(st["garment"], key_name, st["prefix"])
                if kb is not None:
                    active_blocks.append((kb, val))
                    expected_list.append((st["garment"], kb.name, val))
                    found_any = True
            for peer_obj, peer_key in sync_map.get(key_name, ()):
                kb = peer_obj.data.shape_keys.key_blocks[peer_key]
                active_blocks.append((kb, val))
                expected_list.append((peer_obj, peer_key, val))
            if not found_any:
                raise KeyError(f"No garment carries Shape Key {key_name!r} (checked prefixes {prefixes})")
        for kb, val in active_blocks:
            kb.value = val
        safe_label = combo.replace("+", "_").replace("@", "_at_")
        key_pose_labels = ["rest", "arms_down", "bend"]
        combo_low = combo.lower()
        if options.extended_poses or any(tok in combo_low for tok in ("breast", "bust", "mune", "chest")):
            if "arms_cross" in ALL_POSES:
                key_pose_labels.append("arms_cross")
            if find_breast_roots(armature) and "breast_bounce" in ALL_POSES:
                key_pose_labels.append("breast_bounce")
        if any(tok in combo_low for tok in ("heel", "foot", "shoe", "ankle")) and "wrist_ankle" in ALL_POSES:
            key_pose_labels.append("wrist_ankle")
        for label in key_pose_labels:
            pose_dict = poses.get(label, ALL_POSES[label])
            pose_and_record(f"{safe_label}_{label}", label, pose_dict)
            examine(f"{safe_label}_{label}", ("front_quarter", "side") if label == "rest" else (), label,
                    expected_keys=expected_list if options.sync_key else None)
        for kb, _ in active_blocks:
            kb.value = 0.0

    found = [entry["status"] for entry in statuses]
    result = overall_status(found)
    print("RESULT check_poses", result, {s: found.count(s) for s in (FAIL, UNMEASURED, WARN, NOT_APPLICABLE)})

    if options.report:
        report.update(status=result, statuses=statuses)
        report["tested"] = {st["garment"].name: st["covered"] for st in part_state}
        write_json(options.report, report)

    if options.strict and result in BLOCKING_STATUSES:
        sys.exit(2)


if __name__ == "__main__":
    main()
