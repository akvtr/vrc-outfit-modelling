"""Export only the garment and the bones it needs, then re-import the FBX and compare it.

blender -b --factory-startup --python-exit-code 1 --python export_garment.py -- \
    --blend skinned.blend --garment Shirt --name TShirt_Plum --out TShirt_Plum.fbx [--budget 20600]

The last line, "REPORT", holds the counts of the file actually written. Always pass them on to the user.

Do not open the .blend itself: Blender writes the open file's full path, and with it the
Windows account name, into the FBX. The .blend is only read. Exits with an error when the
re-imported file differs or still contains the home path.
"""
import argparse
import os
import sys

import bpy
import numpy as np

POSITION_TOLERANCE = 1e-4
WEIGHT_TOLERANCE = 0.01


def describe(garment):
    armature = garment.find_armature()
    matrix = np.array(garment.matrix_world)

    def world(points):
        return np.array([p.co for p in points]) @ matrix[:3, :3].T + matrix[:3, 3]

    data = garment.data
    data.calc_loop_triangles()
    base = world(data.vertices)
    keys = {}
    if data.shape_keys:
        blocks = data.shape_keys.key_blocks
        for key in blocks[1:]:
            keys[key.name] = float(np.linalg.norm(world(key.data) - world(blocks[0].data), axis=1).max())
    names = [g.name for g in garment.vertex_groups]
    weights = {name: 0.0 for name in names}
    for vertex in data.vertices:
        for group in vertex.groups:
            weights[names[group.group]] += group.weight / len(data.vertices)
    return {
        "triangles": len(data.loop_triangles), "low": base.min(0), "high": base.max(0), "keys": keys,
        "materials": [s.name for s in garment.material_slots], "uv": [u.name for u in data.uv_layers],
        "bones": {b.name: np.array(armature.matrix_world @ b.head_local) for b in armature.data.bones},
        "parents": {b.name: b.parent.name if b.parent else None for b in armature.data.bones},
        "weights": {k: v for k, v in weights.items() if v > 0},
        "active_keys": [k.name for k in data.shape_keys.key_blocks[1:] if k.value] if data.shape_keys else [],
    }


def compare(before, after):
    problems = []
    for field in ("triangles", "materials", "uv", "parents"):
        if before[field] != after[field]:
            problems.append(f"{field}: {before[field]} -> {after[field]}")
    for field in ("low", "high"):
        if np.abs(before[field] - after[field]).max() > POSITION_TOLERANCE:
            problems.append(f"bounds {field}: {before[field]} -> {after[field]}")
    for field, limit in (("bones", POSITION_TOLERANCE), ("keys", POSITION_TOLERANCE), ("weights", WEIGHT_TOLERANCE)):
        if set(before[field]) != set(after[field]):
            problems.append(f"{field} names differ: {set(before[field]) ^ set(after[field])}")
            continue
        for name, value in before[field].items():
            if np.abs(value - after[field][name]).max() > limit:
                problems.append(f"{field} {name}: {value} -> {after[field][name]}")
    return problems


def load(blend, name):
    """Append the garment, which brings its armature along, into an unsaved session."""
    bpy.ops.wm.read_factory_settings(use_empty=True)
    with bpy.data.libraries.load(blend) as (_, wanted):
        wanted.objects = [name]
    garment = wanted.objects[0]
    for item in (garment, garment.find_armature()):
        bpy.context.scene.collection.objects.link(item)
    bpy.context.view_layer.update()
    return garment


def isolate(garment, name):
    """Drop the bones that carry no weight and store everything at metre scale."""
    armature = garment.find_armature()
    garment.name = garment.data.name = name
    used = {garment.vertex_groups[g.group].name for v in garment.data.vertices for g in v.groups if g.weight > 0}
    keep = set()
    for bone_name in used:
        bone = armature.data.bones[bone_name]
        keep |= {bone.name} | {parent.name for parent in bone.parent_recursive}
    bpy.ops.object.select_all(action="DESELECT")
    for item in (garment, armature):
        item.hide_set(False)
        item.select_set(True)
    bpy.context.view_layer.objects.active = armature
    # Metre-scale data without object transforms keeps Unity scales at 1.
    bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)
    bpy.ops.object.mode_set(mode="EDIT")
    for bone in list(armature.data.edit_bones):
        if bone.name not in keep:
            armature.data.edit_bones.remove(bone)
    bpy.ops.object.mode_set(mode="OBJECT")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--blend", required=True)
    parser.add_argument("--garment", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--budget", type=int, help="triangles the avatar leaves for clothing")
    options = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
    garment = load(options.blend, options.garment)
    isolate(garment, options.name)
    before = describe(garment)
    if before["active_keys"]:
        raise RuntimeError(f"Shape Keys left on: {before['active_keys']}")
    bpy.ops.export_scene.fbx(
        filepath=options.out, use_selection=True, object_types={"ARMATURE", "MESH"},
        apply_scale_options="FBX_SCALE_ALL", add_leaf_bones=False, bake_anim=False,
        use_mesh_modifiers=False, mesh_smooth_type="OFF")
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.fbx(filepath=options.out)
    after = describe(next(o for o in bpy.data.objects if o.type == "MESH"))
    problems = compare(before, after)
    print("EXPORTED", options.out, "triangles", after["triangles"], "bones", list(after["bones"]))
    print("KEYS mm", {k: round(v * 1000, 1) for k, v in after["keys"].items()})
    with open(options.out, "rb") as stream:
        content = stream.read()
    home = os.path.expanduser("~")
    if any(path.encode() in content for path in (home, home.replace("\\", "/"))):
        problems.append("the FBX contains the home directory path")
    for problem in problems:
        print("MISMATCH", problem)
    if problems:
        raise RuntimeError("the re-imported FBX does not match")
    print("REIMPORT matches")
    share = f", {after['triangles'] / options.budget:.0%} of the budget {options.budget}" if options.budget else ""
    print(f"REPORT {options.name}: {after['triangles']} triangles{share}, {len(after['materials'])} material(s)")


if __name__ == "__main__":
    main()
