"""Render fixed, repeatable orthographic views of a dressed avatar.

blender -b FILE.blend --factory-startup --python-exit-code 1 --python render_views.py -- \
    --focus Shirt --out DIR [--prefix stage2] [--show Shirt,Body_base] [--margin 1.35] [--frame frame.json]
    [--texture color.png] [--wire]

The .blend is never saved. Avatars face -Y, as Unity-oriented FBX files do after import.
--frame creates a JSON file from the focus object's world bounds and margin on first use.
Reuse it across stages with the same world origin, units and pose. Existing frames override
--margin and never auto-fit, so an enlarged garment may extend beyond the image.
--wire draws the edges of the focused garment, to judge its topology.
--texture switches from gray clay to a two-tone cel preview with that image on the focused garment.
Judge shape in clay and painting in the cel preview; the final look still has to be checked in lilToon.
"""
import argparse
import json
import math
import os
from pathlib import Path
import sys

import bpy
from mathutils import Vector

VIEW_ANGLES = {"front": 0, "front_quarter": 40, "side": 90, "back": 180}
CAMERA_DISTANCE = 5.0
BACKGROUND_COLOR = (0.8, 0.8, 0.8)


WIRE_WIDTH = 0.0004
WIRE_COLOR = (0.05, 0.05, 0.12, 1)
TOON_LIGHT = (-0.35, -0.65, 0.68)
TOON_SHADOW = (0.72, 0.70, 0.88, 1)


def toon_material(name, color, texture=None):
    """Emission only, so the preview does not depend on lights or exposure."""
    material = bpy.data.materials.new(name)
    material.use_nodes = True
    nodes, links = material.node_tree.nodes, material.node_tree.links
    nodes.clear()
    facing = nodes.new("ShaderNodeVectorMath")
    facing.operation = "DOT_PRODUCT"
    facing.inputs[1].default_value = Vector(TOON_LIGHT).normalized()
    links.new(nodes.new("ShaderNodeNewGeometry").outputs["Normal"], facing.inputs[0])
    ramp = nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].position, ramp.color_ramp.elements[0].color = 0.0, TOON_SHADOW
    ramp.color_ramp.elements[1].position, ramp.color_ramp.elements[1].color = 0.12, (1, 1, 1, 1)
    links.new(facing.outputs["Value"], ramp.inputs["Fac"])
    tint = nodes.new("ShaderNodeMix")
    tint.data_type, tint.blend_type = "RGBA", "MULTIPLY"
    tint.inputs[0].default_value = 1
    # Mix nodes carry one socket set per data type; 6 and 7 are the color inputs, output 2 the color.
    tint.inputs[6].default_value = color
    if texture:
        image = nodes.new("ShaderNodeTexImage")
        image.image = bpy.data.images.load(texture)
        links.new(image.outputs["Color"], tint.inputs[6])
    links.new(ramp.outputs["Color"], tint.inputs[7])
    emission = nodes.new("ShaderNodeEmission")
    links.new(tint.outputs[2], emission.inputs["Color"])
    links.new(emission.outputs["Emission"], nodes.new("ShaderNodeOutputMaterial").inputs["Surface"])
    return material


def show_wire(scene, item):
    """Lines as geometry, so they also render without a viewport."""
    for shown in scene.objects:
        if shown.type == "MESH":
            shown.data.materials.clear()
            material = bpy.data.materials.new(shown.name)
            material.diffuse_color = shown.color
            shown.data.materials.append(material)
            shown.data.polygons.foreach_set("material_index", [0] * len(shown.data.polygons))
    line = bpy.data.materials.new("Wire")
    line.diffuse_color = WIRE_COLOR
    item.data.materials.append(line)
    wire = item.modifiers.new("Wire", "WIREFRAME")
    # The width is in object units, and avatars often carry a 0.01 scale.
    wire.thickness = WIRE_WIDTH / item.matrix_world.to_scale().x
    wire.use_replace, wire.use_even_offset, wire.use_boundary = False, False, True
    # Centered on the surface, lines show on both sides, even where faces are turned over.
    wire.offset, wire.material_offset = 0, 1
    scene.display.shading.color_type = "MATERIAL"


def use_toon(scene, focus, texture):
    for item in scene.objects:
        if item.type == "MESH" and not item.hide_render:
            item.data.materials.clear()
            item.data.materials.append(toon_material(item.name, item.color, texture if item.name == focus else None))
    scene.render.engine = "BLENDER_EEVEE"
    scene.view_settings.view_transform = "Standard"


def world_bounds(item):
    corners = [item.matrix_world @ Vector(corner) for corner in item.bound_box]
    return (Vector(min(c[i] for c in corners) for i in range(3)),
            Vector(max(c[i] for c in corners) for i in range(3)))


def framing(item, margin, frame):
    create = frame is not None and not frame.exists()
    if frame is not None and not create:
        data = json.loads(frame.read_text(encoding="utf-8"))
        center, scale = Vector(data["center"]), float(data["ortho_scale"])
        print("FRAME loaded", frame)
    else:
        low, high = world_bounds(item)
        center, scale = (low + high) / 2, max(high - low) * margin
    if len(center) != 3 or not all(math.isfinite(v) for v in (*center, scale)) or scale <= 0:
        raise ValueError("Expected a finite world center and positive orthographic scale")
    if create:
        frame.parent.mkdir(parents=True, exist_ok=True)
        with frame.open("x", encoding="utf-8") as stream:
            json.dump({"center": list(center), "ortho_scale": scale}, stream, indent=2)
        print("FRAME created", frame)
    return center, scale


def render_views(focus, out_dir, prefix, show, margin, resolution=900, views=tuple(VIEW_ANGLES), texture=None, wire=False,
                 frame=None):
    scene = bpy.context.scene
    if show:
        for item in scene.objects:
            if item.type == "MESH":
                item.hide_render = item.name not in show
    center, scale = framing(bpy.data.objects[focus], margin, frame)
    camera_data = bpy.data.cameras.new("PreviewCamera")
    camera_data.type = "ORTHO"
    camera_data.ortho_scale = scale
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
    scene.render.resolution_percentage = 100
    scene.render.pixel_aspect_x = scene.render.pixel_aspect_y = 1
    scene.render.use_border = False
    scene.render.image_settings.file_format = "PNG"
    if wire:
        show_wire(scene, bpy.data.objects[focus])
    if texture:
        use_toon(scene, focus, texture)
        for node in scene.world.node_tree.nodes if scene.world.node_tree else ():
            if node.type == "BACKGROUND":
                node.inputs["Color"].default_value = (*BACKGROUND_COLOR, 1)
    paths = []
    for name in views:
        degrees = VIEW_ANGLES[name]
        angle = math.radians(degrees)
        direction = Vector((math.sin(angle), -math.cos(angle), 0))
        camera.location = center + direction * CAMERA_DISTANCE
        camera.rotation_euler = (math.pi / 2, 0, angle)
        # Blender resolves relative render paths against the drive root on Windows.
        path = os.path.abspath(os.path.join(out_dir, f"{prefix}_{name}.png"))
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
    parser.add_argument("--frame", type=Path)
    parser.add_argument("--texture")
    parser.add_argument("--wire", action="store_true")
    options = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
    shown = {name for name in options.show.split(",") if name}
    print("RENDERED", render_views(options.focus, options.out, options.prefix, shown, options.margin,
                                   texture=options.texture, wire=options.wire, frame=options.frame))
