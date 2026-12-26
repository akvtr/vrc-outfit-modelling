"""Print measurements for an avatars/<avatar>.md file; nothing is saved.

blender -b --factory-startup --python-exit-code 1 --python measure_avatar.py -- AVATAR.fbx [FACE_MESH]

Outputs FBX axes and units, world-space bones in metres, meshes, and each Shape Key as
(name, moved vertices, largest movement in mm). FACE_MESH keys are skipped: they are
numerous and never drive clothing.
"""
import sys
import bpy
from io_scene_fbx import parse_fbx

arguments = sys.argv[sys.argv.index("--") + 1:]
path = arguments[0]
face_mesh = arguments[1] if len(arguments) > 1 else "Body"
root, version = parse_fbx.parse(path)
print("FBXVERSION", version)
for element in root.elems:
    if element.id == b"GlobalSettings":
        for group in element.elems:
            for prop in group.elems:
                print("GLOBAL", [p for p in prop.props])
    if element.id == b"Creator":
        print("CREATOR", element.props)
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.fbx(filepath=path)
armature = next(o for o in bpy.data.objects if o.type == "ARMATURE")
print("ARMATURE", armature.name, tuple(armature.scale), tuple(armature.rotation_euler))
def walk(bone, depth):
    head = armature.matrix_world @ bone.head_local
    tail = armature.matrix_world @ bone.tail_local
    print("BONE", "  " * depth + bone.name, [round(v, 4) for v in head], [round(v, 4) for v in tail])
    for child in bone.children:
        walk(child, depth + 1)
for bone in armature.data.bones:
    if bone.parent is None:
        walk(bone, 0)
for item in bpy.data.objects:
    if item.type != "MESH":
        continue
    print("MESH", item.name, "parent", item.parent and item.parent.name, "scale", tuple(round(v, 4) for v in item.scale), "rot", tuple(round(v, 3) for v in item.rotation_euler), "slots", [s.name for s in item.material_slots], "uv", [u.name for u in item.data.uv_layers], "verts", len(item.data.vertices), "groups", len(item.vertex_groups))
    keys = item.data.shape_keys
    if keys and item.name != face_mesh:
        names = []
        base = keys.key_blocks[0].data
        for key in keys.key_blocks[1:]:
            moved = [(item.matrix_world.to_3x3() @ (key.data[i].co - base[i].co)).length for i in range(len(base))]
            names.append((key.name, sum(m > 1e-5 for m in moved), round(max(moved) * 1000, 1)))
        print("KEYS", item.name, names)
