# SPDX-License-Identifier: GPL-3.0-or-later
"""Shows the graded cell of the current frame in an image, and keeps it up to date.

A timer compares the settings instead of relying on update callbacks, because editing a color ramp sends none.
"""

import os
import time
import traceback

import bpy
import numpy as np

from . import grade, jobs, playback

IMAGE = "Flipbook Preview"
_cells = None  # (folder, time of the files, Cells)
_shown = None  # what the image currently shows
loading = None  # share done while cells are read from disk
_steps = None  # (folder, time of the files, generator that reads them)
_drawn = None  # what the timeline below it currently shows


def forget():
    global _cells, _shown
    _cells = _shown = None
    pause()


def pause():
    """Stop reading. The preview window begins again when it is open."""
    global _steps, loading
    _steps = loading = None


def _wanted(s):
    """(folder, time of the files) of the rendered cells, or None."""
    try:
        folder = jobs.pictures(s)
        return folder, os.path.getmtime(os.path.join(folder, "info.json"))
    except (jobs.JobError, OSError):
        return None


def advance(s, seconds=0.05):
    """Read cells from disk for that long. True once nothing is left to read. Raises OSError."""
    global _cells, _steps, loading
    wanted = _wanted(s)
    if wanted is None or _cells and _cells[:2] == wanted:
        pause()
        return True
    if _steps is None or _steps[:2] != wanted:
        _steps, loading = (*wanted, grade.load(wanted[0])), 0.0
    end = time.perf_counter() + seconds
    try:
        while time.perf_counter() < end:
            loading = next(_steps[2])
    except StopIteration as done:
        _cells = (*wanted, done.value)
        pause()
        return True
    except BaseException:
        pause()
        raise
    return False


def cells(s):
    """The rendered cells, read from disk once. None when there are none."""
    while not advance(s, 60.0):
        pass
    return _cells[2] if _wanted(s) else None


def count(scene):
    """Number of rendered cells, 0 without any or before they are read. Drawing asks for it, so it must not take time."""
    wanted = _wanted(scene.vfx_particles)
    return len(_cells[2].data) if wanted and _cells and _cells[:2] == wanted else 0


def index(s, scene, count):
    return min(max((playback.heading(scene) - s.first_frame) // s.frame_step, 0), count - 1)


def update(scene):
    """Refresh the image when anything changed. Returns it, or None without rendered cells."""
    global _shown
    s = scene.vfx_particles
    found = cells(s)
    if found is None:
        return None
    number, p = index(s, scene, len(found.data)), grade.snapshot(s)
    size, state = found.info["pixels"], (_cells[:2], number, p, tuple(s.backdrop))
    image = bpy.data.images.get(IMAGE)
    if image and tuple(image.size) != (size, size):
        image.scale(size, size)
    elif image and state == _shown:
        return image
    if image is None:
        image = bpy.data.images.new(IMAGE, size, size)
    color, cover = grade.color_cell(found.data[number], found.peaks, p, grade.fade(p, number, len(found.data)))
    color = color + np.float32(s.backdrop) * (1 - cover[..., None])
    pixels = np.dstack([grade.to_srgb(color), np.ones_like(cover)]).astype(np.float32)
    image.pixels.foreach_set(pixels[::-1].ravel())
    image.update()
    _shown = state
    return image


def is_preview(space):
    return space is not None and space.type == 'IMAGE_EDITOR' and space.image is not None and space.image.name == IMAGE


def _free(window, area):
    """(x, y, width, height) of the space that the sidebar, the header and the timeline leave, in pixels of the region."""
    from . import scrubber
    region = next(r for r in area.regions if r.type == 'WINDOW')
    with bpy.context.temp_override(window=window, area=area, region=region):
        system = bpy.context.preferences.system
        (left, right), bottom = scrubber.margins(bpy.context), scrubber.HEIGHT * system.ui_scale
        # The header lies on top of the region only where the two overlap.
        top = sum(max(region.y + region.height - r.y, 0) for r in area.regions
                  if r.type in {'HEADER', 'TOOL_HEADER'} and r.height > 1 and r.alignment == 'TOP')
    return region, left, bottom, region.width - left - right, region.height - bottom - top


def fit(window, area):
    """Zoom the image to the free space. Its place is only known after drawing, see center."""
    region, _, _, width, height = _free(window, area)
    size = max(area.spaces.active.image.size)
    with bpy.context.temp_override(window=window, area=area, region=region):
        bpy.ops.image.view_all(fit_view=True)
        if min(width, height) > 50 and size:
            bpy.ops.image.view_zoom_ratio(ratio=min(width, height) / size * 0.94)
    area.tag_redraw()


def center(window, area):
    region, x, y, width, height = _free(window, area)
    zoom = area.spaces.active.zoom
    now = region.view2d.view_to_region(0.5, 0.5, clip=False)
    with bpy.context.temp_override(window=window, area=area, region=region):
        bpy.ops.image.view_pan(offset=((now[0] - x - width / 2) / zoom[0], (now[1] - y - height / 2) / zoom[1]))
    area.tag_redraw()


def arrange(window, area, tries=20):
    """Open the sidebar on the color settings and fit the image. Runs as a timer: a new area has no size and no
    tabs until it was drawn."""
    steps = iter((fit, center))

    def turn():
        nonlocal tries, ready
        try:
            if area.type != 'IMAGE_EDITOR':
                return None
            if ready:
                step = next(steps, None)
                if step is None:
                    return None
                step(window, area)
                return 0.1
            tries -= 1
            sidebar = next(r for r in area.regions if r.type == 'UI')
            try:
                sidebar.active_panel_category = "VFX Particles"
            except (TypeError, AttributeError):
                pass  # not drawn yet
            ready = tries <= 0 or sidebar.width > 1 and sidebar.active_panel_category == "VFX Particles"
            area.tag_redraw()
            return 0.2 if ready else 0.1  # the sidebar slides in
        except ReferenceError:  # closed already
            return None

    ready = False
    area.spaces.active.show_region_ui = True
    area.spaces.active.show_region_toolbar = False
    area.tag_redraw()
    bpy.app.timers.register(turn, first_interval=0.1)


def _editors():
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == 'IMAGE_EDITOR' and is_preview(area.spaces.active):
                yield window, area


def _tick():
    global _drawn
    try:
        open_ = list(_editors())
        if not open_:
            return 0.5
        if not advance(open_[0][0].scene.vfx_particles):
            jobs.redraw()
            return 0.01
        update(open_[0][0].scene)
        state = (_shown, playback.is_playing())
        if state != _drawn:
            _drawn = state
            for _, area in open_:
                area.tag_redraw()
        return 0.04
    except Exception:  # a timer that raises is dropped for good
        traceback.print_exc()
        return 2.0


def register():
    forget()
    if not bpy.app.background:
        bpy.app.timers.register(_tick, first_interval=0.5, persistent=True)


def unregister():
    if bpy.app.timers.is_registered(_tick):
        bpy.app.timers.unregister(_tick)
    forget()
