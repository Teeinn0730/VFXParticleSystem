# SPDX-License-Identifier: GPL-3.0-or-later
"""Play, seek and replay the particles, like the Particle Effect panel of Unity.

A simulation only exists for frames that were stepped through in order, so a changed setting shows its
full effect after replaying from the first frame. "Resimulate" does that by itself.
"""

import hashlib
import time
import traceback
from collections import namedtuple

import bpy
import numpy as np
from bpy.app.handlers import persistent

from . import emitter, store

# These act after the simulation, so they show at once without a replay.
LOOK = {"Use Size Curve", "Size Multiplier", "Size Multiplier Max", "Size Multiplier Mode", "Use Color Ramp", "Use Dissolve", emitter.APPROVED} | {
    row[0] for module in ("Dissolve", "Render") for row in emitter.MODULES[module][1]}
# The smoke does not depend on these.
UNSEEN = {"Use Color Ramp", emitter.APPROVED} | {row[0] for row in emitter.MODULES["Render"][1]}
SLICE = 0.3  # seconds a replay may hold the interface before the viewport is drawn again
QUICK = 0.15  # replays faster than this follow a slider while it is dragged
PAUSE = 0.25  # others wait until the setting has been left alone for this long

Stats = namedtuple("Stats", "count slowest fastest bounds")


class _State:
    def __init__(self):
        self.playing = False
        self.loop = None  # first and last frame to play instead of the range of the scene
        self.clock = self.due = 0.0
        self.dirty = True
        self.known = None  # settings of the last look, None right after loading a file
        self.changed = None  # time of the last change that still waits for a replay
        self.start = 0  # frame a running replay began at
        self.target = self.at = None  # frame a running replay leads to, and the one it has reached
        self.frame_cost = 0.0
        # Blender stores simulated frames. Everything from the first frame up to "ready" was stepped through in
        # order with the current settings, and can be shown again at once. None: nothing can.
        self.ready = None
        self.gap = False  # frames were skipped, so stored frames after "ready" are wrong
        self.edited = set()  # names of objects whose shape or place was updated since the last look
        self.active = None
        self.stats = {}
        self.problem = None  # the last error reported
        self.recount = False  # geometry changed since Blender's own statistics were last refreshed


_state = _State()


def limits(scene):
    if scene.use_preview_range:
        return scene.frame_preview_start, scene.frame_preview_end
    return scene.frame_start, scene.frame_end


def origin(scene):
    """The frame simulations start from, also when a preview range begins later."""
    return scene.frame_start


def _fps(scene):
    return scene.render.fps / scene.render.fps_base


def systems(scene):
    return [o for o in scene.objects if emitter.modifier(o)]


# --- Transport

def _native_windows():
    """Windows in which Blender's own playback runs."""
    return [w for w in bpy.context.window_manager.windows if w.screen.is_animation_playing]


def is_playing():
    return _state.playing or bool(_native_windows())


def is_replaying():
    return _state.target is not None


def progress():
    """Share of a running replay that is done, or None."""
    if not is_replaying():
        return None
    return min(max((_state.at - _state.start) / max(_state.target - _state.start, 1), 0.0), 1.0)


def pause():
    _state.playing = False
    for window in _native_windows():
        with bpy.context.temp_override(window=window):
            bpy.ops.screen.animation_cancel(restore_frame=False)


def heading(scene):
    """The frame on screen, or the one a running replay leads to."""
    return _state.target if is_replaying() else scene.frame_current


def play(loop=None):
    if not is_playing():
        _state.loop = loop
        _state.playing, _state.clock, _state.due = True, time.perf_counter(), 0.0


def stop(scene):
    pause()
    seek(scene, limits(scene)[0])


def restart(scene):
    stop(scene)
    play()


def get_time(settings):
    scene = settings.id_data
    return max(scene.frame_current - origin(scene), 0) / _fps(scene)


def set_time(settings, seconds):
    scene = settings.id_data
    first, last = limits(scene)
    seek(scene, min(max(origin(scene) + round(seconds * _fps(scene)), first), last))


def show(scene, frame):
    """Jump to a frame at once. Particles may be wrong there until seek is called."""
    _state.target = _state.at = None
    scene.frame_set(frame)


def seek(scene, frame):
    """Show a frame as if played from the start. Only frames that are not stored yet are computed."""
    _look_for_changes(scene)
    _state.target = _state.at = None
    if frame <= origin(scene) or (_state.ready is not None and frame <= _state.ready):
        scene.frame_set(frame)
        _state.clock = time.perf_counter()
        return
    if _state.ready is not None and not _state.gap:
        _state.at = max(_state.ready, origin(scene)) - 1
    else:
        _state.at = origin(scene) - 1
        _state.changed = None  # this replay applies the change as well
    _state.target, _state.start = frame, _state.at
    _replay(scene)


def replay(scene):
    first = origin(scene)
    _state.changed = _state.ready = None
    target = _state.target if is_replaying() else scene.frame_current
    if target > first:
        _state.target, _state.at = target, first - 1
        _state.start = _state.at
        _replay(scene)


def _pass_through(scene, on):
    """Liquids show points on the way, their surface is only needed on the frame that stays."""
    for obj in systems(scene):
        node = emitter.modifier(obj).node_group.nodes.get(emitter.PASSING_NODE)
        if node and node.boolean != on:
            node.boolean = on


def _replay(scene):
    """Step towards the target for one slice of time."""
    begin, steps = time.perf_counter(), 0
    if _state.target - _state.at > 1:
        _pass_through(scene, True)
        # Loading smoke for frames nobody gets to see would take most of the time.
        domain = scene.vfx_particles.domain
        shown = domain is not None and not domain.hide_viewport
        if shown:
            domain.hide_viewport = True
        if _state.at < origin(scene):
            _state.gap = False  # the edit just made has Blender drop all stored frames on the first one
        try:
            while _state.at < _state.target - 1:
                _state.at += 1
                steps += 1
                scene.frame_set(_state.at)
                if time.perf_counter() - begin > SLICE:
                    break
        finally:
            _pass_through(scene, False)
            if shown:
                domain.hide_viewport = False
        _state.frame_cost = (time.perf_counter() - begin) / steps
    if _state.at >= _state.target - 1:
        scene.frame_set(_state.target)
        _state.target = _state.at = None
    _state.clock = time.perf_counter()  # playback goes on from here instead of catching up


# --- Noticing changes

def _plain(value):
    if isinstance(value, bpy.types.ID):
        return value.name_full
    return tuple(value) if hasattr(value, "__len__") and not isinstance(value, str) else value


def _animation(owner):
    """(animated data paths, their keyframes), or None when it is unknown what is animated."""
    data = owner.animation_data
    if data is None:
        return set(), ()
    curves = list(data.drivers)
    if data.action:
        if not hasattr(data.action, "fcurves"):
            return None
        curves += data.action.fcurves
    if data.nla_tracks:
        return None
    keys = tuple((c.data_path, c.array_index, tuple(tuple(k.co) for k in c.keyframe_points)) for c in curves)
    return {c.data_path for c in curves}, keys


def _placement(obj):
    """Where an object stands, unless something else moves it: that would look like a change on every frame."""
    if obj.animation_data or obj.constraints or obj.rigid_body or obj.parent:
        return None
    return tuple(x for row in obj.matrix_basis for x in row)


def _points(node):
    return tuple(tuple((tuple(p.location), p.handle_type) for p in c.points) for c in node.mapping.curves)


def _settings_of(obj, skip=LOOK):
    """Everything the user can set that changes the simulation. Animated values are left out, their keyframes count."""
    animation = _animation(obj)
    if animation is None:
        return ()
    paths, keys = animation
    mod = emitter.modifier(obj)
    out, ids, nodes = [keys, _placement(obj)], emitter.identifiers(mod), mod.node_group.nodes
    for name, identifier in ids.items():
        if name in skip or f'modifiers["{mod.name}"]["{identifier}"]' in paths:
            continue
        value = mod[identifier]
        out.append((name, _plain(value)))
        if isinstance(value, bpy.types.Object):
            out.append(_placement(value))
        elif isinstance(value, bpy.types.Collection):
            out.append(tuple((o.name_full, _placement(o)) for o in value.all_objects))
    if skip:  # the comparison with Manta Flipbook knows no curves here
        # A curve that is not in use changes nothing. Neither does that of the size, unless the smoke is asked about.
        for name, p in emitter.PARAMS.items():
            mode = emitter.value(obj, p.mode, emitter.CURVE)
            if p.main in skip or mode not in {emitter.CURVE, emitter.RANDOM_CURVES} and f'modifiers["{mod.name}"]["{ids.get(p.mode)}"]' not in paths:
                continue
            out += [_points(nodes[n]) for n in p.curves if n in nodes]
    return tuple(out)


def _sources(scene):
    """Names of the objects that particles start from or collide with, and of emitters moved by something else."""
    names = set()
    for obj in systems(scene):
        shape, colliders = emitter.value(obj, "Shape Object"), emitter.value(obj, "Colliders")
        names |= {shape.name_full} if shape else set()
        names |= {o.name_full for o in colliders.all_objects} if colliders else set()
        if obj.parent or obj.constraints:
            names.add(obj.name_full)
    return names


def _mark_changed():
    _state.changed, _state.ready = time.perf_counter(), None


def _look_for_changes(scene):
    found = {o.name_full: _settings_of(o) for o in systems(scene) if o.visible_get()}
    found[""] = (scene.name_full, _fps(scene), origin(scene))
    known, _state.known = _state.known, found
    edited, _state.edited = _state.edited, set()
    if known is None or known[""][0] != found[""][0]:
        _state.ready = None
        return  # another file or scene, nothing was changed in it
    if any(known.get(name) != settings for name, settings in found.items()) or (edited and edited & _sources(scene)):
        _mark_changed()


def _show_only_selected(scene):
    """Hide the particle objects that are not selected. The mark on the object says that we hid it, not the user."""
    layer = bpy.context.view_layer
    objects = [o for o in systems(scene) if o.name in layer.objects]
    if scene.vfx_particles.only_selected:
        keep = [o for o in objects if o.select_get() or o == layer.objects.active]
        if not keep:
            return  # something else is selected, leave things as they are
    else:
        keep = objects
    for obj in objects:
        if obj in keep and obj.get("vfxp_hidden"):
            del obj["vfxp_hidden"]
            obj.hide_set(False)
            _mark_changed()  # it was not simulated while hidden
        elif obj not in keep and not obj.hide_get():
            obj["vfxp_hidden"] = True
            obj.hide_set(True)


# --- The clock

def _busy():
    # Advanced VAT, when it is installed, steps through the frames itself while it bakes.
    if "convert" in store.waiters:  # the particles are not ours yet
        return True
    return bpy.app.is_job_running('RENDER') or getattr(bpy.context.window_manager, "advanced_vat_progress", -1.0) >= 0


def _step(scene, now):
    """Advance playback. Every frame is stepped through; when that is too slow, playback slows down."""
    speed = _fps(scene) * scene.vfx_particles.playback_speed
    _state.due += (now - _state.clock) * speed
    _state.clock = now
    first, last = _state.loop or limits(scene)
    while _state.due >= 1.0:
        _state.due -= 1.0
        frame = scene.frame_current + 1
        if first <= frame <= last:
            scene.frame_set(frame)
        else:
            seek(scene, first)
            if is_replaying():
                break
        if time.perf_counter() - now > 0.1:
            _state.due = 0.0
    return min(max((1.0 - _state.due) / speed - (time.perf_counter() - now), 0.001), 0.05)


def _refresh_statistics(scene):
    """Blender counts the scene once and keeps the result. It often does so just before a new surface is ready,
    and does not notice frames that are set from Python."""
    shown = bpy.context.preferences.view.show_statusbar_stats or any(
        area.type == 'VIEW_3D' and area.spaces.active.overlay.show_stats
        for window in bpy.context.window_manager.windows for area in window.screen.areas)
    if shown and scene.is_editable:
        # Writing this back makes Blender count again and does nothing else. Most other settings either do not
        # refresh the count, or also set the frame or update the scene, which would repeat forever.
        layer = bpy.context.view_layer
        layer.use = layer.use
    _state.recount = False


def tick():
    """One turn of the clock. Returns the seconds until the next."""
    try:
        wait = _turn()
        scene = getattr(bpy.context, "scene", None)
        if _state.recount and scene and not _busy():
            _refresh_statistics(scene)
        return wait
    except Exception:
        # Blender drops a timer that fails, and with it playback, resimulation and the statistics.
        problem = traceback.format_exc()
        if problem != _state.problem:
            _state.problem = problem
            print(f"VFX Particle System: playback had a problem and goes on\n{problem}")
        return 0.5


def _turn():
    scene = getattr(bpy.context, "scene", None)
    if scene is None or bpy.context.view_layer is None or _busy():
        _state.clock = time.perf_counter()
        return 0.2
    if _state.playing and _native_windows():
        pause()  # the space bar was pressed while we play: the user wants it to stop
    active = bpy.context.view_layer.objects.active
    if _state.dirty or active != _state.active:
        _state.dirty, _state.active = False, active
        _show_only_selected(scene)
        _look_for_changes(scene)
    now = time.perf_counter()
    if _state.changed is not None:
        if not scene.vfx_particles.resimulate:
            _state.changed = None
        elif (_state.frame_cost * (scene.frame_current - origin(scene)) < QUICK
              or now - _state.changed > PAUSE):
            replay(scene)
            _redraw()
            return 0.01
    if is_replaying():
        if scene.frame_current != _state.at and _state.at >= origin(scene):
            _state.target = _state.at = None  # the user went elsewhere meanwhile
        else:
            _replay(scene)
            _redraw()
            return 0.01
    if _state.playing:
        wait = _step(scene, now)
        _redraw()
        return wait
    return 0.05


def _redraw():
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == 'VIEW_3D':
                area.tag_redraw()


# --- What the panel shows

def stats(context, obj):
    """Particle count, speeds and world space bounds of the frame on screen."""
    if obj.name not in _state.stats:
        _state.stats[obj.name] = _measure(obj, context.evaluated_depsgraph_get(), context.scene.vfx_particles.show_bounds)
    return _state.stats[obj.name]


def _corners(low, high):
    x, y, z = zip(low, high)
    return np.array([(x[i], y[j], z[k]) for k in (0, 1) for i, j in ((0, 0), (1, 0), (1, 1), (0, 1))])


def _place(points, matrix):
    matrix = np.array(matrix)
    return points @ matrix[:3, :3].T + matrix[:3, 3]


def fluid_key(s):
    """Fingerprint of everything about the particles that shapes the smoke."""
    parts = (_settings_of(s.particles, UNSEEN), s.source_scale)
    return hashlib.sha1(repr(parts).encode()).hexdigest()


def smoke_state(s):
    """What the smoke in the viewport is worth."""
    from . import jobs
    if jobs.job and jobs.job.bake:
        return "Updating..."
    if not jobs.cache_in_use(s):
        return "Not simulated"
    return "Up to date" if s.baked_key == fluid_key(s) else "Outdated"


def _measure(obj, depsgraph, want_bounds):
    evaluated = obj.evaluated_get(depsgraph)
    render = emitter.value(obj, "Render As")
    if render == 2 and evaluated.type == 'MESH' and len(evaluated.data.polygons):
        numbers = evaluated.data.attributes.get(emitter.STATS)
        count, low, high = numbers.data[0].vector if numbers else (0, 0, 0)
        bounds = None
        if want_bounds:
            points = np.empty(len(evaluated.data.vertices) * 3, np.float32)
            evaluated.data.vertices.foreach_get("co", points)
            points = points.reshape(-1, 3)
            bounds = _place(_corners(points.min(0), points.max(0)), evaluated.matrix_world)
        return Stats(round(count), low, high, bounds)
    count, boxes = 0, []
    for item in depsgraph.object_instances:
        if not item.is_instance and item.object.type != 'POINTCLOUD':
            continue
        if item.parent is None or item.parent.original != obj:
            continue
        if item.object.type == 'POINTCLOUD' and render != 1:
            data = item.object.data
            n = len(data.points)
            if not n:
                break
            velocity, points, radius = np.empty(n * 3, np.float32), np.empty(n * 3, np.float32), np.empty(n, np.float32)
            data.attributes["velocity"].data.foreach_get("vector", velocity)
            speed = np.linalg.norm(velocity.reshape(-1, 3), axis=1)
            bounds = None
            if want_bounds:
                data.points.foreach_get("co", points)
                data.points.foreach_get("radius", radius)
                points = _place(points.reshape(-1, 3), item.matrix_world)
                bounds = _corners((points - radius[:, None]).min(0), (points + radius[:, None]).max(0))
            return Stats(n, float(speed.min()), float(speed.max()), bounds)
        count += 1
        if want_bounds:
            box = _place(np.array([tuple(c) for c in item.object.bound_box]), item.matrix_world)
            boxes.append((box.min(0), box.max(0)))
    bounds = _corners(np.min([b[0] for b in boxes], 0), np.max([b[1] for b in boxes], 0)) if boxes else None
    # Copies of an object do not tell their speed.
    return Stats(count, None, None, bounds)


# --- Registration

def catch_up(_owner=None, _context=None):
    """Resimulate was switched: settings changed while it was off are still to be applied."""
    _state.changed = 0.0


def touch(_owner=None, _context=None):
    _state.dirty = True
    _state.stats.clear()


@persistent
def _on_update(scene, depsgraph=None):
    touch()
    for update in depsgraph.updates if depsgraph else ():
        # Only for geometry: refreshing the statistics is an update as well, and would go on forever.
        _state.recount = _state.recount or update.is_updated_geometry
        if isinstance(update.id, bpy.types.Object) and (
                update.is_updated_transform or update.is_updated_geometry and not emitter.modifier(update.id)):
            _state.edited.add(update.id.name_full)


@persistent
def _on_frame(scene, depsgraph=None):
    _state.stats.clear()
    _state.recount = True
    frame, first = scene.frame_current, origin(scene)
    if bpy.app.is_job_running('RENDER') or (depsgraph and depsgraph.mode == 'RENDER'):
        _state.ready, _state.gap = None, True  # rendering moves the scene, but simulates in a place of its own
    elif frame == first:
        _state.ready = first  # Blender may drop the stored frames here
    elif _state.ready is not None and frame > _state.ready:
        if frame == _state.ready + 1 and not _state.gap:
            _state.ready = frame
        else:
            _state.gap = True


@persistent
def _on_undo(*_):
    _state.ready, _state.gap = None, True


@persistent
def _on_load(*_):
    _state.__init__()


def register():
    bpy.app.handlers.depsgraph_update_post.append(_on_update)
    bpy.app.handlers.frame_change_post.append(_on_frame)
    bpy.app.handlers.load_post.append(_on_load)
    bpy.app.handlers.undo_post.append(_on_undo)
    bpy.app.handlers.redo_post.append(_on_undo)
    bpy.app.timers.register(tick, first_interval=0.2, persistent=True)


def unregister():
    if bpy.app.timers.is_registered(tick):
        bpy.app.timers.unregister(tick)
    bpy.app.handlers.redo_post.remove(_on_undo)
    bpy.app.handlers.undo_post.remove(_on_undo)
    bpy.app.handlers.load_post.remove(_on_load)
    bpy.app.handlers.frame_change_post.remove(_on_frame)
    bpy.app.handlers.depsgraph_update_post.remove(_on_update)
    _state.__init__()
