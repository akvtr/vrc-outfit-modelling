"""Synthetic end-to-end regression test suite for vrc-outfit-modelling.

Uses strictly procedural Blender primitives (zero purchased avatar assets) to verify every
bundled script, CLI contract, mode/REST-pose guard, A-pose rig profile, non-manifold & weight
audits, baking/painting pipeline, FBX reimport verification, C# structural integrity, and
Markdown internal links.

Usage:
  python tests/run_tests.py
  BLENDER_BIN="/path/to/blender" python tests/run_tests.py
"""
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILL_DIR = ROOT / "skills" / "vrchat-outfit-modelling"
SCRIPTS_DIR = SKILL_DIR / "scripts"

FIXTURE_BUILDER = r'''
import math
import os
import sys
import bmesh
import bpy
from mathutils import Matrix, Vector

out_dir = sys.argv[sys.argv.index("--") + 1]


def clear_scene():
    bpy.ops.wm.read_factory_settings(use_empty=True)


def add_uv_grid(mesh, u0, u1, v0, v1, flip=False):
    bm = bmesh.new()
    bm.from_mesh(mesh)
    uv_layer = bm.loops.layers.uv.verify()
    # Simple cylindrical/box unwrap into [u0, u1] x [v0, v1] with clean non-overlapping faces.
    bm.faces.ensure_lookup_table()
    cols = max(1, int(math.ceil(math.sqrt(len(bm.faces)))))
    rows = max(1, int(math.ceil(len(bm.faces) / cols)))
    du = (u1 - u0) / cols
    dv = (v1 - v0) / rows
    pad_u = du * 0.14
    pad_v = dv * 0.14
    for idx, f in enumerate(bm.faces):
        r, c = divmod(idx, cols)
        x0, x1 = u0 + c * du + pad_u, u0 + (c + 1) * du - pad_u
        y0, y1 = v0 + r * dv + pad_v, v0 + (r + 1) * dv - pad_v
        n = len(f.loops)
        pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)] if n == 4 else [
            (0.5 * (x0 + x1) + 0.45 * (x1 - x0) * math.cos(2 * math.pi * k / n),
             0.5 * (y0 + y1) + 0.45 * (y1 - y0) * math.sin(2 * math.pi * k / n))
            for k in range(n)
        ]
        if flip:
            pts = list(reversed(pts))
        for loop, uv in zip(f.loops, pts):
            loop[uv_layer].uv = uv
    bm.to_mesh(mesh)
    bm.free()


def make_cylinder_shell(name, radius, z0, z1, segs=16, rings=8, cap=False):
    bm = bmesh.new()
    ring_verts = []
    for r in range(rings + 1):
        t = r / rings
        z = z0 + (z1 - z0) * t
        # Non-uniform spacing so edge_spread >= 2.5 when needed.
        rad = radius * (1.0 + 0.05 * math.sin(t * math.pi))
        verts = []
        for s in range(segs):
            ang = 2 * math.pi * s / segs
            verts.append(bm.verts.new((rad * math.cos(ang), rad * math.sin(ang), z)))
        ring_verts.append(verts)
    for r in range(rings):
        for s in range(segs):
            sn = (s + 1) % segs
            bm.faces.new((ring_verts[r][s], ring_verts[r][sn], ring_verts[r + 1][sn], ring_verts[r + 1][s]))
    if cap:
        bm.faces.new(list(reversed(ring_verts[0])))
        bm.faces.new(ring_verts[-1])
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    for p in obj.data.polygons:
        p.use_smooth = True
    return obj


def set_uv_part(obj, part_id):
    attr = obj.data.attributes.new("uv_part", "INT", "FACE")
    attr.data.foreach_set("value", [part_id] * len(obj.data.polygons))


def build_armature(name, bone_specs, scale=1.0, rot_x_deg=0.0):
    arm_data = bpy.data.armatures.new(name)
    arm_obj = bpy.data.objects.new(name, arm_data)
    bpy.context.scene.collection.objects.link(arm_obj)
    bpy.context.view_layer.objects.active = arm_obj
    bpy.ops.object.mode_set(mode="EDIT")
    created = {}
    for bname, parent_name, head, tail in bone_specs:
        eb = arm_data.edit_bones.new(bname)
        eb.head = Vector(head)
        eb.tail = Vector(tail)
        eb.use_deform = True
        if parent_name:
            eb.parent = created[parent_name]
        created[bname] = eb
    bpy.ops.object.mode_set(mode="OBJECT")
    if scale != 1.0 or rot_x_deg != 0.0:
        # Express bones in scaled space so world positions stay identical to metre coordinates.
        inv = (Matrix.Rotation(math.radians(rot_x_deg), 4, "X") @ Matrix.Scale(scale, 4)).inverted()
        bpy.ops.object.mode_set(mode="EDIT")
        for eb in arm_data.edit_bones:
            eb.head = inv @ eb.head
            eb.tail = inv @ eb.tail
        bpy.ops.object.mode_set(mode="OBJECT")
        arm_obj.rotation_euler = (math.radians(rot_x_deg), 0.0, 0.0)
        arm_obj.scale = (scale, scale, scale)
    bpy.context.view_layer.update()
    return arm_obj


def assign_body_weights(body, arm, bone_names):
    body.parent = arm
    body.matrix_parent_inverse = arm.matrix_world.inverted()
    body.modifiers.new("Armature", "ARMATURE").object = arm
    groups = {n: body.vertex_groups.new(name=n) for n in bone_names.values()}
    for v in body.data.vertices:
        wpos = body.matrix_world @ v.co
        if wpos.z < 0.72:
            if wpos.x >= 0:
                groups[bone_names["UpperLeg.L"]].add([v.index], 1.0, "REPLACE")
            else:
                groups[bone_names["UpperLeg.R"]].add([v.index], 1.0, "REPLACE")
        elif wpos.z < 0.84:
            groups[bone_names["Spine"]].add([v.index], 1.0, "REPLACE")
        else:
            if wpos.y < -0.05 and wpos.x > 0.02 and "Breast_L" in groups:
                groups["Breast_L"].add([v.index], 0.6, "REPLACE")
                groups[bone_names["Chest"]].add([v.index], 0.4, "REPLACE")
            elif wpos.y < -0.05 and wpos.x < -0.02 and "Breast_R" in groups:
                groups["Breast_R"].add([v.index], 0.6, "REPLACE")
                groups[bone_names["Chest"]].add([v.index], 0.4, "REPLACE")
            else:
                groups[bone_names["Chest"]].add([v.index], 1.0, "REPLACE")


def add_body_shape_keys(body):
    body.shape_key_add(name="Basis", from_mix=False)
    for kname, fn in (
        ("Breasts_big", lambda p: Vector((0, -0.02, 0)) if (0.84 <= p.z <= 0.96 and p.y < 0) else Vector()),
        ("Waist_slim", lambda p: Vector((-p.x * 0.12, -p.y * 0.12, 0)) if (0.72 <= p.z <= 0.84) else Vector()),
        ("Chest_2_OFF", lambda p: Vector((-p.x * 0.9, -p.y * 0.9, 0)) if (0.85 <= p.z <= 0.95) else Vector()),
    ):
        sk = body.shape_key_add(name=kname, from_mix=False)
        sk.value = 0.0
        inv = body.matrix_world.inverted()
        for i, v in enumerate(body.data.vertices):
            wp = body.matrix_world @ v.co
            sk.data[i].co = inv @ (wp + fn(wp))


# --- Fixture A: T-pose with Unity 0.01 scale, multi-part garment, static prop, and BadMesh ---
clear_scene()
t_bones = [
    ("Hips", None, (0, 0, 0.72), (0, 0, 0.76)),
    ("Spine", "Hips", (0, 0, 0.76), (0, 0, 0.84)),
    ("Chest", "Spine", (0, 0, 0.84), (0, 0, 0.98)),
    ("Neck", "Chest", (0, 0, 0.98), (0, 0, 1.05)),
    ("Head", "Neck", (0, 0, 1.05), (0, 0, 1.22)),
    ("Breast_L", "Chest", (0.04, -0.05, 0.90), (0.04, -0.10, 0.90)),
    ("Breast_R", "Chest", (-0.04, -0.05, 0.90), (-0.04, -0.10, 0.90)),
    ("Shoulder.L", "Chest", (0.03, 0, 0.96), (0.08, 0, 0.96)),
    ("UpperArm.L", "Shoulder.L", (0.08, 0, 0.96), (0.28, 0, 0.96)),
    ("LowerArm.L", "UpperArm.L", (0.28, 0, 0.96), (0.46, 0, 0.96)),
    ("Shoulder.R", "Chest", (-0.03, 0, 0.96), (-0.08, 0, 0.96)),
    ("UpperArm.R", "Shoulder.R", (-0.08, 0, 0.96), (-0.28, 0, 0.96)),
    ("LowerArm.R", "UpperArm.R", (-0.28, 0, 0.96), (-0.46, 0, 0.96)),
    ("UpperLeg.L", "Hips", (0.06, 0, 0.70), (0.06, 0, 0.38)),
    ("LowerLeg.L", "UpperLeg.L", (0.06, 0, 0.38), (0.06, 0, 0.04)),
    ("Foot.L", "LowerLeg.L", (0.06, 0, 0.04), (0.06, -0.10, 0.02)),
    ("UpperLeg.R", "Hips", (-0.06, 0, 0.70), (-0.06, 0, 0.38)),
    ("LowerLeg.R", "UpperLeg.R", (-0.06, 0, 0.38), (-0.06, 0, 0.04)),
    ("Foot.R", "LowerLeg.R", (-0.06, 0, 0.04), (-0.06, -0.10, 0.02)),
]
arm = build_armature("Armature", t_bones, scale=0.01, rot_x_deg=90.0)

body = make_cylinder_shell("Body_base", 0.11, 0.05, 1.02, segs=24, rings=20)
add_uv_grid(body.data, 0.02, 0.98, 0.02, 0.98)
body_mat = bpy.data.materials.new("BodyMat")
body.data.materials.append(body_mat)
t_map = {n: n for n, _, _, _ in t_bones}
assign_body_weights(body, arm, t_map)
add_body_shape_keys(body)

# VRChat head mesh conventionally named "Body" with facial Shape Keys.
head = make_cylinder_shell("Body", 0.08, 1.04, 1.22, segs=12, rings=4)
add_uv_grid(head.data, 0.02, 0.98, 0.02, 0.98)
head.data.materials.append(body_mat)
head.shape_key_add(name="Basis", from_mix=False)
for expr in ("vrc.v_aa", "Smile", "Blink"):
    k = head.shape_key_add(name=expr, from_mix=False)
    k.data[0].co.y -= 0.005

shared_mat = bpy.data.materials.new("OutfitMat")

inner = make_cylinder_shell("InnerTop", 0.125, 0.68, 0.98, segs=20, rings=10)
add_uv_grid(inner.data, 0.02, 0.48, 0.02, 0.96)
inner.data.materials.append(shared_mat)
set_uv_part(inner, 0)
# Temporary Cloth Pin vertex group to test non-deform cleanup in skin_garment & export_garment.
pin = inner.vertex_groups.new(name="Pin")
for v in inner.data.vertices:
    if v.co.z > 0.94:
        pin.add([v.index], 1.0, "REPLACE")

outer = make_cylinder_shell("OuterJacket", 0.145, 0.66, 0.99, segs=20, rings=10)
add_uv_grid(outer.data, 0.52, 0.98, 0.02, 0.96)
outer.data.materials.append(shared_mat)
set_uv_part(outer, 1)

high = make_cylinder_shell("HighTop", 0.126, 0.68, 0.98, segs=36, rings=20)
add_uv_grid(high.data, 0.02, 0.48, 0.02, 0.96)
high.data.materials.append(shared_mat)

# Static hard-surface prop (no Armature).
bm = bmesh.new()
bmesh.ops.create_cube(bm, size=0.18)
bmesh.ops.bevel(bm, geom=list(bm.edges), offset=0.015, segments=1, affect="EDGES")
bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
prop_mesh = bpy.data.meshes.new("StaticBox")
bm.to_mesh(prop_mesh)
bm.free()
prop = bpy.data.objects.new("StaticBox", prop_mesh)
bpy.context.scene.collection.objects.link(prop)
# Keep a rotated copy to expose stale local normals in world-space visibility tests.
rotated = prop.copy()
rotated.name = "RotatedBox"
rotated.rotation_euler.x = math.pi
bpy.context.scene.collection.objects.link(rotated)
add_uv_grid(prop.data, 0.05, 0.95, 0.05, 0.95)
prop.data.materials.append(bpy.data.materials.new("PropMat"))

# Defective mesh testing wire_edges, bowtie non_manifold_vertices, duplicate_faces, N-gon, sharp edge without UV seam, flipped UV.
bm = bmesh.new()
v0 = bm.verts.new((0.0, 0.0, 0.5))
v1 = bm.verts.new((0.1, 0.0, 0.5))
v2 = bm.verts.new((0.1, 0.1, 0.5))
v3 = bm.verts.new((0.0, 0.1, 0.5))
v4 = bm.verts.new((-0.05, 0.05, 0.5))
f_ngon = bm.faces.new((v0, v1, v2, v3, v4))
# Bowtie vertex at v2 sharing only one vertex with a second triangle:
v5 = bm.verts.new((0.2, 0.1, 0.5))
v6 = bm.verts.new((0.2, 0.2, 0.5))
bm.faces.new((v2, v5, v6))
# Adjacent quad sharing edge (v1, v2):
v7 = bm.verts.new((0.2, 0.0, 0.5))
f_adj = bm.faces.new((v1, v7, v5, v2))
# Another 2-face edge (v7, v5) marked sharp with stitched UV to test sharp_edges_without_uv_seam:
v9 = bm.verts.new((0.3, 0.05, 0.55))
bm.faces.new((v7, v9, v5))
# Third face on edge (v1, v2) creates >2 faces on one edge:
v8 = bm.verts.new((0.15, 0.05, 0.6))
bm.faces.new((v1, v2, v8))
# Wire edge (cloth sewing leftover):
vw0 = bm.verts.new((0.3, 0.0, 0.5))
vw1 = bm.verts.new((0.3, 0.1, 0.5))
bm.edges.new((vw0, vw1))
uv_layer = bm.loops.layers.uv.verify()
for f in bm.faces:
    f.smooth = True
    for loop in f.loops:
        # Deliberately inverted UV (u, -v) & shared across sharp edge (v7, v5)
        loop[uv_layer].uv = (0.5 + loop.vert.co.x, 0.5 - loop.vert.co.y)
for e in bm.edges:
    if set(e.verts) == {v7, v5}:
        e.smooth = False
bad_mesh = bpy.data.meshes.new("BadMesh")
bm.to_mesh(bad_mesh)
bm.free()
bad_obj = bpy.data.objects.new("BadMesh", bad_mesh)
bpy.context.scene.collection.objects.link(bad_obj)
bad_obj.data.materials.append(shared_mat)

t_blend = os.path.join(out_dir, "synthetic_tpose.blend")
bpy.ops.wm.save_as_mainfile(filepath=t_blend)

# Export T-pose avatar as FBX for measure_avatar.py FBX test.
bpy.ops.object.select_all(action="DESELECT")
for o in (arm, body, head):
    o.select_set(True)
bpy.context.view_layer.objects.active = arm
bpy.ops.export_scene.fbx(
    filepath=os.path.join(out_dir, "synthetic_tpose.fbx"),
    use_selection=True, object_types={"ARMATURE", "MESH"},
    apply_scale_options="FBX_SCALE_ALL", add_leaf_bones=False, bake_anim=False,
)

# --- Fixture B: A-pose (35 deg downward arms) + VRoid bone names + REST mode + saved in EDIT mode ---
clear_scene()
a_rad = math.radians(35.0)
dx, dz = 0.20 * math.cos(a_rad), -0.20 * math.sin(a_rad)
a_bones = [
    ("J_Bip_C_Hips", None, (0, 0, 0.72), (0, 0, 0.76)),
    ("J_Bip_C_Spine", "J_Bip_C_Hips", (0, 0, 0.76), (0, 0, 0.84)),
    ("J_Bip_C_Chest", "J_Bip_C_Spine", (0, 0, 0.84), (0, 0, 0.98)),
    ("J_Bip_C_Neck", "J_Bip_C_Chest", (0, 0, 0.98), (0, 0, 1.05)),
    ("J_Bip_C_Head", "J_Bip_C_Neck", (0, 0, 1.05), (0, 0, 1.22)),
    ("J_Bip_L_Shoulder", "J_Bip_C_Chest", (0.03, 0, 0.96), (0.08, 0, 0.96)),
    ("J_Bip_L_UpperArm", "J_Bip_L_Shoulder", (0.08, 0, 0.96), (0.08 + dx, 0, 0.96 + dz)),
    ("J_Bip_L_LowerArm", "J_Bip_L_UpperArm", (0.08 + dx, 0, 0.96 + dz), (0.08 + 2 * dx, 0, 0.96 + 2 * dz)),
    ("J_Bip_R_Shoulder", "J_Bip_C_Chest", (-0.03, 0, 0.96), (-0.08, 0, 0.96)),
    ("J_Bip_R_UpperArm", "J_Bip_R_Shoulder", (-0.08, 0, 0.96), (-0.08 - dx, 0, 0.96 + dz)),
    ("J_Bip_R_LowerArm", "J_Bip_R_UpperArm", (-0.08 - dx, 0, 0.96 + dz), (-0.08 - 2 * dx, 0, 0.96 + 2 * dz)),
    ("J_Bip_L_UpperLeg", "J_Bip_C_Hips", (0.06, 0, 0.70), (0.06, 0, 0.38)),
    ("J_Bip_L_LowerLeg", "J_Bip_L_UpperLeg", (0.06, 0, 0.38), (0.06, 0, 0.04)),
    ("J_Bip_L_Foot", "J_Bip_L_LowerLeg", (0.06, 0, 0.04), (0.06, -0.10, 0.02)),
    ("J_Bip_R_UpperLeg", "J_Bip_C_Hips", (-0.06, 0, 0.70), (-0.06, 0, 0.38)),
    ("J_Bip_R_LowerLeg", "J_Bip_R_UpperLeg", (-0.06, 0, 0.38), (-0.06, 0, 0.04)),
    ("J_Bip_R_Foot", "J_Bip_R_LowerLeg", (-0.06, 0, 0.04), (-0.06, -0.10, 0.02)),
]
arm_a = build_armature("Armature", a_bones)
# Deliberately save in REST mode to verify scripts force POSE evaluation!
arm_a.data.pose_position = "REST"
body_a = make_cylinder_shell("BodyBase", 0.11, 0.05, 1.02, segs=20, rings=16)
add_uv_grid(body_a.data, 0.02, 0.98, 0.02, 0.98)
a_map = {
    "Spine": "J_Bip_C_Spine", "Chest": "J_Bip_C_Chest",
    "UpperLeg.L": "J_Bip_L_UpperLeg", "UpperLeg.R": "J_Bip_R_UpperLeg",
}
assign_body_weights(body_a, arm_a, a_map)
shirt_a = make_cylinder_shell("ShirtA", 0.13, 0.68, 0.98, segs=20, rings=10)
add_uv_grid(shirt_a.data, 0.05, 0.95, 0.05, 0.95)
assign_body_weights(shirt_a, arm_a, a_map)
# Deliberately leave Blender in EDIT mode when saving to verify ensure_object_mode() guards!
bpy.context.view_layer.objects.active = shirt_a
bpy.ops.object.mode_set(mode="EDIT")
bpy.ops.wm.save_as_mainfile(filepath=os.path.join(out_dir, "synthetic_apose.blend"))

# --- Fixture C: Realistic Weight Cases (legs+arms, Plum-style infix Breast_L.001, lining, rigid buttons, skirt proxy) ---
clear_scene()
w_bones = [
    ("Hips", None, (0, 0, 0.72), (0, 0, 0.76)),
    ("Spine", "Hips", (0, 0, 0.76), (0, 0, 0.84)),
    ("Chest", "Spine", (0, 0, 0.84), (0, 0, 0.98)),
    ("Neck", "Chest", (0, 0, 0.98), (0, 0, 1.05)),
    ("Head", "Neck", (0, 0, 1.05), (0, 0, 1.22)),
    ("Breast_L_Root", "Chest", (0.04, -0.04, 0.90), (0.04, -0.07, 0.90)),
    ("Breast_L.001", "Breast_L_Root", (0.04, -0.07, 0.90), (0.04, -0.11, 0.90)),
    ("Breast_R_Root", "Chest", (-0.04, -0.04, 0.90), (-0.04, -0.07, 0.90)),
    ("Breast_R.001", "Breast_R_Root", (-0.04, -0.07, 0.90), (-0.04, -0.11, 0.90)),
    ("Shoulder.L", "Chest", (0.03, 0, 0.96), (0.08, 0, 0.96)),
    ("UpperArm.L", "Shoulder.L", (0.08, 0, 0.96), (0.28, 0, 0.96)),
    ("LowerArm.L", "UpperArm.L", (0.28, 0, 0.96), (0.44, 0, 0.96)),
    ("Hand.L", "LowerArm.L", (0.44, 0, 0.96), (0.52, 0, 0.96)),
    ("Shoulder.R", "Chest", (-0.03, 0, 0.96), (-0.08, 0, 0.96)),
    ("UpperArm.R", "Shoulder.R", (-0.08, 0, 0.96), (-0.28, 0, 0.96)),
    ("LowerArm.R", "UpperArm.R", (-0.28, 0, 0.96), (-0.44, 0, 0.96)),
    ("Hand.R", "LowerArm.R", (-0.44, 0, 0.96), (-0.52, 0, 0.96)),
    ("UpperLeg.L", "Hips", (0.055, 0, 0.70), (0.055, 0, 0.38)),
    ("LowerLeg.L", "UpperLeg.L", (0.055, 0, 0.38), (0.055, 0, 0.05)),
    ("Foot.L", "LowerLeg.L", (0.055, 0, 0.05), (0.055, -0.08, 0.02)),
    ("Toe.L", "Foot.L", (0.055, -0.08, 0.02), (0.055, -0.13, 0.02)),
    ("UpperLeg.R", "Hips", (-0.055, 0, 0.70), (-0.055, 0, 0.38)),
    ("LowerLeg.R", "UpperLeg.R", (-0.055, 0, 0.38), (-0.055, 0, 0.05)),
    ("Foot.R", "LowerLeg.R", (-0.055, 0, 0.05), (-0.055, -0.08, 0.02)),
    ("Toe.R", "Foot.R", (-0.055, -0.08, 0.02), (-0.055, -0.13, 0.02)),
]
arm_w = build_armature("Armature", w_bones)

# Build subdivided multi-limb synthetic body (torso + two legs with crotch gap + two arms)
# so weight bands across Hips/Spine/Chest/UpperLeg/UpperArm are realistic.
def add_tube_to_bmesh(bm, p0, p1, radius, segs=16, rings=10):
    v0, v1 = Vector(p0), Vector(p1)
    axis = v1 - v0
    length = axis.length
    z_dir = axis.normalized()
    ref = Vector((0, 0, 1)) if abs(z_dir.z) < 0.9 else Vector((1, 0, 0))
    x_dir = ref.cross(z_dir).normalized()
    y_dir = z_dir.cross(x_dir).normalized()
    ring_verts = []
    for r in range(rings + 1):
        c = v0 + z_dir * (length * r / rings)
        ring = []
        for s in range(segs):
            ang = 2 * math.pi * s / segs
            ring.append(bm.verts.new(c + (x_dir * math.cos(ang) + y_dir * math.sin(ang)) * radius))
        ring_verts.append(ring)
    for r in range(rings):
        for s in range(segs):
            sn = (s + 1) % segs
            bm.faces.new((ring_verts[r][s], ring_verts[r][sn], ring_verts[r + 1][sn], ring_verts[r + 1][s]))
    bm.faces.new(list(reversed(ring_verts[0])))
    bm.faces.new(ring_verts[-1])

bm_body = bmesh.new()
add_tube_to_bmesh(bm_body, (0, 0, 0.70), (0, 0, 1.02), 0.10, segs=24, rings=12)
for sx in (0.055, -0.055):
    add_tube_to_bmesh(bm_body, (sx, 0, 0.05), (sx, 0, 0.68), 0.042, segs=16, rings=12)
for sx in (1.0, -1.0):
    add_tube_to_bmesh(bm_body, (sx * 0.11, 0, 0.95), (sx * 0.44, 0, 0.95), 0.032, segs=12, rings=10)
bmesh.ops.recalc_face_normals(bm_body, faces=bm_body.faces[:])
body_w_mesh = bpy.data.meshes.new("Body_base")
bm_body.to_mesh(body_w_mesh)
bm_body.free()
body_w = bpy.data.objects.new("Body_base", body_w_mesh)
bpy.context.scene.collection.objects.link(body_w)
add_uv_grid(body_w.data, 0.02, 0.98, 0.02, 0.98)
body_w.parent = arm_w
body_w.modifiers.new("Armature", "ARMATURE").object = arm_w
w_groups = {n: body_w.vertex_groups.new(name=n) for n, _, _, _ in w_bones}
for v in body_w.data.vertices:
    p = v.co
    if p.z < 0.69:
        side = "L" if p.x >= 0 else "R"
        if p.z < 0.38:
            w_groups[f"LowerLeg.{side}"].add([v.index], 1.0, "REPLACE")
        else:
            w_groups[f"UpperLeg.{side}"].add([v.index], 1.0, "REPLACE")
    elif abs(p.x) > 0.11:
        side = "L" if p.x >= 0 else "R"
        if abs(p.x) > 0.28:
            w_groups[f"LowerArm.{side}"].add([v.index], 1.0, "REPLACE")
        else:
            w_groups[f"UpperArm.{side}"].add([v.index], 1.0, "REPLACE")
    elif p.z < 0.78:
        w_groups["Hips"].add([v.index], 0.5, "REPLACE")
        w_groups["Spine"].add([v.index], 0.5, "REPLACE")
    elif p.z < 0.86:
        w_groups["Spine"].add([v.index], 1.0, "REPLACE")
    else:
        if p.y < -0.05 and p.x > 0.02:
            w_groups["Breast_L.001"].add([v.index], 0.65, "REPLACE")
            w_groups["Chest"].add([v.index], 0.35, "REPLACE")
        elif p.y < -0.05 and p.x < -0.02:
            w_groups["Breast_R.001"].add([v.index], 0.65, "REPLACE")
            w_groups["Chest"].add([v.index], 0.35, "REPLACE")
        else:
            w_groups["Chest"].add([v.index], 1.0, "REPLACE")
add_body_shape_keys(body_w)

# Garment with outer shell + reversed-normal interior lining + 2 detached rigid button cubes + InpaintMask.
bm_g = bmesh.new()
# Outer shell cylinder around torso (z=0.70..0.99, r=0.112).
outer_rings = []
for r_i in range(11):
    z = 0.70 + 0.29 * (r_i / 10.0)
    ring = [bm_g.verts.new((0.112 * math.cos(2 * math.pi * s / 20),
                            0.112 * math.sin(2 * math.pi * s / 20), z)) for s in range(20)]
    outer_rings.append(ring)
for r_i in range(10):
    for s in range(20):
        sn = (s + 1) % 20
        bm_g.faces.new((outer_rings[r_i][s], outer_rings[r_i][sn], outer_rings[r_i + 1][sn], outer_rings[r_i + 1][s]))
bmesh.ops.recalc_face_normals(bm_g, faces=bm_g.faces[:])
outer_vert_count = len(bm_g.verts)

# Interior lining cylinder (r=0.108, reversed normals facing inward!).
lining_rings = []
for r_i in range(5):
    z = 0.72 + 0.24 * (r_i / 4.0)
    ring = [bm_g.verts.new((0.108 * math.cos(2 * math.pi * s / 20),
                            0.108 * math.sin(2 * math.pi * s / 20), z)) for s in range(20)]
    lining_rings.append(ring)
lining_faces = []
for r_i in range(4):
    for s in range(20):
        sn = (s + 1) % 20
        lining_faces.append(
            bm_g.faces.new((lining_rings[r_i][sn], lining_rings[r_i][s], lining_rings[r_i + 1][s], lining_rings[r_i + 1][sn]))
        )
lining_end = len(bm_g.verts)

# Two rigid button cubes on the front seam crossing Spine/Chest boundary (z=0.84 and z=0.90).
bmesh.ops.create_cube(bm_g, size=0.016, matrix=Matrix.Translation((0.0, -0.122, 0.84)))
btn1_end = len(bm_g.verts)
bmesh.ops.create_cube(bm_g, size=0.016, matrix=Matrix.Translation((0.0, -0.122, 0.90)))
btn2_end = len(bm_g.verts)

g_mesh = bpy.data.meshes.new("FittedCoat")
bm_g.to_mesh(g_mesh)
bm_g.free()
coat = bpy.data.objects.new("FittedCoat", g_mesh)
bpy.context.scene.collection.objects.link(coat)
add_uv_grid(coat.data, 0.02, 0.98, 0.02, 0.98)
coat.data.materials.append(bpy.data.materials.new("CoatMat"))
vg_inpaint = coat.vertex_groups.new(name="InpaintMask")
vg_lining = coat.vertex_groups.new(name="Lining")
vg_rigid = coat.vertex_groups.new(name="RigidButtons")
for i in range(outer_vert_count):
    if 0.82 <= coat.data.vertices[i].co.z <= 0.87 and abs(coat.data.vertices[i].co.x) > 0.08:
        vg_inpaint.add([i], 1.0, "REPLACE")
vg_lining.add(list(range(outer_vert_count, lining_end)), 1.0, "REPLACE")
vg_rigid.add(list(range(lining_end, btn2_end)), 1.0, "REPLACE")

# Separate reversed-normal lining object for --lining-from test.
sep_lining = make_cylinder_shell("SepLining", 0.107, 0.72, 0.96, segs=20, rings=6)
bm_sl = bmesh.new()
bm_sl.from_mesh(sep_lining.data)
bmesh.ops.reverse_faces(bm_sl, faces=bm_sl.faces[:])
bm_sl.to_mesh(sep_lining.data)
bm_sl.free()
add_uv_grid(sep_lining.data, 0.02, 0.98, 0.02, 0.98)
sep_lining.data.materials.append(bpy.data.materials.new("LiningMat"))

# Skirt proxy (weighted purely to Hips) + flared pleated skirt mesh far from legs for --proxy-source test.
skirt_proxy = make_cylinder_shell("SkirtProxy", 0.14, 0.42, 0.74, segs=16, rings=6)
skirt_proxy.parent = arm_w
skirt_proxy.modifiers.new("Armature", "ARMATURE").object = arm_w
sp_vg = skirt_proxy.vertex_groups.new(name="Hips")
sp_vg.add(list(range(len(skirt_proxy.data.vertices))), 1.0, "REPLACE")

flared_skirt = make_cylinder_shell("FlaredSkirt", 0.155, 0.42, 0.74, segs=24, rings=8)
add_uv_grid(flared_skirt.data, 0.02, 0.98, 0.02, 0.98)
flared_skirt.data.materials.append(bpy.data.materials.new("SkirtMat"))

# Deliberately pre-attach an Armature modifier with Preserve Volume = True on FittedCoat to test auto-disable!
pv_mod = coat.modifiers.new("Armature", "ARMATURE")
pv_mod.object = arm_w
pv_mod.use_deform_preserve_volume = True

bpy.ops.wm.save_as_mainfile(filepath=os.path.join(out_dir, "synthetic_weight_cases.blend"))
print("FIXTURES_READY")
'''


def find_blender():
    env = os.environ.get("BLENDER_BIN")
    if env and Path(env).is_file():
        return env
    found = shutil.which("blender")
    if found:
        return found
    candidates = sorted(
        glob.glob(r"C:\Program Files\Blender Foundation\Blender *\blender.exe")
        + glob.glob("/Applications/Blender.app/Contents/MacOS/Blender"),
        reverse=True,
    )
    if candidates:
        return candidates[0]
    raise RuntimeError("Blender executable not found. Set BLENDER_BIN or install Blender.")


def run_cmd(cmd, expect_code=0, label=""):
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != expect_code:
        raise AssertionError(
            f"[{label}] expected exit {expect_code}, got {proc.returncode}\n"
            f"CMD: {' '.join(cmd)}\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    return proc.stdout, proc.stderr


def blender_cmd(blender, blend, script, args):
    cmd = [blender, "-b"]
    if blend:
        cmd.append(str(blend))
    cmd += ["--factory-startup", "--disable-autoexec", "--python-exit-code", "1",
            "--python", str(script), "--", *[str(a) for a in args]]
    return cmd


def check_markdown_links():
    link_re = re.compile(r"\[[^\]]+\]\(([^)]+)\)")
    broken = []
    for md in list(ROOT.glob("*.md")) + list(SKILL_DIR.rglob("*.md")):
        text = md.read_text(encoding="utf-8")
        for target in link_re.findall(text):
            if target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            rel_path = target.split("#", 1)[0]
            if not rel_path:
                continue
            resolved = (md.parent / rel_path).resolve()
            if not resolved.exists():
                broken.append(f"{md.relative_to(ROOT)} -> {target}")
    if broken:
        raise AssertionError("Broken Markdown links:\n" + "\n".join(broken))
    print("PASS markdown_links (0 broken links)")


def check_outfitcheck_cs():
    cs_path = SCRIPTS_DIR / "OutfitCheck.cs"
    src = cs_path.read_text(encoding="utf-8")
    # Strip string literals and line comments before checking brace/paren balance.
    stripped = re.sub(r"//.*", "", src)
    stripped = re.sub(r'"(?:\\.|[^"\\])*"', '""', stripped)
    for open_c, close_c in (("{", "}"), ("(", ")"), ("[", "]")):
        if stripped.count(open_c) != stripped.count(close_c):
            raise AssertionError(f"Unbalanced {open_c}{close_c} in OutfitCheck.cs")
    required_symbols = [
        "FindTransform", "CheckAnimatorAndParameters", "CheckConstraints",
        "PLAY_SETTLE", "aPoseDeg", "CullBack", "ResolveShader", "_MatCapMask.png",
    ]
    for sym in required_symbols:
        if sym not in src:
            raise AssertionError(f"Missing expected feature {sym!r} in OutfitCheck.cs")
    # Assets saved beside the source FBX would replace the user's tuned Prefab and Materials.
    if "Path.ChangeExtension" in src:
        raise AssertionError("OutfitCheck.cs must write generated assets through GeneratedPath")
    print("PASS OutfitCheck.cs static structure & feature audit")


def main():
    blender = find_blender()
    uv = shutil.which("uv")
    if not uv:
        raise RuntimeError("uv executable not found.")
    print(f"Using Blender: {blender}")
    print(f"Using uv:      {uv}")

    check_markdown_links()
    check_outfitcheck_cs()

    with tempfile.TemporaryDirectory(prefix="vrc_outfit_test_") as tmp:
        tmp_path = Path(tmp)
        builder_py = tmp_path / "build_fixtures.py"
        builder_py.write_text(FIXTURE_BUILDER, encoding="utf-8")
        out, _ = run_cmd(blender_cmd(blender, None, builder_py, [tmp_path]), label="build_fixtures")
        assert "FIXTURES_READY" in out

        t_blend = tmp_path / "synthetic_tpose.blend"
        t_fbx = tmp_path / "synthetic_tpose.fbx"
        a_blend = tmp_path / "synthetic_apose.blend"
        w_blend = tmp_path / "synthetic_weight_cases.blend"

        # 1. measure_avatar.py on FBX (VRChat "Body" skip + rig profile) and A-pose blend
        rig_t = tmp_path / "rig_t.json"
        out, _ = run_cmd(
            blender_cmd(blender, None, SCRIPTS_DIR / "measure_avatar.py",
                        [t_fbx, "--rig-profile-out", rig_t]),
            label="measure_avatar_fbx",
        )
        assert "KEYS Body skipped" in out and "Breasts_big" in out
        assert json.loads(rig_t.read_text(encoding="utf-8"))["rest_pose"] == "T"
        print("PASS measure_avatar.py (FBX + Body head skip + T-pose profile)")

        rig_a = tmp_path / "rig_a.json"
        out, _ = run_cmd(
            blender_cmd(blender, None, SCRIPTS_DIR / "measure_avatar.py",
                        [a_blend, "--rig-profile-out", rig_a]),
            label="measure_avatar_apose",
        )
        prof_a = json.loads(rig_a.read_text(encoding="utf-8"))
        assert prof_a["rest_pose"] == "A" and 28.0 <= prof_a["a_pose_arm_deg"] <= 42.0, prof_a
        assert prof_a["bones"]["UpperArm.L"] == "J_Bip_L_UpperArm", prof_a
        print(f"PASS measure_avatar.py (A-pose {prof_a['a_pose_arm_deg']} deg + VRoid bone auto-map)")

        # 2. inspect_avatar.py (avatar, outfit, prop)
        insp_json = tmp_path / "inspect.json"
        out, _ = run_cmd(
            blender_cmd(blender, t_blend, SCRIPTS_DIR / "inspect_avatar.py",
                        ["--target", "PC", "--mode", "outfit", "--json-out", insp_json]),
            label="inspect_avatar_outfit",
        )
        assert "== アバター検査 (PC / mode=outfit)" in out and "推定テクスチャVRAM" in out
        assert "リップシンク" not in out
        print("PASS inspect_avatar.py (outfit mode + VRAM + JSON)")

        # 3. check_mesh.py (clean multi-part, hard_surface, and BadMesh --strict fail)
        mesh_json = tmp_path / "mesh_ok.json"
        out, _ = run_cmd(
            blender_cmd(blender, t_blend, SCRIPTS_DIR / "check_mesh.py",
                        ["--garments", "InnerTop,OuterJacket", "--kinds", "top,outer",
                         "--body", "Body_base", "--shared-uv", "--budget", "20000",
                         "--uv-image", tmp_path / "atlas.png", "--json-out", mesh_json, "--strict"]),
            label="check_mesh_clean_multi",
        )
        assert "ATLAS ALL ok" in out and (tmp_path / "atlas.png").exists()
        run_cmd(
            blender_cmd(blender, t_blend, SCRIPTS_DIR / "check_mesh.py",
                        ["--garment", "StaticBox", "--kind", "hard_surface", "--strict"]),
            label="check_mesh_hard_surface",
        )
        out, _ = run_cmd(
            blender_cmd(blender, t_blend, SCRIPTS_DIR / "check_mesh.py",
                        ["--garment", "RotatedBox", "--kind", "hard_surface", "--strict"]),
            label="check_mesh_rotated_normals",
        )
        assert "CHECK turned_over_faces 0" in out
        bad_json = tmp_path / "mesh_bad.json"
        out, _ = run_cmd(
            blender_cmd(blender, t_blend, SCRIPTS_DIR / "check_mesh.py",
                        ["--garment", "BadMesh", "--json-out", bad_json, "--strict"]),
            expect_code=2,
            label="check_mesh_bad_strict",
        )
        bad_data = json.loads(bad_json.read_text(encoding="utf-8"))["parts"]["BadMesh"]
        assert bad_data["wire_edges"] >= 1, bad_data
        assert bad_data["non_manifold_vertices"] >= 1, bad_data
        assert bad_data["faces_over_four_sides"] >= 1, bad_data
        assert bad_data["sharp_edges_without_uv_seam"] >= 1, bad_data
        assert bad_data["uv_flipped"] >= 1, bad_data
        print("PASS check_mesh.py (clean shared-atlas, hard_surface, and strict defect detection)")

        # 4. compare_shape.py
        cmp_json = tmp_path / "compare.json"
        out, _ = run_cmd(
            blender_cmd(blender, t_blend, SCRIPTS_DIR / "compare_shape.py",
                        ["--reference", "HighTop", "--garment", "InnerTop",
                         "--samples", "2000", "--p95-mm", "5.0", "--json-out", cmp_json]),
            label="compare_shape",
        )
        assert json.loads(cmp_json.read_text(encoding="utf-8"))["passed"] is True
        print("PASS compare_shape.py")

        # 5. simulate_cloth.py (5-frame smoke + fixed elbows_bent pose preview)
        sim_blend = tmp_path / "sim.blend"
        sim_prev = tmp_path / "sim_prev"
        out, _ = run_cmd(
            blender_cmd(blender, t_blend, SCRIPTS_DIR / "simulate_cloth.py",
                        ["--body", "Body_base", "--garment", "InnerTop", "--frames", "5", "--substeps", "4",
                         "--out", sim_blend, "--pose-preview-dir", sim_prev,
                         "--preview-pose", "elbows_bent", "--rig-profile", rig_t]),
            label="simulate_cloth",
        )
        assert "SIM InnerTop" in out and (sim_prev / "preview3a_elbows_bent_front.png").exists()
        print("PASS simulate_cloth.py (1m sim + fixed elbows_bent preview)")

        # 6. bake_maps.py
        bake_dir = tmp_path / "bakes"
        out, _ = run_cmd(
            blender_cmd(blender, t_blend, SCRIPTS_DIR / "bake_maps.py",
                        ["--low", "InnerTop", "--high", "HighTop", "--body", "Body_base",
                         "--out-dir", bake_dir, "--prefix", "Test", "--size", "128", "--samples", "4"]),
            label="bake_maps",
        )
        assert (bake_dir / "Test_BakedNormal.png").exists()
        assert (bake_dir / "Test_BakedAO.png").exists()
        assert (bake_dir / "Test_Curvature.png").exists()
        assert "AO_SOURCE high" in out
        out, _ = run_cmd(
            blender_cmd(blender, t_blend, SCRIPTS_DIR / "bake_maps.py",
                        ["--low", "InnerTop", "--high", "HighTop", "--body", "Body_base",
                         "--ao-source", "low", "--out-dir", bake_dir, "--prefix", "Direct",
                         "--size", "128", "--samples", "4"]),
            label="bake_direct_ao_with_projected_normals",
        )
        assert "AO_SOURCE low" in out
        # The high mesh must not affect direct AO, even in a combined bake.
        run_cmd(
            blender_cmd(blender, t_blend, SCRIPTS_DIR / "bake_maps.py",
                        ["--low", "InnerTop", "--body", "Body_base", "--maps", "ao",
                         "--out-dir", bake_dir, "--prefix", "LowOnly", "--size", "128", "--samples", "4"]),
            label="bake_low_only_reference",
        )
        assert (bake_dir / "Direct_BakedAO.png").read_bytes() == (bake_dir / "LowOnly_BakedAO.png").read_bytes()
        for suffix in ("BakedNormal", "Curvature"):
            assert (bake_dir / f"Direct_{suffix}.png").read_bytes() == (bake_dir / f"Test_{suffix}.png").read_bytes()
        print("PASS bake_maps.py (projected Normal + Curvature, projected and direct AO)")

        # 7. sculpt_folds.py (--export-only) + paint_garment.py (uv run: Color + --maps --pbr + --guide)
        npz_path = tmp_path / "paint.npz"
        run_cmd(
            blender_cmd(blender, t_blend, SCRIPTS_DIR / "sculpt_folds.py",
                        ["--garments", "InnerTop,OuterJacket", "--body", "Body_base",
                         "--export-only", "--data", npz_path]),
            label="sculpt_folds_export",
        )
        paint_cfg = {
            "size": 128,
            "light": [-0.35, -0.65, 0.68],
            "shadow_style": {"tint": [0.7, 0.7, 0.8], "pale_tint": [0.85, 0.85, 0.9]},
            "matcap_suffix": "_MatCapMask",
            "pbr": {"default_roughness": 0.7, "parts": {"1": {"roughness": 0.3, "metallic": 0.8}}},
            "fold_shade": [0.05, 0.2], "fold_deep": [0.2, 0.4], "fold_light": [0.1, 0.3],
            "occlusion_shade": [0.45, 0.75], "occlusion_deep": [0.2, 0.45],
            "panels": {"0": "cloth", "1": "trim"},
            "names": {"0": "INNER", "1": "OUTER"},
            "materials": {
                "cloth": {"base": "#E0DDD8", "shade": "#B8B4AE", "deep": "#908C86", "light": "#F5F2EE"},
                "trim": {"base": "#334466", "shade": "#22304A", "deep": "#162035", "light": "#4A6088"},
            },
        }
        paint_json = tmp_path / "paint.json"
        paint_json.write_text(json.dumps(paint_cfg), encoding="utf-8")
        color_png = tmp_path / "Test_Color.png"
        run_cmd(
            [uv, "run", str(SCRIPTS_DIR / "paint_garment.py"),
             "--data", str(npz_path), "--paint", str(paint_json), "--out", str(color_png),
             "--baked-normal", str(bake_dir / "Test_BakedNormal.png"),
             "--baked-ao", str(bake_dir / "Test_BakedAO.png"), "--guide"],
            label="paint_garment_color",
        )
        run_cmd(
            [uv, "run", str(SCRIPTS_DIR / "paint_garment.py"),
             "--data", str(npz_path), "--paint", str(paint_json), "--out", str(color_png),
             "--baked-normal", str(bake_dir / "Test_BakedNormal.png"),
             "--baked-ao", str(bake_dir / "Test_BakedAO.png"), "--maps", "--pbr"],
            label="paint_garment_maps",
        )
        for suffix in ("_Color.png", "_EditTarget.png", "_Guide.png", "_Normal.png",
                       "_ShadowColor.png", "_AO.png", "_MatCapMask.png", "_Roughness.png", "_Metallic.png"):
            assert (tmp_path / f"Test{suffix}").exists(), f"Missing Test{suffix}"
        print("PASS sculpt_folds.py + paint_garment.py (Color + Guide + RNM Maps + PBR)")

        # 8. skin_garment.py (layer-chain + breast-dampen + clean-non-deform + symmetry) + weight check
        skinned_blend = tmp_path / "skinned.blend"
        out, _ = run_cmd(
            blender_cmd(blender, t_blend, SCRIPTS_DIR / "skin_garment.py",
                        ["--body", "Body_base", "--garments", "InnerTop,OuterJacket", "--layer-chain",
                         "--keys", "Breasts_big,Waist_slim", "--prefixes", "In_,Out_",
                         "--breast-dampen", "1.0,0.25", "--clean-non-deform", "--check-symmetry",
                         "--out", skinned_blend]),
            label="skin_garment",
        )
        assert "BREAST_DAMPEN OuterJacket" in out and "SYMMETRY OuterJacket" in out
        run_cmd(
            blender_cmd(blender, skinned_blend, SCRIPTS_DIR / "check_mesh.py",
                        ["--garments", "InnerTop,OuterJacket", "--kinds", "top,outer",
                         "--body", "Body_base", "--shared-uv", "--check-weights", "--strict"]),
            label="check_mesh_weights_strict",
        )
        print("PASS skin_garment.py + check_mesh.py --check-weights --strict")

        # 9. diagnose_topology.py (--folds + --compare-rest + --highlight-defects)
        diag_dir = tmp_path / "diag"
        run_cmd(
            blender_cmd(blender, skinned_blend, SCRIPTS_DIR / "diagnose_topology.py",
                        ["--garment", "InnerTop", "--out", diag_dir, "--pose", "arms_down",
                         "--rig-profile", rig_t, "--folds", "--compare-rest", "--resolution", "256"]),
            label="diagnose_topology_rest_compare",
        )
        assert (diag_dir / "arms_down.json").exists() and (diag_dir / "arms_down_front.png").exists()
        diag_bad = tmp_path / "diag_bad"
        run_cmd(
            blender_cmd(blender, t_blend, SCRIPTS_DIR / "diagnose_topology.py",
                        ["--garment", "BadMesh", "--out", diag_bad, "--highlight-defects", "--resolution", "256"]),
            label="diagnose_topology_defects",
        )
        assert json.loads((diag_bad / "current.json").read_text(encoding="utf-8"))["defects"]["non_manifold_edges"] >= 1
        print("PASS diagnose_topology.py (--folds, --compare-rest, --highlight-defects)")

        # 10. check_poses.py (multi-part + layers + twist/wide_stance + combined/intermediate keys + A-pose REST/EDIT guard)
        pose_report = tmp_path / "poses.json"
        out, _ = run_cmd(
            blender_cmd(blender, skinned_blend, SCRIPTS_DIR / "check_poses.py",
                        ["--body", "Body_base", "--garments", "InnerTop,OuterJacket", "--check-layers",
                         "--key-prefixes", "In_,Out_", "--cover-range", "0.15", "--outer-mode", "all",
                         "--poses", "rest,arms_down,elbows_bent,forearm_twist,wide_stance",
                         "--keys", "Breasts_big+Waist_slim,Breasts_big@0.5",
                         "--rig-profile", rig_t, "--no-render", "--report", pose_report, "--out", tmp_path / "poses"]),
            label="check_poses_multi",
        )
        assert "LAYER InnerTop->OuterJacket" in out and "Breasts_big_at_0.5_rest" in out
        out_a, _ = run_cmd(
            blender_cmd(blender, a_blend, SCRIPTS_DIR / "check_poses.py",
                        ["--body", "BodyBase", "--garment", "ShirtA", "--rig-profile", rig_a,
                         "--poses", "rest,arms_down", "--no-render", "--out", tmp_path / "poses_a"]),
            label="check_poses_apose_edit_rest_guard",
        )
        assert "POSE arms_down" in out_a
        print("PASS check_poses.py (multi-layer, twist/wide_stance, A+B & A@0.5 keys, A-pose + REST/EDIT guard)")

        # 11. render_views.py (clay, wire, texture, face-orientation, closeup-bone)
        views_dir = tmp_path / "views"
        run_cmd(
            blender_cmd(blender, skinned_blend, SCRIPTS_DIR / "render_views.py",
                        ["--focus", "InnerTop,OuterJacket", "--show", "InnerTop,OuterJacket,Body_base",
                         "--body", "Body_base", "--out", views_dir, "--prefix", "clay",
                         "--views", "front,back", "--resolution", "256",
                         "--frame-file", views_dir / "frame.json"]),
            label="render_views_clay",
        )
        run_cmd(
            blender_cmd(blender, skinned_blend, SCRIPTS_DIR / "render_views.py",
                        ["--focus", "InnerTop", "--out", views_dir, "--prefix", "fo",
                         "--views", "front", "--resolution", "256", "--face-orientation"]),
            label="render_views_face_orientation",
        )
        run_cmd(
            blender_cmd(blender, skinned_blend, SCRIPTS_DIR / "render_views.py",
                        ["--focus", "InnerTop", "--out", views_dir, "--prefix", "bone",
                         "--views", "front", "--resolution", "256", "--closeup-bone", "UpperArm.L:0.35"]),
            label="render_views_closeup_bone",
        )
        run_cmd(
            blender_cmd(blender, skinned_blend, SCRIPTS_DIR / "render_views.py",
                        ["--focus", "InnerTop", "--out", views_dir, "--prefix", "toon",
                         "--views", "front", "--resolution", "256", "--texture", color_png]),
            label="render_views_toon",
        )
        for f in ("clay_front.png", "fo_front.png", "bone_front.png", "toon_front.png"):
            assert (views_dir / f).exists(), f"Missing {f}"
        print("PASS render_views.py (clay, face-orientation, closeup-bone, toon)")

        # 12. export_garment.py (multi-part rigged with Pin cleanup + --triangulate, and --static prop)
        # Re-add a non-deform Pin group on skinned OuterJacket to verify export_garment strips it safely.
        add_pin_py = tmp_path / "add_pin.py"
        add_pin_py.write_text(
            "import bpy, sys\nobj = bpy.data.objects['OuterJacket']\n"
            "vg = obj.vertex_groups.new(name='Pin')\nvg.add([0, 1], 1.0, 'REPLACE')\n"
            "bpy.ops.wm.save_as_mainfile(filepath=bpy.data.filepath)\n",
            encoding="utf-8",
        )
        run_cmd(blender_cmd(blender, skinned_blend, add_pin_py, []), label="add_pin_remnant")

        fbx_out = tmp_path / "Outfit.fbx"
        exp_json = tmp_path / "export.json"
        out, _ = run_cmd(
            blender_cmd(blender, None, SCRIPTS_DIR / "export_garment.py",
                        ["--blend", skinned_blend, "--garments", "InnerTop,OuterJacket",
                         "--out", fbx_out, "--budget", "20000", "--triangulate", "--json-out", exp_json]),
            label="export_garment_rigged",
        )
        assert "NOTE removed non-bone vertex groups on OuterJacket: ['Pin']" in out
        assert "REIMPORT matches" in out and json.loads(exp_json.read_text(encoding="utf-8"))["matched"] is True

        prop_fbx = tmp_path / "StaticBox.fbx"
        out, _ = run_cmd(
            blender_cmd(blender, None, SCRIPTS_DIR / "export_garment.py",
                        ["--blend", t_blend, "--garment", "StaticBox", "--static", "--out", prop_fbx]),
            label="export_garment_static",
        )
        assert "REIMPORT matches" in out
        print("PASS export_garment.py (rigged + Pin strip + triangulate + static prop + reimport verify)")

        # 13. Realistic VRC Weight Transfer & Audit Regression Suite
        #     (Robust Weight Transfer + InpaintMask + Lining Sync + Rigid Centroid + Proxy Source +
        #      Mirror-X + Plum Infix Mirror Regex + Preserve Volume Hard Fail + Weight Heatmaps + VRC Poses)
        w_skinned = tmp_path / "weight_cases_skinned.blend"
        out, _ = run_cmd(
            blender_cmd(blender, w_blend, SCRIPTS_DIR / "skin_garment.py",
                        ["--body", "Body_base", "--garment", "FittedCoat", "--fit", "fitted",
                         "--inpaint-mask", "InpaintMask", "--lining-group", "Lining",
                         "--rigid-groups", "RigidButtons", "--rigid-mode", "centroid",
                         "--breast-dampen", "0.4", "--mirror-x", "--keys", "Breasts_big",
                         "--clean-non-deform", "--check-symmetry", "--out", w_skinned]),
            label="skin_garment_robust_coat",
        )
        assert "TRANSFER FittedCoat fit=fitted" in out and "inpainted=" in out
        assert "BREAST_DAMPEN FittedCoat factor=0.4" in out and "Breast_L.001" in out
        assert "RIGID FittedCoat group=RigidButtons mode=centroid islands=2" in out
        assert "LINING_SYNC FittedCoat" in out
        assert "MIRROR_X FittedCoat" in out
        assert "NOTE disabled Preserve Volume" in out

        # Verify rigid button islands each hold uniform weights and mirror-x / strict-symmetry passes!
        w_check_json = tmp_path / "coat_weights.json"
        run_cmd(
            blender_cmd(blender, w_skinned, SCRIPTS_DIR / "check_mesh.py",
                        ["--garment", "FittedCoat", "--body", "Body_base",
                         "--check-weights", "--strict-symmetry", "--strict", "--json-out", w_check_json]),
            label="check_mesh_coat_strict_symmetry",
        )
        coat_rep = json.loads(w_check_json.read_text(encoding="utf-8"))["parts"]["FittedCoat"]
        assert coat_rep["opposite_side_bleed"] == 0, coat_rep
        assert coat_rep["weight_asymmetric_pairs"] == 0, coat_rep
        assert coat_rep["preserve_volume_modifiers"] == [], coat_rep
        assert coat_rep["weight_dust_entries"] == 0, coat_rep

        # Test separate --lining-from and --proxy-source on the same file.
        w_lining = tmp_path / "weight_cases_lining.blend"
        out_l, _ = run_cmd(
            blender_cmd(blender, w_skinned, SCRIPTS_DIR / "skin_garment.py",
                        ["--body", "Body_base", "--garment", "SepLining", "--lining-from", "FittedCoat",
                         "--clean-non-deform", "--out", w_lining]),
            label="skin_garment_lining_from",
        )
        assert "LINING_FROM SepLining <- FittedCoat" in out_l

        w_proxy = tmp_path / "weight_cases_proxy.blend"
        out_p, _ = run_cmd(
            blender_cmd(blender, w_lining, SCRIPTS_DIR / "skin_garment.py",
                        ["--body", "Body_base", "--garment", "FlaredSkirt", "--proxy-source", "SkirtProxy",
                         "--fit", "fitted", "--clean-non-deform", "--out", w_proxy]),
            label="skin_garment_proxy_source",
        )
        assert "WEIGHTS FlaredSkirt groups ['Hips']" in out_p, out_p

        # Verify rigid uniformity inside each button island + Plum infix mirror regex unit checks.
        verify_py = tmp_path / "verify_weight_invariants.py"
        verify_py.write_text(
            "import sys, bpy, numpy as np\n"
            f"sys.path.insert(0, r'{SCRIPTS_DIR}')\n"
            "from _rig import mirror_bone_name, is_breast_bone\n"
            "assert mirror_bone_name('Breast_L_Root') == ('L', 'Breast_R_Root')\n"
            "assert mirror_bone_name('Breast_L.001') == ('L', 'Breast_R.001')\n"
            "assert mirror_bone_name('Breast_R.002') == ('R', 'Breast_L.002')\n"
            "assert mirror_bone_name('Skirt_L_01') == ('L', 'Skirt_R_01')\n"
            "assert mirror_bone_name('J_Sec_L_Bust1') == ('L', 'J_Sec_R_Bust1')\n"
            "assert mirror_bone_name('LowerLeg.L') == ('L', 'LowerLeg.R')\n"
            "assert mirror_bone_name('Chest') == (None, 'Chest')\n"
            "assert mirror_bone_name('Collar') == (None, 'Collar')\n"
            "assert mirror_bone_name('Tail.001') == (None, 'Tail.001')\n"
            "assert is_breast_bone('Breast_L.001') and is_breast_bone('breast.r') and not is_breast_bone('Chest')\n"
            "coat = bpy.data.objects['FittedCoat']\n"
            "gnames = {g.index: g.name for g in coat.vertex_groups}\n"
            "def wvec(vi): return {gnames[g.group]: round(g.weight, 5) for g in coat.data.vertices[vi].groups if g.weight > 0}\n"
            "# Last 16 vertices are the 2 rigid 8-vert button cubes.\n"
            "n = len(coat.data.vertices)\n"
            "b1 = [wvec(i) for i in range(n - 16, n - 8)]\n"
            "b2 = [wvec(i) for i in range(n - 8, n)]\n"
            "assert all(w == b1[0] for w in b1), f'Button 1 non-rigid: {b1}'\n"
            "assert all(w == b2[0] for w in b2), f'Button 2 non-rigid: {b2}'\n"
            "assert 'UpperLeg.L' not in b1[0] and 'UpperLeg.R' not in b1[0], f'Button 1 leg leak: {b1[0]}'\n"
            "assert 'UpperLeg.L' not in b2[0] and 'UpperLeg.R' not in b2[0], f'Button 2 leg leak: {b2[0]}'\n"
            "print('WEIGHT_INVARIANTS_OK')\n",
            encoding="utf-8",
        )
        out_v, _ = run_cmd(blender_cmd(blender, w_proxy, verify_py, []), label="verify_weight_invariants")
        assert "WEIGHT_INVARIANTS_OK" in out_v

        # Verify Preserve Volume = True & Plum infix opposite-side bleed fail --strict checks!
        sabotage_py = tmp_path / "sabotage_weights.py"
        sabotage_py.write_text(
            "import bpy\n"
            "coat = bpy.data.objects['FittedCoat']\n"
            "coat.modifiers['Armature'].use_deform_preserve_volume = True\n"
            "vg_r = coat.vertex_groups.get('Breast_R.001') or coat.vertex_groups.new(name='Breast_R.001')\n"
            "for v in coat.data.vertices:\n"
            "    if v.co.x > 0.05:\n"
            "        vg_r.add([v.index], 0.35, 'REPLACE')\n"
            "        break\n"
            "bpy.ops.wm.save_as_mainfile(filepath=bpy.data.filepath)\n",
            encoding="utf-8",
        )
        sab_blend = tmp_path / "sabotaged.blend"
        shutil.copy2(w_proxy, sab_blend)
        run_cmd(blender_cmd(blender, sab_blend, sabotage_py, []), label="sabotage_weights")
        sab_json = tmp_path / "sab_check.json"
        run_cmd(
            blender_cmd(blender, sab_blend, SCRIPTS_DIR / "check_mesh.py",
                        ["--garment", "FittedCoat", "--check-weights", "--strict-symmetry", "--strict",
                         "--json-out", sab_json]),
            expect_code=2,
            label="check_mesh_preserve_volume_and_plum_bleed",
        )
        sab_rep = json.loads(sab_json.read_text(encoding="utf-8"))["parts"]["FittedCoat"]
        assert sab_rep["preserve_volume_modifiers"] == ["Armature"], sab_rep
        assert sab_rep["opposite_side_bleed"] >= 1, sab_rep
        run_cmd(
            blender_cmd(blender, sab_blend, SCRIPTS_DIR / "inspect_avatar.py",
                        ["--mode", "outfit", "--strict"]),
            expect_code=2,
            label="inspect_avatar_preserve_volume_fail",
        )

        # Verify diagnose_topology.py --weights & --weight-bone visualization!
        w_vis_dir = tmp_path / "weight_vis"
        run_cmd(
            blender_cmd(blender, w_proxy, SCRIPTS_DIR / "diagnose_topology.py",
                        ["--garment", "FittedCoat", "--pose", "arms_down",
                         "--weights", "--weight-bone", "Chest", "--resolution", "256", "--out", w_vis_dir]),
            label="diagnose_topology_weights_vis",
        )
        for fname in ("arms_down_weights_bones_front.png", "arms_down_weights_health_front.png",
                      "arms_down_wbone_Chest_front.png", "arms_down.json"):
            assert (w_vis_dir / fname).exists(), f"Missing {fname}"
        assert "weights" in json.loads((w_vis_dir / "arms_down.json").read_text(encoding="utf-8"))

        # Verify new VRC/FBT extended poses & automatic Breasts_big x breast_bounce/arms_cross evaluation!
        vrc_pose_json = tmp_path / "vrc_poses.json"
        out_vp, _ = run_cmd(
            blender_cmd(blender, w_proxy, SCRIPTS_DIR / "check_poses.py",
                        ["--body", "Body_base", "--garment", "FittedCoat",
                         "--poses", "arms_down,arms_cross,arms_overhead,breast_bounce,fbt_sit,back_bend,neck_turn,wrist_ankle",
                         "--keys", "Breasts_big", "--no-render", "--report", vrc_pose_json,
                         "--out", tmp_path / "vrc_poses"]),
            label="check_poses_vrc_extended",
        )
        assert "POSE breast_bounce" in out_vp and "POSE arms_cross" in out_vp and "POSE fbt_sit" in out_vp
        assert "POSE Breasts_big_breast_bounce" in out_vp and "POSE Breasts_big_arms_cross" in out_vp
        print("PASS VRC Robust Weight Transfer, rigid/lining/proxy/mirror, Plum infix bleed, Preserve Volume, "
              "weight heatmaps & VRC/FBT poses")

        # 16. Misspelled mask groups must stop skinning instead of acting as empty masks
        for flag in ("--inpaint-mask", "--lining-group", "--rigid-groups"):
            out, err = run_cmd(
                blender_cmd(blender, w_blend, SCRIPTS_DIR / "skin_garment.py",
                            ["--body", "Body_base", "--garment", "FittedCoat", flag, "Misspelled",
                             "--out", tmp_path / "misspelled.blend"]),
                expect_code=2, label=f"skin_garment_unknown_group{flag}",
            )
            assert f"{flag} 'Misspelled' marks no vertex" in out + err, out + err
        assert not (tmp_path / "misspelled.blend").exists()
        print("PASS skin_garment.py rejects unknown mask groups")

        # 17. check_mesh.py reads the stored mesh, so an unapplied modifier must not pass
        modifier_py = tmp_path / "add_modifier.py"
        modifier_py.write_text(
            "import bpy, sys\n"
            "bpy.data.objects['StaticBox'].modifiers.new('Mirror', 'MIRROR')\n"
            "bpy.ops.wm.save_as_mainfile(filepath=sys.argv[sys.argv.index('--') + 1])\n",
            encoding="utf-8",
        )
        modifier_blend = tmp_path / "modifier.blend"
        run_cmd(blender_cmd(blender, t_blend, modifier_py, [modifier_blend]), label="add_modifier")
        out, _ = run_cmd(
            blender_cmd(blender, modifier_blend, SCRIPTS_DIR / "check_mesh.py",
                        ["--garment", "StaticBox", "--kind", "hard_surface", "--strict"]),
            expect_code=2, label="check_mesh_unapplied_modifier",
        )
        assert "unapplied_modifiers=['Mirror (MIRROR)']" in out, out
        print("PASS check_mesh.py rejects unapplied modifiers")

        # 17b. Shear must be reported even though islands neither overlap nor flip
        stretch_py = tmp_path / "stretch_uv.py"
        stretch_py.write_text(
            "import bpy, sys\n"
            "for name, shear in (('EvenSheet', 0.0), ('ShearedSheet', 2.0)):\n"
            "    bpy.ops.mesh.primitive_plane_add(size=0.4)\n"
            "    sheet = bpy.context.object\n"
            "    sheet.name = name\n"
            "    part = sheet.data.attributes.new('uv_part', 'INT', 'FACE')\n"
            "    part.data[0].value = 7\n"
            "    for loop, uv in zip(sheet.data.loops, sheet.data.uv_layers.active.data):\n"
            "        point = sheet.data.vertices[loop.vertex_index].co\n"
            "        uv.uv = (0.5 + (point.x + shear * point.y) * 0.6, 0.5 + point.y * 0.6)\n"
            "bpy.ops.wm.save_as_mainfile(filepath=sys.argv[sys.argv.index('--') + 1])\n",
            encoding="utf-8",
        )
        stretch_blend = tmp_path / "stretch.blend"
        run_cmd(blender_cmd(blender, t_blend, stretch_py, [stretch_blend]), label="stretch_uv")
        for name, expected in (("EvenSheet", "{}"), ("ShearedSheet", "{'ShearedSheet/7': 1.0}")):
            out, _ = run_cmd(
                blender_cmd(blender, stretch_blend, SCRIPTS_DIR / "check_mesh.py",
                            ["--garment", name, "--kind", "trim"]),
                label=f"check_mesh_{name}",
            )
            assert f"CHECK uv_stretched_parts {expected}" in out, out
        print("PASS check_mesh.py reports stretched UV parts")

        # 18. Local paths outside the home directory must not leak through image textures
        leak_path = r"Q:\ClientName\secret.png" if os.name == "nt" else "/Volumes/ClientName/secret.png"
        leak_py = tmp_path / "add_leaking_image.py"
        leak_py.write_text(
            "import bpy, sys\n"
            "image = bpy.data.images.new('Leak', 4, 4)\n"
            f"image.source, image.filepath = 'FILE', {leak_path!r}\n"
            "material = bpy.data.objects['StaticBox'].material_slots[0].material\n"
            "material.use_nodes = True\n"
            "tree = material.node_tree\n"
            "node = tree.nodes.new('ShaderNodeTexImage')\n"
            "node.image = image\n"
            "shader = next(n for n in tree.nodes if n.type == 'BSDF_PRINCIPLED')\n"
            "tree.links.new(node.outputs['Color'], shader.inputs['Base Color'])\n"
            "bpy.ops.wm.save_as_mainfile(filepath=sys.argv[sys.argv.index('--') + 1])\n",
            encoding="utf-8",
        )
        leak_blend = tmp_path / "leak.blend"
        run_cmd(blender_cmd(blender, t_blend, leak_py, [leak_blend]), label="add_leaking_image")
        out, _ = run_cmd(
            blender_cmd(blender, None, SCRIPTS_DIR / "export_garment.py",
                        ["--blend", leak_blend, "--garment", "StaticBox", "--static", "--out", tmp_path / "leak.fbx"]),
            expect_code=1, label="export_garment_local_path",
        )
        assert "the FBX contains local paths" in out and "ClientName" in out, out
        print("PASS export_garment.py rejects local paths outside the home directory")

        # 15. Checks that cannot measure anything must not pass --strict
        poses_script = SCRIPTS_DIR / "check_poses.py"
        # The tubes sit clear of the body and below the arms, so each case isolates a single status.
        status_py = tmp_path / "make_status_cases.py"
        status_py.write_text(
            "import bpy, sys\n"
            "out = sys.argv[sys.argv.index('--') + 1]\n"
            "arm, body = bpy.data.objects['Armature'], bpy.data.objects['Body_base']\n"
            "def tube(name, radius, z0, z1, bone=None):\n"
            "    bpy.ops.mesh.primitive_cylinder_add(vertices=48, radius=radius, depth=z1 - z0, end_fill_type='NOTHING',\n"
            "                                        location=(0, 0, (z0 + z1) / 2))\n"
            "    obj = bpy.context.object\n"
            "    obj.name = name\n"
            "    if bone:\n"
            "        obj.vertex_groups.new(name=bone).add(range(len(obj.data.vertices)), 1.0, 'REPLACE')\n"
            "        obj.modifiers.new('Armature', 'ARMATURE').object = arm\n"
            "    return obj\n"
            "tube('Clear', 0.13, 0.80, 0.90, 'Chest')\n"
            "tube('FarAway', 0.6, 0.80, 0.90, 'Chest')\n"
            "tube('Unbound', 0.13, 0.80, 0.90)\n"
            "tube('Slipping', 0.13, 0.80, 0.90, 'UpperLeg.L')\n"
            "slab = tube('Crossing', 0.13, 0.80, 0.90, 'Chest')\n"
            "# One long triangle pierces the body between its vertices, which poke counting cannot see.\n"
            "import bmesh\n"
            "bm = bmesh.new()\n"
            "bm.from_mesh(slab.data)\n"
            "z = 0.004\n"
            "corners = [bm.verts.new(c) for c in ((-0.2, 0.09, z), (0.2, 0.09, z), (0.2, 0.09, z + 0.002))]\n"
            "bm.faces.new(corners)\n"
            "bm.to_mesh(slab.data)\n"
            "slab.vertex_groups['Chest'].add(range(len(slab.data.vertices)), 1.0, 'REPLACE')\n"
            "bpy.ops.wm.save_as_mainfile(filepath=out)\n"
            "for bone in arm.data.bones:\n"
            "    if 'Breast' in bone.name or 'UpperLeg' in bone.name:\n"
            "        bone.name = 'Renamed' + str(len(bone.name)) + bone.name[-6:].replace('_', '')\n"
            "bpy.ops.wm.save_as_mainfile(filepath=out.replace('.blend', '_renamed.blend'))\n",
            encoding="utf-8",
        )
        status_blend = tmp_path / "status.blend"
        renamed_blend = tmp_path / "status_renamed.blend"
        run_cmd(blender_cmd(blender, w_blend, status_py, [status_blend]), label="make_status_cases")

        def pose_status(case):
            number, (blend, garment, pose, exemption, _, _) = case
            report = tmp_path / f"status_{number}.json"
            proc = subprocess.run(
                blender_cmd(blender, blend, poses_script,
                            ["--body", "Body_base", "--garment", garment, "--poses", pose, "--no-render", "--strict",
                             "--report", report, "--out", tmp_path / "status",
                             *(["--not-applicable", exemption] if exemption else [])]),
                capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            assert report.exists(), proc.stdout + proc.stderr
            data = json.loads(report.read_text(encoding="utf-8"))
            assert f"RESULT check_poses {data['status']}" in proc.stdout, proc.stdout
            return data["status"], proc.returncode, data["statuses"]

        status_cases = [
            # (blend, garment, pose, exemption, expected status, expected exit code)
            (status_blend, "Clear", "rest", None, "PASS", 0),
            (status_blend, "Slipping", "wide_stance", None, "FAIL", 2),
            (status_blend, "Crossing", "rest", None, "WARN", 0),
            (status_blend, "FarAway", "rest", None, "UNMEASURED", 2),
            (status_blend, "FarAway", "rest", "FarAway=not worn", "PASS", 0),
            # An exemption must not hide a real failure.
            (status_blend, "Slipping", "wide_stance", "Slipping=ignored", "FAIL", 2),
            (renamed_blend, "Clear", "wide_stance", None, "UNMEASURED", 2),
            (renamed_blend, "Clear", "breast_bounce", None, "UNMEASURED", 2),
            # The pose also lowers the arms onto the tube: N/A must leave that WARN visible.
            (renamed_blend, "Clear", "breast_bounce", "breast_bounce=no breast bones", "WARN", 0),
        ]
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(pose_status, enumerate(status_cases)))
        wrong = [(case[1:], got) for case, got in zip(status_cases, results) if case[4:] != got[:2]]
        assert not wrong, wrong
        out, _ = run_cmd(
            blender_cmd(blender, status_blend, SCRIPTS_DIR / "check_mesh.py",
                        ["--garment", "Unbound", "--kind", "prop", "--check-weights", "--strict"]),
            expect_code=2, label="check_mesh_weights_without_armature",
        )
        assert "WEIGHTS UNMEASURED" in out and "RESULT check_mesh UNMEASURED" in out, out
        print("PASS strict statuses (PASS, WARN, FAIL, UNMEASURED, N/A)")

        # 14. Pose directions (log keywords alone cannot catch a leg that moves the wrong way)
        pose_py = tmp_path / "verify_pose_directions.py"
        pose_py.write_text(
            "import sys, bpy\n"
            f"sys.path.insert(0, r'{SCRIPTS_DIR}')\n"
            "from _rig import ALL_POSES, apply_pose\n"
            "arm = bpy.data.objects['Armature']\n"
            "def joints(pose):\n"
            "    missing = apply_pose(arm, ALL_POSES[pose])\n"
            "    assert not missing, (pose, missing)\n"
            "    return {b.name: arm.matrix_world @ b.head for b in arm.pose.bones}\n"
            "rest = joints('rest')\n"
            "wide, sit = joints('wide_stance'), joints('fbt_sit')\n"
            "for side, sign in (('L', 1), ('R', -1)):\n"
            "    hip, knee, ankle = (f'{n}.{side}' for n in ('UpperLeg', 'LowerLeg', 'Foot'))\n"
            "    assert sign * wide[ankle].x > sign * rest[ankle].x + 0.2, ('legs must open', side, wide[ankle])\n"
            "    assert sign * sit[knee].x > sign * rest[knee].x + 0.1, ('knees must open', side, sit[knee])\n"
            "    assert sit[knee].y < rest[knee].y - 0.1, ('thighs must point forward', side, sit[knee])\n"
            "    assert 0 < sign * sit[ankle].x < sign * sit[knee].x - 0.1, ('shins must fold inward', side, sit[ankle])\n"
            "    assert sit[ankle].z < sit[hip].z, ('ankles must stay below the hips', side, sit[ankle])\n"
            "print('POSE_DIRECTIONS_OK')\n",
            encoding="utf-8",
        )
        out, _ = run_cmd(blender_cmd(blender, w_blend, pose_py, []), label="verify_pose_directions")
        assert "POSE_DIRECTIONS_OK" in out
        print("PASS pose directions (wide_stance, fbt_sit)")

        # 15. check_openings.py (a collar standing off the neck versus one that closes against it)
        openings_blend = tmp_path / "openings.blend"
        openings_py = tmp_path / "build_openings.py"
        openings_py.write_text(
            "import math, bpy\n"
            "bpy.ops.wm.read_factory_settings(use_empty=True)\n"
            "def shell(name, rings, bone=None):\n"
            "    n = 24\n"
            "    points = [(r * math.cos(2 * math.pi * i / n), r * math.sin(2 * math.pi * i / n), z)\n"
            "              for r, z in rings for i in range(n)]\n"
            "    faces = [(k * n + i, k * n + (i + 1) % n, (k + 1) * n + (i + 1) % n, (k + 1) * n + i)\n"
            "             for k in range(len(rings) - 1) for i in range(n)]\n"
            "    mesh = bpy.data.meshes.new(name)\n"
            "    mesh.from_pydata(points, [], faces)\n"
            "    item = bpy.data.objects.new(name, mesh)\n"
            "    bpy.context.scene.collection.objects.link(item)\n"
            "    if bone:\n"
            "        item.vertex_groups.new(name=bone).add(range(len(points)), 1.0, 'REPLACE')\n"
            "shell('Neck', [(0.05, 0.0), (0.05, 0.15), (0.05, 0.3)])\n"
            "shell('GapCollar', [(0.1, 0.0), (0.1, 0.1), (0.1, 0.2)], 'Neck')\n"
            "shell('ClosedCollar', [(0.1, 0.0), (0.1, 0.1), (0.1, 0.18), (0.052, 0.2)], 'Neck')\n"
            f"bpy.ops.wm.save_as_mainfile(filepath=r'{openings_blend}')\n",
            encoding="utf-8",
        )
        run_cmd([blender, "-b", "--factory-startup", "--disable-autoexec", "--python-exit-code", "1",
                 "--python", str(openings_py)], label="build_openings")
        for garment, extra, code, verdict in (
            ("GapCollar", [], 2, "FAIL"),
            ("ClosedCollar", [], 0, "PASS"),
            ("GapCollar", ["--not-applicable", "Neck=two-sided cloth"], 0, "PASS"),
        ):
            out, _ = run_cmd(
                blender_cmd(blender, openings_blend, SCRIPTS_DIR / "check_openings.py",
                            ["--garments", garment, "--occluders", "Neck", "--strict", *extra]),
                expect_code=code, label=f"check_openings_{garment}",
            )
            assert f"RESULT check_openings {verdict}" in out, out
            assert ("OPENING rest Neck" in out) == (garment == "GapCollar"), out
        print("PASS check_openings.py (gap, closed collar, N/A)")

    print("\nALL SYNTHETIC REGRESSION TESTS PASSED!")


if __name__ == "__main__":
    main()
