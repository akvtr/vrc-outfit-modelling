"""Shared Blender/Python utilities for the vrc-outfit-modelling script suite.

Not intended to be executed directly. Centralizes mode guards, armature lookup,
world-space mesh evaluation, non-uniform scale handling, connected-component
labeling, stretched-face detection, and JSON output so all scripts share one
consistent implementation.
"""
import json
import math
import sys
from pathlib import Path

import bpy
import numpy as np
from mathutils import Vector

sys.dont_write_bytecode = True

STRETCHED_RATIO = 4.0
BAND_TAPER = 1.6

# Shared verdicts. UNMEASURED means a required check could not run, so it must never read as a pass.
PASS, WARN, NOT_APPLICABLE, UNMEASURED, FAIL = "PASS", "WARN", "N/A", "UNMEASURED", "FAIL"
BLOCKING_STATUSES = (FAIL, UNMEASURED)


def overall_status(statuses):
    """Worst status wins; N/A never hides or creates a problem."""
    return next((s for s in (FAIL, UNMEASURED, WARN) if s in statuses), PASS)


def ensure_object_mode():
    """Return Blender to OBJECT mode before running selection/bake/export ops."""
    if bpy.context.mode != "OBJECT":
        try:
            bpy.ops.object.mode_set(mode="OBJECT")
        except RuntimeError:
            # No active object in the scene; ensure at least view layer is clean.
            pass


def find_armature(obj):
    """Find the driving Armature via Armature modifier or direct Armature parent."""
    if obj is None:
        return None
    for mod in obj.modifiers:
        if mod.type == "ARMATURE" and mod.object:
            return mod.object
    parent = obj.parent
    if parent and parent.type == "ARMATURE":
        return parent
    return None


def ensure_pose_mode_eval(armature):
    """Force POSE evaluation so saved REST-position armatures never cause silent false negatives."""
    if armature is None or armature.type != "ARMATURE":
        return
    if armature.data.pose_position != "POSE":
        armature.data.pose_position = "POSE"
        bpy.context.view_layer.update()


def world_scale_magnitude(obj):
    """Positive geometric-mean scale across all three axes (safe under non-uniform or negative scale)."""
    sx, sy, sz = (abs(v) for v in obj.matrix_world.to_scale())
    product = sx * sy * sz
    return max(product ** (1.0 / 3.0), 1e-6)


def parse_list_arg(values):
    """Accept either comma-separated strings or repeated CLI arguments and return a clean list."""
    if not values:
        return []
    if isinstance(values, str):
        values = [values]
    out = []
    for entry in values:
        if not entry:
            continue
        for token in str(entry).split(","):
            token = token.strip()
            if token:
                out.append(token)
    return out


def evaluated_mesh_world(item):
    """Return (points[N,3], vertex_normals[N,3], polygons[list[tuple]]) in world space."""
    graph = bpy.context.evaluated_depsgraph_get()
    evaluated = item.evaluated_get(graph)
    data = evaluated.to_mesh()
    try:
        mat = np.array(item.matrix_world, dtype=np.float64)
        rot = item.matrix_world.to_3x3()
        raw = np.empty((len(data.vertices), 3), dtype=np.float64)
        data.vertices.foreach_get("co", raw.ravel())
        points = raw @ mat[:3, :3].T + mat[:3, 3]
        # Normal matrix handles non-uniform and negative scales accurately.
        try:
            normal_mat = rot.inverted().transposed()
        except ValueError:
            normal_mat = rot
        normals = np.array([(normal_mat @ v.normal).normalized() for v in data.vertices], dtype=np.float64)
        polygons = [tuple(p.vertices) for p in data.polygons]
        return points, normals, polygons
    finally:
        evaluated.to_mesh_clear()


def part_numbers(bm):
    """Connected component index (0..K-1) for every vertex in a BMesh."""
    bm.verts.ensure_lookup_table()
    numbers, count = {}, 0
    for start in bm.verts:
        if start.index in numbers:
            continue
        stack, numbers[start.index] = [start], count
        while stack:
            for edge in stack.pop().link_edges:
                for vertex in edge.verts:
                    if vertex.index not in numbers:
                        numbers[vertex.index] = count
                        stack.append(vertex)
        count += 1
    return numbers


def is_stretched(face):
    """Flag faces with extreme aspect ratio, exempting clean uniform rectangular trim bands."""
    lengths = [max(e.calc_length(), 1e-9) for e in face.edges]
    if not lengths or max(lengths) <= STRETCHED_RATIO * min(lengths):
        return False
    # A narrow band around a collar or hem is made of clean rectangles and is meant to be thin.
    return len(lengths) != 4 or any(
        max(a, b) > BAND_TAPER * min(a, b) for a, b in (lengths[::2], lengths[1::2])
    )


def world_height(objects):
    """Compute world-space Z span across one or more mesh objects; returns 0.0 if empty."""
    corners = []
    for obj in objects:
        if obj is not None and obj.type == "MESH" and obj.data.vertices:
            corners.extend(obj.matrix_world @ Vector(c) for c in obj.bound_box)
    if not corners:
        return 0.0
    return float(max(c.z for c in corners) - min(c.z for c in corners))


def write_json(path, payload):
    """Write UTF-8 indented JSON creating parent directories as needed."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def configure_utf8_stdout():
    """Avoid UnicodeEncodeError on legacy Windows codepages."""
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except OSError:
            pass
