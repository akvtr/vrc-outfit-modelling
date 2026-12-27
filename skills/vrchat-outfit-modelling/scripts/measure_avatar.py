"""Print measurements for an avatars/<avatar>.md file and optionally export a rig profile JSON.

blender -b --factory-startup --disable-autoexec --python-exit-code 1 --python measure_avatar.py -- \
    AVATAR.fbx [FACE_MESH] [--skip-keys-on Body] [--rig-profile-out rig.json] [--json-out report.json]

Supports .fbx, .blend, .glb/.gltf, and .obj inputs; nothing in the source file is modified.
Outputs FBX axes and units (when available), detected front axis / T-or-A rest pose, world-space
bones in metres, meshes, and each Shape Key as (name, moved vertices, largest movement in mm).
By convention in VRChat avatars, the head/face mesh is typically named "Body" while the torso/limbs
mesh is named "Body_base", "BodyBase", or "Body2"; keys on --skip-keys-on (default: "Body") are
summarized instead of dumped verbosely. Pass --skip-keys-on "" to dump every mesh's Shape Keys.
"""
import argparse
import os
import sys

import bpy

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import configure_utf8_stdout, parse_list_arg, world_height, write_json  # noqa: E402
from _rig import build_rig_profile  # noqa: E402


def inspect_fbx_header(path):
    header = {"fbx_version": None, "creator": None, "globals": []}
    if not path.lower().endswith(".fbx"):
        return header
    try:
        from io_scene_fbx import parse_fbx
    except ImportError:
        print("NOTE io_scene_fbx.parse_fbx unavailable in this Blender build; skipping raw FBX header parse")
        return header
    root, version = parse_fbx.parse(path)
    header["fbx_version"] = version
    print("FBXVERSION", version)
    for element in root.elems:
        if element.id == b"GlobalSettings":
            for group in element.elems:
                for prop in group.elems:
                    vals = [p for p in prop.props]
                    header["globals"].append([str(v) for v in vals])
                    print("GLOBAL", vals)
        if element.id == b"Creator":
            header["creator"] = [str(p) for p in element.props]
            print("CREATOR", element.props)
    return header


def load_source(path):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".blend":
        bpy.ops.wm.open_mainfile(filepath=path)
        return
    bpy.ops.wm.read_factory_settings(use_empty=True)
    if ext == ".fbx":
        bpy.ops.import_scene.fbx(filepath=path)
    elif ext in (".glb", ".gltf"):
        bpy.ops.import_scene.gltf(filepath=path)
    elif ext == ".obj":
        if hasattr(bpy.ops.wm, "obj_import"):
            bpy.ops.wm.obj_import(filepath=path)
        else:
            bpy.ops.import_scene.obj(filepath=path)
    else:
        raise ValueError(f"Unsupported input format: {ext} ({path})")


def main():
    configure_utf8_stdout()
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    parser = argparse.ArgumentParser(description="Measure an avatar or 3D model without saving.")
    parser.add_argument("source", help="Input .fbx, .blend, .glb/.gltf, or .obj file")
    parser.add_argument("face_mesh_positional", nargs="?", default=None,
                        help="Optional legacy positional face mesh name to skip verbose keys")
    parser.add_argument("--skip-keys-on", default=None,
                        help="Comma-separated mesh names whose Shape Keys are summarized (default: Body; '' for none)")
    parser.add_argument("--bones", default="{}.{}", help="Fallback paired bone naming pattern (default: '{}.{}')")
    parser.add_argument("--rig-profile-out", help="Write detected rig profile JSON for pose/skin scripts")
    parser.add_argument("--json-out", help="Write full measurement report as JSON")
    options = parser.parse_args(argv)

    path = os.path.abspath(options.source)
    if options.skip_keys_on is not None:
        skip_meshes = set(parse_list_arg(options.skip_keys_on))
    elif options.face_mesh_positional is not None:
        skip_meshes = set(parse_list_arg(options.face_mesh_positional))
    else:
        # VRChat avatars conventionally name the face/head mesh "Body".
        skip_meshes = {"Body"}

    header = inspect_fbx_header(path)
    load_source(path)

    armatures = [o for o in bpy.data.objects if o.type == "ARMATURE"]
    mesh_objects = [o for o in bpy.data.objects if o.type == "MESH"]
    height_m = round(world_height(mesh_objects), 4)
    print("HEIGHT_M", height_m, "ARMATURES", len(armatures), "MESHES", len(mesh_objects))

    report = {
        "source": path,
        "header": header,
        "height_m": height_m,
        "armatures": [],
        "meshes": [],
        "rig_profile": None,
    }

    for idx, armature in enumerate(armatures):
        print("ARMATURE", armature.name, tuple(round(v, 5) for v in armature.scale),
              tuple(round(v, 4) for v in armature.rotation_euler), "bones", len(armature.data.bones))
        profile = build_rig_profile(armature, options.bones)
        print("RIG_DETECT", armature.name, "front", profile["front_axis"],
              "rest_pose", profile["rest_pose"], "a_pose_arm_deg", profile["a_pose_arm_deg"],
              "mapped_bones", len(profile["bones"]))
        if idx == 0:
            report["rig_profile"] = profile
            if options.rig_profile_out:
                write_json(options.rig_profile_out, profile)
                print("RIG_PROFILE_SAVED", os.path.abspath(options.rig_profile_out))

        bones_out = []

        def walk(bone, depth):
            head = [round(v, 4) for v in (armature.matrix_world @ bone.head_local)]
            tail = [round(v, 4) for v in (armature.matrix_world @ bone.tail_local)]
            print("BONE", "  " * depth + bone.name, head, tail)
            bones_out.append({"name": bone.name, "parent": bone.parent.name if bone.parent else None,
                              "deform": bone.use_deform, "head": head, "tail": tail})
            for child in bone.children:
                walk(child, depth + 1)

        for bone in armature.data.bones:
            if bone.parent is None:
                walk(bone, 0)
        report["armatures"].append({
            "name": armature.name,
            "scale": [round(v, 5) for v in armature.scale],
            "rotation_euler": [round(v, 4) for v in armature.rotation_euler],
            "bone_count": len(armature.data.bones),
            "profile": profile,
            "bones": bones_out,
        })

    for item in mesh_objects:
        item.data.calc_loop_triangles()
        info = {
            "name": item.name,
            "parent": item.parent.name if item.parent else None,
            "scale": [round(v, 4) for v in item.scale],
            "rot": [round(v, 3) for v in item.rotation_euler],
            "slots": [s.name for s in item.material_slots],
            "uv": [u.name for u in item.data.uv_layers],
            "verts": len(item.data.vertices),
            "triangles": len(item.data.loop_triangles),
            "groups": len(item.vertex_groups),
            "shape_keys": [],
        }
        print("MESH", item.name, "parent", info["parent"], "scale", tuple(info["scale"]),
              "rot", tuple(info["rot"]), "slots", info["slots"], "uv", info["uv"],
              "verts", info["verts"], "tris", info["triangles"], "groups", info["groups"])
        keys = item.data.shape_keys
        if keys and len(keys.key_blocks) > 1:
            if item.name in skip_meshes:
                count = len(keys.key_blocks) - 1
                print("KEYS", item.name, f"skipped ({count} keys; pass --skip-keys-on '' to inspect)")
                info["shape_keys_skipped"] = count
            else:
                names = []
                base = keys.key_blocks[0].data
                mat3 = item.matrix_world.to_3x3()
                for key in keys.key_blocks[1:]:
                    if not base:
                        names.append((key.name, 0, 0.0))
                        continue
                    moved = [(mat3 @ (key.data[i].co - base[i].co)).length for i in range(len(base))]
                    names.append((key.name, sum(m > 1e-5 for m in moved), round(max(moved) * 1000, 1)))
                print("KEYS", item.name, names)
                info["shape_keys"] = [{"name": n, "moved_verts": c, "max_mm": d} for n, c, d in names]
        report["meshes"].append(info)

    if options.json_out:
        write_json(options.json_out, report)


if __name__ == "__main__":
    main()
