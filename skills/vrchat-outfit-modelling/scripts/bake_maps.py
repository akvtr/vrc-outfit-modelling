"""Bake Tangent-Space Normal, AO, and Curvature maps from Stage 3-A high-poly to Stage 3-B low-poly.

blender -b FILE.blend --factory-startup --python-exit-code 1 --python bake_maps.py -- \
    --low Top,Jacket [--high Top_High,Jacket_High] --out-dir DIR --prefix Outfit \
    [--body Body_base] [--size 2048] [--samples 32] [--extrusion 0.015] \
    [--ray-distance 0.03] [--ao-distance 0.12] [--margin 16] [--maps normal,ao,curvature]

Nothing in the .blend is saved. Each (high, low) pair is baked in isolation onto an RGBA buffer
and composited onto the shared UV atlas before dilation, so removable outer parts never cast
drop shadows or bake rays onto inner parts that share the same texture. When --high is omitted,
AO is self-baked from --low (with optional --body contact).
"""
import argparse
import os
import sys

import bpy
import numpy as np

NORMAL_NEUTRAL = np.array([0.5, 0.5, 1.0], dtype=np.float32)


def dilate_rgb(rgb, mask, iterations):
    """Extend valid texels outward into unused atlas space without scipy."""
    out = rgb.copy()
    filled = mask.copy()
    for _ in range(iterations):
        if filled.all():
            break
        acc = np.zeros_like(out)
        cnt = np.zeros(filled.shape, dtype=np.float32)
        for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (-1, 1), (1, -1), (1, 1)):
            shifted_mask = np.roll(np.roll(filled, dy, axis=0), dx, axis=1)
            shifted_rgb = np.roll(np.roll(out, dy, axis=0), dx, axis=1)
            if dy > 0:
                shifted_mask[:dy, :] = False
            elif dy < 0:
                shifted_mask[dy:, :] = False
            if dx > 0:
                shifted_mask[:, :dx] = False
            elif dx < 0:
                shifted_mask[:, dx:] = False
            acc += shifted_rgb * shifted_mask[..., None]
            cnt += shifted_mask
        grow = (~filled) & (cnt > 0)
        if not grow.any():
            break
        out[grow] = acc[grow] / cnt[grow, None]
        filled[grow] = True
    return out


def save_png(path, rgb, is_non_color=True):
    # Blender resolves relative image paths from drive root on Windows unless absolute.
    path = os.path.abspath(path)
    height, width = rgb.shape[:2]
    image = bpy.data.images.new(os.path.basename(path), width, height, alpha=False)
    image.colorspace_settings.name = "Non-Color" if is_non_color else "sRGB"
    rgba = np.ones((height, width, 4), dtype=np.float32)
    rgba[..., :3] = np.clip(rgb, 0.0, 1.0)
    image.pixels.foreach_set(rgba.ravel())
    image.filepath_raw = path
    image.file_format = "PNG"
    image.save()
    bpy.data.images.remove(image)


def read_image_rgba(image):
    width, height = image.size
    buf = np.empty(width * height * 4, dtype=np.float32)
    image.pixels.foreach_get(buf)
    return buf.reshape((height, width, 4))


def make_bake_target_material(name, image, ao_distance=None):
    """Material holding the active Image Texture node Cycles bakes into (and optional AO shader)."""
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    nodes, links = mat.node_tree.nodes, mat.node_tree.links
    nodes.clear()
    output = nodes.new("ShaderNodeOutputMaterial")
    if ao_distance is not None:
        ao = nodes.new("ShaderNodeAmbientOcclusion")
        ao.samples = 16
        ao.inputs["Distance"].default_value = ao_distance
        emit = nodes.new("ShaderNodeEmission")
        links.new(ao.outputs["AO"], emit.inputs["Color"])
        links.new(emit.outputs["Emission"], output.inputs["Surface"])
    else:
        bsdf = nodes.new("ShaderNodeBsdfPrincipled")
        links.new(bsdf.outputs["BSDF"], output.inputs["Surface"])
    tex = nodes.new("ShaderNodeTexImage")
    tex.image = image
    nodes.active = tex
    return mat


def make_ao_source_material(name, ao_distance):
    """Shader emitting local ambient occlusion so Cycles AO bake distance works across Blender 4.x/5.x."""
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    nodes, links = mat.node_tree.nodes, mat.node_tree.links
    nodes.clear()
    ao = nodes.new("ShaderNodeAmbientOcclusion")
    ao.samples = 16
    ao.inputs["Distance"].default_value = ao_distance
    emit = nodes.new("ShaderNodeEmission")
    output = nodes.new("ShaderNodeOutputMaterial")
    links.new(ao.outputs["AO"], emit.inputs["Color"])
    links.new(emit.outputs["Emission"], output.inputs["Surface"])
    return mat


def set_materials(obj, mat):
    original = list(obj.data.materials)
    obj.data.materials.clear()
    obj.data.materials.append(mat)
    if obj.data.polygons:
        obj.data.polygons.foreach_set("material_index", [0] * len(obj.data.polygons))
    return original


def restore_materials(obj, original):
    obj.data.materials.clear()
    for mat in original:
        obj.data.materials.append(mat)


def uv_coverage_mask(obj, size):
    """Exact bottom-up UV raster mask of obj so multi-part atlas compositing never overwrites other parts."""
    mesh = obj.data
    uv_layer = mesh.uv_layers.active
    if uv_layer is None:
        raise RuntimeError(f"{obj.name} has no active UV layer")
    mesh.calc_loop_triangles()
    uvs = np.array([l.uv for l in uv_layer.data], dtype=np.float32)
    tris = np.array([t.loops for t in mesh.loop_triangles], dtype=np.int32)
    tri_uv = uvs[tris] * size - 0.5
    mask = np.zeros((size, size), dtype=bool)
    for a, b, c in tri_uv:
        low = np.maximum(np.floor(np.minimum(np.minimum(a, b), c)).astype(int), 0)
        high = np.minimum(np.ceil(np.maximum(np.maximum(a, b), c)).astype(int), size - 1)
        if low[0] > high[0] or low[1] > high[1]:
            continue
        area = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
        if abs(area) < 1e-12:
            continue
        x, y = np.meshgrid(np.arange(low[0], high[0] + 1), np.arange(low[1], high[1] + 1))
        s = ((x - a[0]) * (c[1] - a[1]) - (y - a[1]) * (c[0] - a[0])) / area
        t = ((b[0] - a[0]) * (y - a[1]) - (b[1] - a[1]) * (x - a[0])) / area
        inside = (s >= -1e-5) & (t >= -1e-5) & (s + t <= 1.0 + 1e-5)
        mask[y[inside], x[inside]] = True
    return mask


def bake_pass(pairs, body, size, samples, extrusion, ray_distance, ao_distance, mode):
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = samples
    scene.cycles.use_denoising = False
    scene.cycles.max_bounces = 2

    bake = scene.render.bake
    bake.use_clear = True
    bake.margin = 0
    bake.cage_extrusion = extrusion
    bake.max_ray_distance = ray_distance
    bake.normal_space = "TANGENT"
    bake.normal_r = "POS_X"
    bake.normal_g = "POS_Y"
    bake.normal_b = "POS_Z"

    neutral = NORMAL_NEUTRAL if mode == "normal" else np.array([1.0, 1.0, 1.0], dtype=np.float32)
    atlas = np.broadcast_to(neutral, (size, size, 3)).copy()
    covered = np.zeros((size, size), dtype=bool)

    all_objects = list(scene.objects)
    prev_vis = [(o, o.hide_render, o.hide_viewport) for o in all_objects]
    ao_source_mat = make_ao_source_material("__bake_ao_src", ao_distance) if mode == "ao" else None
    body_orig_mats = None
    if mode == "ao" and body is not None:
        body_orig_mats = set_materials(body, ao_source_mat)

    try:
        for high, low in pairs:
            if mode == "normal" and high is None:
                continue
            for obj in all_objects:
                obj.hide_render = True
                obj.hide_viewport = True

            low.hide_render = False
            low.hide_viewport = False
            if high is not None:
                high.hide_render = False
                high.hide_viewport = False
            if mode == "ao" and body is not None:
                body.hide_render = False
                body.hide_viewport = False

            target_img = bpy.data.images.new(f"__bake_{mode}_{low.name}", size, size, alpha=True)
            target_img.colorspace_settings.name = "Non-Color"
            # Clear to alpha=0 so only texels actually touched by this low-poly mesh are composited.
            target_img.pixels.foreach_set(np.zeros(size * size * 4, dtype=np.float32))

            low_mat = make_bake_target_material(f"__bake_low_{low.name}", target_img,
                                                ao_distance=ao_distance if (mode == "ao" and high is None) else None)
            low_orig_mats = set_materials(low, low_mat)
            high_orig_mats = set_materials(high, ao_source_mat) if (mode == "ao" and high is not None) else None

            bpy.ops.object.select_all(action="DESELECT")
            if high is not None:
                high.select_set(True)
            low.select_set(True)
            bpy.context.view_layer.objects.active = low

            bake.use_selected_to_active = high is not None
            bake_type = "NORMAL" if mode == "normal" else "EMIT"
            bpy.ops.object.bake(type=bake_type)

            rgba = read_image_rgba(target_img)
            # Cycles writes alpha=1 across cleared background pixels, so composite strictly via low's UV mask.
            hit = uv_coverage_mask(low, size)
            atlas[hit] = rgba[hit, :3]
            covered |= hit

            restore_materials(low, low_orig_mats)
            bpy.data.materials.remove(low_mat)
            if high_orig_mats is not None:
                restore_materials(high, high_orig_mats)
            bpy.data.images.remove(target_img)
    finally:
        if body_orig_mats is not None and body is not None:
            restore_materials(body, body_orig_mats)
        if ao_source_mat is not None:
            bpy.data.materials.remove(ao_source_mat)
        for obj, hr, hv in prev_vis:
            obj.hide_render = hr
            obj.hide_viewport = hv

    return atlas, covered


def box_blur(grid, radius):
    """Fast separable box blur using numpy only."""
    if radius <= 0:
        return grid
    k = 2 * radius + 1
    out = grid
    for axis in (0, 1):
        pad = [(0, 0)] * out.ndim
        pad[axis] = (radius, radius)
        padded = np.pad(out, pad, mode="edge")
        cs = np.cumsum(padded, axis=axis, dtype=np.float64)
        sl_hi = [slice(None)] * out.ndim
        sl_lo = [slice(None)] * out.ndim
        sl_hi[axis] = slice(k, None)
        sl_lo[axis] = slice(0, -k)
        first = [slice(None)] * out.ndim
        first[axis] = slice(k - 1, k)
        diff = cs[tuple(sl_hi)] - cs[tuple(sl_lo)]
        out = (np.concatenate([cs[tuple(first)], diff], axis=axis) / k).astype(np.float32)
    return out


def curvature_from_normal(normal_rgb, covered):
    """Approximate fold ridge/valley curvature from tangent-space normal divergence (0.5 = flat)."""
    n = normal_rgb * 2.0 - 1.0
    nx, ny = n[..., 0], n[..., 1]
    # Divergence of tangent xy components: positive on convex ridges, negative in concave valleys.
    curv = np.zeros(nx.shape, dtype=np.float32)
    for radius, weight in ((1, 0.5), (3, 0.5)):
        sx = box_blur(nx, radius)
        sy = box_blur(ny, radius)
        dnx_dx = np.gradient(sx, axis=1)
        dny_dy = np.gradient(sy, axis=0)
        curv += weight * (dnx_dx + dny_dy)
    val = np.clip(0.5 + curv * 2.5, 0.0, 1.0)
    val[~covered] = 0.5
    return np.repeat(val[..., None], 3, axis=2)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--low", required=True, help="comma-separated Stage 3-B target mesh objects")
    parser.add_argument("--high", default="", help="comma-separated Stage 3-A source mesh objects (same order as --low)")
    parser.add_argument("--body", default="", help="optional body mesh included during AO bake")
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--prefix", required=True)
    parser.add_argument("--size", type=int, default=2048)
    parser.add_argument("--samples", type=int, default=32)
    parser.add_argument("--extrusion", type=float, default=0.015)
    parser.add_argument("--ray-distance", type=float, default=0.03)
    parser.add_argument("--ao-distance", type=float, default=0.12)
    parser.add_argument("--margin", type=int, default=16)
    parser.add_argument("--maps", default="normal,ao,curvature")
    options = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])

    low_names = [n.strip() for n in options.low.split(",") if n.strip()]
    high_names = [n.strip() for n in options.high.split(",") if n.strip()]
    if high_names and len(high_names) != len(low_names):
        parser.error("--high must have the same number of meshes as --low")
    pairs = [(bpy.data.objects[high_names[i]] if high_names else None, bpy.data.objects[name])
             for i, name in enumerate(low_names)]
    body = bpy.data.objects[options.body] if options.body else None
    wanted = {m.strip().lower() for m in options.maps.split(",") if m.strip()}
    out_dir = os.path.abspath(options.out_dir)
    os.makedirs(out_dir, exist_ok=True)

    outputs = []
    normal_rgb, normal_cov = None, None
    if ("normal" in wanted or "curvature" in wanted) and high_names:
        normal_rgb, normal_cov = bake_pass(pairs, None, options.size, options.samples,
                                           options.extrusion, options.ray_distance, options.ao_distance, "normal")
        dilated_normal = dilate_rgb(normal_rgb, normal_cov, options.margin)
        if "normal" in wanted:
            path = os.path.join(out_dir, f"{options.prefix}_BakedNormal.png")
            save_png(path, dilated_normal, is_non_color=True)
            outputs.append(path)
        if "curvature" in wanted:
            curv_rgb = curvature_from_normal(dilated_normal, normal_cov)
            path = os.path.join(out_dir, f"{options.prefix}_Curvature.png")
            save_png(path, dilate_rgb(curv_rgb, normal_cov, options.margin), is_non_color=True)
            outputs.append(path)

    if "ao" in wanted:
        ao_rgb, ao_cov = bake_pass(pairs, body, options.size, options.samples,
                                   options.extrusion, options.ray_distance, options.ao_distance, "ao")
        path = os.path.join(out_dir, f"{options.prefix}_BakedAO.png")
        save_png(path, dilate_rgb(ao_rgb, ao_cov, options.margin), is_non_color=True)
        outputs.append(path)

    print("BAKED", options.prefix, "size", options.size, "files", outputs)


if __name__ == "__main__":
    main()
