# SPDX-License-Identifier: GPL-3.0-or-later
"""Viewport drawings of the selected particle object: emission shape in light blue, bounds in yellow."""

import math

import bpy
import gpu
from gpu_extras.batch import batch_for_shader
from mathutils import Vector

from . import emitter, playback

COLOR = (0.45, 0.85, 1.0, 0.9)
BOUNDS_COLOR = (1.0, 0.85, 0.2, 0.9)
SEGMENTS = 48
MAX_EDGES = 20000  # beyond this a mesh is outlined by its bounding box
BOX_EDGES = ((0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4), (0, 4), (1, 5), (2, 6), (3, 7))


def _arc(radius, z=0.0, axes=(0, 1), start=0.0, turn=2 * math.pi):
    """Line pairs of a circle or part of one, in the plane of two axes."""
    points = []
    for i in range(SEGMENTS + 1):
        a = start + turn * i / SEGMENTS
        p = [0.0, 0.0, 0.0]
        p[axes[0]], p[axes[1]] = radius * math.cos(a), radius * math.sin(a)
        p[2] += z
        points.append(tuple(p))
    return [p for pair in zip(points, points[1:]) for p in pair]


def _meridian(radius, angle, low):
    """Line pairs from the latitude `low` to the pole of a ball, at an angle around Z."""
    points = []
    for i in range(SEGMENTS + 1):
        up = low + (math.pi / 2 - low) * i / SEGMENTS
        points.append((radius * math.cos(up) * math.cos(angle), radius * math.cos(up) * math.sin(angle), radius * math.sin(up)))
    return [p for pair in zip(points, points[1:]) for p in pair]


def _box(corners):
    return [corners[i] for edge in BOX_EDGES for i in edge]


def _arrow(length):
    tip, side, back = (0, 0, length), length * 0.08, length * 0.85
    return [(0, 0, 0), tip, tip, (side, 0, back), tip, (-side, 0, back), tip, (0, side, back), tip, (0, -side, back)]


def shape_lines(shape, radius, angle, thickness, box, arc=360.0, length=None):
    """Line pairs in the emitter's own space. length: of a cone that emits from its volume. The same limits as emitter._shape, which the tests compare."""
    lines = []
    # A second outline shows the empty core when only the outer part emits.
    sizes = [radius] + ([radius * (1 - thickness)] if 0 < thickness < 1 else [])
    turn = math.radians(arc)
    whole = arc >= 360
    # Around Z: the quarters inside the arc, and both of its ends.
    around = [k * math.pi / 2 for k in range(4) if whole or k * math.pi / 2 < turn - 1e-6] + ([] if whole else [turn])
    if shape == 'CONE':
        length = max(radius * 2, 1.0) if length is None else length
        lean = math.radians(angle)
        for r in sizes:
            # Particles start leaning in proportion to their distance from the axis.
            tilt = lean * (r / radius if radius else 1.0)
            top, z = r + length * math.sin(tilt), length * math.cos(tilt)
            lines += _arc(r, turn=turn) + _arc(top, z, turn=turn)
            if r == radius:
                for a in around:
                    c, s = math.cos(a), math.sin(a)
                    lines += [(r * c, r * s, 0), (top * c, top * s, z)]
    elif shape == 'SPHERE':
        for r in sizes:
            lines += _arc(r, turn=turn) + [p for a in around for p in _meridian(r, a, -math.pi / 2)]
    elif shape == 'HEMISPHERE':
        for r in sizes:
            lines += _arc(r, turn=turn) + [p for a in around for p in _meridian(r, a, 0.0)]
    if shape in emitter.ROUND and not whole and thickness > 0:
        core = radius * (1 - thickness)  # the two cut sides
        for a in (0.0, turn):
            lines += [(core * math.cos(a), core * math.sin(a), 0.0), (radius * math.cos(a), radius * math.sin(a), 0.0)]
    if shape == 'BOX':
        x, y, z = (abs(v) / 2 for v in box)
        lines += _box([(-x, -y, -z), (x, -y, -z), (x, y, -z), (-x, y, -z), (-x, -y, z), (x, -y, z), (x, y, z), (-x, y, z)])
        lines += _arrow(z + max(x, y, z, 0.25))
    return lines


def _mesh_lines(source, depsgraph):
    """World space edges of the object particles are emitted from."""
    source = source.evaluated_get(depsgraph)
    if source.type != 'MESH' or len(source.data.edges) > MAX_EDGES:
        points = [Vector(c) for c in source.bound_box]
        lines = _box(points)
    else:
        vertices = source.data.vertices
        lines = [vertices[i].co for e in source.data.edges for i in e.vertices]
    return [source.matrix_world @ p for p in lines]


def world_lines(obj, depsgraph):
    shape = emitter.SHAPES[emitter.value(obj, "Shape")][0]
    if shape == 'MESH':
        source = emitter.value(obj, "Shape Object")
        return _mesh_lines(source, depsgraph) if source else []
    matrix = obj.evaluated_get(depsgraph).matrix_world
    return [matrix @ Vector(p) for p in shape_lines(
        shape, emitter.value(obj, "Radius"), emitter.value(obj, "Angle"), emitter.value(obj, "Radius Thickness", 1.0),
        tuple(emitter.value(obj, "Box Size")), emitter.value(obj, "Arc", 360.0),
        emitter.value(obj, "Length") if emitter.value(obj, "Cone From", 0) else None)]


def _draw():
    context = bpy.context
    obj = emitter.active(context)
    settings = context.scene.vfx_particles
    if (not context.space_data.overlay.show_overlays
            or obj is None or not context.active_object.select_get() or not obj.visible_get()):
        return
    if settings.show_shape:
        _draw_lines(context, world_lines(obj, context.evaluated_depsgraph_get()), COLOR)
    if settings.show_bounds:
        bounds = playback.stats(context, obj).bounds
        _draw_lines(context, _box(bounds) if bounds is not None else [], BOUNDS_COLOR)


def _draw_lines(context, lines, color):
    if not lines:
        return
    shader = gpu.shader.from_builtin('POLYLINE_UNIFORM_COLOR')
    batch = batch_for_shader(shader, 'LINES', {"pos": [tuple(p) for p in lines]})
    gpu.state.blend_set('ALPHA')
    gpu.state.depth_test_set('NONE')  # visible through the particles, like in Unity
    shader.uniform_float("viewportSize", gpu.state.viewport_get()[2:])
    shader.uniform_float("lineWidth", 1.5 * context.preferences.system.ui_scale)
    shader.uniform_float("color", color)
    batch.draw(shader)
    gpu.state.blend_set('NONE')


_handle = None


def register():
    global _handle
    _handle = bpy.types.SpaceView3D.draw_handler_add(_draw, (), 'WINDOW', 'POST_VIEW')


def unregister():
    bpy.types.SpaceView3D.draw_handler_remove(_handle, 'WINDOW')
