"""Render fixed, repeatable orthographic views of a dressed avatar.

blender -b FILE.blend --factory-startup --python-exit-code 1 --python render_views.py -- \
    --focus Shirt --out DIR [--prefix stage2] [--show Shirt,Body_base] [--margin 1.35]

The .blend is never saved. Avatars face -Y, as Unity-oriented FBX files do after import.
"""
import argparse
import math
import os
import sys

import bpy
from mathutils import Vector

VIEW_ANGLES = {"front": 0, "front_quarter": 40, "side": 90, "back": 180}
CAMERA_DISTANCE = 5.0
BACKGROUND_COLOR = (0.8, 0.8, 0.8)


def world_bounds(item):
    corners = [item.matrix_world @ Vector(corner) for corner in item.bound_box]
    return (Vector(min(c[i] for c in corners) for i in range(3)),
            Vector(max(c[i] for c in corners) for i in range(3)))


def render_views(focus, out_dir, prefix, show, margin, resolution=900, views=tuple(VIEW_ANGLES)):
    scene = bpy.context.scene
    if show:
        for item in scene.objects:
            if item.type == "MESH":
                item.hide_render = item.name not in show
    low, high = world_bounds(bpy.data.objects[focus])
    center = (low + high) / 2
    camera_data = bpy.data.cameras.new("PreviewCamera")
    camera_data.type = "ORTHO"
    camera_data.ortho_scale = max(high - low) * margin
    camera = bpy.data.objects.new("PreviewCamera", camera_data)
    scene.collection.objects.link(camera)
    scene.camera = camera
    scene.render.engine = "BLENDER_WORKBENCH"
    shading = scene.display.shading
    shading.light, shading.color_type = "STUDIO", "OBJECT"
    shading.show_cavity, shading.cavity_type = True, "BOTH"
    scene.world = scene.world or bpy.data.worlds.new("PreviewWorld")
    scene.world.color = BACKGROUND_COLOR
    scene.render.film_transparent = False
    scene.render.image_settings.color_mode = "RGB"
    scene.render.resolution_x = scene.render.resolution_y = resolution
    scene.render.image_settings.file_format = "PNG"
    paths = []
    for name in views:
        degrees = VIEW_ANGLES[name]
        angle = math.radians(degrees)
        direction = Vector((math.sin(angle), -math.cos(angle), 0))
        camera.location = center + direction * CAMERA_DISTANCE
        camera.rotation_euler = (math.pi / 2, 0, angle)
        path = os.path.join(out_dir, f"{prefix}_{name}.png")
        scene.render.filepath = path
        bpy.ops.render.render(write_still=True)
        paths.append(path)
    return paths


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--focus", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--prefix", default="view")
    parser.add_argument("--show", default="")
    parser.add_argument("--margin", type=float, default=1.35)
    options = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
    shown = {name for name in options.show.split(",") if name}
    print("RENDERED", render_views(options.focus, options.out, options.prefix, shown, options.margin))
