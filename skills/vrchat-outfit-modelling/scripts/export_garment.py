"""Export separated garment part(s) and only the bones they need, then re-import and verify the FBX.

Single garment (backwards compatible):
  blender -b --factory-startup --python-exit-code 1 --python export_garment.py -- \
      --blend skinned.blend --garment Shirt --name TShirt_Plum --out TShirt_Plum.fbx [--budget 20600]

Multiple separated garment parts in one FBX:
  blender -b --factory-startup --python-exit-code 1 --python export_garment.py -- \
      --blend skinned.blend --garments Costume_Top,Costume_Jacket,Costume_Ribbon \
      --out Outfit_Plum.fbx [--names Top,Jacket,Ribbon] [--budget 20600]

The final "REPORT" (and per-part "REPORT_PART") lines hold counts from the re-imported FBX actually
written. Always report them to the user.

Do not open the .blend itself: Blender writes the open file's full path (including the Windows
account name) into the FBX. The .blend is only appended from into a clean unsaved session.
Exits with an error if any non-Armature modifier is unapplied, any Shape Key is non-zero, any
re-imported part differs, or the home directory path leaks into the FBX.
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
            weights[names[group.group]] += group.weight / max(len(data.vertices), 1)
    return {
        "triangles": len(data.loop_triangles), "low": base.min(0), "high": base.max(0), "keys": keys,
        "materials": [s.name for s in garment.material_slots], "uv": [u.name for u in data.uv_layers],
        "bones": {b.name: np.array(armature.matrix_world @ b.head_local) for b in armature.data.bones},
        "parents": {b.name: b.parent.name if b.parent else None for b in armature.data.bones},
        "weights": {k: v for k, v in weights.items() if v > 0},
        "active_keys": [k.name for k in data.shape_keys.key_blocks[1:] if k.value] if data.shape_keys else [],
    }


def compare(part_name, before, after):
    problems = []
    for field in ("triangles", "materials", "uv", "parents"):
        if before[field] != after[field]:
            problems.append(f"{part_name} {field}: {before[field]} -> {after[field]}")
    for field in ("low", "high"):
        if np.abs(before[field] - after[field]).max() > POSITION_TOLERANCE:
            problems.append(f"{part_name} bounds {field}: {before[field]} -> {after[field]}")
    for field, limit in (("bones", POSITION_TOLERANCE), ("keys", POSITION_TOLERANCE), ("weights", WEIGHT_TOLERANCE)):
        if set(before[field]) != set(after[field]):
            problems.append(f"{part_name} {field} names differ: {set(before[field]) ^ set(after[field])}")
            continue
        for name, value in before[field].items():
            if np.abs(value - after[field][name]).max() > limit:
                problems.append(f"{part_name} {field} {name}: {value} -> {after[field][name]}")
    return problems


def load(blend, garment_names):
    """Append all garments, bringing their shared armature along, into an unsaved session."""
    bpy.ops.wm.read_factory_settings(use_empty=True)
    with bpy.data.libraries.load(blend) as (_, wanted):
        wanted.objects = list(garment_names)
    garments = [obj for obj in wanted.objects if obj is not None]
    if len(garments) != len(garment_names):
        missing = set(garment_names) - {g.name for g in garments}
        raise RuntimeError(f"Objects not found in {blend}: {sorted(missing)}")
    armatures = {g.find_armature() for g in garments}
    if None in armatures:
        raise RuntimeError("Every exported garment must be bound to an Armature")
    if len(armatures) != 1:
        raise RuntimeError(f"All garments in one FBX must share a single Armature, found {[a.name for a in armatures]}")
    armature = armatures.pop()
    bpy.context.scene.collection.objects.link(armature)
    for garment in garments:
        bpy.context.scene.collection.objects.link(garment)
    bpy.context.view_layer.update()
    return garments, armature


def isolate(garments, armature, out_names, ignore_modifiers):
    """Keep the union of bones weighted across all garments and apply metre-scale transforms together."""
    keep = set()
    for garment, out_name in zip(garments, out_names):
        if not ignore_modifiers:
            extra = [f"{m.name} ({m.type})" for m in garment.modifiers if m.type != "ARMATURE"]
            if extra:
                raise RuntimeError(f"{garment.name} has unapplied non-Armature modifiers {extra}")
        garment.name = garment.data.name = out_name
        used = {garment.vertex_groups[g.group].name for v in garment.data.vertices for g in v.groups if g.weight > 0}
        for bone_name in used:
            bone = armature.data.bones[bone_name]
            keep |= {bone.name} | {parent.name for parent in bone.parent_recursive}

    bpy.ops.object.select_all(action="DESELECT")
    armature.hide_set(False)
    armature.select_set(True)
    for garment in garments:
        garment.hide_set(False)
        garment.select_set(True)
    bpy.context.view_layer.objects.active = armature
    # Apply rotation and scale to Armature and all separated meshes together so Unity scales stay 1.
    bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)
    bpy.ops.object.mode_set(mode="EDIT")
    for bone in list(armature.data.edit_bones):
        if bone.name not in keep:
            armature.data.edit_bones.remove(bone)
    bpy.ops.object.mode_set(mode="OBJECT")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--blend", required=True)
    parser.add_argument("--garment", help="single garment object (alias for --garments)")
    parser.add_argument("--garments", help="comma-separated garment objects to keep separated in one FBX")
    parser.add_argument("--name", help="rename single exported garment object")
    parser.add_argument("--names", default="", help="optional comma-separated target names matching --garments")
    parser.add_argument("--out", required=True)
    parser.add_argument("--budget", type=int, help="total triangles the avatar leaves for clothing")
    parser.add_argument("--ignore-modifiers", action="store_true")
    options = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])

    garment_names = [n.strip() for n in (options.garments or options.garment or "").split(",") if n.strip()]
    if not garment_names:
        parser.error("provide --garments or --garment")
    if options.names:
        out_names = [n.strip() for n in options.names.split(",") if n.strip()]
    elif options.name and len(garment_names) == 1:
        out_names = [options.name]
    else:
        out_names = list(garment_names)
    if len(out_names) != len(garment_names):
        parser.error("--names count must match --garments")
    if len(set(out_names)) != len(out_names):
        parser.error("exported object names must be unique")

    out_path = os.path.abspath(options.out)
    garments, armature = load(os.path.abspath(options.blend), garment_names)
    isolate(garments, armature, out_names, options.ignore_modifiers)

    before = {}
    for garment in garments:
        info = describe(garment)
        if info["active_keys"]:
            raise RuntimeError(f"Shape Keys left on ({garment.name}): {info['active_keys']}")
        before[garment.name] = info

    bpy.ops.export_scene.fbx(
        filepath=out_path, use_selection=True, object_types={"ARMATURE", "MESH"},
        apply_scale_options="FBX_SCALE_ALL", add_leaf_bones=False, bake_anim=False,
        use_mesh_modifiers=False, mesh_smooth_type="OFF")

    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.fbx(filepath=out_path)
    imported_meshes = {o.name: o for o in bpy.data.objects if o.type == "MESH"}

    problems = []
    if set(imported_meshes) != set(before):
        problems.append(f"mesh object names differ: {sorted(before)} -> {sorted(imported_meshes)}")
    after = {}
    for name in out_names:
        if name not in imported_meshes:
            continue
        after[name] = describe(imported_meshes[name])
        problems.extend(compare(name, before[name], after[name]))

    with open(out_path, "rb") as stream:
        content = stream.read()
    home = os.path.expanduser("~")
    if any(path.encode() in content for path in (home, home.replace("\\", "/"))):
        problems.append("the FBX contains the home directory path")

    total_tris = sum(info["triangles"] for info in after.values())
    all_bones = sorted({b for info in after.values() for b in info["bones"]})
    unique_materials = sorted({m for info in after.values() for m in info["materials"]})
    print("EXPORTED", options.out, "parts", len(after), "triangles", total_tris, "bones", all_bones)
    for name in out_names:
        if name in after:
            info = after[name]
            print("KEYS mm", name, {k: round(v * 1000, 1) for k, v in info["keys"].items()})

    for problem in problems:
        print("MISMATCH", problem)
    if problems:
        raise RuntimeError("the re-imported FBX does not match")
    print("REIMPORT matches")

    for name in out_names:
        info = after[name]
        print(f"REPORT_PART {name}: {info['triangles']} triangles, {len(info['materials'])} material slot(s), "
              f"materials={info['materials']}")
    share = f", {total_tris / options.budget:.0%} of the budget {options.budget}" if options.budget else ""
    label = out_names[0] if len(out_names) == 1 else os.path.splitext(os.path.basename(options.out))[0]
    print(f"REPORT {label}: {total_tris} triangles{share}, {len(out_names)} part(s)/SkinnedMeshRenderer(s), "
          f"{len(unique_materials)} unique material(s)")


if __name__ == "__main__":
    main()
