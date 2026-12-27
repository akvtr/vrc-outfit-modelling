# /// script
# requires-python = ">=3.10"
# dependencies = ["numpy", "scipy", "pillow"]
# ///
"""Paint a cel-style texture set from the data exported by sculpt_folds.py.

uv run paint_garment.py --data paint.npz --paint paint.json --out Garment_Color.png [--size 1024] [--maps]
    [--guide] [--check-art generated.jpg] [--baked-normal Garment_Bake.png]

Everything is evaluated per texel in world space, so lines keep their width across UV seams.
paint.json (lengths in metres, colors as #RRGGBB; pairs are [begin, full] thresholds):
  "light": direction toward the painted light     "panels": {"uv_part": "material name"}
  "materials": {name: {base, shade, deep, light, gradient?: {low, high, color, strength},
                      occlusion?: 0-1}}
  "fold_shade" / "fold_deep" / "fold_light": how much a fold turns away from or toward the light
  "occlusion_shade" / "occlusion_deep": share of open sky, for armpits and under trims
  "lines": [{curve, width, soft, color, strength, offset?, dash?, on?}] at a distance from a curve.
           Curves are the names in design.json, or "0|10" for the border between two parts.
  "bands": [{on, axis, center, width, soft, color, strength, mirror?, dash?}] at a world coordinate
  "ribs": [{on, origin, axis, count, color, strength}] knit lines around an axis
  "decals": [{image, on, center, size, axis, sign}] images projected along an axis, or
            [{image, on, uv, size, key?, foil?, relief?}] placed flat on a panel: uv and size as shares
            of the texture, y down. "key": true removes a flat green background.
            "foil": true sends its gold areas to the foil mask.
  "base_image": hand-painted or generated texture in the same UV layout. It replaces the panel fill and
            painted folds; occlusion, lines, ribs, bands and decals still go on top, at full resolution.
Any line, band, rib or decal may carry "relief": millimetres raised (or sunk, if negative) in the normal map.

--guide also writes what an image model needs to repaint the garment: X_EditTarget.png, the texture on a
plain background, and X_Guide.png, one color per part. "names": {"0": "FRONT"} in paint.json labels them.
--check-art writes only X_ArtCheck.png, the generated picture with the true UV outlines in green.
--maps writes, instead of X_Color.png, the other textures OutfitCheck.cs assigns to lilToon. They can be
smaller than the color, so run both at once, for example 4096 for the color and 2048 for the maps:
  X_Normal (folds the mesh misses, seams, knit relief), X_ShadowColor (deeper, hue-shifted colors),
  X_AO (shadow border mask), X_Foil (metal print mask), X_Knit (tileable jersey detail normal)
--maps --baked-normal X_Bake.png uses a Blender tangent-space (+Y, Non-Color) RGB or RGBA PNG,
exactly --size square, baked onto the final UVs after mesh edits. Include all intended folds in
the high mesh. This replaces the procedural fold normals and reorients only the paint relief
over the bake. Keep the bake separate from the generated maps, especially X_Normal.png.
"""
import argparse
import json
import os
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy.ndimage import binary_erosion, distance_transform_edt, gaussian_filter
from scipy.spatial import cKDTree

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fold_field import folded_normals, smoothstep  # noqa: E402

RIB_SHARPNESS = (0.1, 0.7)
KNIT_SIZE = 512
KNIT_STITCHES = 16
BASE_BORDER = 4
GREEN_KEY = (0.12, 0.45)
SHADOW_TINT = (0.60, 0.46, 0.74)
PALE_SHADOW_TINT = (0.88, 0.76, 0.86)
PALE_RANGE = (0.45, 0.85)
SHADOW_GAMMA = 1.12
SHADOW_SATURATION = 1.25
GUIDE_BACKGROUND = (40, 40, 40)
GUIDE_COLORS = {"blue": (120, 160, 230), "green": (120, 210, 160), "yellow": (240, 200, 90), "pink": (235, 120, 150),
                "purple": (170, 130, 220), "orange": (240, 150, 80), "cyan": (110, 215, 230), "white": (235, 235, 235)}
OCCLUSION_FLOOR = 0.45
FOIL_HUE = (0.075, 0.165)
FOIL_SATURATION = (0.28, 0.42)
FOIL_VALUE = (0.45, 0.62)


def color(text):
    return np.array([int(text[i:i + 2], 16) for i in (1, 3, 5)], dtype=float) / 255


def rasterize(uv, size):
    """Triangle index and barycentric factors of every covered texel."""
    owner = np.full((size, size), -1, dtype=np.int32)
    factors = np.zeros((size, size, 3), dtype=np.float32)
    corners = np.concatenate(
        [uv[..., :1] * size - 0.5, (1 - uv[..., 1:]) * size - 0.5], axis=2)
    for index, (a, b, c) in enumerate(corners):
        low = np.maximum(np.floor(np.minimum(np.minimum(a, b), c)).astype(int), 0)
        high = np.minimum(np.ceil(np.maximum(np.maximum(a, b), c)).astype(int), size - 1)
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


def fill_outside(image, covered, nearest=None):
    """Extend colors past the UV borders, or mipmaps pull the background into the seams."""
    rows, columns = nearest if nearest is not None else nearest_covered(covered)
    return image[rows, columns]


def nearest_covered(covered):
    return distance_transform_edt(~covered, return_distances=False, return_indices=True)


def load_base(path, covered):
    size = len(covered)
    picture = Image.open(path).convert("RGB")
    small = np.asarray(picture, dtype=float) / 255
    mask = np.asarray(Image.fromarray(covered).resize(picture.size, Image.NEAREST))
    # Generated art bleeds a few pixels of background over the island borders.
    clean = fill_outside(small, binary_erosion(mask, iterations=BASE_BORDER))
    enlarged = Image.fromarray((clean * 255 + 0.5).astype(np.uint8)).resize((size, size), Image.LANCZOS)
    return np.asarray(enlarged, dtype=float)[covered] / 255


def shadow_color(image):
    """Deeper, hue-shifted version of each color. Pale cloth gets a lighter tint, or cream turns purple."""
    pale = smoothstep(*PALE_RANGE, image.mean(1, keepdims=True))
    tint = np.array(SHADOW_TINT) * (1 - pale) + np.array(PALE_SHADOW_TINT) * pale
    return image**SHADOW_GAMMA * tint


def remove_green(picture):
    rgb = picture[..., :3].copy()
    spill = rgb[..., 1] - np.maximum(rgb[..., 0], rgb[..., 2])
    rgb[..., 1] = np.minimum(rgb[..., 1], np.maximum(rgb[..., 0], rgb[..., 2]))
    return np.dstack([rgb, 1 - smoothstep(*GREEN_KEY, spill)])


def gold_share(rgb):
    high, low = rgb.max(1), rgb.min(1)
    spread = np.maximum(high - low, 1e-6)
    hue = np.where(high == rgb[:, 0], ((rgb[:, 1] - rgb[:, 2]) / spread / 6) % 1, 0.5)
    inside = smoothstep(FOIL_HUE[0] - 0.015, FOIL_HUE[0], hue) * (1 - smoothstep(FOIL_HUE[1], FOIL_HUE[1] + 0.02, hue))
    return inside * smoothstep(*FOIL_SATURATION, spread / np.maximum(high, 1e-6)) * smoothstep(*FOIL_VALUE, high)


def sample_picture(picture, columns, rows):
    """Bilinear lookup; coordinates are shares of the picture, y down."""
    height, width = picture.shape[:2]
    x, y = np.clip(columns * width - 0.5, 0, width - 1.001), np.clip(rows * height - 0.5, 0, height - 1.001)
    x0, y0 = x.astype(int), y.astype(int)
    fx, fy = (x - x0)[:, None], (y - y0)[:, None]
    return ((picture[y0, x0] * (1 - fx) + picture[y0, x0 + 1] * fx) * (1 - fy)
            + (picture[y0 + 1, x0] * (1 - fx) + picture[y0 + 1, x0 + 1] * fx) * fy)


def save(path, image):
    Image.fromarray((np.clip(image, 0, 1) * 255 + 0.5).astype(np.uint8)).save(path)


def pack_normal(slope_x, slope_y):
    normal = np.dstack([-slope_x, -slope_y, np.ones_like(slope_x)])
    return normal / np.linalg.norm(normal, axis=2, keepdims=True) * 0.5 + 0.5


def reorient_relief(path, covered, slope_x, slope_y):
    """Rotate tangent-space relief from +Z onto the baked normal at each covered texel."""
    with Image.open(path) as bake:
        if bake.format != "PNG" or bake.mode not in ("RGB", "RGBA") or bake.size != covered.shape[::-1]:
            raise ValueError(f"Expected an RGB/RGBA normal PNG at {len(covered)} x {len(covered)}: {path}")
        base = np.asarray(bake)[covered, :3].astype(np.float32) / 127.5 - 1
    invalid = base[:, 2] < -0.01
    if invalid.any():
        # A close fold may pick up the opposite surface even when most of the bake looks fine.
        y, x = np.unravel_index(np.flatnonzero(covered)[invalid.argmax()], covered.shape)
        raise ValueError(f"Bake contains {invalid.sum()} back-facing or empty texels inside UV islands. "
                         f"First pixel from top left: ({x}, {y}). Check cage and UVs.")
    base /= np.linalg.norm(base, axis=1, keepdims=True)
    # Reoriented normal mapping uses the shortest rotation from +Z to the base.
    # The detail vector is reflected in XY, so the two negated slopes become positive.
    base[:, 2] += 1
    detail = np.column_stack((slope_x, slope_y, np.ones_like(slope_x)))
    result = base * (np.sum(base * detail, axis=1) / base[:, 2])[:, None] - detail
    return result / np.linalg.norm(result, axis=1, keepdims=True) * 0.5 + 0.5


def knit_normal():
    """Interlocking V stitches of jersey; wraps at every border so it can be tiled."""
    v, u = np.mgrid[0:KNIT_SIZE, 0:KNIT_SIZE] / KNIT_SIZE * KNIT_STITCHES
    leg = np.abs(u % 1 - 0.5) * 2
    yarn = np.abs((v + leg * 0.75) % 1 - 0.5) * 2
    height = np.sqrt(np.clip(1 - yarn**2, 0, 1)) * np.sqrt(np.clip(1 - (leg * 2 - 1) ** 2, 0, 1))
    height = gaussian_filter(height, 1.2, mode="wrap")
    across = (np.roll(height, -1, 1) - np.roll(height, 1, 1)) / 2
    down = (np.roll(height, -1, 0) - np.roll(height, 1, 0)) / 2
    return pack_normal(across * 6, -down * 6)


def write_guide(stem, color, covered, part, names):
    """The two pictures an image model needs: what to repaint, and which island is which."""
    target = np.full(color.shape, GUIDE_BACKGROUND, dtype=np.uint8)
    target[covered] = (np.clip(color[covered], 0, 1) * 255 + 0.5).astype(np.uint8)
    Image.fromarray(target).save(stem + "_EditTarget.png")
    guide = np.full(color.shape, GUIDE_BACKGROUND, dtype=np.uint8)
    labels, rows_columns = np.full(covered.shape, -1), {}
    labels[covered] = part
    legend = {}
    for number, (name, shade) in zip(sorted(set(part.tolist())), GUIDE_COLORS.items()):
        guide[labels == number] = shade
        rows_columns[number] = np.nonzero(labels == number)
        legend[number] = name
    picture = Image.fromarray(guide)
    pen, font = ImageDraw.Draw(picture), ImageFont.load_default(len(covered) // 45)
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


def fold_slopes(data, triangle, weight, position, normal):
    """Tilt of the designed folds measured against the normals the game mesh really has."""
    def blend(name):
        value = (data[name][triangle] * weight).sum(1)
        return value / np.linalg.norm(value, axis=1, keepdims=True)

    up, tangent = blend("shading_normal"), blend("tangent")
    side = np.cross(up, tangent) * data["tangent_sign"][triangle][:, :1]
    target = folded_normals(position, normal, list(data["folds"]))
    height = np.maximum((target * up).sum(1), 0.2)
    return -(target * tangent).sum(1) / height, -(target * side).sum(1) / height


def write_maps(options, data, covered, triangle, weight, position, normal, part, shell, image, relief, foil, sky, contact):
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
    bumps = spread(relief / 1000)
    down, across = np.gradient(bumps)
    slope_x = across[covered] / texel
    slope_y = -down[covered] / texel
    if options.baked_normal:
        normals = spread(reorient_relief(options.baked_normal, covered, slope_x, slope_y))
    else:
        fold_x, fold_y = fold_slopes(data, triangle, weight, position, normal)
        on_shell = np.isin(part, shell)
        normals = pack_normal(spread(slope_x + fold_x * on_shell), spread(slope_y + fold_y * on_shell))
    save(stem + "_Normal.png", normals)
    del normals
    deeper = shadow_color(image)
    gray = deeper.mean(1, keepdims=True)
    save(stem + "_ShadowColor.png", spread(gray + (deeper - gray) * SHADOW_SATURATION))
    border = 1 - (1 - OCCLUSION_FLOOR) * (1 - smoothstep(0.2, 0.75, sky)) * contact
    save(stem + "_AO.png", spread(np.repeat(border[:, None], 3, axis=1)))
    save(stem + "_Foil.png", spread(np.repeat(foil[:, None], 3, axis=1)))
    save(stem + "_Knit.png", knit_normal())
    print("MAPS", stem, "foil", round(float(foil.mean()), 3))


def main():
    parser = argparse.ArgumentParser()
    for name in ("data", "paint", "out"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--size", type=int)
    parser.add_argument("--maps", action="store_true")
    parser.add_argument("--baked-normal", help="tangent-space +Y bake to combine with paint relief in --maps")
    parser.add_argument("--guide", action="store_true")
    parser.add_argument("--check-art")
    options = parser.parse_args()
    if (options.maps or options.guide or options.check_art) and not options.out.endswith("_Color.png"):
        parser.error("--maps, --guide and --check-art need --out to end in _Color.png")
    if options.baked_normal:
        if not options.maps or options.check_art:
            parser.error("--baked-normal requires --maps without --check-art")
        stem = options.out[:-len("_Color.png")]
        for suffix in ("Normal", "ShadowColor", "AO", "Foil", "Knit"):
            output = f"{stem}_{suffix}.png"
            if os.path.exists(output) and os.path.samefile(options.baked_normal, output):
                parser.error(f"--baked-normal would be overwritten by {output}")
    folder = os.path.dirname(os.path.abspath(options.paint))
    # The file holds fold records as objects; only load data you exported yourself.
    data = np.load(options.data, allow_pickle=True)
    with open(options.paint, encoding="utf-8") as file:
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
    normal /= np.linalg.norm(normal, axis=1, keepdims=True)
    sky = (data["occlusion"][triangle] * weight[..., 0]).sum(1)
    part = data["part"][triangle]
    light = np.array(paint["light"], float) / np.linalg.norm(paint["light"])
    # Only the change caused by folds is painted; the shader lights the overall form.
    turned = np.zeros(len(position))
    if "base_image" not in paint:
        turned = (folded_normals(position, normal, list(data["folds"])) - normal) @ light

    shaded_parts = {int(n): paint["materials"][m].get("occlusion", 1) for n, m in paint["panels"].items()}
    reach = np.array([shaded_parts[p] for p in range(int(part.max()) + 1) if p in shaded_parts])
    contact = reach[np.searchsorted(sorted(shaded_parts), part)]
    shade = np.maximum(smoothstep(*paint["fold_shade"], -turned),
                       (1 - smoothstep(*paint["occlusion_shade"][::-1], sky)) * contact)
    deep = np.maximum(smoothstep(*paint["fold_deep"], -turned),
                      (1 - smoothstep(*paint["occlusion_deep"][::-1], sky)) * contact)
    bright = smoothstep(*paint["fold_light"], turned) * (1 - shade)
    image = np.zeros((len(position), 3))
    relief, foil = np.zeros(len(position)), np.zeros(len(position))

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
        image += (shadow_color(image) - image) * (0.55 * shade + 0.35 * deep)[:, None]

    def allowed(entry):
        return np.isin(part, entry["on"]) if "on" in entry else np.ones(len(part), bool)

    def stroke(entry, distance):
        mask = 1 - smoothstep(entry["width"], entry["width"] + entry["soft"], np.abs(distance - entry.get("offset", 0)))
        if "dash" in entry:
            travel = position @ np.array([1.0, 1.0, 1.0]) if entry.get("axis", 0) != 2 else (
                np.arctan2(position[:, 0], position[:, 1]) * 0.12)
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
        reach = entry["width"] + entry["soft"] + entry.get("offset", 0)
        distance = cKDTree(data["curve_" + entry["curve"]]).query(position, distance_upper_bound=reach * 1.1, workers=8)[0]
        stroke(entry, np.where(np.isfinite(distance), distance, 1))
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
        if entry.get("foil"):
            foil[inside] = np.maximum(foil[inside] * (1 - texel[:, 3]), gold_share(texel[:, :3]) * texel[:, 3])
        # Keep the painted shading visible on the print.
        shaded = texel[:, :3] * (1 - 0.16 * shade[inside, None])
        image[inside] += (shaded - image[inside]) * texel[:, 3:]

    if maps:
        write_maps(options, data, covered, triangle, weight, position, normal, part,
                   paint.get("shell_parts", [0, 1]), image, relief, foil, sky, contact)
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
