"""Shared rig profile, bone mapping, and world-space posing utilities.

Not intended to be executed directly. Centralizes pose presets, A-pose compensation,
cross-convention bone resolution (VRChat/Unity, VRoid/VRM, Mixamo, custom maps),
and dependency-cycle diagnostics so simulate_cloth.py, check_poses.py, and
diagnose_topology.py always share identical pose math.
"""
import json
import math
import re
import sys
from pathlib import Path

import bpy
from mathutils import Matrix, Vector

sys.dont_write_bytecode = True
from _common import ensure_pose_mode_eval  # noqa: E402

# Canonical pose library for a T-pose rig facing -Y with +Z up and left arm along +X.
# Each entry maps canonical bone -> (axis, degrees) or (axis, left_deg, right_deg).
# Paired bones mirror Y and Z rotations on the right side (except 3-tuple explicit angles).
CORE_POSES = {
    "rest": {},
    "arms_down": {"Shoulder": ("Y", 8), "UpperArm": ("Y", 62)},
    "arms_up": {"Shoulder": ("Y", -20), "UpperArm": ("Y", -50)},
    "arms_forward": {"Shoulder": ("Z", -12), "UpperArm": ("Z", -70)},
    "elbows_bent": {"Shoulder": ("Y", 8), "UpperArm": ("Y", 65), "LowerArm": ("X", -115)},
    "squat": {"UpperLeg": ("X", -95), "LowerLeg": ("X", 110), "Spine": ("X", 20), "UpperArm": ("Y", 50)},
    "sit": {"UpperLeg": ("X", -95), "LowerLeg": ("X", 95), "Spine": ("X", 10),
            "UpperArm": ("Y", 58), "LowerArm": ("X", -75)},
    "twist": {"Spine": ("Z", 20), "Chest": ("Z", 20), "UpperArm": ("Y", 50)},
    "bend": {"Spine": ("X", 25), "Chest": ("X", 20), "UpperArm": ("Y", 40)},
}

EXTENDED_POSES = {
    "arms_asym": {"Shoulder": ("Y", -20, -8), "UpperArm": ("Y", -55, -62), "Spine": ("Z", 12)},
    "head_tilt": {"Neck": ("X", 18), "Head": ("Z", 25), "UpperArm": ("Y", 55)},
    # Twist/roll & abduction poses catch candy-wrapper sleeve collapse and crotch/skirt tearing.
    "forearm_twist": {"Shoulder": ("Y", 6), "UpperArm": ("Y", 55), "LowerArm": ("Z", 110)},
    "upperarm_roll": {"Shoulder": ("Z", -10), "UpperArm": ("Z", -60), "UpperArm_roll": ("Y", 55)},
    "wide_stance": {"UpperLeg": ("Y", 32), "UpperArm": ("Y", 50)},
}

ALL_POSES = {**CORE_POSES, **EXTENDED_POSES}

# Common naming aliases for auto-detection across VRChat, VRoid/VRM, Mixamo, and Blender rigs.
UNPAIRED_ALIASES = {
    "Hips": ("Hips", "hips", "J_Bip_C_Hips", "mixamorig:Hips", "pelvis", "Pelvis"),
    "Spine": ("Spine", "spine", "J_Bip_C_Spine", "mixamorig:Spine", "spine.001"),
    "Chest": ("Chest", "chest", "J_Bip_C_Chest", "mixamorig:Spine1", "spine.002"),
    "UpperChest": ("UpperChest", "Upper_Chest", "J_Bip_C_UpperChest", "mixamorig:Spine2", "spine.003"),
    "Neck": ("Neck", "neck", "J_Bip_C_Neck", "mixamorig:Neck"),
    "Head": ("Head", "head", "J_Bip_C_Head", "mixamorig:Head"),
}

PAIRED_ALIASES = {
    "Shoulder": ("{0}.{1}", "{0}_{1}", "{2}{0}", "J_Bip_{1}_{0}", "mixamorig:{2}{0}",
                 "clavicle_{l}", "Clavicle.{1}", "Clavicle_{1}"),
    "UpperArm": ("{0}.{1}", "{0}_{1}", "{2}{0}", "J_Bip_{1}_{0}", "mixamorig:{2}Arm",
                 "Arm.{1}", "Arm_{1}", "upper_arm.{1}", "Upper_Arm.{1}", "Upper_Arm_{1}"),
    "LowerArm": ("{0}.{1}", "{0}_{1}", "{2}{0}", "J_Bip_{1}_{0}", "mixamorig:{2}ForeArm",
                 "Elbow.{1}", "ForeArm.{1}", "ForeArm_{1}", "forearm.{1}", "Lower_Arm.{1}", "Lower_Arm_{1}"),
    "Hand": ("{0}.{1}", "{0}_{1}", "{2}{0}", "J_Bip_{1}_{0}", "mixamorig:{2}Hand", "Wrist.{1}", "hand.{1}"),
    "UpperLeg": ("{0}.{1}", "{0}_{1}", "{2}{0}", "J_Bip_{1}_{0}", "mixamorig:{2}UpLeg",
                 "Thigh.{1}", "Thigh_{1}", "thigh.{1}", "Upper_Leg.{1}", "Upper_Leg_{1}"),
    "LowerLeg": ("{0}.{1}", "{0}_{1}", "{2}{0}", "J_Bip_{1}_{0}", "mixamorig:{2}Leg",
                 "Knee.{1}", "Shin.{1}", "shin.{1}", "Lower_Leg.{1}", "Lower_Leg_{1}"),
    "Foot": ("{0}.{1}", "{0}_{1}", "{2}{0}", "J_Bip_{1}_{0}", "mixamorig:{2}Foot", "Ankle.{1}", "foot.{1}"),
}

FRONT_TO_YAW_DEG = {
    "-Y": 0.0,
    "+Y": 180.0,
    "+X": 90.0,
    "-X": -90.0,
}


def default_rig_profile():
    return {
        "front_axis": "-Y",
        "up_axis": "+Z",
        "rest_pose": "T",
        "a_pose_arm_deg": 0.0,
        "bone_pattern": "{}.{}",
        "bones": {},
    }


def load_rig_profile(path=None, bone_pattern="{}.{}"):
    profile = default_rig_profile()
    profile["bone_pattern"] = bone_pattern
    if path:
        raw = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        if not isinstance(raw, dict):
            raise ValueError(f"Rig profile must be a JSON object: {path}")
        profile.update({k: v for k, v in raw.items() if k != "bones"})
        if isinstance(raw.get("bones"), dict):
            profile["bones"].update(raw["bones"])
    if profile["front_axis"] not in FRONT_TO_YAW_DEG:
        raise ValueError(f"Unsupported front_axis {profile['front_axis']!r}; choose from {list(FRONT_TO_YAW_DEG)}")
    return profile


def detect_bone_map(armature, bone_pattern="{}.{}"):
    """Resolve canonical Humanoid bone names against an arbitrary armature."""
    existing = set(armature.data.bones.keys())
    mapping = {}
    for canonical, candidates in UNPAIRED_ALIASES.items():
        for name in candidates:
            if name in existing:
                mapping[canonical] = name
                break
    for canonical, patterns in PAIRED_ALIASES.items():
        for side, full, low in (("L", "Left", "l"), ("R", "Right", "r")):
            key = f"{canonical}.{side}"
            # Prefer explicit bone_pattern first.
            primary = bone_pattern.format(canonical, side)
            if primary in existing:
                mapping[key] = primary
                continue
            for pat in patterns:
                candidate = pat.format(canonical, side, full, l=low)
                if candidate in existing:
                    mapping[key] = candidate
                    break
    return mapping


def detect_rest_pose(armature, bone_map):
    """Estimate whether the rig is in T-pose or A-pose from UpperArm rest vectors."""
    angles = []
    for side in ("L", "R"):
        arm_name = bone_map.get(f"UpperArm.{side}")
        if not arm_name or arm_name not in armature.data.bones:
            continue
        arm_bone = armature.data.bones[arm_name]
        head = armature.matrix_world @ arm_bone.head_local
        lower_name = bone_map.get(f"LowerArm.{side}")
        if lower_name and lower_name in armature.data.bones:
            tail = armature.matrix_world @ armature.data.bones[lower_name].head_local
        else:
            tail = armature.matrix_world @ arm_bone.tail_local
        vec = tail - head
        horiz = math.hypot(vec.x, vec.y)
        if horiz > 1e-4:
            # Downward angle below horizontal in degrees (0 = T-pose, 30-50 = A-pose).
            down_deg = math.degrees(math.atan2(-vec.z, horiz))
            angles.append(down_deg)
    if not angles:
        return "T", 0.0
    mean_deg = sum(angles) / len(angles)
    if mean_deg >= 12.0:
        return "A", round(mean_deg, 1)
    return "T", round(max(mean_deg, 0.0), 1)


def detect_front_axis(armature, bone_map):
    """Estimate facing direction from Foot/Toes or Head/Nose if available; defaults to -Y."""
    foot_l = bone_map.get("Foot.L")
    if foot_l and foot_l in armature.data.bones:
        b = armature.data.bones[foot_l]
        v = (armature.matrix_world @ b.tail_local) - (armature.matrix_world @ b.head_local)
        if abs(v.y) > abs(v.x) and abs(v.y) > 0.01:
            return "-Y" if v.y < 0 else "+Y"
        if abs(v.x) > abs(v.y) and abs(v.x) > 0.01:
            return "+X" if v.x > 0 else "-X"
    return "-Y"


def build_rig_profile(armature, bone_pattern="{}.{}"):
    bone_map = detect_bone_map(armature, bone_pattern)
    rest_pose, a_pose_deg = detect_rest_pose(armature, bone_map)
    front_axis = detect_front_axis(armature, bone_map)
    return {
        "front_axis": front_axis,
        "up_axis": "+Z",
        "rest_pose": rest_pose,
        "a_pose_arm_deg": a_pose_deg if rest_pose == "A" else 0.0,
        "bone_pattern": bone_pattern,
        "bones": bone_map,
    }


def load_poses(path=None, base_poses=None):
    poses = dict(base_poses if base_poses is not None else CORE_POSES)
    if path:
        extra = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        if not isinstance(extra, dict) or not extra:
            raise ValueError("Expected a nonempty JSON object of named poses")
        for label, bones in extra.items():
            if not re.fullmatch(r"[\w-]+", label) or label in poses or label == "current":
                raise ValueError(f"Invalid or reserved pose name: {label}")
            if not isinstance(bones, dict) or not bones:
                raise ValueError(f"Expected rotations for {label}")
            parsed = {}
            for bone, rotation in bones.items():
                if not (bone and isinstance(rotation, list) and len(rotation) in (2, 3)
                        and rotation[0] in ("X", "Y", "Z")
                        and all(type(v) in (float, int) and math.isfinite(v) for v in rotation[1:])):
                    raise ValueError(f"Invalid rotation for {label}/{bone}: {rotation}")
                parsed[bone] = tuple(rotation)
            poses[label] = parsed
    return poses


def reset_pose(armature):
    ensure_pose_mode_eval(armature)
    for bone in armature.pose.bones:
        bone.matrix_basis = Matrix.Identity(4)
    bpy.context.view_layer.update()


def _resolve_bone_name(armature, canonical, side, profile):
    bones = armature.pose.bones
    custom = profile.get("bones", {})
    if side is None:
        if canonical in custom and custom[canonical] in bones:
            return custom[canonical]
        if canonical in bones:
            return canonical
        for alias in UNPAIRED_ALIASES.get(canonical, ()):
            if alias in bones:
                return alias
        return None
    key = f"{canonical}.{side}"
    if key in custom and custom[key] in bones:
        return custom[key]
    formatted = profile.get("bone_pattern", "{}.{}").format(canonical, side)
    if formatted in bones:
        return formatted
    full = "Left" if side == "L" else "Right"
    low = side.lower()
    for pat in PAIRED_ALIASES.get(canonical, ()):
        candidate = pat.format(canonical, side, full, l=low)
        if candidate in bones:
            return candidate
    return None


def _axis_vector(axis_name, front_axis):
    base = {"X": Vector((1, 0, 0)), "Y": Vector((0, 1, 0)), "Z": Vector((0, 0, 1))}[axis_name]
    yaw = FRONT_TO_YAW_DEG.get(front_axis, 0.0)
    if yaw == 0.0:
        return base
    return (Matrix.Rotation(math.radians(yaw), 3, "Z") @ base).normalized()


def rotate_bone_world(armature, bone_name, axis_vec, degrees):
    if not bone_name or bone_name not in armature.pose.bones:
        return False
    bone = armature.pose.bones[bone_name]
    bpy.context.view_layer.update()
    world = armature.matrix_world @ bone.matrix
    pivot = Matrix.Translation(world.translation)
    rot = Matrix.Rotation(math.radians(degrees), 4, axis_vec)
    turned = pivot @ rot @ pivot.inverted() @ world
    bone.matrix = armature.matrix_world.inverted() @ turned
    bpy.context.view_layer.update()
    return True


def apply_pose(armature, pose, bone_pattern="{}.{}", profile=None):
    """Apply a named pose dictionary with A-pose compensation and rig-profile bone resolution.

    Returns a list of canonical bone entries that could not be found on the armature.
    """
    ensure_pose_mode_eval(armature)
    reset_pose(armature)
    prof = profile if profile is not None else load_rig_profile(None, bone_pattern)
    front_axis = prof.get("front_axis", "-Y")
    a_pose_deg = float(prof.get("a_pose_arm_deg", 0.0)) if prof.get("rest_pose", "T").upper() == "A" else 0.0
    missing = []

    for raw_name, spec in pose.items():
        # Strip optional suffix like "UpperArm_roll" so a second rotation can target the same bone.
        canonical = raw_name.split("_", 1)[0] if raw_name.endswith("_roll") else raw_name
        axis_name = spec[0]
        axis_vec = _axis_vector(axis_name, front_axis)

        if len(spec) == 3:
            _, left_deg, right_deg = spec
            if canonical == "UpperArm" and axis_name == "Y" and a_pose_deg:
                left_deg = left_deg - a_pose_deg
                right_deg = right_deg + a_pose_deg
            for side, deg in (("L", left_deg), ("R", right_deg)):
                target = _resolve_bone_name(armature, canonical, side, prof)
                if not rotate_bone_world(armature, target, axis_vec, deg):
                    missing.append(f"{canonical}.{side}")
            continue

        _, degrees = spec
        # Direct unpaired bone (or exact bone name in pose file).
        direct = _resolve_bone_name(armature, canonical, None, prof)
        if direct is not None:
            rotate_bone_world(armature, direct, axis_vec, degrees)
            # Distribute Chest bend/twist slightly into UpperChest if present on the rig.
            if canonical == "Chest":
                upper = _resolve_bone_name(armature, "UpperChest", None, prof)
                if upper is not None:
                    rotate_bone_world(armature, upper, axis_vec, degrees * 0.4)
            continue

        adj_deg = degrees
        if canonical == "UpperArm" and axis_name == "Y" and a_pose_deg and not raw_name.endswith("_roll"):
            # Compensate for A-pose rest angle so arms_down / arms_up reach the same world angle.
            adj_deg = degrees - a_pose_deg
        found_any = False
        for side, sign in (("L", 1), ("R", -1)):
            target = _resolve_bone_name(armature, canonical, side, prof)
            deg = adj_deg if axis_name == "X" else adj_deg * sign
            if rotate_bone_world(armature, target, axis_vec, deg):
                found_any = True
            else:
                missing.append(f"{canonical}.{side}")
        if not found_any and canonical not in PAIRED_ALIASES:
            missing.append(canonical)

    return missing


def detect_constraint_cycles(armature):
    """Static check for parent/constraint cycles among bones in an Armature."""
    if armature is None or armature.type != "ARMATURE":
        return []
    graph = {}
    for pb in armature.pose.bones:
        deps = set()
        if pb.parent:
            deps.add(pb.parent.name)
        for con in pb.constraints:
            if con.mute:
                continue
            target = getattr(con, "target", None)
            subtarget = getattr(con, "subtarget", "")
            if target == armature and subtarget:
                deps.add(subtarget)
        graph[pb.name] = deps

    state = {}  # 0=unvisited, 1=visiting, 2=done
    cycles = []

    def dfs(node, trail):
        state[node] = 1
        for nxt in graph.get(node, ()):
            if nxt not in graph:
                continue
            if state.get(nxt, 0) == 1:
                idx = trail.index(nxt)
                cycles.append(trail[idx:] + [nxt])
            elif state.get(nxt, 0) == 0:
                dfs(nxt, trail + [nxt])
        state[node] = 2

    for bone_name in graph:
        if state.get(bone_name, 0) == 0:
            dfs(bone_name, [bone_name])
    return cycles
