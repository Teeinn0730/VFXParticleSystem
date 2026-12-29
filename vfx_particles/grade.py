# SPDX-License-Identifier: GPL-3.0-or-later
"""Turns the measured frames into colors. Only numpy, so it is quick enough to follow a slider.

A measured cell has the light on the smoke in R, fire in G, surrounding light in B and the opacity of the smoke
in A, everything premultiplied and linear. Row 0 is at the top.
"""

import json
import os
from collections import namedtuple

import bpy
import numpy as np

Cells = namedtuple("Cells", "data peaks info")  # data: (cell, y, x, 4) half floats
_FIRE = [(0.0, (0, 0, 0)), (0.12, (0.10, 0.006, 0.001)), (0.35, (0.75, 0.09, 0.008)), (0.65, (1.0, 0.42, 0.05)), (1.0, (1.0, 0.92, 0.55))]
_BASE = {"smoke_color": (0.4, 0.4, 0.4), "light_color": (1.0, 0.95, 0.88), "light_strength": 1.0, "ambient_color": (0.6, 0.75, 1.0),
         "ambient_strength": 0.3, "smoke_contrast": 1.4, "opacity": 1.0, "fire_intensity": 1.0, "fire_contrast": 1.0, "glow": 0.25,
         "glow_size": 0.05, "exposure": 0.0, "saturation": 1.0, "hue": 0.0}
LOOKS = {
    'NATURAL': {"name": "Natural Fire", "ramp": _FIRE},
    'DARK': {"name": "Oily Explosion", "ramp": _FIRE, "smoke_color": (0.07, 0.06, 0.055), "smoke_contrast": 1.6, "opacity": 1.5,
             "fire_contrast": 1.4, "ambient_strength": 0.6},
    'WHITE': {"name": "White Smoke", "ramp": _FIRE, "smoke_color": (0.85, 0.87, 0.9), "ambient_strength": 0.5},
    'MAGIC': {"name": "Blue Magic", "smoke_color": (0.05, 0.1, 0.3), "light_color": (0.6, 0.8, 1.0), "glow": 0.6,
              "ramp": [(0.0, (0, 0, 0)), (0.15, (0.01, 0.02, 0.16)), (0.45, (0.02, 0.22, 0.9)), (0.75, (0.12, 0.75, 1.0)), (1.0, (0.85, 1.0, 1.0))]},
    'TOXIC': {"name": "Toxic Green", "smoke_color": (0.08, 0.2, 0.04), "ambient_color": (0.5, 1.0, 0.6), "glow": 0.5,
              "ramp": [(0.0, (0, 0, 0)), (0.15, (0.005, 0.07, 0.005)), (0.45, (0.06, 0.5, 0.01)), (0.75, (0.45, 1.0, 0.05)), (1.0, (0.95, 1.0, 0.6))]},
    'SHADOW': {"name": "Purple Shadow", "smoke_color": (0.06, 0.02, 0.1), "ambient_color": (0.7, 0.5, 1.0), "glow": 0.5, "opacity": 1.4,
               "ramp": [(0.0, (0, 0, 0)), (0.15, (0.05, 0.004, 0.12)), (0.45, (0.4, 0.03, 0.8)), (0.75, (0.95, 0.2, 0.9)), (1.0, (1.0, 0.85, 1.0))]},
}


def apply_look(settings, key):
    from . import effect
    look = LOOKS[key]
    for name, value in _BASE.items():
        setattr(settings, name, look.get(name, value))
    ramp = effect.ramp_node(settings, create=True).color_ramp
    ramp.color_mode, ramp.interpolation = 'RGB', 'LINEAR'
    while len(ramp.elements) > 1:
        ramp.elements.remove(ramp.elements[-1])
    ramp.elements[0].position, ramp.elements[0].color = look["ramp"][0][0], (*look["ramp"][0][1], 1)
    for place, color in look["ramp"][1:]:
        ramp.elements.new(place).color = (*color, 1)
    settings.look_ready = True


def snapshot(s):
    """All settings as plain values: hashable to notice changes, and safe to keep."""
    from . import effect
    node = effect.ramp_node(s)
    out = {k: tuple(getattr(s, k)) if k.endswith("_color") else getattr(s, k) for k in _BASE}
    out["fade_in"], out["fade_out"] = s.fade_in, s.fade_out
    if node:
        ramp = node.color_ramp
        out["ramp"] = (ramp.color_mode, ramp.interpolation, ramp.hue_interpolation,
                       tuple((e.position, tuple(e.color)) for e in ramp.elements))
        out["table"] = tuple(tuple(ramp.evaluate(i / 255)[:3]) for i in range(256))
    else:
        out["ramp"], out["table"] = None, tuple((i / 255,) * 3 for i in range(256))
    return out


def load(folder):
    """A generator: yields the share done, returns all rendered cells and the brightest values of each measurement."""
    with open(os.path.join(folder, "info.json"), encoding="utf-8") as f:
        info = json.load(f)
    size = info["pixels"]
    data = np.empty((info["frames"], size, size, 4), np.float16)
    buffer = np.empty(size * size * 4, np.float32)
    for i in range(info["frames"]):
        path = os.path.join(folder, f"cell_{i:04}.exr")
        try:
            image = bpy.data.images.load(path)
        except RuntimeError as ex:
            raise OSError(f"{path} is missing. Render the cells again") from ex
        try:
            image.colorspace_settings.name = 'Non-Color'
            image.alpha_mode = 'CHANNEL_PACKED'
            if tuple(image.size) != (size, size):
                raise OSError(f"{image.filepath} cannot be read")
            image.pixels.foreach_get(buffer)
        finally:
            bpy.data.images.remove(image)
        data[i] = np.clip(np.nan_to_num(buffer), 0, 60000).reshape(size, size, 4)[::-1]
        yield (i + 1) / info["frames"] * 0.7
    return Cells(data, (yield from _peaks(data)), info)


def _peaks(data):
    """Close to the maximum, but not led astray by single bright pixels."""
    light, ambient, fire = [], [], []
    for i, cell in enumerate(data):
        cell = cell.astype(np.float32)
        solid = cell[..., 3] > 0.1
        light.append(cell[..., 0][solid] / cell[..., 3][solid])
        ambient.append(cell[..., 2][solid] / cell[..., 3][solid])
        fire.append(cell[..., 1].ravel())
        yield 0.7 + (i + 1) / len(data) * 0.2
    out = []
    for values in (light, fire, ambient):
        values = np.concatenate(values)
        values = values[values > (values.max() if len(values) else 0) * 0.02]
        out.append(float(np.percentile(values, 99.0)) if len(values) else 1.0)
        yield 0.9 + len(out) / 30
    # Without any fire its channel only holds traces from denoising, which must not be blown up.
    return max(out[0], 1e-4), max(out[1], 0.05), max(out[2], 1e-4)


def blur(image, radius):
    """Three box blurs in each direction, close to a Gaussian. (y, x, channels)"""
    radius = max(int(round(radius)), 1)
    for axis in (0, 1):
        for _ in range(3):
            pad = [(0, 0)] * image.ndim
            pad[axis] = (radius + 1, radius)
            total = np.cumsum(np.pad(image, pad), axis=axis, dtype=np.float64)
            n = total.shape[axis]
            image = ((np.take(total, range(2 * radius + 1, n), axis) - np.take(total, range(n - 2 * radius - 1), axis))
                     / (2 * radius + 1)).astype(np.float32)
    return image


def fade(p, index, count):
    out = 1.0
    if p["fade_in"]:
        out = min(out, index / p["fade_in"])
    if p["fade_out"]:
        out = min(out, (count - 1 - index) / p["fade_out"])
    return out


def _turn_hue(color, angle):
    cos, sin = np.cos(angle), np.sin(angle) / np.sqrt(3)
    a, b, c = cos + (1 - cos) / 3, (1 - cos) / 3 - sin, (1 - cos) / 3 + sin
    return color @ np.array([[a, b, c], [c, a, b], [b, c, a]], np.float32).T


def color_cell(cell, peaks, p, fade=1.0):
    """(premultiplied linear color, coverage) of one cell."""
    cell = cell.astype(np.float32)
    alpha = cell[..., 3].clip(0, 1)
    safe = np.maximum(alpha, 1e-3)
    light = (cell[..., 0] / safe / peaks[0]).clip(0, 2) ** p["smoke_contrast"]
    ambient = (cell[..., 2] / safe / peaks[2]).clip(0, 2) ** p["smoke_contrast"]
    # Opacity acts on the thickness of the smoke, so thin parts react and nothing exceeds 1.
    alpha = 1 - (1 - alpha.clip(0, 0.9999)) ** p["opacity"]
    lit = (light[..., None] * np.float32(p["light_color"]) * p["light_strength"]
           + ambient[..., None] * np.float32(p["ambient_color"]) * p["ambient_strength"])
    smoke = lit * np.float32(p["smoke_color"]) * alpha[..., None]

    heat = ((cell[..., 1] / peaks[1] * p["fire_intensity"]) ** p["fire_contrast"]).clip(0, 1)
    table, steps = np.float32(p["table"]), np.linspace(0, 1, len(p["table"]), dtype=np.float32)
    fire = np.stack([np.interp(heat, steps, table[:, i]) for i in range(3)], axis=-1).astype(np.float32)
    # A ramp that does not start at black must not fill the empty parts of the cell.
    fire *= (heat / 0.01).clip(0, 1)[..., None]
    if p["glow"] > 0:
        size = len(cell)
        edge = np.minimum(np.arange(size), np.arange(size)[::-1]) / (size * 0.06)
        edge = edge.clip(0, 1).astype(np.float32)  # the halo ends before the cell does
        fire = fire + blur(fire, size * p["glow_size"] / 2) * p["glow"] * (edge[:, None] * edge)[..., None]

    color = (smoke + fire) * 2.0 ** p["exposure"]
    cover = 1 - (1 - alpha) * (1 - (fire * 2.0 ** p["exposure"]).max(-1).clip(0, 1))
    if p["hue"]:
        color = _turn_hue(color, p["hue"])
    if p["saturation"] != 1:
        gray = color @ np.float32((0.2126, 0.7152, 0.0722))
        color = gray[..., None] + (color - gray[..., None]) * p["saturation"]
    return color.clip(0, None) * fade, cover * fade


def spread(color, weight):
    """Continue premultiplied colors into the empty surroundings, so filtering does not pull in black. Returns straight color."""
    out = np.where(weight[..., None] > 1 / 255, color / np.maximum(weight, 1e-6)[..., None], 0)
    empty = weight <= 1 / 255
    for radius in (2, 8, 32):
        if not empty.any() or empty.all():
            break
        near = blur(weight[..., None], radius)[..., 0]
        found = empty & (near > 1e-5)
        out[found] = (blur(color, radius)[found] / near[found][:, None])
        empty &= ~found
    return out


def to_srgb(linear):
    linear = linear.clip(0, 1)
    return np.where(linear <= 0.0031308, linear * 12.92, 1.055 * linear ** (1 / 2.4) - 0.055)


def color_pixels(cell, peaks, p, fade, premultiplied=False):
    """Finished 8 bit pixels of a cell."""
    color, cover = color_cell(cell, peaks, p, fade)
    if not premultiplied:
        color = spread(color, cover)
    return _bytes(np.dstack([to_srgb(color), cover]))


def data_pixels(cell, peaks, fade):
    """The measurements as 8 bit pixels: R light, G fire, B ambient (as square roots), A opacity."""
    cell = cell.astype(np.float32)
    alpha = cell[..., 3].clip(0, 1)
    light = spread(cell[..., (0, 2)], alpha) / np.float32((peaks[0], peaks[2]))
    fire = cell[..., 1] / peaks[1] * fade
    rgb = np.sqrt(np.stack([light[..., 0], fire, light[..., 1]], axis=-1).clip(0, 1))
    return _bytes(np.dstack([rgb, alpha * fade]))


def _bytes(values):
    return (values.clip(0, 1) * 255 + 0.5).astype(np.uint8)
