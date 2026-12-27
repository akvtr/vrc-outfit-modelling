"""Bind garment part(s) to the avatar: copy weights and body-shape Shape Keys using physical-distance smoothing.

Single garment:
  blender -b details.blend --factory-startup --disable-autoexec --python-exit-code 1 --python skin_garment.py -- \
      --body Body_base --garment Shirt --keys Breasts_big,Waist_slim --out skinned.blend \
      [--prefix Shirt_] [--exclude-bones Hair_,Skirt_] [--weight-radius-mm 14] [--key-radius-mm 35] \
      [--preserve-bones Swing_,Ribbon_] [--clean-non-deform] [--check-symmetry]

Multi-part layered outfit (inner to outer):
  blender -b details.blend --factory-startup --disable-autoexec --python-exit-code 1 --python skin_garment.py -- \
      --body Body_base --garments Costume_Top,Costume_Jacket --layer-chain \
      --keys Breasts_big,Waist_slim --prefixes Top_,Jacket_ --breast-dampen 1.0,0.25 \
      --exclude-bones Hair_,Skirt_ --out skinned.blend

Run at Rest Pose with all body Shape Keys at 0 and all non-Armature modifiers already applied.
Reports deform-only influence counts, unnormalized vertices, remaining non-deform vertex groups
(such as Cloth Pin groups), and warns if --breast-dampen < 1.0 matches zero bones.
"""
import argparse
import os
import sys

import bpy
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree
from mathutils.interpolate import poly_3d_calc

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import configure_utf8_stdout, ensure_object_mode, find_armature, parse_list_arg  # noqa: E402

MAX_INFLUENCES = 4
MIN_WEIGHT = 0.01
KEY_CLEARANCE_RATIO = 0.7
MIN_CLEARANCE = 0.002
CONTACT_RANGE = 0.05
INNER_WEIGHT_RANGE = 0.03
PUSH_STEPS = 12
EDGE_FLOOR_M = 0.003
MAX_DIFFUSION_SUBSTEPS = 250
DEFAULT_BREAST_PREFIXES = "Breast_,Bust_,Mune_,Oppai_,Chest_L,Chest_R,J_Sec_L_Bust,J_Sec_R_Bust"


def adjacency(data):
    links = [[] for _ in data.vertices]
    for edge in data.edges:
        a, b = edge.vertices
        links[a].append(b)
        links[b].append(a)
    return links


def diffuse_hops(values, links, steps):
    for _ in range(steps):
        average = np.array([values[near].mean(axis=0) if near else values[i] for i, near in enumerate(links)])
        values = (values + average) / 2
    return values


def diffuse_physical(values, points, edges, radius_mm):
    if radius_mm <= 0 or len(edges) == 0:
        return values
    radius_m = radius_mm / 1000.0
    u, v = edges[:, 0], edges[:, 1]
    lengths = np.maximum(np.linalg.norm(points[v] - points[u], axis=1), EDGE_FLOOR_M)
    cond = 1.0 / lengths
    mass = np.zeros(len(points), dtype=np.float64)
    total_cond = np.zeros(len(points), dtype=np.float64)
    np.add.at(mass, u, lengths)
    np.add.at(mass, v, lengths)
    np.add.at(total_cond, u, cond)
    np.add.at(total_cond, v, cond)
    safe_mass = np.where(mass > 0, mass, 1.0)
    rates = 2.0 * total_cond / safe_mass
    max_rate = float(rates.max())
    if max_rate <= 0:
        return values
    target_time = 0.5 * radius_m * radius_m
    dt_safe = 0.4 / max_rate
    steps = min(MAX_DIFFUSION_SUBSTEPS, max(1, int(np.ceil(target_time / dt_safe))))
    dt = min(dt_safe, target_time / steps)
    factor = (2.0 * dt / safe_mass)[:, None]
    out = values.astype(np.float64, copy=True)
    for _ in range(steps):
        flux = (out[v] - out[u]) * cond[:, None]
        accum = np.zeros_like(out)
        np.add.at(accum, u, flux)
        np.add.at(accum, v, -flux)
        out += accum * factor
    return out


def smooth_field(values, points, edges, links, radius_mm, legacy_steps):
    if legacy_steps is not None:
        return diffuse_hops(values, links, legacy_steps)
    return diffuse_physical(values, points, edges, radius_mm)


def build_surface(points, polygons):
    return BVHTree.FromPolygons([Vector(p) for p in points], polygons)


def sample_surface(tree, points, polygons, garment_points):
    samples = []
    for point in garment_points:
        location, _, index, dist = tree.find_nearest(Vector(point))
        corners = polygons[index]
        samples.append((corners, poly_3d_calc([Vector(points[c]) for c in corners], location), dist))
    return samples


def signed_distance(tree, point):
    location, normal, _, _ = tree.find_nearest(Vector(point))
    offset = Vector(point) - location
    return offset.dot(normal), normal, offset.length


def reserved_weights(garment, armature, prefixes):
    if not prefixes:
        n = len(garment.data.vertices)
        return set(), np.ones(n), np.full(n, MAX_INFLUENCES)
    kept = {g.index: g.name for g in garment.vertex_groups if g.name.startswith(prefixes)}
    for prefix in prefixes:
        if not any(name.startswith(prefix) for name in kept.values()):
            raise ValueError(f"No garment group matches --preserve-bones prefix {prefix!r} on {garment.name}")
    for name in kept.values():
        bone = armature.data.bones.get(name)
        if not bone or not bone.use_deform:
            raise ValueError(f"Preserved group {name!r} has no deform bone on {armature.name}")

    remaining = np.ones(len(garment.data.vertices))
    slots = np.full(len(remaining), MAX_INFLUENCES)
    for vertex in garment.data.vertices:
        i = vertex.index
        for group in vertex.groups:
            if group.group in kept and group.weight > 0:
                remaining[i] -= group.weight
                slots[i] -= 1
        if abs(remaining[i]) < 1e-6:
            remaining[i] = 0
        if remaining[i] < 0 or slots[i] < 0 or (slots[i] == 0 and remaining[i] > 0):
            raise ValueError(f"Invalid preserved weights at vertex {i} on {garment.name}: "
                             f"sum {1 - remaining[i]}, influences {MAX_INFLUENCES - slots[i]}")
    return set(kept.values()), remaining, slots


def read_weight_matrix(obj, names):
    column = {obj.vertex_groups[name].index: i for i, name in enumerate(names) if name in obj.vertex_groups}
    matrix = np.zeros((len(obj.data.vertices), len(names)))
    for vertex in obj.data.vertices:
        for group in vertex.groups:
            if group.group in column:
                matrix[vertex.index, column[group.group]] = group.weight
    return matrix


def apply_breast_dampen(weights, names, armature, prefixes, factor, garment_name):
    if factor >= 1.0 or not prefixes:
        return weights
    col_by_name = {n: i for i, n in enumerate(names)}
    out = weights.copy()
    matched = []
    for i, name in enumerate(names):
        if not name.startswith(prefixes):
            continue
        bone = armature.data.bones.get(name)
        target_col = None
        while bone and bone.parent:
            bone = bone.parent
            if not bone.name.startswith(prefixes) and bone.name in col_by_name:
                target_col = col_by_name[bone.name]
                break
        if target_col is None:
            continue
        matched.append(name)
        moved = out[:, i] * (1.0 - factor)
        out[:, i] *= factor
        out[:, target_col] += moved
    if not matched:
        print(f"WARNING --breast-dampen={factor} on {garment_name} matched 0 bones "
              f"(checked prefixes {prefixes}); pass --breast-prefixes for this avatar's bone names")
    else:
        print(f"BREAST_DAMPEN {garment_name} factor={factor} bones={matched}")
    return out


def copy_weights(body, garment, rest, edges, links, samples, inner_layers, excluded, preserved,
                 radius_mm, legacy_steps, follow_inner, breast_dampen, breast_prefixes, clean_non_deform):
    armature = find_armature(body)
    deform = {b.name for b in armature.data.bones if b.use_deform}
    kept, remaining, slots = reserved_weights(garment, armature, preserved)
    names = [g.name for g in body.vertex_groups
             if g.name in deform and g.name not in kept and not g.name.startswith(excluded)]
    source = read_weight_matrix(body, names)
    weights = np.array([np.average(source[list(c)], axis=0, weights=f) for c, f, _ in samples])

    if inner_layers and follow_inner > 0:
        inner_points, inner_polys, inner_weights = [], [], []
        offset = 0
        for inner in inner_layers:
            pts = mesh_world_points(inner)
            polys = [tuple(vi + offset for vi in p.vertices) for p in inner.data.polygons]
            inner_points.append(pts)
            inner_polys.extend(polys)
            inner_weights.append(read_weight_matrix(inner, names))
            offset += len(pts)
        all_inner_pts = np.vstack(inner_points)
        all_inner_w = np.vstack(inner_weights)
        inner_tree = build_surface(all_inner_pts, inner_polys)
        for idx, pt in enumerate(rest):
            loc, _, poly_i, dist = inner_tree.find_nearest(Vector(pt))
            if dist < INNER_WEIGHT_RANGE:
                corners = inner_polys[poly_i]
                factors = poly_3d_calc([Vector(all_inner_pts[c]) for c in corners], loc)
                iw = np.average(all_inner_w[list(corners)], axis=0, weights=factors)
                if iw.sum() > 0.5:
                    t = follow_inner * (1.0 - dist / INNER_WEIGHT_RANGE)
                    weights[idx] = (1.0 - t) * weights[idx] + t * iw

    weights = apply_breast_dampen(weights, names, armature, breast_prefixes, breast_dampen, garment.name)
    weights = smooth_field(weights, rest, edges, links, radius_mm, legacy_steps)
    order = np.argsort(weights, axis=1)[:, ::-1]
    np.put_along_axis(weights, order[:, MAX_INFLUENCES:], 0, axis=1)
    for rank in range(min(MAX_INFLUENCES, len(names))):
        full = slots <= rank
        weights[full, order[full, rank]] = 0
    weights[weights < MIN_WEIGHT] = 0
    total = weights.sum(axis=1)
    missing = (total == 0) & (remaining > 0)
    if missing.any():
        raise RuntimeError(f"{int(missing.sum())} vertices on {garment.name} found no body weights")
    weights *= (remaining / np.where(total > 0, total, 1))[:, None]

    for group in reversed(list(garment.vertex_groups)):
        if group.name in kept:
            continue
        if clean_non_deform or group.name in deform:
            garment.vertex_groups.remove(group)
    if kept:
        print("PRESERVED", garment.name, "groups", sorted(kept), "vertices", int((slots < MAX_INFLUENCES).sum()))
    for i, name in enumerate(names):
        used = np.nonzero(weights[:, i])[0]
        if len(used):
            group = garment.vertex_groups.new(name=name)
            for index in used:
                group.add([int(index)], float(weights[index, i]), "REPLACE")
    return armature


def find_matching_key(obj, base_key_name):
    if not obj.data.shape_keys:
        return None
    blocks = obj.data.shape_keys.key_blocks
    if base_key_name in blocks:
        return blocks[base_key_name]
    for kb in blocks[1:]:
        if kb.name.endswith("_" + base_key_name) or kb.name.endswith(base_key_name):
            return kb
    return None


def mesh_world_points(obj, key_block=None):
    mat = np.array(obj.matrix_world)
    if key_block is not None:
        raw = np.array([p.co for p in key_block.data])
    elif obj.data.shape_keys:
        raw = np.array([p.co for p in obj.data.shape_keys.key_blocks[0].data])
    else:
        raw = np.array([v.co for v in obj.data.vertices])
    return raw @ mat[:3, :3].T + mat[:3, 3]


def combined_surface(body_pts, body_polys, inner_layers, key_name=None):
    all_pts = [body_pts]
    all_polys = list(body_polys)
    offset = len(body_pts)
    for inner in inner_layers:
        kb = find_matching_key(inner, key_name) if key_name else None
        pts = mesh_world_points(inner, kb)
        all_pts.append(pts)
        all_polys.extend([tuple(vi + offset for vi in p.vertices) for p in inner.data.polygons])
        offset += len(pts)
    return build_surface(np.vstack(all_pts), all_polys)


def key_offsets(rest, morphed_body, body_points, body_polys, inner_layers, key_name,
                samples, edges, links, rest_distance, radius_mm, legacy_steps, max_clearance_m):
    moved = morphed_body - body_points
    delta = np.array([np.average(moved[list(c)], axis=0, weights=f) for c, f, _ in samples])
    delta = smooth_field(delta, rest, edges, links, radius_mm, legacy_steps)
    tree = combined_surface(morphed_body, body_polys, inner_layers, key_name=key_name)
    wanted = np.maximum(np.minimum(rest_distance * KEY_CLEARANCE_RATIO, max_clearance_m), MIN_CLEARANCE)
    for step in range(PUSH_STEPS):
        push = np.zeros_like(delta)
        for index, point in enumerate(rest + delta):
            distance, normal, length = signed_distance(tree, point)
            if length < CONTACT_RANGE and distance < wanted[index]:
                push[index] = np.array(normal) * (wanted[index] - distance)
        if not push.any():
            break
        delta = delta + push
        if step < PUSH_STEPS - 3:
            delta = smooth_field(delta, rest, edges, links, radius_mm * 0.2, 1 if legacy_steps is not None else None)
    return delta


def check_unapplied_modifiers(garment, ignore):
    if ignore:
        return
    extra = [f"{m.name} ({m.type})" for m in garment.modifiers if m.type != "ARMATURE"]
    if extra:
        raise RuntimeError(
            f"{garment.name} has unapplied non-Armature modifiers {extra}; apply them before Stage 5 "
            f"(or pass --ignore-modifiers)")


def expand_per_part(raw, count, default, parser, flag_name):
    if not raw:
        return [default] * count
    items = [v.strip() for v in raw.split(",")]
    if len(items) == 1 and count > 1:
        return items * count
    if len(items) != count:
        parser.error(f"{flag_name} count ({len(items)}) must match garment count ({count})")
    return items


def main():
    configure_utf8_stdout()
    ensure_object_mode()
    parser = argparse.ArgumentParser()
    parser.add_argument("--body", required=True)
    parser.add_argument("--garment", help="Single garment object (alias for --garments)")
    parser.add_argument("--garments", help="Comma-separated garment objects, ordered inner to outer")
    parser.add_argument("--keys", default="")
    parser.add_argument("--prefix", default="")
    parser.add_argument("--prefixes", default="", help="Comma-separated per-garment Shape Key prefixes")
    parser.add_argument("--exclude-bones", default="")
    parser.add_argument("--preserve-bones")
    parser.add_argument("--weight-radius-mm", type=float, default=14.0)
    parser.add_argument("--key-radius-mm", type=float, default=35.0)
    parser.add_argument("--weight-steps", type=int, default=None)
    parser.add_argument("--key-steps", type=int, default=None)
    parser.add_argument("--inner-garments", default="")
    parser.add_argument("--layer-chain", action="store_true")
    parser.add_argument("--follow-inner-weights", type=float, default=0.65)
    parser.add_argument("--breast-dampen", default="1.0")
    parser.add_argument("--breast-prefixes", default=DEFAULT_BREAST_PREFIXES)
    parser.add_argument("--max-clearance-mm", type=float, default=6.0)
    parser.add_argument("--clean-non-deform", action="store_true",
                        help="Remove non-deform vertex groups (such as Cloth Pin groups) during skinning")
    parser.add_argument("--check-symmetry", action="store_true",
                        help="Run L/R weight mirror symmetry & opposite-side bleed diagnostics after transfer")
    parser.add_argument("--ignore-modifiers", action="store_true")
    parser.add_argument("--out", required=True)
    options = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])

    garment_names = parse_list_arg(options.garments or options.garment)
    if not garment_names:
        parser.error("provide --garments or --garment")
    prefixes = expand_per_part(options.prefixes, len(garment_names), options.prefix, parser, "--prefixes")
    dampens = [float(v) for v in expand_per_part(options.breast_dampen, len(garment_names), "1.0", parser, "--breast-dampen")]
    breast_prefixes = tuple(parse_list_arg(options.breast_prefixes))

    preserved = ()
    if options.preserve_bones is not None:
        preserved = tuple(p.strip() for p in options.preserve_bones.split(","))
        if not all(preserved):
            parser.error("--preserve-bones needs non-empty prefixes")

    body = bpy.data.objects[options.body]
    armature = find_armature(body)
    if armature is None:
        parser.error(f"Body {body.name} has no Armature")
    deform_bones = {b.name for b in armature.data.bones if b.use_deform}
    to_world = np.array(body.matrix_world)
    inverse = np.linalg.inv(to_world)
    body_polys = [tuple(p.vertices) for p in body.data.polygons]

    def key_points(name):
        return mesh_world_points(body, body.data.shape_keys.key_blocks[name])

    body_points = mesh_world_points(body)
    body_tree = build_surface(body_points, body_polys)
    excluded = tuple(parse_list_arg(options.exclude_bones)) or ("\0",)
    inner_layers = [bpy.data.objects[n] for n in parse_list_arg(options.inner_garments)]
    key_names = parse_list_arg(options.keys)
    max_clearance_m = options.max_clearance_mm / 1000.0

    def local(points):
        return points @ inverse[:3, :3].T + inverse[:3, 3]

    analyze_weights = None
    if options.check_symmetry:
        from check_mesh import analyze_weights  # noqa: E402

    for garment_name, key_prefix, dampen in zip(garment_names, prefixes, dampens):
        garment = bpy.data.objects[garment_name]
        check_unapplied_modifiers(garment, options.ignore_modifiers)
        bindings = [mod for mod in garment.modifiers if mod.type == "ARMATURE"]
        if len(bindings) > 1 or (bindings and bindings[0].object != armature):
            parser.error(f"{garment.name} must use one modifier targeting the body armature")
        if preserved and find_armature(garment) not in (None, armature):
            parser.error(f"Painted garment {garment.name} and body must use the same working armature")
        if garment.data.shape_keys:
            if key_names:
                parser.error(f"{garment.name} already has Shape Keys; omit --keys for weight transfer only")
            if find_armature(garment) != armature or garment.matrix_world != body.matrix_world:
                parser.error("Weight-only transfer with Shape Keys requires the body's binding and mesh space")

        # Read Basis coordinates when Shape Keys already exist so world positions stay consistent.
        rest = mesh_world_points(garment)
        edges = np.array([[e.vertices[0], e.vertices[1]] for e in garment.data.edges], dtype=np.int32)
        links = adjacency(garment.data)
        samples = sample_surface(body_tree, body_points, body_polys, rest)
        rest_tree = combined_surface(body_points, body_polys, inner_layers, key_name=None)
        rest_distance = np.array([max(signed_distance(rest_tree, p)[0], 0.0) for p in rest])

        part_preserved = tuple(p for p in preserved if any(g.name.startswith(p) for g in garment.vertex_groups))
        if preserved and len(garment_names) == 1:
            part_preserved = preserved

        copy_weights(body, garment, rest, edges, links, samples, inner_layers, excluded, part_preserved,
                     options.weight_radius_mm, options.weight_steps, options.follow_inner_weights,
                     dampen, breast_prefixes, options.clean_non_deform)

        if not garment.data.shape_keys:
            garment.data.vertices.foreach_set("co", local(rest).ravel())
            garment.parent = armature
            garment.matrix_parent_inverse = body.matrix_parent_inverse
            garment.matrix_basis = body.matrix_basis
            if not bindings:
                garment.modifiers.new("Armature", "ARMATURE").object = armature

        if key_names:
            garment.shape_key_add(name="Basis", from_mix=False)
        for name in key_names:
            delta = key_offsets(rest, key_points(name), body_points, body_polys, inner_layers, name,
                                samples, edges, links, rest_distance, options.key_radius_mm,
                                options.key_steps, max_clearance_m)
            key = garment.shape_key_add(name=key_prefix + name, from_mix=False)
            key.value = 0
            key.data.foreach_set("co", local(rest + delta).ravel())
            length = np.linalg.norm(delta, axis=1) * 1000
            print("KEY", garment.name, key.name, "moved", int((length > 0.01).sum()),
                  "max mm", round(float(length.max()), 1))

        garment.data.update()
        deform_indices = {g.index for g in garment.vertex_groups if g.name in deform_bones}
        non_deform = [g.name for g in garment.vertex_groups if g.name not in deform_bones]
        counts, unnorm = [], 0
        for v in garment.data.vertices:
            ws = [g.weight for g in v.groups if g.group in deform_indices and g.weight > 0]
            counts.append(len(ws))
            if ws and abs(sum(ws) - 1.0) > 0.01:
                unnorm += 1
        print("WEIGHTS", garment.name, "groups", [g.name for g in garment.vertex_groups if g.name in deform_bones],
              "unassigned", counts.count(0), "max influences", max(counts) if counts else 0,
              "unnormalized", unnorm)
        if non_deform:
            print(f"NOTE {garment.name} still carries non-deform vertex groups {non_deform} "
                  "(pass --clean-non-deform or remove before export)")
        if analyze_weights is not None:
            w_diag = analyze_weights(garment)
            print("SYMMETRY", garment.name, "bleed", w_diag["opposite_side_bleed"],
                  "asymmetric_pairs", w_diag["weight_asymmetric_pairs"],
                  "max_asymmetry", w_diag["weight_max_asymmetry"])

        if options.layer_chain:
            inner_layers.append(garment)

    bpy.ops.wm.save_as_mainfile(filepath=os.path.abspath(options.out))


if __name__ == "__main__":
    main()
