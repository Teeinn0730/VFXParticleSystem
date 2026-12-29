# SPDX-License-Identifier: GPL-3.0-or-later
"""Puts the cells together and writes the flipbooks. Cells run left to right, then top to bottom."""

import json
import os
import struct
import zlib

import numpy as np

from . import grade, motion


def write_png(path, pixels, srgb):
    """8 bit RGBA, row 0 at the top. Written here so that color below alpha 0 is kept untouched."""
    height, width = pixels.shape[:2]

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    # Rows as differences to the row above compress far better than plain values.
    rows = np.zeros((height, 1 + width * 4), np.uint8)
    flat = pixels.reshape(height, -1)
    rows[0, 1:] = flat[0]
    rows[1:, 0] = 2
    rows[1:, 1:] = flat[1:] - flat[:-1]
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
                + (chunk(b"sRGB", b"\0") if srgb else b"") + chunk(b"IDAT", zlib.compress(rows.tobytes(), 6)) + chunk(b"IEND", b""))


def assemble(cells, columns, rows):
    size = cells[0].shape[0]
    sheet = np.zeros((rows * size, columns * size, 4), np.uint8)
    for i, cell in enumerate(cells):
        y, x = i // columns * size, i % columns * size
        sheet[y:y + size, x:x + size] = cell
    return sheet


def crowded(cells, p):
    """Cells whose smoke or fire is cut off by the border."""
    out = []
    for i, cell in enumerate(cells.data):
        edge = np.concatenate([cell[0], cell[-1], cell[:, 0], cell[:, -1]]).astype(np.float32)
        if grade.fade(p, i, len(cells.data)) > 0 and max(edge[:, 3].max(), edge[:, 1].max() / cells.peaks[1]) > 0.05:
            out.append(i + 1)
    return out


def write(s, cells, folder, name, files):
    """Write everything that is switched on and put the file names into `files`.

    A generator that yields the share done, so the interface stays alive. All settings are read before the first
    step, and nothing is written until every cell is graded: closing it early leaves earlier files as they were.
    """
    p, count = grade.snapshot(s), len(cells.data)
    columns, rows, alpha_mode = s.columns, s.rows, s.alpha_mode
    save_color, save_data, save_motion, save_frames = s.save_color, s.save_data, s.save_motion, s.save_frames
    fades = [grade.fade(p, i, count) for i in range(count)]
    premultiplied = alpha_mode == 'PREMULTIPLIED'
    size = cells.info["pixels"]
    # Writing a sheet takes about as long as grading a few cells, and measuring motion as long as grading two.
    total = count * (bool(save_color or save_frames) + save_data + 2 * save_motion) + 10
    colored, measured, moving, done, intensity = [], [], [], 0, None
    for wanted, out, pixels in ((save_color or save_frames, colored, lambda c, f: grade.color_pixels(c, cells.peaks, p, f, premultiplied)),
                                (save_data, measured, lambda c, f: grade.data_pixels(c, cells.peaks, f))):
        for cell, fade in zip(cells.data, fades) if wanted else ():
            out.append(pixels(cell, fade))
            done += 1
            yield done / total
    for _, v in motion.vectors(cells) if save_motion else ():
        moving.append(v)
        done += 2
        yield done / total
    os.makedirs(folder, exist_ok=True)
    if colored:
        if save_color:
            files["color"] = f"{name}_{columns}x{rows}.png"
            write_png(os.path.join(folder, files["color"]), assemble(colored, columns, rows), True)
            yield (done + 5) / total
        if save_frames:
            files["frames"] = f"{name}_frames"
            os.makedirs(os.path.join(folder, files["frames"]), exist_ok=True)
            for i, cell in enumerate(colored):
                write_png(os.path.join(folder, files["frames"], f"{name}_{i + 1:04}.png"), cell, True)
    if save_data:
        files["data"] = f"{name}_{columns}x{rows}_data.png"
        write_png(os.path.join(folder, files["data"]), assemble(measured, columns, rows), False)
    if save_motion:
        intensity = motion.strength(moving)
        files["motion"] = f"{name}_{columns}x{rows}_motion.png"
        write_png(os.path.join(folder, files["motion"]), assemble([motion.encode(v, intensity) for v in moving], columns, rows), False)
    look = {k: v for k, v in p.items() if k not in {"ramp", "table"}}
    look["fire_ramp"] = [list(p["table"][i]) for i in range(0, 256, 17)]  # 16 even steps, linear
    info = {"version": 1, "columns": columns, "rows": rows, "frames": count, "fps": cells.info["fps"], "cellSize": size,
            "order": "left to right, top to bottom", "alpha": alpha_mode.lower(), "files": files,
            "data": {"r": "light", "g": "fire", "b": "ambient", "a": "smoke opacity", "rgbEncoding": "sqrt", "colorSpace": "linear"},
            "motion": {"r": "right", "g": "up", "zero": 0.5, "intensity": intensity, "unit": "cells", "colorSpace": "linear"}
                      if save_motion else None,
            "worldSize": cells.info["width"] if cells.info["ortho"] else None,
            "emitterInCell": [0.5 + v / cells.info["width"] for v in cells.info["emitter"]] if cells.info["ortho"] else None,
            "look": look}
    files["info"] = f"{name}_flipbook.json"
    with open(os.path.join(folder, files["info"]), "w", encoding="utf-8") as f:
        json.dump(info, f, indent=2)
    s.motion_intensity = intensity or 0
