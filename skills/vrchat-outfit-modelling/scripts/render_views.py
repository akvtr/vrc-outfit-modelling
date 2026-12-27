"""Render fixed, repeatable orthographic views of a dressed avatar (single or multi-part outfit).

blender -b FILE.blend --factory-startup --python-exit-code 1 --python render_views.py -- \
    --focus Top,Jacket --out DIR [--prefix stage2] [--show Top,Jacket,Body_base] [--body Body_base] \
    [--margin 1.35] [--resolution 900] [--views front,front_quarter,side,back] \
    [--closeup collar|chest|armpit|waist|hem|x,y,z:scale] \
    [--texture color.png | Top=top.png,Jacket=jacket.png] [--wire]

The .blend is never saved. Avatars face -Y, as Unity-oriented FBX files do after import.
--focus accepts one object or a comma-separated list of separated outfit parts to frame together.
--wire draws the edges of the focused garment(s) to judge topology.
--texture switches from gray clay to a two-tone cel preview (single shared atlas or per-object map).
--frame X Y Z WIDTH reuses a printed FRAME. --frame-file PATH saves or loads it as JSON.
--closeup frames a specific area (collar, chest, armpit, waist, hem) derived from the focus bounds.
In clay mode, objects left at Blender's default white color receive distinct neutral colors so
body vs layered garments remain readable.
"""
import argparse
import json
from pathlib import Path
import math
import os
import sys

import bpy
from mathutils import Vector

VIEW_ANGLES = {
    "front": 0,
    "front_quarter": 40,
    "side": 90,
    "side_left": -90,
    "back_quarter": 140,
    "back": 180,
}
CAMERA_DISTANCE = 5.0
BACKGROUND_COLOR = (0.8, 0.8, 0.8)
WIRE_WIDTH = 0.0004
WIRE_COLOR = (0.05, 0.05, 0.12, 1)
TOON_LIGHT = (-0.35, -0.65, 0.68)
TOON_SHADOW = (0.72, 0.70, 0.88, 1)
BODY_CLAY_COLOR = (0.78, 0.71, 0.66, 1.0)
GARMENT_CLAY_PALETTE = [
    (0.56, 0.64, 0.76, 1.0),
    (0.73, 0.59, 0.56, 1.0),
    (0.55, 0.70, 0.61, 1.0),
    (0.70, 0.66, 0.53, 1.0),
    (0.65, 0.58, 0.73, 1.0),
]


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
        image.image = bpy.data.images.load(os.path.abspath(texture), check_existing=True)
        links.new(image.outputs["Color"], tint.inputs[6])
    links.new(ramp.outputs["Color"], tint.inputs[7])
    emission = nodes.new("ShaderNodeEmission")
    links.new(tint.outputs[2], emission.inputs["Color"])
    links.new(emission.outputs["Emission"], nodes.new("ShaderNodeOutputMaterial").inputs["Surface"])
    return material


def is_default_white(color):
    return all(abs(c - 1.0) < 1e-3 for c in color[:3])


def assign_distinct_clay_colors(scene, focus_names, body_name=None):
    """Prevent default white meshes from blending together in clay renders."""
    palette_idx = 0
    focus_set = set(focus_names)
    for item in scene.objects:
        if item.type != "MESH" or item.hide_render:
            continue
        if not is_default_white(item.color):
            continue
        if item.name == body_name or item.name not in focus_set:
            item.color = BODY_CLAY_COLOR
        else:
            item.color = GARMENT_CLAY_PALETTE[palette_idx % len(GARMENT_CLAY_PALETTE)]
            palette_idx += 1


def show_wire(scene, items):
    """Lines as geometry, so they also render without a viewport."""
    for shown in scene.objects:
        if shown.type == "MESH":
            shown.data.materials.clear()
            material = bpy.data.materials.new(shown.name)
            material.diffuse_color = shown.color
            shown.data.materials.append(material)
            if shown.data.polygons:
                shown.data.polygons.foreach_set("material_index", [0] * len(shown.data.polygons))
    line = bpy.data.materials.new("Wire")
    line.diffuse_color = WIRE_COLOR
    for item in items:
        item.data.materials.append(line)
        wire = item.modifiers.new("Wire", "WIREFRAME")
        # The width is in object units, and avatars often carry a 0.01 scale.
        scale = max(abs(item.matrix_world.to_scale().x), 1e-6)
        wire.thickness = WIRE_WIDTH / scale
        wire.use_replace, wire.use_even_offset, wire.use_boundary = False, False, True
        # Centered on the surface, lines show on both sides, even where faces are turned over.
        wire.offset, wire.material_offset = 0, 1
    scene.display.shading.color_type = "MATERIAL"


def parse_texture_map(texture_spec, focus_names):
    if not texture_spec:
        return {}
    if isinstance(texture_spec, dict):
        return texture_spec
    if "=" in texture_spec:
        mapping = {}
        for entry in texture_spec.split(","):
            if "=" in entry:
                name, path = entry.split("=", 1)
                mapping[name.strip()] = path.strip()
        return mapping
    return {name: texture_spec for name in focus_names}


def use_toon(scene, texture_map):
    for item in scene.objects:
        if item.type == "MESH" and not item.hide_render:
            item.data.materials.clear()
            item.data.materials.append(toon_material(item.name, item.color, texture_map.get(item.name)))
    # Blender 4.2-4.5 names EEVEE "BLENDER_EEVEE_NEXT", whereas Blender 5.x uses "BLENDER_EEVEE".
    engines = {e.identifier for e in scene.render.bl_rna.properties["engine"].enum_items}
    scene.render.engine = "BLENDER_EEVEE" if "BLENDER_EEVEE" in engines else "BLENDER_EEVEE_NEXT"
    scene.view_settings.view_transform = "Standard"


def world_bounds(items):
    corners = [item.matrix_world @ Vector(corner) for item in items for corner in item.bound_box]
    return (Vector(min(c[i] for c in corners) for i in range(3)),
            Vector(max(c[i] for c in corners) for i in range(3)))


def resolve_framing(low, high, margin, closeup):
    size = high - low
    span = max(size)
    center = (low + high) / 2
    if not closeup:
        return center, span * margin
    if ":" in closeup:
        coords, scale_text = closeup.rsplit(":", 1)
        x, y, z = (float(v) for v in coords.split(","))
        return Vector((x, y, z)), float(scale_text)
    presets = {
        "collar": (Vector((center.x, center.y, low.z + size.z * 0.88)), span * 0.34),
        "chest": (Vector((center.x, center.y, low.z + size.z * 0.65)), span * 0.42),
        "armpit": (Vector((low.x + size.x * 0.72, center.y, low.z + size.z * 0.72)), span * 0.36),
        "waist": (Vector((center.x, center.y, low.z + size.z * 0.38)), span * 0.44),
        "hem": (Vector((center.x, center.y, low.z + size.z * 0.12)), span * 0.44),
    }
    if closeup not in presets:
        raise ValueError(f"Unknown --closeup {closeup!r}; use {list(presets)} or x,y,z:scale")
    return presets[closeup]


def render_views(focus, out_dir, prefix, show, margin, resolution=900,
                 views=("front", "front_quarter", "side", "back"),
                 texture=None, wire=False, frame=None, closeup=None, body_name=None, frame_file=None):
    if wire and texture:
        raise ValueError("--wire and --texture cannot be combined in one pass; run separately")
    focus_names = [focus] if isinstance(focus, str) else list(focus)
    focus_items = [bpy.data.objects[name] for name in focus_names]
    scene = bpy.context.scene
    if show:
        for item in scene.objects:
            if item.type == "MESH":
                item.hide_render = item.name not in show
    assign_distinct_clay_colors(scene, focus_names, body_name=body_name)
    if frame_file and frame is not None:
        raise ValueError("Choose either --frame or --frame-file")
    if frame_file and frame_file.exists():
        data = json.loads(frame_file.read_text(encoding="utf-8"))
        frame = [*data["center"], data["ortho_scale"]]
    if frame is None:
        graph = bpy.context.evaluated_depsgraph_get()
        low, high = world_bounds([item.evaluated_get(graph) for item in focus_items])
        center, ortho_scale = resolve_framing(low, high, margin, closeup)
        frame = [*center, ortho_scale]
    elif closeup:
        raise ValueError("Choose either --frame or --closeup")
    if len(frame) != 4 or not all(math.isfinite(v) for v in frame) or frame[3] <= 0:
        raise ValueError("Expected finite coordinates and positive width")
    if frame_file and not frame_file.exists():
        frame_file.parent.mkdir(parents=True, exist_ok=True)
        with frame_file.open("x", encoding="utf-8") as stream:
            json.dump({"center": frame[:3], "ortho_scale": frame[3]}, stream)
    print("FRAME", *frame)
    center = Vector(frame[:3])
    camera_data = bpy.data.cameras.new("PreviewCamera")
    camera_data.type = "ORTHO"
    camera_data.ortho_scale = frame[3]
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
    if wire:
        show_wire(scene, focus_items)
    if texture:
        use_toon(scene, parse_texture_map(texture, focus_names))
        for node in scene.world.node_tree.nodes if scene.world.node_tree else ():
            if node.type == "BACKGROUND":
                node.inputs["Color"].default_value = (*BACKGROUND_COLOR, 1)
    out_dir = os.path.abspath(out_dir)
    os.makedirs(out_dir, exist_ok=True)
    paths = []
    for name in views:
        degrees = VIEW_ANGLES[name]
        angle = math.radians(degrees)
        direction = Vector((math.sin(angle), -math.cos(angle), 0))
        camera.location = center + direction * CAMERA_DISTANCE
        camera.rotation_euler = (math.pi / 2, 0, angle)
        path = os.path.abspath(os.path.join(out_dir, f"{prefix}_{name}.png"))
        scene.render.filepath = path
        bpy.ops.render.render(write_still=True)
        paths.append(path)
    return paths


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--focus", required=True, help="object name or comma-separated list of outfit parts")
    parser.add_argument("--out", required=True)
    parser.add_argument("--prefix", default="view")
    parser.add_argument("--show", default="")
    parser.add_argument("--body", default="", help="body mesh name for clay color separation")
    parser.add_argument("--margin", type=float, default=1.35)
    parser.add_argument("--frame-file", type=Path)
    parser.add_argument("--frame", nargs=4, type=float)
    parser.add_argument("--resolution", type=int, default=900)
    parser.add_argument("--views", default="front,front_quarter,side,back")
    parser.add_argument("--closeup", help="collar, chest, armpit, waist, hem, or x,y,z:scale")
    parser.add_argument("--texture", help="single image path or PartA=a.png,PartB=b.png")
    parser.add_argument("--wire", action="store_true")
    options = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
    focus_list = [n.strip() for n in options.focus.split(",") if n.strip()]
    shown = {n.strip() for n in options.show.split(",") if n.strip()}
    view_list = [v.strip() for v in options.views.split(",") if v.strip()]
    print("RENDERED", render_views(
        focus_list, options.out, options.prefix, shown, options.margin,
        resolution=options.resolution, views=view_list, texture=options.texture,
        wire=options.wire, frame=options.frame, frame_file=options.frame_file, closeup=options.closeup, body_name=options.body or None))
