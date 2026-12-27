"""Measure surface drift between two evaluated mesh objects in the same Blender scene.

blender -b FILE.blend --factory-startup --disable-autoexec --python-exit-code 1 --python compare_shape.py -- \
    --reference Shirt_High --garment Shirt [--samples 20000] [--p95-mm N] [--max-mm N] [--json-out report.json]

Use matching parts, pose, Shape Keys and viewport modifiers. World transforms are preserved.
Distances use the scene's unit scale (metres per Blender unit). Each direction reports the
95th percentile of deterministic, area-weighted samples and the largest distance among
those samples and all face vertices. The worst point is in world Blender units.
"""
import argparse
import math
import os
import sys

import bpy
import numpy as np
from mathutils.bvhtree import BVHTree

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import configure_utf8_stdout, ensure_object_mode, write_json  # noqa: E402


def surface(name, graph):
    obj = bpy.context.scene.objects[name].evaluated_get(graph)
    if obj.type != "MESH":
        raise ValueError(f"{name} is not a mesh")
    mesh = obj.data
    mesh.calc_loop_triangles()
    points = np.empty((len(mesh.vertices), 3), dtype=np.float32)
    mesh.vertices.foreach_get("co", points.ravel())
    matrix = np.array(obj.matrix_world)
    points = points @ matrix[:3, :3].T + matrix[:3, 3]
    triangles = np.empty((len(mesh.loop_triangles), 3), dtype=np.int32)
    mesh.loop_triangles.foreach_get("vertices", triangles.ravel())
    a, b, c = points[triangles.T]
    areas = np.linalg.norm(np.cross(b - a, c - a), axis=1) / 2
    if not np.isfinite(areas).all() or not np.any(areas > 0):
        raise ValueError(f"{name} has no usable surface or contains invalid coordinates")
    valid = areas > 0
    return points, triangles[valid], areas[valid]


def deviation(source, target, samples, mm):
    points, triangles, areas = source
    tree = BVHTree.FromPolygons(target[0], target[1], all_triangles=True)
    rng = np.random.default_rng(0)
    selected = rng.choice(len(areas), samples, p=areas / areas.sum())
    a, b, c = points[triangles[selected].T]
    u, v = rng.random((2, samples, 1))
    sampled = a + np.sqrt(u) * ((1 - v) * (b - a) + v * (c - a))
    probes = np.concatenate((sampled, points[np.unique(triangles)]))
    distances = np.fromiter((tree.find_nearest(p)[3] for p in probes), dtype=float, count=len(probes)) * mm
    if not np.isfinite(distances).all():
        raise ValueError("Invalid nearest-surface distance")
    worst = np.argmax(distances)
    return float(np.percentile(distances[:samples], 95)), float(distances[worst]), probes[worst]


def main():
    configure_utf8_stdout()
    ensure_object_mode()
    parser = argparse.ArgumentParser()
    parser.add_argument("--reference", required=True)
    parser.add_argument("--garment", required=True)
    parser.add_argument("--samples", type=int, default=20000)
    parser.add_argument("--p95-mm", type=float)
    parser.add_argument("--max-mm", type=float)
    parser.add_argument("--json-out", help="Optional path to save structured JSON report")
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
    if args.reference == args.garment or args.samples < 1:
        parser.error("Choose two distinct objects and a positive sample count")
    for limit in (args.p95_mm, args.max_mm):
        if limit is not None and (not math.isfinite(limit) or limit < 0):
            parser.error("Distance limits must be finite and nonnegative")
    graph = bpy.context.evaluated_depsgraph_get()
    mm = bpy.context.scene.unit_settings.scale_length * 1000
    surfaces = {name: surface(name, graph) for name in (args.reference, args.garment)}
    failed = False
    results = []
    for source, target in ((args.reference, args.garment), (args.garment, args.reference)):
        p95, maximum, worst = deviation(surfaces[source], surfaces[target], args.samples, mm)
        print(f"SHAPE {source} -> {target} samples={args.samples} p95_mm={p95:.4f} "
              f"max_mm={maximum:.4f} worst_world={worst.tolist()}")
        results.append({
            "source": source, "target": target, "samples": args.samples,
            "p95_mm": round(p95, 4), "max_mm": round(maximum, 4),
            "worst_world": [round(float(c), 4) for c in worst],
        })
        if ((args.p95_mm is not None and p95 > args.p95_mm) or
                (args.max_mm is not None and maximum > args.max_mm)):
            failed = True
    if args.json_out:
        write_json(args.json_out, {"results": results, "p95_limit_mm": args.p95_mm,
                                   "max_limit_mm": args.max_mm, "passed": not failed})
    if failed:
        raise RuntimeError("Shape deviation exceeds the supplied limits")


if __name__ == "__main__":
    main()
