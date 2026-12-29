"""Find gaps at collars, cuffs and hems through which the inside of a garment is visible.

  blender -b skinned.blend --factory-startup --disable-autoexec --python-exit-code 1 --python check_openings.py -- \
      --garments Shirt,Jacket --occluders Body_base,Body [--hide Chest_2_OFF,Spine_1_OFF] \
      [--rig-profile rig.json] [--bones "{}.{}"] [--poses rest,arms_down,neck_turn] [--pose-file poses.json] \
      [--azimuth-step 30] [--elevations 0,20,45] [--max-area 0.5] [--min-depth 0.01] [--report openings.json] [--strict] \
      [--not-applicable "LowerArm.L=wide sleeve, two-sided material"]

Unity draws cloth one-sided by default, so a back face seen from outside is a hole in the outfit, while Blender
draws it as ordinary cloth. Every back face is tested towards each camera direction; only front-facing cloth and
the occluders block the view. Visible area is summed per connected region and named after its strongest bone.
Pass every visible skin mesh (body and head) as an occluder, but no hair: hair moves and would hide a gap.
A gap that shows a proper lining is not reported, so look at the oblique close-ups as well.
Garments without an Armature (stage 3-B) are measured at rest only.

  OPENING <pose> <region> area_cm2 .. centre_m .. view azimuth/elevation (0 = front, 90 = the wearer's left)
  RESULT check_openings PASS | FAIL | UNMEASURED      --strict exits with code 2 on FAIL and UNMEASURED
The input .blend is never saved.
"""
import argparse
import math
import os
import sys
from collections import defaultdict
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
    FRONT_TO_YAW_DEG,
    apply_pose,
    load_poses,
    load_rig_profile,
    reset_pose,
    split_missing_bones,
)

RAY_OFFSET = 2e-5
RAY_LENGTH = 10.0
MIN_FACING = 0.1            # Edge-on faces cover no visible area and only add noise.
DEFAULT_POSES = "rest,arms_down,neck_turn"
M2_TO_CM2 = 1e4


def camera_directions(step, elevations, yaw):
    """Unit vectors from the garment towards each camera, keyed by (azimuth, elevation) in degrees."""
    views = {}
    for elevation in elevations:
        for azimuth in range(0, 360, step):
            a, e = math.radians(azimuth + yaw), math.radians(elevation)
            views[azimuth, elevation] = Vector((math.sin(a) * math.cos(e), -math.cos(a) * math.cos(e), math.sin(e)))
    return views


def dominant_bones(item):
    """Strongest vertex group per face, so a region can be named after a body part."""
    names = {g.index: g.name for g in item.vertex_groups}
    result = []
    for face in item.data.polygons:
        total = defaultdict(float)
        for index in face.vertices:
            for group in item.data.vertices[index].groups:
                total[names[group.group]] += group.weight
        result.append(max(total, key=total.get) if total else item.name)
    return result


def triangulated(garments):
    """World-space triangles of all garments with their bone names and shared vertex numbers."""
    points, triangles, bones, base = [], [], [], 0
    for item in garments:
        coordinates, _, polygons = evaluated_mesh_world(item)
        if len(polygons) != len(item.data.polygons):
            raise ValueError(f"{item.name}: apply modifiers other than Armature first")
        for polygon, bone in zip(polygons, dominant_bones(item)):
            for i in range(1, len(polygon) - 1):
                triangles.append([base + polygon[0], base + polygon[i], base + polygon[i + 1]])
                bones.append(bone)
        points.append(coordinates)
        base += len(coordinates)
    return np.concatenate(points), np.array(triangles), bones


def regions_of(visible, triangles):
    """Group visible triangles that share a vertex."""
    parent = {}

    def root(v):
        while parent.setdefault(v, v) != v:
            parent[v] = parent[parent[v]]
            v = parent[v]
        return v

    for face in visible:
        a, b, c = (int(v) for v in triangles[face])
        parent[root(b)] = root(a)
        parent[root(c)] = root(a)
    groups = defaultdict(list)
    for face in visible:
        groups[root(int(triangles[face][0]))].append(face)
    return groups.values()


def visible_openings(garments, occluders, views, min_depth):
    """Largest visible back-face area for each bone region over all views."""
    points, triangles, bones = triangulated(garments)
    corners = points[triangles]
    cross = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    double_area = np.linalg.norm(cross, axis=1)
    normals = cross / np.maximum(double_area, 1e-15)[:, None]
    # Three samples per triangle keep one ray from deciding a whole large face.
    samples = [np.einsum("fij,i->fj", corners, w)
               for w in ((0.6, 0.2, 0.2), (0.2, 0.6, 0.2), (0.2, 0.2, 0.6))]
    skin = []
    for item in occluders:
        coordinates, _, polygons = evaluated_mesh_world(item)
        skin.append(BVHTree.FromPolygons([tuple(p) for p in coordinates], polygons))
    worst = {}
    for view, direction in views.items():
        facing = normals @ np.array(direction)
        front = np.flatnonzero(facing > 0)
        # Culled faces do not block the view, so the cloth tree holds only faces turned to this camera.
        cloth = BVHTree.FromPolygons([tuple(p) for p in points], [tuple(t) for t in triangles[front].tolist()])
        area = {}
        for face in np.flatnonzero((facing < -MIN_FACING) & (double_area > 1e-12)):
            open_samples = 0
            for sample in samples:
                origin = Vector(sample[face]) + direction * RAY_OFFSET
                trees = (cloth, *skin)
                blocked = any(tree.ray_cast(origin, direction, RAY_LENGTH)[0] for tree in trees)
                # A layer close behind fills the view with cloth or skin, so the missing face goes unnoticed.
                backed = any(tree.ray_cast(origin, -direction, min_depth)[0] for tree in trees)
                if not blocked and not backed:
                    open_samples += 1
            if open_samples:
                area[int(face)] = -facing[face] * double_area[face] / 2 * open_samples / len(samples)
        for group in regions_of(list(area), triangles):
            by_bone = defaultdict(float)
            for face in group:
                by_bone[bones[face]] += area[face]
            name, total = max(by_bone, key=by_bone.get), sum(by_bone.values()) * M2_TO_CM2
            if total > worst.get(name, {"area_cm2": 0})["area_cm2"]:
                centre = np.average(corners[group].mean(1), axis=0, weights=[area[f] for f in group])
                worst[name] = {"area_cm2": round(total, 2), "centre_m": centre.round(3).tolist(),
                               "azimuth": view[0], "elevation": view[1]}
    return worst


def main():
    configure_utf8_stdout()
    ensure_object_mode()
    parser = argparse.ArgumentParser()
    parser.add_argument("--garments", required=True, help="Comma-separated garments worn together")
    parser.add_argument("--occluders", required=True, help="Every visible skin mesh, e.g. Body_base,Body")
    parser.add_argument("--hide", default="", help="Body Shape Keys the outfit sets to 1")
    parser.add_argument("--rig-profile")
    parser.add_argument("--bones", default="{}.{}")
    parser.add_argument("--poses", help=f"Default: {DEFAULT_POSES}, or rest without an Armature")
    parser.add_argument("--pose-file")
    parser.add_argument("--azimuth-step", type=int, default=30)
    parser.add_argument("--elevations", default="0,20,45", help="Camera heights in degrees")
    parser.add_argument("--max-area", type=float, default=0.5, help="Allowed visible inside per region in cm2")
    parser.add_argument("--min-depth", type=float, default=0.01,
                        help="Ignore back faces with cloth or skin closer than this behind them, in metres")
    parser.add_argument("--not-applicable", action="append", default=[], metavar="REGION=REASON",
                        help="Accept an opening whose inside is meant to be seen")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--strict", action="store_true")
    options = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])

    garments = [bpy.data.objects[n] for n in parse_list_arg(options.garments)]
    occluders = [bpy.data.objects[n] for n in parse_list_arg(options.occluders)]
    exempt = {}
    for entry in options.not_applicable:
        name, _, reason = entry.partition("=")
        if not reason.strip():
            parser.error(f"--not-applicable needs a reason: {entry!r}")
        exempt[name] = reason.strip()
    for key in parse_list_arg(options.hide):
        found = [o.data.shape_keys.key_blocks[key] for o in occluders
                 if o.data.shape_keys and key in o.data.shape_keys.key_blocks]
        if not found:
            parser.error(f"Unknown Shape Key for --hide: {key!r}")
        for block in found:
            block.value = 1.0

    profile = load_rig_profile(options.rig_profile, options.bones)
    poses = load_poses(options.pose_file, base_poses=ALL_POSES)
    armature = next((find_armature(g) for g in garments if find_armature(g)), None)
    labels = parse_list_arg(options.poses or (DEFAULT_POSES if armature else "rest"))
    unknown = set(labels) - poses.keys()
    if unknown:
        parser.error(f"Unknown poses: {sorted(unknown)}")
    if armature is None and labels != ["rest"]:
        parser.error("Poses other than rest need an Armature on the garments")
    ensure_pose_mode_eval(armature)
    views = camera_directions(options.azimuth_step, [float(e) for e in parse_list_arg(options.elevations)],
                              FRONT_TO_YAW_DEG[profile.get("front_axis", "-Y")])

    statuses, report = [], {}
    for label in labels:
        required = []
        if armature:
            reset_pose(armature)
            missing = apply_pose(armature, poses[label], options.bones, profile=profile)
            required, _ = split_missing_bones(poses[label], missing)
        bpy.context.view_layer.update()
        if required:
            statuses.append(UNMEASURED)
            print("STATUS", UNMEASURED, label, f"pose incomplete, missing bones {required}")
        report[label] = visible_openings(garments, occluders, views, options.min_depth)
        for name, found in sorted(report[label].items(), key=lambda item: -item[1]["area_cm2"]):
            if found["area_cm2"] <= options.max_area:
                continue
            status = NOT_APPLICABLE if name in exempt else FAIL
            statuses.append(status)
            found["status"] = status
            print("OPENING", label, name, "area_cm2", found["area_cm2"], "centre_m", found["centre_m"],
                  "view", f"{found['azimuth']}/{found['elevation']:g}", status, exempt.get(name, ""))
    result = overall_status(statuses)
    print("RESULT check_openings", result)
    if options.report:
        write_json(options.report, {"status": result, "max_area_cm2": options.max_area, "poses": report})
    if options.strict and result in BLOCKING_STATUSES:
        sys.exit(2)


if __name__ == "__main__":
    main()
