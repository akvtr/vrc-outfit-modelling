"""Height of designed folds at any point in space. Shared by sculpt_folds.py and paint_garment.py.

One function drives both the geometry and the painted shading, so they always agree.
A fold is a ridge along a traced line: it rises steeply on one side and falls gently on the other.
"""
import numpy as np

STEEP_SHARE = 0.4
CHUNK = 200000


def smoothstep(low, high, value):
    x = np.clip((value - low) / (high - low), 0, 1)
    return x * x * (3 - 2 * x)


def smooth_curve(points, steps=8):
    """Catmull-Rom through the given points, extended at both ends."""
    points = np.asarray(points, dtype=float)
    padded = np.vstack([2 * points[0] - points[1], points, 2 * points[-1] - points[-2]])
    curve = []
    for i in range(1, len(padded) - 2):
        a, b, c, d = padded[i - 1:i + 3]
        for t in np.arange(steps) / steps:
            curve.append(0.5 * (2 * b + (c - a) * t + (2 * a - 5 * b + 4 * c - d) * t**2 + (3 * b - a - 3 * c + d) * t**3))
    return np.array(curve + [points[-1]])


def one_fold(positions, fold):
    line, normals = fold["line"], fold["normals"]
    start, step = line[:-1], np.diff(line, axis=0)
    length = np.linalg.norm(step, axis=1)
    travelled = np.concatenate([[0], np.cumsum(length)])
    offset = positions[:, None] - start[None]
    along = np.clip((offset * step).sum(2) / length**2, 0, 1)
    gap = offset - along[..., None] * step
    distance = np.linalg.norm(gap, axis=2)
    nearest = distance.argmin(1)
    rows = np.arange(len(positions))
    across = np.cross(normals[:-1], step)
    across /= np.linalg.norm(across, axis=1, keepdims=True)
    side = np.sign((gap[rows, nearest] * across[nearest]).sum(1)) * fold["side"]
    u = distance[rows, nearest] * side / fold["width"]
    t = (travelled[nearest] + along[rows, nearest] * length[nearest]) / travelled[-1]
    profile = np.where(u < 0, smoothstep(-STEEP_SHARE, 0, u), 1 - smoothstep(0, 1, u))
    # A zero fade leaves the end open, for folds that run off a hem.
    begin, end = fold["fade"]
    taper = (smoothstep(0, begin, t) if begin else 1) * (1 - smoothstep(1 - end, 1, t) if end else 1)
    return fold["depth"] * profile * taper


def height(positions, folds):
    total = np.zeros(len(positions))
    for fold in folds:
        reach = fold["width"]
        low, high = fold["line"].min(0) - reach, fold["line"].max(0) + reach
        near = np.nonzero(((positions > low) & (positions < high)).all(1))[0]
        for chunk in np.array_split(near, len(near) // CHUNK + 1):
            if len(chunk):
                total[chunk] += one_fold(positions[chunk], fold)
    return total


def folded_normals(positions, normals, folds, epsilon=0.0015):
    """Surface normals after the folds, without needing a dense mesh."""
    helper = np.where(np.abs(normals[:, 2:3]) < 0.9, [[0.0, 0.0, 1.0]], [[1.0, 0.0, 0.0]])
    first = np.cross(helper, normals)
    first /= np.linalg.norm(first, axis=1, keepdims=True)
    second = np.cross(normals, first)
    result = normals.copy()
    for tangent in (first, second):
        slope = (height(positions + tangent * epsilon, folds) - height(positions - tangent * epsilon, folds)) / (2 * epsilon)
        result -= tangent * slope[:, None]
    return result / np.linalg.norm(result, axis=1, keepdims=True)
