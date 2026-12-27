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

from mathutils.kdtree import KDTree

POSITION_TOLERANCE = 1e-4
WEIGHT_TOLERANCE = 1e-5
UV_TOLERANCE = 1e-5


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
        basis = world(blocks[0].data)
        for key in blocks[1:]:
            keys[key.name] = world(key.data) - basis
    names = [g.name for g in garment.vertex_groups]
    weights = [{names[g.group]: g.weight for g in vertex.groups if g.weight > 0} for vertex in data.vertices]
    faces = [(p.material_index, tuple(p.vertices), p.loop_start) for p in data.polygons]
    if not faces or len({i for _, vertices, _ in faces for i in vertices}) != len(base):
        raise ValueError("Expected a garment with faces and no loose vertices")
    uv = {layer.name: np.array([loop.uv for loop in layer.data]) for layer in data.uv_layers}
    return {
        "name": garment.name, "triangles": len(data.loop_triangles), "base": base, "keys": keys,
        "materials": [s.name for s in garment.material_slots], "uv": uv, "faces": faces,
        "bones": {b.name: np.array(armature.matrix_world @ b.head_local) for b in armature.data.bones},
        "parents": {b.name: b.parent.name if b.parent else None for b in armature.data.bones},
        "weights": weights,
        "active_keys": [k.name for k in data.shape_keys.key_blocks[1:] if k.value] if data.shape_keys else [],
    }


def face_matches(a, b, face, candidate):
    material, vertices, start = face
    other_material, others, offset = candidate
    if material != other_material or len(vertices) != len(others):
        return False

    def corner_matches(i, j):
        v, w = vertices[i], others[j]
        if np.linalg.norm(a["base"][v] - b["base"][w]) > POSITION_TOLERANCE:
            return False
        left, right = a["weights"][v], b["weights"][w]
        if any(abs(left.get(k, 0) - right.get(k, 0)) > WEIGHT_TOLERANCE for k in left.keys() | right.keys()):
            return False
        for key, delta in a["keys"].items():
            if np.linalg.norm(delta[v] - b["keys"][key][w]) > POSITION_TOLERANCE:
                return False
        return all(np.linalg.norm(uv[start + i] - b["uv"][name][offset + j]) <= UV_TOLERANCE
                   for name, uv in a["uv"].items())

    # FBX may rotate a polygon's starting corner, but must preserve winding.
    n = len(vertices)
    return any(all(corner_matches(i, (i + shift) % n) for i in range(n)) for shift in range(n))


def compare_faces(before, after):
    # A nearest-vertex lookup alone can silently pair the wrong side of a seam.
    def centers(mesh):
        for _, vertices, _ in mesh["faces"]:
            yield mesh["base"][list(vertices)].mean(axis=0)

    tree = KDTree(len(after["faces"]))
    for index, center in enumerate(centers(after)):
        tree.insert(center, index)
    tree.balance()
    used = set()
    for i, center in enumerate(centers(before)):
        for _, j, _ in sorted(tree.find_range(center, POSITION_TOLERANCE), key=lambda hit: hit[2]):
            if j not in used and face_matches(before, after, before["faces"][i], after["faces"][j]):
                used.add(j)
                break
        else:
            return [f"face {i} near {center}: geometry, winding, material, UV, weights or Shape Keys differ"]
    return []


def compare(before, after):
    problems = []
    for field in ("name", "triangles", "materials", "parents", "active_keys"):
        if before[field] != after[field]:
            problems.append(f"{field}: {before[field]} -> {after[field]}")
    for field in ("base", "faces"):
        if len(before[field]) != len(after[field]):
            problems.append(f"{field} count: {len(before[field])} -> {len(after[field])}")
    for field in ("keys", "uv"):
        if list(before[field]) != list(after[field]):
            problems.append(f"{field} names or order: {list(before[field])} -> {list(after[field])}")
    for name, value in before["bones"].items():
        if name in after["bones"] and np.linalg.norm(value - after["bones"][name]) > POSITION_TOLERANCE:
            problems.append(f"bone {name}: {value} -> {after['bones'][name]}")
    return problems or compare_faces(before, after)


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
        problems.extend(f"{name}: {issue}" for issue in compare(before[name], after[name]))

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
            print("KEYS mm", name, {k: round(float(np.linalg.norm(v, axis=1).max()) * 1000, 1) for k, v in info["keys"].items()})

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
