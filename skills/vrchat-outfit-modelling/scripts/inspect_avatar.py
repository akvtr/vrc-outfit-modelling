"""Read-only Blender inspection for VRChat avatars, outfits, and general 3D assets. Scene is never modified.

Blender CLI:
  blender -b FILE.blend --factory-startup --disable-autoexec --python-exit-code 1 --python inspect_avatar.py -- \
      [--collection NAME] [--target PC|MOBILE] [--mode avatar|outfit|prop] [--merge-dist 1e-5] \
      [--json-out report.json] [--strict]

Blender MCP:
  Append print(report(inspect_avatar(collection=None, target="PC", mode="avatar"))) and execute.

Embedded and adapted from YabusameR/vrchat-skills (vrchat-avatar-blender-guide, MIT License).
See ../THIRD_PARTY_NOTICES.md for license details.
"""
import argparse
import os
import sys

import bmesh
import bpy
from mathutils import Vector

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import configure_utf8_stdout, find_armature, write_json  # noqa: E402
from _rig import detect_constraint_cycles  # noqa: E402

# Excellent / Good / Medium / Poor upper bounds (VRChat docs, 2026-12)
LIMITS = {
    "PC": {
        "triangles": (32000, 70000, 70000, 70000),
        "skinned": (1, 2, 8, 16),
        "bones": (75, 150, 256, 400),
        "texture_mb": (40.0, 75.0, 110.0, 150.0),
    },
    "MOBILE": {
        "triangles": (7500, 10000, 15000, 20000),
        "skinned": (1, 1, 2, 2),
        "bones": (75, 90, 150, 150),
        "texture_mb": (10.0, 18.0, 25.0, 40.0),
    },
}
RANKS = ("Excellent", "Good", "Medium", "Poor", "Very Poor")
VISEMES = ("sil", "pp", "ff", "th", "dd", "kk", "ch", "ss", "nn", "rr",
           "aa", "e", "ih", "oh", "ou")
VISEME_ALIAS = {"ee": "e", "i": "ih", "o": "oh", "u": "ou"}


def _rank(value, limits):
    return RANKS[next((i for i, m in enumerate(limits) if value <= m), 4)]


def _parts(bm):
    seen, parts = set(), []
    for first in bm.faces:
        if first.index in seen:
            continue
        seen.add(first.index)
        stack, part = [first], []
        while stack:
            face = stack.pop()
            part.append(face)
            for edge in face.edges:
                for other in edge.link_faces:
                    if other.index not in seen:
                        seen.add(other.index)
                        stack.append(other)
        parts.append(part)
    return parts


def _flipped_parts(bm):
    """Count closed shells whose signed volume is negative (completely inside-out)."""
    count = 0
    for part in _parts(bm):
        if any(not e.is_manifold for f in part for e in f.edges):
            continue
        origin = part[0].verts[0].co.copy()
        volume = 0.0
        for f in part:
            a = f.verts[0].co - origin
            for i in range(1, len(f.verts) - 1):
                b, c = f.verts[i].co - origin, f.verts[i + 1].co - origin
                volume += a.dot(b.cross(c))
        count += int(volume < 0)
    return count


def _duplicate_faces(bm):
    seen = set()
    dups = 0
    for f in bm.faces:
        key = frozenset(v.index for v in f.verts)
        if key in seen:
            dups += 1
        else:
            seen.add(key)
    return dups


def _estimate_texture_mb(img, target):
    """Approximate GPU VRAM in MB with mipmaps (x1.33): 1 B/px (BC7/ASTC 4x4) on PC/Mobile."""
    w, h = img.size[0], img.size[1]
    if w <= 0 or h <= 0:
        return 0.0
    # Compressed HQ (BC7 on PC, ASTC 4x4 on Quest) is ~1 byte/pixel; mipmaps add 1/3.
    bytes_per_px = 1.0 if target == "PC" else 1.0
    return (w * h * bytes_per_px * 1.3333) / (1024.0 * 1024.0)


def _mesh_info(obj, depsgraph, merge_dist, mode):
    me = obj.data
    info = {"name": obj.name, "slots": max(1, len(obj.material_slots)), "issues": [], "hard_issues": []}
    add = info["issues"].append
    add_hard = info["hard_issues"].append

    evaluated = obj.evaluated_get(depsgraph)
    mesh = evaluated.to_mesh()
    mesh.calc_loop_triangles()
    info["triangles"] = len(mesh.loop_triangles)
    evaluated.to_mesh_clear()

    bm = bmesh.new()
    bm.from_mesh(me)
    bm.verts.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    bm.transform(obj.matrix_world)
    if obj.matrix_world.determinant() < 0:
        add("負のスケール")
        add_hard("negative_scale")
        bmesh.ops.reverse_faces(bm, faces=bm.faces[:])
    counts = {
        "重複頂点": len(bmesh.ops.find_doubles(bm, verts=bm.verts[:], dist=merge_dist)["targetmap"]),
        "開いた辺": sum(e.is_boundary for e in bm.edges),
        "ワイヤー辺(面なし辺)": sum(len(e.link_faces) == 0 for e in bm.edges),
        "3面以上が共有する辺": sum(len(e.link_faces) > 2 for e in bm.edges),
        "非多様体頂点": sum(not v.is_manifold for v in bm.verts if v.link_faces),
        "重複面": _duplicate_faces(bm),
        "隣と向きが逆の辺": sum(len(e.link_faces) == 2 and not e.is_contiguous for e in bm.edges),
        "全体が裏返った部品": _flipped_parts(bm),
        "面積0の面": sum(f.calc_area() < 1e-10 for f in bm.faces),
        "面のない頂点": sum(not v.link_faces for v in bm.verts),
        "Nゴン(5角以上)": sum(len(f.verts) > 4 for f in bm.faces),
    }
    bm.free()
    hard_labels = {"重複頂点", "ワイヤー辺(面なし辺)", "3面以上が共有する辺", "非多様体頂点",
                   "重複面", "隣と向きが逆の辺", "全体が裏返った部品", "面のない頂点", "Nゴン(5角以上)"}
    for label, n in counts.items():
        if n:
            add(f"{label}: {n}")
            if label in hard_labels:
                add_hard(f"{label}={n}")

    if getattr(me, "has_custom_normals", False):
        add("Custom Split Normalsあり(意図通りか確認)")

    loc, rot, scale = obj.matrix_basis.decompose()
    if any(abs(s - 1) > 1e-4 for s in scale) and "負のスケール" not in info["issues"]:
        add("スケール未適用: " + ", ".join(f"{s:.3f}" for s in scale))
    if rot.angle > 1e-4 and abs(rot.angle - 6.283185) > 1e-4:
        add("回転未適用")
    if not me.uv_layers:
        add("UVなし")
        add_hard("missing_uv")
    if any(s.material is None for s in obj.material_slots) or not obj.material_slots:
        add("マテリアルのないスロット")

    arm = find_armature(obj)
    info["skinned"] = bool(arm or me.shape_keys)
    if arm:
        pv_mods = [m.name for m in obj.modifiers if m.type == "ARMATURE" and m.use_deform_preserve_volume]
        if pv_mods:
            add("ArmatureのPreserve Volume有効(UnityはLBSのため変形ズレ): " + ", ".join(pv_mods))
            add_hard("preserve_volume_enabled")
        deform = {b.name for b in arm.data.bones if b.use_deform}
        groups = {g.index for g in obj.vertex_groups if g.name in deform}
        non_deform = [g.name for g in obj.vertex_groups if g.name not in deform]
        if non_deform:
            add("非Deform頂点グループ残留: " + ", ".join(non_deform[:8]))
        none = many = unnormal = 0
        for v in me.vertices:
            weights = [g.weight for g in v.groups if g.group in groups and g.weight > 1e-4]
            none += not weights
            many += len(weights) > 4
            unnormal += bool(weights) and abs(sum(weights) - 1) > 0.01
        for label, n in (("ウェイトのない頂点", none), ("影響ボーンが5本以上の頂点", many),
                         ("ウェイト合計が1でない頂点", unnormal)):
            if n:
                add(f"{label}: {n}")
                add_hard(f"{label}={n}")
    elif mode != "prop" and not (obj.parent and obj.parent_type == "BONE"):
        add("アーマチュアにつながっていない")

    if me.shape_keys:
        keys = me.shape_keys.key_blocks
        info["shape_keys"] = [k.name for k in keys]
        still = []
        for k in keys[1:]:
            base = k.relative_key.data
            if all((p.co - base[i].co).length < 1e-6 for i, p in enumerate(k.data)):
                still.append(k.name)
        still = [n for n in still if not n.lower().endswith("sil")]
        if still:
            add("動きのないシェイプキー: " + ", ".join(still[:10]))
        mods = [m.type for m in obj.modifiers if m.type != "ARMATURE"]
        if mods:
            add("シェイプキーと未適用モディファイアが同居: " + ", ".join(mods))
            add_hard("shape_keys_with_modifiers")
    return info


def _images(objects):
    found, stack, seen = {}, [], set()
    for obj in objects:
        for slot in obj.material_slots:
            if slot.material and slot.material.node_tree:
                stack.append(slot.material.node_tree)
    while stack:
        tree = stack.pop()
        if tree.name_full in seen and tree.is_embedded_data is False:
            continue
        seen.add(tree.name_full)
        for node in tree.nodes:
            if node.type == "TEX_IMAGE" and node.image:
                found[node.image.name] = node.image
            elif node.type == "GROUP" and node.node_tree:
                stack.append(node.node_tree)
    return found.values()


def inspect_avatar(collection=None, target="PC", merge_dist=1e-5, mode="avatar"):
    target = target.upper()
    mode = mode.lower()
    if target not in LIMITS:
        raise ValueError("target は PC か MOBILE")
    if mode not in ("avatar", "outfit", "prop"):
        raise ValueError("mode は avatar / outfit / prop")
    if collection:
        if collection not in bpy.data.collections:
            raise ValueError(f"コレクションがない: {collection}")
        source = bpy.data.collections[collection].all_objects
    else:
        source = [o for o in bpy.context.view_layer.objects if o.visible_get()]
    objects = list(source)
    mesh_objects = [o for o in objects if o.type == "MESH"]
    armatures = {o for o in objects if o.type == "ARMATURE"}
    armatures |= {a for a in map(find_armature, mesh_objects) if a}
    depsgraph = bpy.context.evaluated_depsgraph_get()
    meshes = [_mesh_info(o, depsgraph, merge_dist, mode) for o in mesh_objects]
    scene_issues = []
    hard_scene_issues = []

    unit = bpy.context.scene.unit_settings
    if abs(unit.scale_length - 1) > 1e-6:
        scene_issues.append(f"Unit Scaleが1でない: {unit.scale_length}")
    if mode != "prop" and len(armatures) != 1:
        scene_issues.append(f"アーマチュアが1つでない: {len(armatures)}")
    for arm in armatures:
        _, rot, scale = arm.matrix_basis.decompose()
        if any(abs(s - 1) > 1e-4 for s in scale) or 1e-4 < rot.angle < 6.283:
            scene_issues.append(f"アーマチュアの回転・スケール未適用(書き出し時にApply確認): {arm.name}")
        if arm.data.pose_position == "REST":
            scene_issues.append(f"アーマチュアがREST固定(ポーズ検証前にPOSEへ戻す): {arm.name}")
        if arm.data.pose_position == "POSE" and any(
                max(abs(pb.matrix_basis[r][c] - (r == c)) for r in range(4) for c in range(4)) > 1e-4
                for pb in arm.pose.bones):
            scene_issues.append(f"Rest Poseに戻っていない: {arm.name}")
        cycles = detect_constraint_cycles(arm)
        if cycles:
            msg = f"ボーン/コンストレイント循環参照: {arm.name} ({len(cycles)}件, 例: {' -> '.join(cycles[0])})"
            scene_issues.append(msg)
            hard_scene_issues.append(msg)

    images = []
    est_texture_mb = 0.0
    for img in _images(mesh_objects):
        mb = _estimate_texture_mb(img, target)
        est_texture_mb += mb
        images.append(f"{img.name} {img.size[0]}x{img.size[1]} (~{mb:.1f}MB)")
        if img.source in {"FILE", "TILED"} and not img.packed_file:
            path = bpy.path.abspath(img.filepath, library=img.library)
            if img.source == "TILED":
                path = path.replace("<UDIM>", "1001")
            if not os.path.isfile(path):
                msg = f"画像のリンク切れ: {img.name}"
                scene_issues.append(msg)
                hard_scene_issues.append(msg)
    est_texture_mb = round(est_texture_mb, 2)

    missing_visemes = []
    if mode == "avatar":
        names = [k.lower() for m in meshes for k in m.get("shape_keys", [])]
        have = {n.split("v_", 1)[1] for n in names if n.startswith(("vrc.v_", "v_"))}
        have = {VISEME_ALIAS.get(n, n) for n in have}
        missing_visemes = [v for v in VISEMES if v not in have]

    corners = [o.matrix_world @ Vector(c) for o in mesh_objects for c in o.bound_box if o.data.vertices]
    height = max(c.z for c in corners) - min(c.z for c in corners) if corners else 0.0
    totals = {
        "triangles": sum(m["triangles"] for m in meshes),
        "skinned": sum(m["skinned"] for m in meshes),
        "bones": sum(len(a.data.bones) for a in armatures),
        "texture_mb": est_texture_mb,
    }
    ranks = {k: _rank(v, LIMITS[target][k]) for k, v in totals.items()}
    return {
        "target": target,
        "mode": mode,
        "height": height,
        "totals": totals,
        "ranks": ranks,
        "static": sum(not m["skinned"] for m in meshes),
        "slots": sum(m["slots"] for m in meshes),
        "meshes": meshes,
        "images": images,
        "missing_visemes": missing_visemes,
        "scene_issues": scene_issues,
        "hard_issues": hard_scene_issues + [f"{m['name']}:{i}" for m in meshes for i in m["hard_issues"]],
    }


def report(r):
    label = {"triangles": "三角面", "skinned": "Skinned Mesh", "bones": "ボーン", "texture_mb": "推定テクスチャVRAM(MB)"}
    out = [f"== アバター検査 ({r['target']} / mode={r['mode']}) ==", f"高さ: {r['height']:.3f} m"]
    for k, v in r["totals"].items():
        val = f"{v:.1f}" if k == "texture_mb" else f"{v:,}"
        out.append(f"{label[k]}: {val} → {r['ranks'][k]}")
    out.append(f"通常のMesh: {r['static']} / マテリアルスロット: {r['slots']}")
    out.append("画像: " + (", ".join(r["images"]) or "なし"))
    if r["mode"] == "avatar":
        missing = r["missing_visemes"]
        out.append("リップシンク: " + ("15種あり" if not missing else "不足 " + ", ".join(missing)))
    out.append("-- 要確認 (シーン) --")
    out += [f"- {i}" for i in r["scene_issues"]] or ["- なし"]
    out.append("-- 要確認 (メッシュ別) --")
    for m in sorted(r["meshes"], key=lambda m: -m["triangles"]):
        out.append(f"- {m['name']}: {m['triangles']:,}面 / " + ("; ".join(m["issues"]) or "問題なし"))
    out.append("※VRAMはBC7/ASTC圧縮＋ミップマップの概算。最終ランクとPhysBoneはUnityのSDKで確認する。")
    return "\n".join(out)


def _run_cli():
    configure_utf8_stdout()
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    parser = argparse.ArgumentParser(description="Inspect a VRChat avatar, outfit, or 3D asset in Blender (read-only).")
    parser.add_argument("--collection", default=None, help="Collection name to inspect (default: visible objects)")
    parser.add_argument("--target", type=str.upper, default="PC", choices=["PC", "MOBILE"],
                        help="Performance rank target: PC or MOBILE (default: PC)")
    parser.add_argument("--mode", type=str.lower, default="avatar", choices=["avatar", "outfit", "prop"],
                        help="Inspection scope: avatar (full), outfit (skip visemes), prop (static OK)")
    parser.add_argument("--merge-dist", type=float, default=1e-5,
                        help="Vertex distance threshold for duplicate check in metres (default: 1e-5)")
    parser.add_argument("--json-out", help="Optional path to save structured JSON report")
    parser.add_argument("--strict", action="store_true", help="Exit with code 2 if hard issues are found")
    args = parser.parse_args(argv)
    result = inspect_avatar(collection=args.collection, target=args.target, merge_dist=args.merge_dist, mode=args.mode)
    print(report(result))
    if args.json_out:
        write_json(args.json_out, result)
    if args.strict and result["hard_issues"]:
        sys.exit(2)


if __name__ == "__main__" and os.path.basename(globals().get("__file__", "")) == "inspect_avatar.py":
    _run_cli()
