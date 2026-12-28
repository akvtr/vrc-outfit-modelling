"""Export garment part(s) or static 3D asset(s) to FBX, then re-import and verify every face.

Single rigged garment:
  blender -b --factory-startup --disable-autoexec --python-exit-code 1 --python export_garment.py -- \
      --blend skinned.blend --garment Shirt --name TShirt_Plum --out TShirt_Plum.fbx [--budget 20600]

Multiple separated rigged parts in one FBX:
  blender -b --factory-startup --disable-autoexec --python-exit-code 1 --python export_garment.py -- \
      --blend skinned.blend --garments Costume_Top,Costume_Jacket,Costume_Ribbon \
      --out Outfit_Plum.fbx [--names Top,Jacket,Ribbon] [--budget 20600] [--triangulate] [--json-out report.json]

Static (non-rigged) prop or hard-surface asset:
  blender -b --factory-startup --disable-autoexec --python-exit-code 1 --python export_garment.py -- \
      --blend prop.blend --garment Lantern --static --out Lantern.fbx

Do not open the source .blend directly: Blender writes the open file's full path (including user
account names) into the FBX. Objects are appended into a clean unsaved session.
Automatically strips non-deform vertex groups (e.g. Cloth Pin groups) on the export copy instead of
crashing, handles multi-user mesh data blocks safely, supports bone-parented rigid accessories, and
fails if any Shape Key is non-zero, non-Armature modifier is unapplied, re-import differs, or any
absolute local path (home directory, other drives, network shares) leaks into the FBX.
"""
import argparse
import os
import re
import sys

import bmesh
import bpy
import numpy as np
from mathutils.kdtree import KDTree

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import configure_utf8_stdout, find_armature, parse_list_arg, write_json  # noqa: E402
from _rig import detect_constraint_cycles  # noqa: E402

POSITION_TOLERANCE = 1e-4
WEIGHT_TOLERANCE = 1e-5
UV_TOLERANCE = 1e-5
# Drive letters, UNC shares, and Unix roots that name a user or mounted disk. The letter guard skips "https:/".
LOCAL_PATH = re.compile(r"(?<![A-Za-z])[A-Za-z]:[\\/]|^\\\\[^\\]|^/(?:Users|home|root|Volumes|mnt|media|tmp|var|private)/")


def describe(garment):
    armature = find_armature(garment)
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
        raise ValueError(f"Expected {garment.name} to have faces and no loose vertices")
    uv = {layer.name: np.array([loop.uv for loop in layer.data]) for layer in data.uv_layers}
    bones = ({b.name: np.array(armature.matrix_world @ b.head_local) for b in armature.data.bones}
             if armature else {})
    parents = ({b.name: b.parent.name if b.parent else None for b in armature.data.bones}
               if armature else {})
    return {
        "name": garment.name, "triangles": len(data.loop_triangles), "base": base, "keys": keys,
        "materials": [s.name for s in garment.material_slots], "uv": uv, "faces": faces,
        "bones": bones, "parents": parents, "weights": weights,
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

    n = len(vertices)
    return any(all(corner_matches(i, (i + shift) % n) for i in range(n)) for shift in range(n))


def compare_faces(before, after):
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


def local_paths(path):
    """Absolute local paths stored in the FBX. Parses strings, since compressed arrays match by chance."""
    from io_scene_fbx import parse_fbx

    home = os.path.expanduser("~").replace("\\", "/").lower()
    found = set()
    pending = [parse_fbx.parse(path)[0]]
    while pending:
        element = pending.pop()
        pending.extend(element.elems)
        for value in element.props:
            if isinstance(value, bytes):
                text = value.decode("utf-8", errors="replace")
                if LOCAL_PATH.search(text) or home in text.replace("\\", "/").lower():
                    found.add(text)
    return sorted(found)


def load(blend, garment_names, static_mode):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    with bpy.data.libraries.load(blend) as (_, wanted):
        wanted.objects = list(garment_names)
    garments = [obj for obj in wanted.objects if obj is not None]
    if len(garments) != len(garment_names):
        missing = set(garment_names) - {g.name for g in garments}
        raise RuntimeError(f"Objects not found in {blend}: {sorted(missing)}")

    armatures = {find_armature(g) for g in garments}
    armatures.discard(None)
    if static_mode:
        if armatures:
            raise RuntimeError(f"--static requested but objects are bound to armature(s): {[a.name for a in armatures]}")
        armature = None
    else:
        if len(armatures) == 0:
            raise RuntimeError("No Armature found; pass --static to export non-rigged meshes")
        if len(armatures) > 1:
            raise RuntimeError(f"All garments in one FBX must share a single Armature, found {[a.name for a in armatures]}")
        armature = armatures.pop()
        if any(find_armature(g) is None for g in garments):
            raise RuntimeError("Mixed rigged and non-rigged objects; bind rigid parts to a bone or export separately")
        bpy.context.scene.collection.objects.link(armature)

    for garment in garments:
        bpy.context.scene.collection.objects.link(garment)
    bpy.context.view_layer.update()
    return garments, armature


def triangulate_preserving_keys(garment):
    """Triangulate polygons in place (preserves Shape Keys via Edit Mode quad-to-tris)."""
    if not any(len(p.vertices) > 3 for p in garment.data.polygons):
        return
    if not garment.data.shape_keys:
        bm = bmesh.new()
        bm.from_mesh(garment.data)
        bmesh.ops.triangulate(bm, faces=bm.faces[:], quad_method="BEAUTY", ngon_method="BEAUTY")
        bm.to_mesh(garment.data)
        bm.free()
        garment.data.update()
        return
    bpy.ops.object.select_all(action="DESELECT")
    garment.select_set(True)
    bpy.context.view_layer.objects.active = garment
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.quads_convert_to_tris(quad_method="BEAUTY", ngon_method="BEAUTY")
    bpy.ops.object.mode_set(mode="OBJECT")


def isolate(garments, armature, out_names, ignore_modifiers, strict_groups, do_triangulate):
    keep = set()
    if armature is not None:
        cycles = detect_constraint_cycles(armature)
        if cycles:
            raise RuntimeError(f"Armature {armature.name} has dependency cycles: {cycles[:3]}")
        deform_bones = {b.name for b in armature.data.bones}
    else:
        deform_bones = set()

    for garment, out_name in zip(garments, out_names):
        if not ignore_modifiers:
            extra = [f"{m.name} ({m.type})" for m in garment.modifiers if m.type != "ARMATURE"]
            if extra:
                raise RuntimeError(f"{garment.name} has unapplied non-Armature modifiers {extra}")
        pv_mods = [m.name for m in garment.modifiers if m.type == "ARMATURE" and m.use_deform_preserve_volume]
        if pv_mods:
            print(f"NOTE {garment.name} has Preserve Volume enabled on {pv_mods}; "
                  "Unity/VRChat uses Linear Blend Skinning (LBS), so verify deformation with Preserve Volume OFF")
        if garment.data.users > 1:
            garment.data = garment.data.copy()
        garment.name = garment.data.name = out_name
        if do_triangulate:
            triangulate_preserving_keys(garment)

        if armature is not None:
            # Remove non-bone vertex groups (e.g. Cloth Pin groups) so export never crashes on KeyError.
            removed_groups = []
            for vg in reversed(list(garment.vertex_groups)):
                if vg.name not in deform_bones:
                    removed_groups.append(vg.name)
                    if not strict_groups:
                        garment.vertex_groups.remove(vg)
            if removed_groups:
                if strict_groups:
                    raise RuntimeError(f"{garment.name} carries non-bone vertex groups: {sorted(removed_groups)}")
                print(f"NOTE removed non-bone vertex groups on {garment.name}: {sorted(removed_groups)}")

            used = {garment.vertex_groups[g.group].name for v in garment.data.vertices for g in v.groups if g.weight > 0}
            if garment.parent_type == "BONE" and garment.parent_bone:
                used.add(garment.parent_bone)
            for bone_name in used:
                bone = armature.data.bones[bone_name]
                keep |= {bone.name} | {parent.name for parent in bone.parent_recursive}

    bpy.ops.object.select_all(action="DESELECT")
    if armature is not None:
        armature.hide_set(False)
        armature.select_set(True)
    for garment in garments:
        garment.hide_set(False)
        garment.select_set(True)
    bpy.context.view_layer.objects.active = armature or garments[0]
    # Apply rotation and scale together so Unity/Unreal receive scale=1.
    bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)
    if armature is not None:
        bpy.ops.object.mode_set(mode="EDIT")
        for bone in list(armature.data.edit_bones):
            if bone.name not in keep:
                armature.data.edit_bones.remove(bone)
        bpy.ops.object.mode_set(mode="OBJECT")


def main():
    configure_utf8_stdout()
    parser = argparse.ArgumentParser()
    parser.add_argument("--blend", required=True)
    parser.add_argument("--garment", help="Single mesh object (alias for --garments)")
    parser.add_argument("--garments", help="Comma-separated mesh objects to keep separated in one FBX")
    parser.add_argument("--name", help="Rename single exported mesh object")
    parser.add_argument("--names", default="", help="Optional comma-separated target names matching --garments")
    parser.add_argument("--out", required=True)
    parser.add_argument("--budget", type=int, help="Total triangles budget")
    parser.add_argument("--static", action="store_true", help="Export static (non-rigged) mesh(es)")
    parser.add_argument("--triangulate", action="store_true",
                        help="Triangulate on the export copy to lock Normal Map diagonals across engines")
    parser.add_argument("--strict-groups", action="store_true",
                        help="Fail instead of stripping non-bone vertex groups like Pin")
    parser.add_argument("--ignore-modifiers", action="store_true")
    parser.add_argument("--json-out", help="Optional path to save structured JSON verification report")
    options = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])

    garment_names = parse_list_arg(options.garments or options.garment)
    if not garment_names:
        parser.error("provide --garments or --garment")
    if options.names:
        out_names = parse_list_arg(options.names)
    elif options.name and len(garment_names) == 1:
        out_names = [options.name]
    else:
        out_names = list(garment_names)
    if len(out_names) != len(garment_names):
        parser.error("--names count must match --garments")
    if len(set(out_names)) != len(out_names):
        parser.error("exported object names must be unique")

    out_path = os.path.abspath(options.out)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    garments, armature = load(os.path.abspath(options.blend), garment_names, options.static)
    isolate(garments, armature, out_names, options.ignore_modifiers, options.strict_groups, options.triangulate)

    before = {}
    for garment in garments:
        info = describe(garment)
        if info["active_keys"]:
            raise RuntimeError(f"Shape Keys left on ({garment.name}): {info['active_keys']}")
        before[garment.name] = info

    obj_types = {"MESH"} if options.static else {"ARMATURE", "MESH"}
    bpy.ops.export_scene.fbx(
        filepath=out_path, use_selection=True, object_types=obj_types,
        apply_scale_options="FBX_SCALE_ALL", add_leaf_bones=False, bake_anim=False,
        use_mesh_modifiers=False, mesh_smooth_type="OFF",
    )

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

    leaked = local_paths(out_path)
    if leaked:
        problems.append(f"the FBX contains local paths {leaked}; disconnect these image textures before exporting")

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
    if options.json_out:
        write_json(options.json_out, {
            "out": out_path,
            "matched": not problems,
            "problems": problems,
            "static": options.static,
            "triangulated": options.triangulate,
            "total_triangles": total_tris,
            "budget": options.budget,
            "bones": all_bones,
            "unique_materials": unique_materials,
            "parts": {
                n: {"triangles": after[n]["triangles"], "materials": after[n]["materials"],
                    "shape_keys": list(after[n]["keys"].keys())}
                for n in out_names if n in after
            },
        })
    if problems:
        raise RuntimeError("the exported FBX failed verification")
    print("REIMPORT matches")

    for name in out_names:
        info = after[name]
        print(f"REPORT_PART {name}: {info['triangles']} triangles, {len(info['materials'])} material slot(s), "
              f"materials={info['materials']}")
    share = f", {total_tris / options.budget:.0%} of the budget {options.budget}" if options.budget else ""
    label = out_names[0] if len(out_names) == 1 else os.path.splitext(os.path.basename(options.out))[0]
    renderer_label = "mesh(es)" if options.static else "part(s)/SkinnedMeshRenderer(s)"
    print(f"REPORT {label}: {total_tris} triangles{share}, {len(out_names)} {renderer_label}, "
          f"{len(unique_materials)} unique material(s)")


if __name__ == "__main__":
    main()
