"""Bind a garment to the avatar: copy weights and body-shape Shape Keys from the body.

blender -b details.blend --factory-startup --python-exit-code 1 --python skin_garment.py -- \
    --body Body_base --garment Shirt --keys Breasts_big,Waist_slim --out skinned.blend \
    [--prefix Shirt_] [--exclude-bones Hair_,Skirt_] [--weight-steps 3] [--key-steps 12] \
    [--preserve-bones Swing_,Ribbon_]

Run at Rest Pose with all body Shape Keys at 0.
Apply non-Armature modifiers on a working copy first. A single existing
Armature modifier targeting the body's rig is reused without resetting it.
--preserve-bones: comma-separated prefixes of hand-painted garment groups on
the body's working armature. Keep their exact weights, filling the remaining
weight and influence slots from the body. Other groups are replaced.
For an already bound garment with Shape Keys, omit --keys to keep those keys.
"""
import argparse
import sys

import bpy
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree
from mathutils.interpolate import poly_3d_calc

MAX_INFLUENCES = 4
MIN_WEIGHT = 0.01
KEY_CLEARANCE_RATIO = 0.7
MIN_CLEARANCE = 0.002
CONTACT_RANGE = 0.05
PUSH_STEPS = 12


def adjacency(data):
    links = [[] for _ in data.vertices]
    for edge in data.edges:
        a, b = edge.vertices
        links[a].append(b)
        links[b].append(a)
    return links


def diffuse(values, links, steps):
    for _ in range(steps):
        average = np.array([values[near].mean(axis=0) if near else values[i] for i, near in enumerate(links)])
        values = (values + average) / 2
    return values


def body_surface(points, polygons):
    return BVHTree.FromPolygons([Vector(p) for p in points], polygons)


def sample_body(tree, points, polygons, garment_points):
    """For each garment vertex: body polygon vertices and their interpolation factors."""
    samples = []
    for point in garment_points:
        location, _, index, _ = tree.find_nearest(Vector(point))
        corners = polygons[index]
        samples.append((corners, poly_3d_calc([Vector(points[c]) for c in corners], location)))
    return samples


def signed_distance(tree, point):
    location, normal, _, _ = tree.find_nearest(Vector(point))
    offset = Vector(point) - location
    return offset.dot(normal), normal, offset.length


def reserved_weights(garment, armature, prefixes):
    """Reserve both weight and slots so even small painted influences survive pruning."""
    kept = {g.index: g.name for g in garment.vertex_groups if g.name.startswith(prefixes)}
    for prefix in prefixes:
        if not any(name.startswith(prefix) for name in kept.values()):
            raise ValueError(f"No garment group matches --preserve-bones prefix {prefix!r}")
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
        # Float32 sums near one must not generate an extra tiny bone.
        if abs(remaining[i]) < 1e-6:
            remaining[i] = 0
        if remaining[i] < 0 or slots[i] < 0 or (slots[i] == 0 and remaining[i] > 0):
            raise ValueError(f"Invalid preserved weights at vertex {i}: "
                             f"sum {1 - remaining[i]}, influences {MAX_INFLUENCES - slots[i]}")
    return set(kept.values()), remaining, slots


def copy_weights(body, garment, samples, links, excluded, steps, preserved):
    armature = body.find_armature()
    kept, remaining, slots = reserved_weights(garment, armature, preserved)
    names = [g.name for g in body.vertex_groups
             if g.name in armature.data.bones and armature.data.bones[g.name].use_deform
             and g.name not in kept and not g.name.startswith(excluded)]
    column = {body.vertex_groups[name].index: i for i, name in enumerate(names)}
    source = np.zeros((len(body.data.vertices), len(names)))
    for vertex in body.data.vertices:
        for group in vertex.groups:
            if group.group in column:
                source[vertex.index, column[group.group]] = group.weight
    weights = np.array([np.average(source[list(c)], axis=0, weights=f) for c, f in samples])
    weights = diffuse(weights, links, steps)
    order = np.argsort(weights, axis=1)[:, ::-1]
    np.put_along_axis(weights, order[:, MAX_INFLUENCES:], 0, axis=1)
    for rank in range(min(MAX_INFLUENCES, len(names))):
        full = slots <= rank
        weights[full, order[full, rank]] = 0
    weights[weights < MIN_WEIGHT] = 0
    total = weights.sum(axis=1)
    missing = (total == 0) & (remaining > 0)
    if missing.any():
        raise RuntimeError(f"{int(missing.sum())} vertices found no body weights")
    weights *= (remaining / np.where(total > 0, total, 1))[:, None]
    for group in reversed(list(garment.vertex_groups)):
        if group.name not in kept:
            garment.vertex_groups.remove(group)
    if kept:
        print("PRESERVED groups", sorted(kept), "vertices", int((slots < MAX_INFLUENCES).sum()))
    for i, name in enumerate(names):
        used = np.nonzero(weights[:, i])[0]
        if len(used):
            group = garment.vertex_groups.new(name=name)
            for index in used:
                group.add([int(index)], float(weights[index, i]), "REPLACE")
    return armature


def key_offsets(rest, morphed_body, body_points, polygons, samples, links, rest_distance, steps):
    """Follow the body, spread the movement like cloth, then keep clear of the new shape."""
    moved = morphed_body - body_points
    delta = np.array([np.average(moved[list(c)], axis=0, weights=f) for c, f in samples])
    delta = diffuse(delta, links, steps)
    tree = body_surface(morphed_body, polygons)
    wanted = np.maximum(np.minimum(rest_distance * KEY_CLEARANCE_RATIO, 0.006), MIN_CLEARANCE)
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
            delta = diffuse(delta, links, 1)
    return delta


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--body", required=True)
    parser.add_argument("--garment", required=True)
    parser.add_argument("--keys", default="")
    parser.add_argument("--prefix", default="")
    parser.add_argument("--exclude-bones", default="")
    parser.add_argument("--preserve-bones")
    parser.add_argument("--weight-steps", type=int, default=3)
    parser.add_argument("--key-steps", type=int, default=12)
    parser.add_argument("--out", required=True)
    options = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
    body, garment = bpy.data.objects[options.body], bpy.data.objects[options.garment]
    # Samples use the base mesh. Evaluated geometry may have different vertices.
    modifiers = [m.name for m in garment.modifiers if m.type != "ARMATURE"]
    if modifiers:
        parser.error(f"Apply non-Armature modifiers on a working copy first: {modifiers}")
    if len(garment.modifiers) > 1:
        parser.error("Use a single Armature modifier on the garment")
    binding = garment.modifiers[0] if garment.modifiers else None
    if not body.find_armature() or (binding and binding.object != body.find_armature()):
        parser.error("The garment must bind to the body's working armature")
    preserved = ()
    if options.preserve_bones is not None:
        preserved = tuple(p.strip() for p in options.preserve_bones.split(","))
        if not all(preserved):
            parser.error("--preserve-bones needs non-empty prefixes")
        if garment.find_armature() not in (None, body.find_armature()):
            parser.error("Painted garment and body must use the same working armature")
    if garment.data.shape_keys:
        if options.keys:
            parser.error("Garment already has Shape Keys; omit --keys for weight transfer only")
        if garment.find_armature() != body.find_armature() or garment.matrix_world != body.matrix_world:
            parser.error("Weight-only transfer with Shape Keys requires the body's binding and mesh space")
    to_world = np.array(body.matrix_world)
    polygons = [tuple(p.vertices) for p in body.data.polygons]

    def world(points):
        return points @ to_world[:3, :3].T + to_world[:3, 3]

    def key_points(name):
        data = body.data.shape_keys.key_blocks[name].data
        return world(np.array([p.co for p in data]))

    body_points = key_points(body.data.shape_keys.key_blocks[0].name) if body.data.shape_keys else world(
        np.array([v.co for v in body.data.vertices]))
    rest = np.array([garment.matrix_world @ v.co for v in garment.data.vertices])
    links = adjacency(garment.data)
    tree = body_surface(body_points, polygons)
    samples = sample_body(tree, body_points, polygons, rest)
    rest_distance = np.array([max(signed_distance(tree, p)[0], 0) for p in rest])
    excluded = tuple(p for p in options.exclude_bones.split(",") if p) or ("\0",)
    armature = copy_weights(body, garment, samples, links, excluded, options.weight_steps, preserved)

    # Store the garment in the same space as the avatar's own meshes.
    inverse = np.linalg.inv(to_world)

    def local(points):
        return points @ inverse[:3, :3].T + inverse[:3, 3]

    if not garment.data.shape_keys:
        garment.data.vertices.foreach_set("co", local(rest).ravel())
        garment.parent = armature
        garment.matrix_parent_inverse = body.matrix_parent_inverse
        garment.matrix_basis = body.matrix_basis
    if not binding:
        garment.modifiers.new("Armature", "ARMATURE").object = armature
    names = [n for n in options.keys.split(",") if n]
    if names:
        garment.shape_key_add(name="Basis", from_mix=False)
    for name in names:
        delta = key_offsets(rest, key_points(name), body_points, polygons, samples, links, rest_distance, options.key_steps)
        key = garment.shape_key_add(name=options.prefix + name, from_mix=False)
        # Blender may create keys already switched on, which would hide errors in every later check.
        key.value = 0
        key.data.foreach_set("co", local(rest + delta).ravel())
        length = np.linalg.norm(delta, axis=1) * 1000
        print("KEY", key.name, "moved", int((length > 0.01).sum()), "max mm", round(float(length.max()), 1))
    garment.data.update()
    counts = [sum(g.weight > 0 for g in v.groups) for v in garment.data.vertices]
    print("WEIGHTS groups", [g.name for g in garment.vertex_groups], "unassigned", counts.count(0), "max influences", max(counts))
    bpy.ops.wm.save_as_mainfile(filepath=options.out)


if __name__ == "__main__":
    main()
