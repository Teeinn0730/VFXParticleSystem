# SPDX-License-Identifier: GPL-3.0-or-later
"""Timeline along the bottom of the Flipbook Preview. It counts the cells of the flipbook, not the frames of the scene.

One gizmo, for the same reason as the playback panel in controls.py.
"""

import bpy
import gpu

from . import playback, preview
from .controls import ACCENT, BACK, BUTTON, FIELD, HOVER, TEXT, _rect, _shapes, _text

HEIGHT, PAD, ROW = 48, 6, 20  # at a UI scale of 1
BUTTONS = (("play", 48), ("previous", 24), ("next", 24))
LABEL = 150
DIM = (.6, .6, .6, 1)
PARTS = ["play", "previous", "next", "track", "blank"]  # blank catches clicks between the controls


def margins(context):
    """Pixels of the region that the toolbar and the sidebar cover, left and right."""
    if not context.preferences.system.use_region_overlap:
        return 0, 0
    wide = [r for r in context.area.regions if r.type in {'UI', 'TOOLS'} and r.width > 1]
    return tuple(sum(r.width for r in wide if r.alignment == side) for side in ('LEFT', 'RIGHT'))


def layout(context):
    """{part: (x, y, width, height)} in pixels of the region."""
    scale = context.preferences.system.ui_scale
    left, right = margins(context)
    width = max(context.region.width - left - right, 1)
    parts = {"panel": (left, 0, width, HEIGHT * scale)}
    x, y, row = left + PAD * scale, (HEIGHT - PAD - ROW) * scale, ROW * scale
    for name, size in BUTTONS:
        parts[name] = (x, y, size * scale, row)
        x += (size + 2) * scale
    parts["label"] = (x + 6 * scale, y, LABEL * scale, row)
    parts["track"] = (left + PAD * scale, PAD * scale, max(width - 2 * PAD * scale, 1), (HEIGHT - 2 * PAD - ROW - 2) * scale)
    return parts


def part_at(context, position):
    def inside(rect):
        return rect[0] <= position[0] < rect[0] + rect[2] and rect[1] <= position[1] < rect[1] + rect[3]

    parts = layout(context)
    if not inside(parts["panel"]):
        return None
    return next((name for name in PARTS if name in parts and inside(parts[name])), "blank")


def cell_at(context, x, count):
    left, _, width, _ = layout(context)["track"]
    return min(max(int((x - left) / width * count), 0), count - 1)


def frame_of(s, cell):
    return s.first_frame + cell * s.frame_step


def toggle(scene, count):
    """Play the cells in a loop, whatever the length of the scene is."""
    s = scene.vfx_particles
    if playback.is_playing():
        playback.pause()
    else:
        playback.play((s.first_frame, frame_of(s, count) - 1))


class VFXP_GT_scrubber(bpy.types.Gizmo):
    bl_idname = "VFXP_GT_scrubber"

    def setup(self):
        self.part = None

    def test_select(self, context, location):
        part = part_at(context, location)
        if part != self.part:
            self.part = part
            context.area.tag_redraw()
        return -1 if part is None else PARTS.index(part)

    def draw(self, context):
        scene, scale = context.scene, context.preferences.system.ui_scale
        s, count = scene.vfx_particles, preview.count(scene)
        if not count:
            return
        parts, current = layout(context), preview.index(s, scene, count)
        hover = self.part if self.is_highlight or self.is_modal else None
        gpu.state.blend_set('ALPHA')
        gpu.state.depth_test_set('NONE')
        _rect(parts["panel"], BACK)
        for name, text in (("play", "Pause" if playback.is_playing() else "Play"), ("previous", "<"), ("next", ">")):
            _rect(parts[name], HOVER if hover == name else BUTTON)
            _text(parts[name], text, scale, center=True)
        _text(parts["label"], f"Cell {current + 1} / {count}   Frame {frame_of(s, current)}", scale)

        x, y, width, height = parts["track"]
        cell = width / count
        _rect(parts["track"], FIELD)
        # As many numbers as fit without touching.
        every = next((n for n in (1, 2, 4, 8, 16, 32, 64) if cell * n > 26 * scale), 128)
        lines = [(x + i * cell, y + h) for i in range(1, count) for h in (0, height * (.5 if i % every == 0 else .22))]
        if lines and cell > 3:
            _shapes('LINES', lines, BUTTON)
        _rect((x + current * cell, y, max(cell, 3 * scale), height), ACCENT)
        for i in range(0, count, every):
            _text((x + i * cell + 3 * scale, y, cell, height), str(i + 1), scale, color=(0, 0, 0, 1) if i == current else DIM)
        gpu.state.blend_set('NONE')

    def invoke(self, context, event):
        scene, s = context.scene, context.scene.vfx_particles
        count = preview.count(scene)
        self.part = part_at(context, (event.mouse_region_x, event.mouse_region_y))
        self.before = scene.frame_current
        if not count:
            return {'CANCELLED'}
        if self.part == "play":
            toggle(scene, count)
        elif self.part in {"previous", "next"}:
            playback.pause()
            cell = preview.index(s, scene, count) + (1 if self.part == "next" else -1)
            playback.seek(scene, frame_of(s, min(max(cell, 0), count - 1)))
        elif self.part == "track":
            playback.pause()
            self._show(context, event)
        context.area.tag_redraw()
        return {'RUNNING_MODAL'}

    def _show(self, context, event):
        count = preview.count(context.scene)
        if count:
            frame = frame_of(context.scene.vfx_particles, cell_at(context, event.mouse_region_x, count))
            if frame != context.scene.frame_current:
                playback.show(context.scene, frame)
            context.area.tag_redraw()

    def modal(self, context, event, tweak):
        if self.part == "track" and event.type == 'MOUSEMOVE':
            self._show(context, event)
        return {'RUNNING_MODAL'}

    def exit(self, context, cancel):
        if self.part == "track":
            # While dragging only the picture matters. Now the particles catch up as well.
            playback.seek(context.scene, self.before if cancel else context.scene.frame_current)


class VFXP_GGT_scrubber(bpy.types.GizmoGroup):
    bl_idname = "VFXP_GGT_scrubber"
    bl_label = "Flipbook Timeline"
    bl_space_type = 'IMAGE_EDITOR'
    bl_region_type = 'WINDOW'
    bl_options = {'PERSISTENT', 'SCALE', 'SHOW_MODAL_ALL'}

    @classmethod
    def poll(cls, context):
        return preview.is_preview(context.space_data) and preview.count(context.scene) > 0

    def setup(self, context):
        gizmo = self.gizmos.new(VFXP_GT_scrubber.bl_idname)
        gizmo.use_draw_modal = True


classes = (VFXP_GT_scrubber, VFXP_GGT_scrubber)
