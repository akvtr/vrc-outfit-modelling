# /// script
# requires-python = ">=3.10"
# dependencies = ["numpy", "scipy", "pillow>=10.1"]
# ///
"""Paint a cel-style or PBR-ready texture set from sculpt_folds.py data and optional Stage 3-B bakes.

uv run paint_garment.py --data paint.npz --paint paint.json --out Garment_Color.png [--size 1024]
    [--maps] [--knit] [--pbr] [--include-fold-normals]
    [--baked-normal Outfit_BakedNormal.png] [--baked-ao Outfit_BakedAO.png]
    [--guide] [--check-art generated.jpg]

Everything is evaluated per texel in world space, so lines keep their width across UV seams.
Optional style/customization keys in paint.json (all backwards compatible):
  "shadow_style": {"tint": [r,g,b], "pale_tint": [r,g,b], "pale_range": [lo,hi],
                   "gamma": 1.12, "saturation": 1.25}
  "matcap_suffix": "_MatCapMask" (default "_Foil" for legacy OutfitCheck compatibility)
  "matcap_color_range": {"hue": [0.075,0.165], "saturation": [0.28,0.42], "value": [0.45,0.62]}
  "pbr": {"default_roughness": 0.75, "default_metallic": 0.0,
          "parts": {"10": {"roughness": 0.25, "metallic": 0.9}}}
  "shell_parts": list of uv_part IDs (defaults to all parts present in paint.npz, not [0, 1])

When --baked-normal / "baked_normal" is supplied, procedural fold_field normals are NOT layered on
top of the baked normal unless --include-fold-normals is explicitly passed (preventing double-baked
folds); seam/stitch/decal relief is still combined cleanly via Reoriented Normal Mapping (RNM).
"""
import argparse
import colorsys
import json
import os
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy.ndimage import binary_erosion, distance_transform_edt, gaussian_filter, label as cc_label
from scipy.spatial import cKDTree

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fold_field import folded_normals, smoothstep  # noqa: E402

RIB_SHARPNESS = (0.1, 0.7)
KNIT_SIZE = 512
KNIT_STITCHES = 16
BASE_BORDER = 4
GREEN_KEY = (0.12, 0.45)
DEFAULT_SHADOW_TINT = (0.60, 0.46, 0.74)
DEFAULT_PALE_SHADOW_TINT = (0.88, 0.76, 0.86)
DEFAULT_PALE_RANGE = (0.45, 0.85)
DEFAULT_SHADOW_GAMMA = 1.12
DEFAULT_SHADOW_SATURATION = 1.25
GUIDE_BACKGROUND = (40, 40, 40)
BASE_GUIDE_COLORS = [
    ("blue", (120, 160, 230)),
    ("green", (120, 210, 160)),
    ("yellow", (240, 200, 90)),
    ("pink", (235, 120, 150)),
    ("purple", (170, 130, 220)),
    ("orange", (240, 150, 80)),
    ("cyan", (110, 215, 230)),
    ("white", (235, 235, 235)),
]
OCCLUSION_FLOOR = 0.45
DEFAULT_FOIL_HUE = (0.075, 0.165)
DEFAULT_FOIL_SATURATION = (0.28, 0.42)
DEFAULT_FOIL_VALUE = (0.45, 0.62)


def color(text):
    return np.array([int(text[i:i + 2], 16) for i in (1, 3, 5)], dtype=float) / 255


def guide_palette(count):
    """Return `count` perceptually distinct (name, rgb) pairs without colliding past 8 parts."""
    if count <= len(BASE_GUIDE_COLORS):
        return BASE_GUIDE_COLORS[:count]
    out = list(BASE_GUIDE_COLORS)
    extra = count - len(BASE_GUIDE_COLORS)
    for i in range(extra):
        hue = ((i + 0.5) / extra + 0.08) % 1.0
        sat = 0.65 if i % 2 == 0 else 0.45
        val = 0.88 if i % 2 == 0 else 0.72
        r, g, b = colorsys.hsv_to_rgb(hue, sat, val)
        out.append((f"color_{len(out)}", (int(r * 255), int(g * 255), int(b * 255))))
    return out


def rasterize(uv, size):
    owner = np.full((size, size), -1, dtype=np.int32)
    factors = np.zeros((size, size, 3), dtype=np.float32)
    corners = np.concatenate(
        [uv[..., :1] * size - 0.5, (1 - uv[..., 1:]) * size - 0.5], axis=2)
    for index, (a, b, c) in enumerate(corners):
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
        inside = (s >= -1e-6) & (t >= -1e-6) & (s + t <= 1 + 1e-6)
        owner[y[inside], x[inside]] = index
        factors[y[inside], x[inside]] = np.stack([1 - s - t, s, t], axis=-1)[inside]
    return owner, factors


def read_image(path, mode="RGB"):
    return np.asarray(Image.open(path).convert(mode), dtype=float) / 255


def read_map_resized(path, size, mode="RGB"):
    picture = Image.open(path).convert(mode)
    if picture.size != (size, size):
        picture = picture.resize((size, size), Image.LANCZOS)
    return np.asarray(picture, dtype=float) / 255


def fill_outside(image, covered, nearest=None):
    rows, columns = nearest if nearest is not None else nearest_covered(covered)
    return image[rows, columns]


def nearest_covered(covered):
    return distance_transform_edt(~covered, return_distances=False, return_indices=True)


def adaptive_erode(mask, max_border):
    islands, count = cc_label(mask)
    if count == 0:
        return mask
    dist = distance_transform_edt(mask)
    keep = np.zeros_like(mask)
    for idx in range(1, count + 1):
        here = islands == idx
        peak = float(dist[here].max())
        margin = min(float(max_border), max(0.0, (peak - 1.5) * 0.5))
        keep |= here & (dist > margin)
    return keep


def load_base(path, covered):
    size = len(covered)
    picture = Image.open(path).convert("RGB")
    small = np.asarray(picture, dtype=float) / 255
    mask = np.asarray(Image.fromarray(covered).resize(picture.size, Image.NEAREST))
    clean = fill_outside(small, adaptive_erode(mask, BASE_BORDER))
    enlarged = Image.fromarray((clean * 255 + 0.5).astype(np.uint8)).resize((size, size), Image.LANCZOS)
    return np.asarray(enlarged, dtype=float)[covered] / 255


def shadow_color(image, style=None):
    """Deeper, hue-shifted version of each color; customizable via paint.json 'shadow_style'."""
    cfg = style or {}
    base_tint = np.array(cfg.get("tint", DEFAULT_SHADOW_TINT), dtype=float)
    pale_tint = np.array(cfg.get("pale_tint", DEFAULT_PALE_SHADOW_TINT), dtype=float)
    pale_lo, pale_hi = cfg.get("pale_range", DEFAULT_PALE_RANGE)
    gamma = float(cfg.get("gamma", DEFAULT_SHADOW_GAMMA))
    pale = smoothstep(pale_lo, pale_hi, image.mean(1, keepdims=True))
    tint = base_tint * (1 - pale) + pale_tint * pale
    return np.clip(image, 0.0, 1.0) ** gamma * tint


def remove_green(picture):
    rgb = picture[..., :3].copy()
    spill = rgb[..., 1] - np.maximum(rgb[..., 0], rgb[..., 2])
    rgb[..., 1] = np.minimum(rgb[..., 1], np.maximum(rgb[..., 0], rgb[..., 2]))
    return np.dstack([rgb, 1 - smoothstep(*GREEN_KEY, spill)])


def hsv_mask_share(rgb, color_range=None):
    """Extract a configurable HSV range (defaults to metallic gold when omitted)."""
    cfg = color_range or {}
    hue_lo, hue_hi = cfg.get("hue", DEFAULT_FOIL_HUE)
    sat_lo, sat_hi = cfg.get("saturation", DEFAULT_FOIL_SATURATION)
    val_lo, val_hi = cfg.get("value", DEFAULT_FOIL_VALUE)
    high, low = rgb.max(1), rgb.min(1)
    spread = np.maximum(high - low, 1e-6)
    r, g, b = rgb[:, 0], rgb[:, 1], rgb[:, 2]
    hue = np.where(
        high == r, ((g - b) / spread / 6.0) % 1.0,
        np.where(high == g, ((b - r) / spread + 2.0) / 6.0, ((r - g) / spread + 4.0) / 6.0),
    )
    inside = smoothstep(hue_lo - 0.015, hue_lo, hue) * (1 - smoothstep(hue_hi, hue_hi + 0.02, hue))
    return inside * smoothstep(sat_lo, sat_hi, spread / np.maximum(high, 1e-6)) * smoothstep(val_lo, val_hi, high)


def sample_picture(picture, columns, rows):
    height, width = picture.shape[:2]
    x, y = np.clip(columns * width - 0.5, 0, width - 1.001), np.clip(rows * height - 0.5, 0, height - 1.001)
    x0, y0 = x.astype(int), y.astype(int)
    fx, fy = (x - x0)[:, None], (y - y0)[:, None]
    return ((picture[y0, x0] * (1 - fx) + picture[y0, x0 + 1] * fx) * (1 - fy)
            + (picture[y0 + 1, x0] * (1 - fx) + picture[y0 + 1, x0 + 1] * fx) * fy)


def save(path, image):
    Image.fromarray((np.clip(image, 0, 1) * 255 + 0.5).astype(np.uint8)).save(path)


def slopes_to_unit_normal(slope_x, slope_y):
    normal = np.stack([-slope_x, -slope_y, np.ones_like(slope_x)], axis=-1)
    return normal / np.linalg.norm(normal, axis=-1, keepdims=True)


def blend_rnm(base, detail):
    t = base + np.array([0.0, 0.0, 1.0])
    u = detail * np.array([-1.0, -1.0, 1.0])
    dot = (t * u).sum(axis=-1, keepdims=True)
    tz = np.maximum(t[..., 2:3], 1e-5)
    combined = t * (dot / tz) - u
    length = np.linalg.norm(combined, axis=-1, keepdims=True)
    fallback = np.broadcast_to(np.array([0.0, 0.0, 1.0]), combined.shape).copy()
    return np.divide(combined, length, out=fallback, where=length > 1e-6)


def pack_unit_normal(unit_normal):
    return unit_normal * 0.5 + 0.5


def pack_normal(slope_x, slope_y):
    return pack_unit_normal(slopes_to_unit_normal(slope_x, slope_y))


def knit_normal():
    v, u = np.mgrid[0:KNIT_SIZE, 0:KNIT_SIZE] / KNIT_SIZE * KNIT_STITCHES
    leg = np.abs(u % 1 - 0.5) * 2
    yarn = np.abs((v + leg * 0.75) % 1 - 0.5) * 2
    height = np.sqrt(np.clip(1 - yarn**2, 0, 1)) * np.sqrt(np.clip(1 - (leg * 2 - 1) ** 2, 0, 1))
    height = gaussian_filter(height, 1.2, mode="wrap")
    across = (np.roll(height, -1, 1) - np.roll(height, 1, 1)) / 2
    down = (np.roll(height, -1, 0) - np.roll(height, 1, 0)) / 2
    return pack_normal(across * 6, -down * 6)


def write_guide(stem, color_img, covered, part, names):
    target = np.full(color_img.shape, GUIDE_BACKGROUND, dtype=np.uint8)
    target[covered] = (np.clip(color_img[covered], 0, 1) * 255 + 0.5).astype(np.uint8)
    Image.fromarray(target).save(stem + "_EditTarget.png")
    guide = np.full(color_img.shape, GUIDE_BACKGROUND, dtype=np.uint8)
    labels, rows_columns = np.full(covered.shape, -1), {}
    labels[covered] = part
    unique_parts = sorted(set(part.tolist()))
    palette = guide_palette(len(unique_parts))
    legend = {}
    for idx, number in enumerate(unique_parts):
        name, shade = palette[idx]
        guide[labels == number] = shade
        rows_columns[number] = np.nonzero(labels == number)
        legend[number] = name
    picture = Image.fromarray(guide)
    pen = ImageDraw.Draw(picture)
    try:
        font = ImageFont.load_default(max(12, len(covered) // 45))
    except TypeError:
        font = ImageFont.load_default()
    for number, (rows, columns) in rows_columns.items():
        if str(number) in names:
            pen.text((columns.mean(), rows.mean()), names[str(number)], fill=(0, 0, 0), font=font, anchor="mm")
    picture.save(stem + "_Guide.png")
    print("GUIDE", {names.get(str(n), n): c for n, c in legend.items()})


def check_art(path, stem, covered):
    outline = covered ^ binary_erosion(covered, iterations=max(len(covered) // 700, 1))
    art = np.array(Image.open(path).convert("RGB").resize(covered.shape[::-1], Image.LANCZOS))
    art[outline] = (0, 255, 0)
    Image.fromarray(art).save(stem + "_ArtCheck.png")
    print("ARTCHECK", stem + "_ArtCheck.png")


def tangent_frame(data, triangle, weight):
    def blend(name):
        value = (data[name][triangle] * weight).sum(1)
        length = np.linalg.norm(value, axis=1, keepdims=True)
        return np.divide(value, length, out=np.zeros_like(value), where=length > 1e-8)

    up, tangent = blend("shading_normal"), blend("tangent")
    side = np.cross(up, tangent) * data["tangent_sign"][triangle][:, :1]
    return up, tangent, side


def fold_slopes(data, triangle, weight, position, normal):
    folds = list(data["folds"])
    if not folds:
        zeros = np.zeros(len(position), dtype=float)
        return zeros, zeros
    up, tangent, side = tangent_frame(data, triangle, weight)
    target = folded_normals(position, normal, folds)
    height = np.maximum((target * up).sum(1), 0.2)
    return -(target * tangent).sum(1) / height, -(target * side).sum(1) / height


def resolve_optional_path(cli_path, json_key, paint, folder):
    raw = cli_path or paint.get(json_key)
    if not raw:
        return None
    return raw if os.path.isabs(raw) else os.path.join(folder, raw)


def build_outline_mask(paint, data, position, part):
    spec = paint.get("outline_mask")
    if not spec:
        return None
    mask = np.full(len(position), float(spec.get("default", 1.0)), dtype=float)
    for part_id, val in spec.get("parts", {}).items():
        mask[part == int(part_id)] = float(val)
    for entry in spec.get("curves", []):
        curve_key = "curve_" + entry["curve"]
        if curve_key not in data or len(data[curve_key]) == 0:
            continue
        width = float(entry["width"])
        soft = float(entry.get("soft", width * 0.5))
        dist = cKDTree(data[curve_key]).query(position, distance_upper_bound=(width + soft) * 1.1, workers=-1)[0]
        dist = np.where(np.isfinite(dist), dist, 1.0)
        band = 1 - smoothstep(width, width + soft, dist)
        target = float(entry.get("value", 0.25))
        mask = mask * (1 - band) + np.minimum(mask, target) * band
    return np.clip(mask, 0.0, 1.0)


def write_maps(options, data, paint, covered, triangle, weight, position, normal, part, shell, image, relief, foil,
               sky, contact, baked_normal_ts):
    stem = options.out[: -len("_Color.png")]
    size, nearest = len(covered), nearest_covered(covered)

    def spread(values):
        canvas = np.zeros((size, size) + values.shape[1:])
        canvas[covered] = values
        return fill_outside(canvas, covered, nearest)

    corners, chart = data["position"][triangle], data["uv"][triangle]
    area = np.linalg.norm(np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0]), axis=1)
    first, second = chart[:, 1] - chart[:, 0], chart[:, 2] - chart[:, 0]
    texel = np.sqrt(area / np.maximum(np.abs(first[:, 0] * second[:, 1] - first[:, 1] * second[:, 0]), 1e-12)) / size

    # Avoid double-layering procedural fold_field normals on top of real Stage 3-B Cycles baked normals.
    if baked_normal_ts is not None and not options.include_fold_normals:
        fold_x = np.zeros(len(position), dtype=float)
        fold_y = np.zeros(len(position), dtype=float)
    else:
        fold_x, fold_y = fold_slopes(data, triangle, weight, position, normal)

    bumps = spread(relief / 1000.0)
    down, across = np.gradient(bumps)
    on_shell = np.isin(part, shell)
    slope_x = across[covered] / texel + fold_x * on_shell
    slope_y = -down[covered] / texel + fold_y * on_shell
    detail_n = slopes_to_unit_normal(slope_x, slope_y)
    final_n = blend_rnm(baked_normal_ts, detail_n) if baked_normal_ts is not None else detail_n
    save(stem + "_Normal.png", spread(pack_unit_normal(final_n)))

    shadow_cfg = paint.get("shadow_style") or {}
    deeper = shadow_color(image, shadow_cfg)
    gray = deeper.mean(1, keepdims=True)
    sat = float(shadow_cfg.get("saturation", DEFAULT_SHADOW_SATURATION))
    save(stem + "_ShadowColor.png", spread(gray + (deeper - gray) * sat))

    border = 1 - (1 - OCCLUSION_FLOOR) * (1 - smoothstep(0.2, 0.75, sky)) * contact
    save(stem + "_AO.png", spread(np.repeat(border[:, None], 3, axis=1)))

    matcap_suffix = paint.get("matcap_suffix", "_Foil")
    save(stem + matcap_suffix + ".png", spread(np.repeat(foil[:, None], 3, axis=1)))
    written = ["Normal", "ShadowColor", "AO", matcap_suffix.lstrip("_")]

    if options.knit or paint.get("knit"):
        save(stem + "_Knit.png", knit_normal())
        written.append("Knit")

    outline = build_outline_mask(paint, data, position, part)
    if outline is not None:
        save(stem + "_OutlineWidthMask.png", spread(np.repeat(outline[:, None], 3, axis=1)))
        written.append("OutlineWidthMask")

    if options.pbr or paint.get("pbr"):
        pbr_cfg = paint.get("pbr") or {}
        rough = np.full(len(position), float(pbr_cfg.get("default_roughness", 0.75)), dtype=float)
        metal = np.full(len(position), float(pbr_cfg.get("default_metallic", 0.0)), dtype=float)
        for pid, vals in pbr_cfg.get("parts", {}).items():
            here = part == int(pid)
            if "roughness" in vals:
                rough[here] = float(vals["roughness"])
            if "metallic" in vals:
                metal[here] = float(vals["metallic"])
        # MatCap/metallic mask boosts metallic and tightens roughness if not overridden.
        metal = np.maximum(metal, foil * float(pbr_cfg.get("matcap_metallic", 0.9)))
        rough = np.minimum(rough, 1.0 - foil * (1.0 - float(pbr_cfg.get("matcap_roughness", 0.22))))
        save(stem + "_Roughness.png", spread(np.repeat(rough[:, None], 3, axis=1)))
        save(stem + "_Metallic.png", spread(np.repeat(metal[:, None], 3, axis=1)))
        written.extend(["Roughness", "Metallic"])

    print("MAPS", stem, "written", written, "matcap_mean", round(float(foil.mean()), 3))


def main():
    parser = argparse.ArgumentParser()
    for name in ("data", "paint", "out"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--size", type=int)
    parser.add_argument("--maps", action="store_true")
    parser.add_argument("--knit", action="store_true", help="Emit X_Knit.png during --maps (knit/jersey only)")
    parser.add_argument("--pbr", action="store_true", help="Emit X_Roughness.png and X_Metallic.png during --maps")
    parser.add_argument("--include-fold-normals", action="store_true",
                        help="Also blend fold_field slopes on top of --baked-normal (off by default)")
    parser.add_argument("--baked-normal", help="Stage 3-B Cycles baked tangent-space normal map")
    parser.add_argument("--baked-ao", help="Stage 3-B Cycles baked AO map")
    parser.add_argument("--guide", action="store_true")
    parser.add_argument("--check-art")
    options = parser.parse_args()
    if (options.maps or options.guide or options.check_art) and not options.out.endswith("_Color.png"):
        parser.error("--maps, --guide and --check-art need --out to end in _Color.png")
    folder = os.path.dirname(os.path.abspath(options.paint))
    data = np.load(options.data, allow_pickle=True)
    with open(options.paint, encoding="utf-8-sig") as file:
        paint = json.load(file)
    paint_texture(options, data, paint, folder, options.size or paint["size"], options.maps)


def paint_texture(options, data, paint, folder, size, maps):
    owner, factors = rasterize(data["uv"], size)
    covered = owner >= 0
    if options.check_art:
        check_art(options.check_art, options.out[: -len("_Color.png")], covered)
        return
    triangle, weight = owner[covered], factors[covered][..., None]
    position = (data["position"][triangle] * weight).sum(1)
    normal = (data["normal"][triangle] * weight).sum(1)
    n_len = np.linalg.norm(normal, axis=1, keepdims=True)
    normal = np.divide(normal, n_len, out=np.zeros_like(normal), where=n_len > 1e-8)
    sky = (data["occlusion"][triangle] * weight[..., 0]).sum(1)
    part = data["part"][triangle]
    light = np.array(paint["light"], float) / np.linalg.norm(paint["light"])
    shadow_cfg = paint.get("shadow_style") or {}
    matcap_color_cfg = paint.get("matcap_color_range") or {}

    baked_normal_path = resolve_optional_path(options.baked_normal, "baked_normal", paint, folder)
    baked_ao_path = resolve_optional_path(options.baked_ao, "baked_ao", paint, folder)
    baked_normal_ts = None
    if maps:
        stem = options.out[:-len("_Color.png")]
        matcap_suffix = paint.get("matcap_suffix", "_Foil")
        for source in (baked_normal_path, baked_ao_path):
            for suffix in ("_Normal.png", "_AO.png", "_ShadowColor.png", matcap_suffix + ".png",
                           "_Knit.png", "_OutlineWidthMask.png", "_Roughness.png", "_Metallic.png"):
                output = stem + suffix
                if source and os.path.exists(output) and os.path.samefile(source, output):
                    raise ValueError(f"Keep baked inputs separate from generated maps: {output}")
    if baked_normal_path:
        raw_n = read_map_resized(baked_normal_path, size, "RGB")[covered] * 2.0 - 1.0
        raw_len = np.linalg.norm(raw_n, axis=1, keepdims=True)
        baked_normal_ts = np.divide(raw_n, raw_len,
                                    out=np.broadcast_to([0.0, 0.0, 1.0], raw_n.shape).copy(), where=raw_len > 1e-6)
    if baked_ao_path:
        baked_ao_val = read_map_resized(baked_ao_path, size, "L")[covered]
        sky = np.minimum(sky, baked_ao_val)

    turned = np.zeros(len(position))
    if "base_image" not in paint:
        if baked_normal_ts is not None:
            up, tangent, side = tangent_frame(data, triangle, weight)
            world_baked = (baked_normal_ts[:, 0:1] * tangent
                           + baked_normal_ts[:, 1:2] * side
                           + baked_normal_ts[:, 2:3] * up)
            w_len = np.linalg.norm(world_baked, axis=1, keepdims=True)
            world_baked = np.divide(world_baked, w_len, out=up.copy(), where=w_len > 1e-6)
            turned += (world_baked - up) @ light
        folds = list(data["folds"])
        if folds and (baked_normal_ts is None or options.include_fold_normals):
            turned += (folded_normals(position, normal, folds) - normal) @ light

    shaded_parts = {int(n): paint["materials"][m].get("occlusion", 1.0) for n, m in paint["panels"].items()}
    contact = np.array([shaded_parts.get(int(p), 1.0) for p in part], dtype=float)
    occ_shade_lo, occ_shade_hi = sorted(paint["occlusion_shade"])
    occ_deep_lo, occ_deep_hi = sorted(paint["occlusion_deep"])
    shade = np.maximum(smoothstep(*paint["fold_shade"], -turned),
                       (1 - smoothstep(occ_shade_lo, occ_shade_hi, sky)) * contact)
    deep = np.maximum(smoothstep(*paint["fold_deep"], -turned),
                      (1 - smoothstep(occ_deep_lo, occ_deep_hi, sky)) * contact)
    bright = smoothstep(*paint["fold_light"], turned) * (1 - shade)
    image = np.zeros((len(position), 3))
    relief, foil = np.zeros(len(position)), np.zeros(len(position))
    if paint.get("matcap_parts"):
        foil[np.isin(part, paint["matcap_parts"])] = 1.0

    def blend(mask, target):
        image[:] = image + (color(target) - image) * mask[:, None]

    for number, name in paint["panels"].items():
        material, here = paint["materials"][name], part == int(number)
        if "base_image" in paint:
            continue
        blend(here * 1.0, material["base"])
        if "gradient" in material:
            fade = material["gradient"]
            blend(here * (1 - smoothstep(fade["low"], fade["high"], position[:, 2])) * fade["strength"], fade["color"])
        for mask, tone in ((bright, "light"), (shade, "shade"), (deep, "deep")):
            blend(here * mask, material[tone])

    if "base_image" in paint:
        image[:] = load_base(os.path.join(folder, paint["base_image"]), covered)
        image += (shadow_color(image, shadow_cfg) - image) * (0.55 * shade + 0.35 * deep)[:, None]

    def allowed(entry):
        return np.isin(part, entry["on"]) if "on" in entry else np.ones(len(part), bool)

    def stroke(entry, distance, travel_override=None):
        mask = 1 - smoothstep(entry["width"], entry["width"] + entry["soft"], np.abs(distance - entry.get("offset", 0)))
        if "dash" in entry:
            if travel_override is not None:
                travel = travel_override
            elif entry.get("axis", 0) == 2:
                # Compute actual local horizontal radius around curve/origin instead of hardcoding 0.12 m.
                origin_xy = np.array(entry.get("origin", [0.0, 0.0])[:2], dtype=float)
                rel = position[:, :2] - origin_xy
                radius = float(entry.get("dash_radius", max(float(np.median(np.linalg.norm(rel, axis=1))), 0.02)))
                travel = np.arctan2(rel[:, 0], rel[:, 1]) * radius
            else:
                # Project along the two axes perpendicular to the band axis for consistent metric dash length.
                axis_idx = int(entry.get("axis", 0))
                orth = np.delete(position, axis_idx, axis=1)
                travel = orth[:, 0] + orth[:, 1]
            wave = np.abs((travel / entry["dash"]) % 1 - 0.5)
            mask = mask * (1 - smoothstep(0.28, 0.36, wave))
        mask = mask * allowed(entry)
        blend(mask * entry["strength"], entry["color"])
        relief[:] += mask * entry.get("relief", 0)

    for entry in paint.get("ribs", []):
        around = np.delete(position - np.array(entry["origin"]), entry["axis"], axis=1)
        wave = np.cos(np.arctan2(around[:, 1], around[:, 0]) * entry["count"])
        blend(smoothstep(*RIB_SHARPNESS, wave) * entry["strength"] * allowed(entry), entry["color"])
        relief += -wave * entry.get("relief", 0) * allowed(entry)
    for entry in paint.get("lines", []):
        curve_key = "curve_" + entry["curve"]
        if curve_key not in data or len(data[curve_key]) == 0:
            continue
        pts = data[curve_key]
        reach = entry["width"] + entry["soft"] + entry.get("offset", 0)
        dist, nearest_idx = cKDTree(pts).query(position, distance_upper_bound=reach * 1.1, workers=-1)
        travel_override = None
        if "dash" in entry and len(pts) > 1:
            # Estimate local arc length along the curve from nearest sample index.
            seg = np.linalg.norm(np.diff(pts, axis=0), axis=1)
            arc = np.concatenate([[0.0], np.cumsum(seg)])
            safe_idx = np.clip(nearest_idx, 0, len(arc) - 1)
            travel_override = arc[safe_idx]
        stroke(entry, np.where(np.isfinite(dist), dist, 1.0), travel_override=travel_override)
    for entry in paint.get("bands", []):
        coordinate = position[:, entry["axis"]]
        stroke(entry, (np.abs(coordinate) if entry.get("mirror") else coordinate) - entry["center"])
    for entry in paint.get("decals", []):
        picture = read_image(os.path.join(folder, entry["image"]), "RGBA")
        if entry.get("key"):
            picture = remove_green(picture)
        if "uv" in entry:
            rows, columns = np.nonzero(covered)
            local = (np.c_[columns, rows] + 0.5) / size - np.array(entry["uv"])
            local = local / entry["size"] + 0.5
            facing = True
        else:
            local = (np.delete(position, entry["axis"], axis=1) - np.array(entry["center"])) / entry["size"] + 0.5
            local[:, 1] = 1 - local[:, 1]
            facing = normal[:, entry["axis"]] * entry["sign"] > 0
        inside = allowed(entry) & ((local > 0) & (local < 1)).all(1) & facing
        texel = sample_picture(picture, local[inside, 0], local[inside, 1])
        relief[inside] += texel[:, 3] * entry.get("relief", 0)
        if entry.get("matcap_mask"):
            foil[inside] = np.maximum(foil[inside], texel[:, 3])
        elif entry.get("foil"):
            foil[inside] = np.maximum(
                foil[inside] * (1 - texel[:, 3]),
                hsv_mask_share(texel[:, :3], entry.get("matcap_color_range") or matcap_color_cfg) * texel[:, 3],
            )
        shaded = texel[:, :3] * (1 - 0.16 * shade[inside, None])
        image[inside] += (shaded - image[inside]) * texel[:, 3:]

    default_shell = sorted(set(part.tolist()))
    if maps:
        write_maps(options, data, paint, covered, triangle, weight, position, normal, part,
                   paint.get("shell_parts", default_shell), image, relief, foil, sky, contact, baked_normal_ts)
        return
    canvas = np.zeros((size, size, 3))
    canvas[covered] = image
    if options.guide:
        write_guide(options.out[: -len("_Color.png")], canvas, covered, part, paint.get("names", {}))
    save(options.out, fill_outside(canvas, covered))
    print("PAINTED", options.out, size, "covered", round(float(covered.mean()), 3), "shade", round(float(shade.mean()), 3),
          "deep", round(float(deep.mean()), 3), "light", round(float(bright.mean()), 3))


if __name__ == "__main__":
    main()
