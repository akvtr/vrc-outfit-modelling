"""Export only the garment and the bones it needs, then re-import the FBX and compare it.

blender -b --factory-startup --python-exit-code 1 --python export_garment.py -- \
    --blend skinned.blend --garment Shirt --name TShirt_Plum --out TShirt_Plum.fbx [--budget 20600]

The last line, "REPORT", holds the counts of the file actually written. Always pass them on to the user.

Do not open the .blend itself: Blender writes the open file's full path, and with it the
Windows account name, into the FBX. The .blend is only read. Exits with an error when the
re-imported file differs or still contains the home path.
Finalize all modifiers except one Armature on the working copy. Remove loose
vertices. Re-import checks face corners in world space, including winding,
material slots, UVs, skin weights and Shape Key offsets, independent of order.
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


def load(blend, name):
    """Append the garment, which brings its armature along, into an unsaved session."""
    bpy.ops.wm.read_factory_settings(use_empty=True)
    with bpy.data.libraries.load(blend) as (_, wanted):
        wanted.objects = [name]
    garment = wanted.objects[0]
    if garment is None or garment.type != "MESH":
        raise ValueError(f"Garment mesh not found: {name}")
    if len(garment.modifiers) != 1 or garment.modifiers[0].type != "ARMATURE" or not garment.modifiers[0].object:
        raise ValueError("Finalize the working copy before FBX export: keep only one bound Armature modifier")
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
    print("KEYS mm", {k: round(float(np.linalg.norm(v, axis=1).max()) * 1000, 1) for k, v in after["keys"].items()})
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
