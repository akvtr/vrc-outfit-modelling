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
# Append '#2' (or '_roll') to apply a second world-axis rotation to the same bone.
CORE_POSES = {
    "rest": {},
    # 72 deg + 10 deg clavicle reaches natural resting arm hang (~82 deg) to expose armpit/sleeve clipping.
    "arms_down": {"Shoulder": ("Y", 10), "UpperArm": ("Y", 72)},
    # 80 deg + 25 deg clavicle tests real overhead shoulder/armpit stretch rather than shallow lifts.
    "arms_up": {"Shoulder": ("Y", -25), "UpperArm": ("Y", -80)},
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
    # A full stride: long narrow hems stretch between the legs here while squat and sit still look fine.
    "walk": {"UpperLeg": ("X", -35, 25), "LowerLeg": ("X", 15, 30), "Shoulder": ("Y", 6), "UpperArm": ("Y", 56)},
    # A leg points down, not sideways like an arm, so abduction needs the opposite Y sign.
    "wide_stance": {"UpperLeg": ("Y", -32), "UpperArm": ("Y", 50)},
    # VRChat-specific high-frequency VR & FBT poses.
    "arms_cross": {"Shoulder": ("Z", -16), "UpperArm": ("Y", 42), "UpperArm#2": ("Z", -68), "LowerArm": ("Z", -85)},
    "arms_overhead": {"Shoulder": ("Y", -32), "UpperArm": ("Y", -105)},
    "neck_turn": {"Neck": ("Z", 28), "Head": ("Z", 35), "Neck#2": ("X", 18), "UpperArm": ("Y", 70)},
    "wrist_ankle": {"UpperArm": ("Y", 68), "LowerArm": ("X", -55), "Hand": ("Y", 45),
                    "Foot": ("X", 35), "Toes": ("X", -25)},
    # Bend the knee while its hinge is still on X, then roll, flex, and open the hip so the shin folds
    # inward. Ankles stop short of the midline because crossed shins would register as cloth poke-through.
    "fbt_sit": {"LowerLeg": ("X", 100), "UpperLeg": ("Z", 60), "UpperLeg#2": ("X", -85), "UpperLeg#3": ("Z", 50),
                "Spine": ("X", 12), "UpperArm": ("Y", 65)},
    "back_bend": {"Spine": ("X", -18), "Chest": ("X", -18), "UpperArm": ("Y", 58)},
    # Tests dynamic breast PhysBone droop + sway against garment chest weighting (especially --breast-dampen).
    "breast_bounce": {"Breast": ("X", 24), "Breast#2": ("Z", 14), "UpperArm": ("Y", 65)},
}

ALL_POSES = {**CORE_POSES, **EXTENDED_POSES}

# Case-insensitive prefixes used to locate breast PhysBone chains across VRChat/VRM avatars.
DEFAULT_BREAST_PREFIXES = (
    "Breast_", "Breast.", "Bust_", "Bust.", "Mune_", "Mune.", "Oppai_", "Oppai.",
    "Chichi_", "Chest_L", "Chest_R", "Chest.L", "Chest.R", "J_Sec_L_Bust", "J_Sec_R_Bust",
)

# Comprehensive L/R mirror patterns supporting suffix (.L/_L/-L), prefix (Left/L_/J_Bip_L_),
# and infix (_L_/_L./.L.) naming such as Plum's Breast_L_Root, Breast_L.001, and Skirt_L_01.
_LEFT_MIRROR_PATTERNS = (
    (re.compile(r"^(.+)\.L$"), r"\1.R"),
    (re.compile(r"^(.+)_L$"), r"\1_R"),
    (re.compile(r"^(.+)-L$"), r"\1-R"),
    (re.compile(r"^(.+)\.l$"), r"\1.r"),
    (re.compile(r"^(.+)_l$"), r"\1_r"),
    (re.compile(r"^J_([A-Za-z]+)_L_(.+)$"), r"J_\1_R_\2"),
    (re.compile(r"^mixamorig:Left(.+)$"), r"mixamorig:Right\1"),
    (re.compile(r"^Left(.+)$"), r"Right\1"),
    (re.compile(r"^(.+[._-])Left([._-].*|$)$"), r"\1Right\2"),
    (re.compile(r"^L([._-].+)$"), r"R\1"),
    (re.compile(r"^(.+?[._-])L([._-].+)$"), r"\1R\2"),
    (re.compile(r"^(.+?[._-])l([._-].+)$"), r"\1r\2"),
)
_RIGHT_MIRROR_PATTERNS = (
    (re.compile(r"^(.+)\.R$"), r"\1.L"),
    (re.compile(r"^(.+)_R$"), r"\1_L"),
    (re.compile(r"^(.+)-R$"), r"\1-L"),
    (re.compile(r"^(.+)\.r$"), r"\1.l"),
    (re.compile(r"^(.+)_r$"), r"\1_l"),
    (re.compile(r"^J_([A-Za-z]+)_R_(.+)$"), r"J_\1_L_\2"),
    (re.compile(r"^mixamorig:Right(.+)$"), r"mixamorig:Left\1"),
    (re.compile(r"^Right(.+)$"), r"Left\1"),
    (re.compile(r"^(.+[._-])Right([._-].*|$)$"), r"\1Left\2"),
    (re.compile(r"^R([._-].+)$"), r"L\1"),
    (re.compile(r"^(.+?[._-])R([._-].+)$"), r"\1L\2"),
    (re.compile(r"^(.+?[._-])r([._-].+)$"), r"\1l\2"),
)


def mirror_bone_name(name):
    """Return (side, mirrored_name) where side is 'L', 'R', or None for center bones."""
    for pat, repl in _LEFT_MIRROR_PATTERNS:
        if pat.match(name):
            return "L", pat.sub(repl, name)
    for pat, repl in _RIGHT_MIRROR_PATTERNS:
        if pat.match(name):
            return "R", pat.sub(repl, name)
    return None, name


def is_breast_bone(name, prefixes=DEFAULT_BREAST_PREFIXES):
    """Case-insensitive check for breast physics/deform bones across avatar naming schemes."""
    low = name.lower()
    for p in prefixes:
        if p and low.startswith(p.lower()):
            return True
    return False


def find_breast_roots(armature, prefixes=DEFAULT_BREAST_PREFIXES):
    """Find top-most breast bones (paired by L/R side) to pose dynamic breast bounce."""
    if armature is None or armature.type != "ARMATURE":
        return []
    roots = []
    for bone in armature.data.bones:
        if not is_breast_bone(bone.name, prefixes):
            continue
        # Only pose the root of each breast chain so child segments follow naturally.
        if bone.parent and is_breast_bone(bone.parent.name, prefixes):
            continue
        side, _ = mirror_bone_name(bone.name)
        if side is None:
            head_x = (armature.matrix_world @ bone.head_local).x
            side = "L" if head_x >= 0 else "R"
        roots.append((bone.name, side))
    return roots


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
    "Toes": ("Toe.{1}", "Toe_{1}", "{0}.{1}", "{0}_{1}", "{2}ToeBase", "J_Bip_{1}_ToeBase",
             "mixamorig:{2}ToeBase", "toe.{1}", "toes.{1}"),
}

# Unity Humanoid does not require these, so a rig without them is valid and a pose can skip them.
OPTIONAL_BONES = {"Shoulder", "Chest", "Neck", "Toes", "Breast"}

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
    split_missing_bones() separates the ones that invalidate the pose from the optional ones.
    """
    ensure_pose_mode_eval(armature)
    reset_pose(armature)
    prof = profile if profile is not None else load_rig_profile(None, bone_pattern)
    front_axis = prof.get("front_axis", "-Y")
    a_pose_deg = float(prof.get("a_pose_arm_deg", 0.0)) if prof.get("rest_pose", "T").upper() == "A" else 0.0
    missing = []

    for raw_name, spec in pose.items():
        # Strip optional suffix like "UpperArm#2" or "UpperArm_roll" so multiple rotations can target one bone.
        is_secondary = "#" in raw_name or raw_name.endswith("_roll")
        canonical = raw_name.split("#", 1)[0]
        if canonical.endswith("_roll"):
            canonical = canonical[:-5]
        axis_name = spec[0]
        axis_vec = _axis_vector(axis_name, front_axis)

        if canonical == "Breast":
            _, degrees = spec[:2]
            breast_roots = find_breast_roots(armature)
            if not breast_roots:
                missing.append(canonical)
            for bname, side in breast_roots:
                sign = 1 if side == "L" else -1
                deg = degrees if axis_name == "X" else degrees * sign
                rotate_bone_world(armature, bname, axis_vec, deg)
            continue

        if len(spec) == 3:
            _, left_deg, right_deg = spec
            if canonical == "UpperArm" and axis_name == "Y" and a_pose_deg and not is_secondary:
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
        if canonical == "UpperArm" and axis_name == "Y" and a_pose_deg and not is_secondary:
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


def split_missing_bones(pose, missing):
    """Return (required, optional) missing bones for a pose.

    Optional bones become required when they are the only thing the pose tests besides the arms,
    which are lowered in most poses just to clear the torso.
    """
    names = sorted(set(missing))
    tested = {re.split(r"#|_roll$", raw)[0] for raw in pose} - {"UpperArm"}
    absent = {name.split(".", 1)[0] for name in names}
    if tested and tested <= absent:
        return names, []
    required = [name for name in names if name.split(".", 1)[0] not in OPTIONAL_BONES]
    return required, [name for name in names if name not in required]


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
