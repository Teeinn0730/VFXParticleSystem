# SPDX-License-Identifier: GPL-3.0-or-later
"""Takes over files of the two add-ons this one grew out of, and trees made by its own earlier versions."""

import hashlib

import bpy
from bpy.app.handlers import persistent

from . import effect, emitter, jobs, playback, store

LIVE = not bpy.app.background  # there is an interface that must not freeze
FLIPBOOK = "manta_flipbook"  # where Manta Flipbook kept its settings, under the names we still use


def _was_fresh(old):
    """Whether Manta Flipbook would have called the smoke up to date. Has to be asked before the tree changes."""
    obj = old.get("particles")
    if not emitter.modifier(obj) or not old.get("baked_key"):
        return False
    points = emitter.modifier(obj).node_group.nodes["Size Curve"].mapping.curves[0].points
    parts = (playback._settings_of(obj, ()), tuple((tuple(p.location), p.handle_type) for p in points), old.get("source_scale", 1.0))
    return hashlib.sha1(repr(parts).encode()).hexdigest() == old["baked_key"]


def _take_over(scene, fresh):
    old, s = scene[FLIPBOOK], scene.vfx_particles
    if s.domain is None:
        for key in old.keys():
            if key in s.bl_rna.properties and not s.bl_rna.properties[key].is_skip_save:
                value = old[key]
                if isinstance(value, bpy.types.ID):
                    setattr(s, key, value)
                else:  # as stored, so that no update function runs
                    s.bl_system_properties_get(do_create=True)[key] = value.to_list() if hasattr(value, "to_list") else value
        obj = s.particles
        if emitter.modifier(obj):
            emitter.set_inputs(obj, **{"Render As": emitter.MANTA})
            obj[effect.MARK] = True
            obj.hide_render = False  # the tree itself keeps the points out of a picture now
            if fresh:
                s.baked_key = playback.fluid_key(s)
    # Both the copy from Blender 4 and the one in use, or both add-ons would work on the same smoke.
    del scene[FLIPBOOK]
    stored = scene.bl_system_properties_get()
    if stored and FLIPBOOK in stored:
        del stored[FLIPBOOK]


def run():
    """Convert the open file now, or as soon as the nodes for it are prepared."""
    if LIVE and emitter.needs_upgrade() and not store.ready(emitter.GROUP):
        store.request("convert")
        if not bpy.app.timers.is_registered(_watch):
            bpy.app.timers.register(_watch, first_interval=0.1, persistent=True)
    else:
        store.release("convert")  # an earlier file may have waited
        _convert()


def _watch():
    if "convert" not in store.waiters:
        return None
    jobs.redraw()
    if store.running():
        return 0.1
    store.release("convert")
    _convert()
    for window in bpy.context.window_manager.windows[:1]:
        with bpy.context.temp_override(window=window):  # or the first undo would bring the old particles back
            if bpy.ops.ed.undo_push.poll():
                bpy.ops.ed.undo_push(message="Convert Particles")
    return None


def _convert():
    scenes = [s for s in bpy.data.scenes if FLIPBOOK in s and not s.library]
    fresh = {s.name: _was_fresh(s[FLIPBOOK]) for s in scenes}
    emitter.upgrade_trees()
    for scene in scenes:
        _take_over(scene, fresh[scene.name])


@persistent
def _on_load(*_):
    run()
    store.release("add")  # that operator ended with the old file


def register():
    bpy.app.handlers.load_post.append(_on_load)
    # Files are not accessible while an add-on registers, so the open one is updated right after.
    bpy.app.timers.register(run, first_interval=0)


def unregister():
    bpy.app.handlers.load_post.remove(_on_load)
    for timer in (run, _watch):
        if bpy.app.timers.is_registered(timer):
            bpy.app.timers.unregister(timer)
    for who in list(store.waiters):
        store.release(who)
