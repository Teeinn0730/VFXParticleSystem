# SPDX-License-Identifier: GPL-3.0-or-later
"""Motion vectors between the cells, for engines that blend flipbook frames by moving them (FlipBook_MotionVectors in Unreal).

They are measured from the pictures (optical flow), not taken from the fluid: what counts is that a cell moved along its
vectors lands on the next cell. All vectors here are (x, y) in cells, x to the right and y DOWN, per cell of the flipbook.

Unreal shows   cell_i(uv - phase * v_i(uv))   blended with   cell_i+1(uv + (1 - phase) * v_i+1(uv)).
So the vectors of a cell have to fit both the step out of it and the step into it.
"""

import numpy as np

from .grade import blur

SIZE = 128  # vectors are smooth, so more pixels per cell only cost time and memory


def features(cell, peaks):
    """What is tracked: opacity, light on the smoke and fire. Independent of the colors chosen later."""
    cell = cell.astype(np.float32)
    out = np.dstack([cell[..., 3].clip(0, 1), np.sqrt((cell[..., 0] / peaks[0]).clip(0, 1)), np.sqrt((cell[..., 1] / peaks[1]).clip(0, 1))])
    while len(out) > SIZE:
        out = _half(out)
    return out


def _half(image):
    return (image[::2, ::2] + image[1::2, ::2] + image[::2, 1::2] + image[1::2, 1::2]) / 4


def _double(image):
    """Twice the size, bilinear, pixel centers in place."""
    n = len(image)
    place = ((np.arange(2 * n) + 0.5) / 2 - 0.5).clip(0, n - 1)
    low = np.minimum(place.astype(int), n - 2)
    part = (place - low).astype(np.float32)
    image = image[low] * (1 - part)[:, None, None] + image[low + 1] * part[:, None, None]
    return image[:, low] * (1 - part)[None, :, None] + image[:, low + 1] * part[None, :, None]


def sample(image, x, y):
    """Bilinear, in pixels, clamped to the border."""
    height, width = image.shape[:2]
    x, y = x.clip(0, width - 1), y.clip(0, height - 1)
    x0, y0 = np.minimum(x.astype(np.int32), width - 2), np.minimum(y.astype(np.int32), height - 2)
    fx, fy = (x - x0).astype(np.float32)[..., None], (y - y0).astype(np.float32)[..., None]
    flat, at = image.reshape(-1, image.shape[2]), y0 * width + x0
    return ((flat[at] * (1 - fx) + flat[at + 1] * fx) * (1 - fy) + (flat[at + width] * (1 - fx) + flat[at + width + 1] * fx) * fy)


def _pyramid(image):
    out = [image]
    while len(out[-1]) >= 16 and len(out[-1]) % 2 == 0:
        out.append(_half(out[-1]))
    return out


def flow(first, second, rounds=4, window=3, firm=0.03):
    """Vectors v in pixels with second(x + v) = first(x). Lucas-Kanade from coarse to fine; `first` and `second` are pyramids."""
    v = np.zeros((*first[-1].shape[:2], 2), np.float32)
    for a, b in zip(reversed(first), reversed(second)):
        if len(v) != len(a):
            v = _double(v) * 2
        n = len(a)
        y, x = np.mgrid[:n, :n].astype(np.float32)
        ay, ax = np.gradient(a, axis=(0, 1))
        for _ in range(rounds):
            moved = sample(b, x + v[..., 0], y + v[..., 1])
            by, bx = np.gradient(moved, axis=(0, 1))
            gx, gy, d = (ax + bx) / 2, (ay + by) / 2, a - moved
            sums = np.stack([(gx * gx).sum(-1), (gx * gy).sum(-1), (gy * gy).sum(-1), (gx * d).sum(-1), (gy * d).sum(-1)], -1)
            xx, xy, yy, xd, yd = np.moveaxis(blur(sums, window), -1, 0)
            xx, yy = xx + firm, yy + firm
            det = xx * yy - xy * xy
            step = np.stack([(yy * xd - xy * yd) / det, (xx * yd - xy * xd) / det], -1)
            v = v + step.clip(-1.5, 1.5)
            # Places without any structure follow their surroundings, also just outside of the smoke.
            trust = ((xx + yy) / (xx + yy + 20 * firm))[..., None] ** 2 + 1e-4
            v = blur(v * trust, 1) / blur(trust, 1)
    return v


def _misfit(first, second, v):
    """How much the cells still differ after moving, smoothed."""
    n = len(first)
    y, x = np.mgrid[:n, :n].astype(np.float32)
    return blur(((sample(second, x + v[..., 0], y + v[..., 1]) - first) ** 2).sum(-1, keepdims=True), 3)


def vectors(cells):
    """Yields (index, vectors in cells) for each cell in order."""
    count, before, back = len(cells.data), None, None
    now = _pyramid(features(cells.data[0], cells.peaks))
    for i in range(count):
        size = len(now[0])
        after = _pyramid(features(cells.data[i + 1], cells.peaks)) if i + 1 < count else None
        total, weights = np.zeros((size, size, 2), np.float32), 0
        for other, sign in ((after, 1), (before, -1)):
            if other:  # the direction that explains the pictures better counts more
                v = flow(now, other)
                weight = 1 / (_misfit(now[0], other[0], v) + 1e-3)
                total, weights = total + v * weight * sign, weights + weight
        yield i, total / np.maximum(weights, 1e-9) / size
        before, now = now, after


def strength(all_vectors):
    """The Motion Vector Intensity that makes the most of 8 bits."""
    return max(float(np.ceil(max(abs(v).max() for v in all_vectors) * 1e4) / 1e4), 0.001)


def encode(v, intensity):
    """8 bit pixels: R to the right, G up, 0.5 is no motion."""
    out = np.full((*v.shape[:2], 4), 255, np.uint8)
    out[..., 0] = (v[..., 0] / intensity * 127.5 + 127.5).round().clip(0, 255)
    out[..., 1] = (-v[..., 1] / intensity * 127.5 + 127.5).round().clip(0, 255)
    out[..., 2] = 0
    return out


def blend(current, following, vectors_current, vectors_following, phase):
    """What Unreal's FlipBook_MotionVectors makes of two cells. The vectors are in cells and may be smaller than them."""
    n, m = len(current), len(vectors_current)
    y, x = np.mgrid[:n, :n].astype(np.float32)
    at = ((x + 0.5) * m / n - 0.5, (y + 0.5) * m / n - 0.5)
    a, b = (sample(v, *at) * n for v in (vectors_current, vectors_following))
    first = sample(current, x - phase * a[..., 0], y - phase * a[..., 1])
    second = sample(following, x + (1 - phase) * b[..., 0], y + (1 - phase) * b[..., 1])
    return first * (1 - phase) + second * phase
