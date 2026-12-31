# SPDX-License-Identifier: GPL-3.0-or-later
"""Module based particle system, built on a Geometry Nodes simulation zone.

Every setting is an input of the modifier, so it can be keyframed. Curves live on nodes inside the
group, which is why each particle object gets its own copy of the tree.
"""

import math
from collections import namedtuple

import bpy
from bpy_extras.anim_utils import action_get_channelbag_for_slot

from . import look, store, surface

GROUP = "VFX Particles"
# Trees of the add-ons this one grew out of: Advanced VAT up to 0.11.1, and Manta Flipbook up to 0.5.0.
OLD_GROUPS = ("AVAT Particles", "MFB Particles")
SPACES = [('WORLD', "World", "Particles stay behind when the emitter moves"),
          ('LOCAL', "Local", "Particles move along with the emitter")]
VELOCITY_SPACES = [('LOCAL', "Local", "Along the axes of the emitter"),
                   ('WORLD', "World", "Along the axes of the world")]
SHAPES = [('CONE', "Cone", "Disc that sprays along local Z, opening by Angle"),
          ('SPHERE', "Sphere", "Outwards from a ball"),
          ('HEMISPHERE', "Hemisphere", "Outwards from the upper half of a ball"),
          ('BOX', "Box", "Along local Z from anywhere inside a box"),
          ('MESH', "Mesh Surface", "Along the normals of another object")]
ARC_MODES = [('RANDOM', "Random", "Anywhere on the arc"),
             ('LOOP', "Loop", "Travel around the arc and start over"),
             ('PING_PONG', "Ping-Pong", "Travel to the end of the arc and back"),
             ('BURST_SPREAD', "Burst Spread", "Spread the particles born together evenly over the arc")]
ROUND = {'CONE', 'SPHERE', 'HEMISPHERE'}  # shapes with a radius and an arc
RENDERS = [('POINTS', "Points", "Fast preview, renders as spheres in Cycles"),
           ('MESH', "Mesh", "A copy of an object on every particle"),
           ('SURFACE', "Liquid Surface", "One mesh wrapped around all particles, for Fluid VAT"),
           ('MANTA', "MantaFlow", "The particles feed smoke and fire. They show as points in the viewport and never render")]
MANTA = 3
PATTERNS = [('DROPS', "Drops", "The liquid breaks up into clumps that shrink and vanish"),
            ('HOLES', "Holes", "Round holes open up and leave a web that tears")]
FOLLOWS = [('WATER', "Water", "The pattern moves along with the particles"),
           ('SPACE', "Fixed", "The pattern stands still and the particles pass through it")]
CONE_FROM = [('BASE', "Base", "From the disc at the bottom"),
             ('VOLUME', "Volume", "From anywhere inside the cone, up to Length")]
BOX_FROM = [('VOLUME', "Volume", "From anywhere inside the box"),
            ('SHELL', "Shell", "From the six sides"),
            ('EDGE', "Edge", "From the twelve edges")]
MESH_FROM = [('SURFACE', "Surface", "From the faces"),
             ('VOLUME', "Volume", "From anywhere inside. Needs a closed mesh, an open one keeps its surface")]
MODES = [('CONSTANT', "Constant", "One value"),
         ('CURVE', "Curve", "A curve over time, multiplied by the value"),
         ('RANDOM', "Random Between Two Constants", "Another value for every particle"),
         ('RANDOM_CURVES', "Random Between Two Curves", "Every particle stays somewhere between two curves")]
CONSTANT, CURVE, RANDOM, RANDOM_CURVES = range(4)

STATS = "vfxp_stats"  # particle count, lowest and highest speed, on the faces of a liquid
PASSING_NODE = "Passing Through"  # on while a replay only passes through a frame
APPROVED = "Approved Cost"  # the heaviest liquid the user has agreed to compute
F, I, B, VEC = 'Float', 'Int', 'Bool', 'Vector'
# module: (toggle or None, [(input, type, default, slider min, slider max)])
# The range only limits dragging. Typing accepts any number, because Blender treats the limits of a
# modifier input as soft. Measured: any one slider at either end, on an otherwise
# default fountain, stays under 0.1 s per frame. Several heavy ends at once multiply and can still stall.
MODULES = {
    "Main": (None, [
        ("Duration", F, 5.0, 0.1, 60.0), ("Looping", B, True, None, None),
        ("Lifetime Min", F, 1.5, 0.05, 10.0), ("Lifetime Max", F, 2.5, 0.05, 10.0),
        ("Speed Min", F, 4.0, -20.0, 50.0), ("Speed Max", F, 5.0, -20.0, 50.0),
        ("Size Min", F, 0.08, 0.01, 1.0), ("Size Max", F, 0.15, 0.01, 1.0),
        ("Gravity", F, 1.0, -5.0, 5.0), ("Drag", F, 0.0, 0.0, 10.0), ("Force", VEC, (0, 0, 0), -50.0, 50.0),
        ("Max Particles", I, 10000, 0, 20000), ("Seed", I, 0, 0, 10000), ("Space", I, 0, 0, 1),
        ("Inherit Velocity", F, 0.0, 0.0, 2.0)]),
    "Emission": ("Use Emission", [
        ("Rate", F, 200.0, 0.0, 2000.0), ("Burst Count", I, 0, 0, 10000), ("Burst Time", F, 0.0, 0.0, 60.0),
        ("Burst Cycles", I, 1, 1, 50), ("Burst Interval", F, 0.5, 0.05, 10.0)]),
    "Shape": (None, [
        ("Shape", I, 0, 0, 4), ("Angle", F, 15.0, 0.0, 90.0), ("Radius", F, 0.2, 0.0, 10.0),
        ("Radius Thickness", F, 1.0, 0.0, 1.0), ("Arc", F, 360.0, 0.0, 360.0), ("Arc Mode", I, 0, 0, 3),
        ("Arc Speed", F, 1.0, -10.0, 10.0), ("Arc Spread", F, 0.0, 0.0, 1.0), ("Box Size", VEC, (1, 1, 1), 0.0, 20.0), ("Shape Object", 'Object', None, None, None),
        ("Randomize Direction", F, 0.0, 0.0, 1.0), ("Cone From", I, 0, 0, 1), ("Length", F, 5.0, 0.0, 20.0),
        ("Box From", I, 0, 0, 2), ("Mesh From", I, 0, 0, 1)]),
    "Velocity over Lifetime": ("Use Velocity over Lifetime", [
        ("Linear", VEC, (0, 0, 0), -20.0, 20.0), ("Velocity Space", I, 0, 0, 1),
        ("Orbital", VEC, (0, 0, 0), -10.0, 10.0), ("Orbital Offset", VEC, (0, 0, 0), -10.0, 10.0),
        ("Radial", F, 0.0, -20.0, 20.0), ("Speed Modifier", F, 1.0, -5.0, 5.0)]),
    "Size over Lifetime": ("Use Size Curve", [("Size Multiplier", F, 1.0, 0.0, 5.0)]),
    "Color over Lifetime": ("Use Color Ramp", []),
    "Noise": ("Use Noise", [
        ("Noise Strength", F, 5.0, 0.0, 50.0), ("Noise Frequency", F, 0.7, 0.01, 10.0),
        ("Noise Scroll", F, 0.3, -5.0, 5.0), ("Noise Octaves", F, 1.0, 0.0, 4.0)]),
    "Collision": ("Use Collision", [
        ("Colliders", 'Collection', None, None, None), ("Bounce", F, 0.4, 0.0, 1.0), ("Friction", F, 0.1, 0.0, 1.0),
        ("Radius Scale", F, 1.0, 0.0, 3.0), ("Kill on Hit", B, False, None, None)]),
    "Dissolve": ("Use Dissolve", [
        ("Dissolve Strength", F, 0.0, -1.0, 1.0), ("Dissolve by Age", F, 0.0, 0.0, 1.0),
        ("Dissolve Pattern", I, 0, 0, 1), ("Dissolve Follow", I, 0, 0, 1), ("Pattern Size", F, 0.5, 0.05, 5.0),
        ("Distortion", F, 0.3, 0.0, 2.0), ("Dissolve Edge", F, 0.5, 0.0, 1.0), ("Dissolve Softness", F, 0.2, 0.0, 0.5)]),
    "Render": (None, [
        ("Render As", I, 0, 0, 3), ("Mesh Object", 'Object', None, None, None), ("Random Rotation", B, True, None, None),
        ("Material", 'Material', None, None, None),
        ("Surface Radius", F, 2.0, 0.5, 3.0), ("Voxel Size", F, 0.07, 0.03, 1.0),
        ("Speed Stretch", F, 0.0, 0.0, 0.2), ("Volume Smooth", I, 4, 0, 16),
        ("Threshold", F, 0.1, 0.01, 1.0), ("Adaptivity", F, 0.0, 0.0, 1.0), ("Smooth Iterations", I, 3, 0, 20),
        ("Min Thickness", F, 0.0, 0.0, 0.2),
        (APPROVED, F, 0.0, None, None)]),
}
TIMELINE_RANGE = {"From Min": "frame_start", "From Max": "frame_end"}
Param = namedtuple("Param", "module main other clock index mode curves")
SYSTEM, LIFE, TIMELINE = "SYSTEM", "LIFE", "TIMELINE"


def _params():
    """Inputs that can also be a curve or random. {name: Param}

    main: input with the constant, which is also what curves are multiplied by. other: the second constant.
    clock: whether curves run over the Duration of the system, the life of the particle or the timeline of the scene.
    index: which random number of the particle decides. curves: names of the nodes with the two curves.
    """
    out = {}

    def add(module, name, clock, index, main=None, other=None, curves=None):
        out[name] = Param(module, main or name, other or f"{name} Max", clock, index, f"{name} Mode",
                          curves or (f"{name}: Curve", f"{name}: Second Curve"))

    for name, index in (("Lifetime", 12), ("Speed", 11), ("Size", 13)):
        add("Main", name, SYSTEM, index, f"{name} Max", f"{name} Min")
    add("Main", "Gravity", SYSTEM, 20)
    add("Main", "Drag", LIFE, 21)
    add("Main", "Force", LIFE, 22)
    add("Main", "Inherit Velocity", SYSTEM, 23)
    add("Emission", "Rate", SYSTEM, 24)
    add("Emission", "Burst Count", SYSTEM, 25)
    add("Shape", "Arc Speed", SYSTEM, 26)
    for index, name in enumerate(("Linear", "Orbital", "Orbital Offset", "Radial"), 27):
        add("Velocity over Lifetime", name, LIFE, index)
    add("Velocity over Lifetime", "Speed Modifier", LIFE, 31, curves=("Speed Curve", "Speed Second Curve"))
    add("Size over Lifetime", "Size Multiplier", LIFE, 32, curves=("Size Curve", "Size Second Curve"))
    add("Noise", "Noise Strength", LIFE, 33)
    add("Noise", "Noise Scroll", SYSTEM, 34)
    add("Collision", "Bounce", LIFE, 35)
    add("Collision", "Friction", LIFE, 36)
    add("Dissolve", "Dissolve Strength", TIMELINE, 37)
    return out


PARAMS = _params()
MODE_AT_START = {"Lifetime": RANDOM, "Speed": RANDOM, "Size": RANDOM, "Size Multiplier": CURVE}


def _row(module, name):
    return next(row for row in MODULES[module][1] if row[0] == name)


# The inputs for the modes stand behind those of their module, in the order of PARAMS.
for _name, _param in PARAMS.items():
    _rows = MODULES[_param.module][1]
    if all(row[0] != _param.other for row in _rows):
        _rows.append((_param.other, *_row(_param.module, _param.main)[1:]))
    _rows.append((_param.mode, I, MODE_AT_START.get(_name, CONSTANT), 0, 3))
PARAM_OF = {name: key for key, p in PARAMS.items() for name in (p.main, p.other)}
HIDDEN = {p.mode for p in PARAMS.values()} | {APPROVED}
CURVES = [name for p in PARAMS.values() for name in p.curves] + ["Color Ramp"]
# Upper face count of each level, with the measured cost of a million estimated faces on one frame.
SECONDS, SECONDS_THIN, GIGABYTES = 0.3, 0.15, 0.3
LEVELS = [(0.3e6, "Light"), (1e6, "Medium"), (3e6, "Heavy"), (math.inf, "Dangerous")]
LIMIT = LEVELS[2][0]
ON_BY_DEFAULT = {"Use Emission", "Use Size Curve"}

PRESETS = {
    'FOUNTAIN': ("Fountain", "Steady upward spray", {}),
    'BURST': ("Burst", "One explosion in all directions", {
        "Rate": 0.0, "Burst Count": 1000, "Looping": False, "Shape": 1, "Speed Min": 2.0, "Speed Max": 7.0, "Drag": 1.0}),
    'DRIFT': ("Drift", "Slow turbulent cloud", {
        "Rate": 150.0, "Lifetime Min": 3.0, "Lifetime Max": 5.0, "Speed Min": 0.3, "Speed Max": 0.8, "Gravity": -0.05,
        "Drag": 1.5, "Angle": 25.0, "Radius": 0.4, "Use Noise": True, "Noise Strength": 4.0}),
}


class _S:
    """A node socket with operators. Vector operands make vector math."""

    def __init__(self, build, socket, vector=False):
        self.b, self.socket, self.vector = build, socket, vector

    def _do(self, op, a, b):
        vector = any(isinstance(v, _S) and v.vector for v in (a, b))
        return self.b.vmath(op, a, b) if vector else self.b.math(op, a, b)

    def __add__(self, o): return self._do('ADD', self, o)
    def __sub__(self, o): return self._do('SUBTRACT', self, o)
    def __rsub__(self, o): return self._do('SUBTRACT', o, self)
    def __mul__(self, o): return self._do('MULTIPLY', self, o)
    def __truediv__(self, o): return self._do('DIVIDE', self, o)
    def __neg__(self): return self._do('MULTIPLY', self, -1.0)
    __radd__, __rmul__ = __add__, __mul__


class _Build:
    def __init__(self, tree):
        self.tree, self.count = tree, 0
        self.groups = {}

    def node(self, kind, _inputs=None, **props):
        n = self.tree.nodes.new(kind)
        n.location = (self.count // 6 * 220, -(self.count % 6) * 260)
        self.count += 1
        for k, v in props.items():
            if getattr(n, k) != v:  # any assignment makes Blender go through the whole tree
                setattr(n, k, v)
        for k, v in (_inputs or {}).items():
            self.set(n, k, v)
        return n

    def set(self, node, key, value):
        """Connect or assign one input. Names pick the enabled socket, as nodes keep one per data type."""
        socket = node.inputs[key] if isinstance(key, int) else next(
            s for s in node.inputs if s.name == key and s.enabled)
        if isinstance(value, _S):
            value = value.socket
        if isinstance(value, bpy.types.NodeSocket):
            self.tree.links.new(value, socket)
        elif not isinstance(value, (int, float)) or socket.default_value != value:
            socket.default_value = value

    @staticmethod
    def out(node, name=None):
        return next(s for s in node.outputs if s.enabled and (name is None or s.name == name))

    def f(self, node, name=None):
        return _S(self, self.out(node, name))

    def v(self, node, name=None):
        return _S(self, self.out(node, name), True)

    def math(self, op, *args):
        n = self.node('ShaderNodeMath', operation=op)
        for i, a in enumerate(args):
            self.set(n, i, a)
        return self.f(n)

    def vmath(self, op, *args):
        n = self.node('ShaderNodeVectorMath', operation=op)
        for i, a in enumerate(args):
            scalar = isinstance(a, (int, float))
            self.set(n, "Scale" if op == 'SCALE' and i else i, (a,) * 3 if scalar and op != 'SCALE' else a)
        return _S(self, self.out(n), op not in {'DOT_PRODUCT', 'LENGTH', 'DISTANCE'})

    def xyz(self, x, y, z):
        return self.v(self.node('ShaderNodeCombineXYZ', {0: x, 1: y, 2: z}))

    def less(self, a, b): return self.math('LESS_THAN', a, b)

    def switch(self, kind, condition, no, yes):
        n = self.node('GeometryNodeSwitch', {"Switch": condition}, input_type=kind)
        for key, value in (("False", no), ("True", yes)):
            if value is not None:
                self.set(n, key, value)
        return _S(self, self.out(n), kind == 'VECTOR')

    def choose(self, kind, index, values):
        n = self.node('GeometryNodeIndexSwitch', data_type=kind)
        while len(n.index_switch_items) < len(values):
            n.index_switch_items.new()
        self.set(n, "Index", index)
        for i, value in enumerate(values):
            self.set(n, i + 1, value)
        return _S(self, self.out(n), kind == 'VECTOR')

    def attribute(self, name, kind='FLOAT'):
        n = self.node('GeometryNodeInputNamedAttribute', {"Name": name}, data_type=kind)
        return _S(self, self.out(n, "Attribute"), kind == 'FLOAT_VECTOR')

    def store(self, geometry, name, value, kind='FLOAT', domain='POINT'):
        return self.out(self.node('GeometryNodeStoreNamedAttribute', {"Geometry": geometry, "Name": name, "Value": value},
                                  data_type=kind, domain=domain))

    def random(self, seed, index, low=0.0, high=1.0):
        """Per particle and constant over its life: the id attribute picks the value."""
        return self.f(self.node('FunctionNodeRandomValue', {"Min": low, "Max": high, "Seed": seed * 101 + index}, data_type='FLOAT'))

    def curve(self, name, clock, vector):
        """A curve that is evaluated at the clock, from 0 to 1. The names tell the panels which node to show."""
        if vector:
            return self.v(self.node('ShaderNodeVectorCurve', {"Vector": self.xyz(clock, clock, clock)}, name=name, label=name))
        return self.f(self.node('ShaderNodeFloatCurve', {"Value": clock}, name=name, label=name))

    def param(self, get, name, clock, draw=None):
        """The value of a parameter in whatever mode it is. draw: a number from 0 to 1 instead of that of the particle."""
        p, seed = PARAMS[name], get("Seed")
        main, other = get(p.main), get(p.other)
        if main.vector:
            draw = self.xyz(*(self.random(seed, p.index + 100 * k) for k in (1, 2, 3)))
        first, second = (self.curve(n, clock, main.vector) for n in p.curves)
        # Written like this the pairs give exactly the numbers they gave before there were modes.
        chance = other + (main - other) * draw if draw is not None else self.random(seed, p.index, other, main)
        if draw is None:
            draw = self.random(seed, p.index + 100)
        # Only the chosen side is computed.
        return self.choose('VECTOR' if main.vector else 'FLOAT', get(p.mode),
                           [main, main * first, chance, main * (second + (first - second) * draw)])

    def draw(self, get, name, number):
        """One random number from 0 to 1 for the whole system, another one for every `number`."""
        return self.f(self.node('FunctionNodeRandomValue', {"Min": 0.0, "Max": 1.0, "ID": number, "Seed": get("Seed") * 101 + PARAMS[name].index},
                                data_type='FLOAT'))

    def sample(self, geometry, value, index, kind, domain):
        n = self.node('GeometryNodeSampleIndex', {"Geometry": geometry, "Value": value, "Index": index}, data_type=kind, domain=domain)
        return _S(self, self.out(n), kind == 'FLOAT_VECTOR')

    def transform(self, geometry, matrix):
        return self.out(self.node('GeometryNodeTransform', {"Mode": "Matrix", "Geometry": geometry, "Transform": matrix}))

    def point(self, vector, matrix):
        return self.v(self.node('FunctionNodeTransformPoint', {"Vector": vector, "Transform": matrix}))

    def direction(self, vector, matrix):
        return self.v(self.node('FunctionNodeTransformDirection', {"Direction": vector, "Transform": matrix}))


def _interface(tree):
    face = tree.interface
    face.new_socket("Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
    for module, (toggle, inputs) in MODULES.items():
        panel = face.new_panel(module, default_closed=module != "Main")
        rows = ([(toggle, B, toggle in ON_BY_DEFAULT, None, None)] if toggle else []) + inputs
        for name, kind, value, low, high in rows:
            socket = face.new_socket(name, in_out='INPUT', socket_type='NodeSocket' + kind, parent=panel)
            if value is not None:
                socket.default_value = value
            if low is not None:
                socket.min_value, socket.max_value = low, high
            socket.hide_in_modifier = name in HIDDEN


def _velocity(b, get, matrix, to_local, origin, position, step, life):
    """What Velocity over Lifetime does: a function that turns a vector by the orbit of this step, the velocity that
    moves the particle besides its own, and the factor for all of it."""
    world = get("Velocity Space")

    def place(vector):
        """From the chosen space to that of the simulation."""
        return b.switch('VECTOR', world, b.direction(vector, matrix), b.switch('VECTOR', get("Space"), vector, b.direction(vector, to_local)))

    speed = b.param(get, "Speed Modifier", life)
    orbit = b.param(get, "Orbital", life)
    # All of the step is scaled by the modifier later, but an angle has to be scaled before.
    angle = b.vmath('LENGTH', orbit) * step * speed
    axis = b.vmath('NORMALIZE', place(orbit))

    def turned(vector, by=angle):
        return b.v(b.node('ShaderNodeVectorRotate', {"Vector": vector, "Center": (0.0, 0.0, 0.0), "Axis": axis, "Angle": by},
                          rotation_type='AXIS_ANGLE'))

    away = position - (origin + place(b.param(get, "Orbital Offset", life)))
    # The way along the arc, as a velocity. Turning exactly keeps circles closed.
    orbiting = (turned(away) - away) / (step * speed)
    extra = place(b.param(get, "Linear", life)) + b.vmath('NORMALIZE', away) * b.param(get, "Radial", life) + orbiting
    return turned, extra, speed


def _emitted_bursts(b, get, time):
    """Bursts fired before `time`, counting every loop of the system."""
    def within(t):
        fired = b.math('CEIL', (t - get("Burst Time")) / get("Burst Interval"))
        return b.math('MINIMUM', b.math('MAXIMUM', fired, 0.0), get("Burst Cycles"))
    duration = get("Duration")
    loops = b.math('FLOOR', time / duration)
    looped = loops * within(duration) + within(time - loops * duration)
    return b.switch('FLOAT', get("Looping"), within(b.math('MINIMUM', time, duration)), looped)


def _along_arc(b, get, travel, order):
    """Angle around local Z at which a particle is born."""
    part = b.choose('FLOAT', get("Arc Mode"), [
        b.random(get("Seed"), 1), b.math('FRACT', travel), b.math('PINGPONG', travel, 1.0), order])
    # Spread leaves only steps of that part of the arc. The small number keeps a step that is met exactly.
    gap = get("Arc Spread")
    part = b.switch('FLOAT', b.less(0.0, gap), part, b.math('FLOOR', part / gap + 1e-4) * gap)
    return part * b.math('RADIANS', get("Arc"))


def _inside(b, get, points, tris, on_mesh, normal):
    """Store a random place inside the mesh on every point, as "inside".

    A line that starts anywhere on the surface, in a direction that favours straight inwards by the cosine, is a
    random line through the body. Picking a line by its length and a place on it at random reaches every place
    alike. Of the lines tried one after the other, each replaces the choice with the chance of its share so far.
    """
    seed = get("Seed")
    points = b.store(b.store(points, "inside", on_mesh(0.0), 'FLOAT_VECTOR'), "tried", 0.0)
    begin, end = b.node('GeometryNodeRepeatInput'), b.node('GeometryNodeRepeatOutput')
    begin.pair_with_output(end)
    end.repeat_items.new('INT', "Round")
    b.set(begin, "Iterations", 12)
    b.set(begin, "Geometry", points)
    b.set(begin, "Round", 1)
    turn = b.f(begin, "Round")
    b.set(end, "Round", turn + 1.0)
    where, inward = on_mesh(turn), -normal(turn)
    z, angle = b.random(seed + turn * 7.0, 61, -1.0, 1.0), b.random(seed + turn * 7.0, 62, 0.0, 6.2831853)
    ring = b.math('SQRT', b.math('MAXIMUM', 1.0 - z * z, 0.0))
    ahead = b.vmath('NORMALIZE', inward + b.xyz(ring * b.math('COSINE', angle), ring * b.math('SINE', angle), z))
    ray = b.node('GeometryNodeRaycast', {"Target Geometry": tris, "Source Position": where + ahead * 1e-4, "Ray Direction": ahead,
                                         "Ray Length": 1e5})
    # Leaving the body means meeting a face from behind.
    leaves = b.less(0.0, b.vmath('DOT_PRODUCT', b.v(ray, "Hit Normal"), ahead))
    length = b.f(ray, "Hit Distance") * b.f(ray, "Is Hit") * leaves
    captured = b.node('GeometryNodeCaptureAttribute', {"Geometry": b.out(begin, "Geometry")}, domain='POINT')
    total = b.attribute("tried") + length
    better = b.less(b.random(seed + turn * 7.0, 63) * total, length)
    place = b.switch('VECTOR', better, b.attribute("inside", 'FLOAT_VECTOR'), where + ahead * (length * b.random(seed + turn * 7.0, 64)))
    for kind, name, value in (('VECTOR', "Place", place), ('FLOAT', "Total", total)):
        captured.capture_items.new(kind, name)
        b.set(captured, name, value)
    points = b.store(b.out(captured, "Geometry"), "inside", b.v(captured, "Place"), 'FLOAT_VECTOR')
    b.set(end, "Geometry", b.store(points, "tried", b.f(captured, "Total")))
    return b.out(end, "Geometry")


def _on_box(b, get, r):
    """Places on the sides and on the edges of the box, by area and by length."""
    seed, size = get("Seed"), get("Box Size")
    n = b.node('ShaderNodeSeparateXYZ', {0: b.vmath('ABSOLUTE', size)})
    x, y, z = (_S(b, s) for s in n.outputs)
    pick = b.random(seed, 40)
    side = [b.math('SIGN', b.random(seed, k, -1.0, 1.0)) * 0.5 for k in (41, 42, 43)]

    def among(weights):
        """Which of three, 0 to 2, by weight."""
        at = pick * (weights[0] + weights[1] + weights[2])
        return b.less(weights[0], at) + b.less(weights[0] + weights[1], at)

    # Flat along the chosen axis on a side, free along it on an edge.
    shell = b.choose('VECTOR', among([y * z, x * z, x * y]), [b.xyz(side[0], r[1], r[2]), b.xyz(r[0], side[1], r[2]), b.xyz(r[0], r[1], side[2])])
    edge = b.choose('VECTOR', among([x, y, z]), [b.xyz(r[0], side[1], side[2]), b.xyz(side[0], r[1], side[2]), b.xyz(side[0], side[1], r[2])])
    return shell * size, edge * size


def _shape(b, get, new, source_mesh, travel, order):
    """Position and direction of a new particle in the emitter's own space.

    `travel` is how many turns around the arc have passed when it is born, `order` its place from 0 to 1 among those
    born on the same frame. Also returns the new points, as finding places inside a mesh stores something on them.
    """
    seed = get("Seed")
    angle = _along_arc(b, get, travel, order)
    cos, sin = b.math('COSINE', angle), b.math('SINE', angle)
    r1, r2 = b.random(seed, 2), b.random(seed, 3)
    radius, thickness = get("Radius"), get("Radius Thickness")

    # Ball: uniform direction, radius from the shell (Radius Thickness 0) to the whole ball (1).
    z = r1 * 2.0 - 1.0
    ring = b.math('SQRT', b.math('MAXIMUM', 1.0 - z * z, 0.0))
    ball = b.xyz(ring * cos, ring * sin, z)
    dome = b.xyz(ring * cos, ring * sin, b.math('ABSOLUTE', z))
    inner = b.math('POWER', 1.0 - thickness, 3.0)
    depth = b.math('POWER', inner + (1.0 - inner) * r2, 1 / 3) * radius
    # Cone: the outer particles lean out by the full angle.
    inner = b.math('POWER', 1.0 - thickness, 2.0)
    out = b.math('SQRT', inner + (1.0 - inner) * r2)
    lean = b.math('RADIANS', get("Angle")) * out
    spread = b.math('SINE', lean)
    cone = b.xyz(spread * cos, spread * sin, b.math('COSINE', lean))
    disc = b.xyz(cos * out * radius, sin * out * radius, 0.0)
    # Inside the cone they are further along their way. The cone gets wider, so there is more room at the far end.
    length, rise = get("Length"), b.random(seed, 44)
    wide = radius + length * b.math('SINE', b.math('RADIANS', get("Angle")))
    cube, cube_wide = radius * radius * radius, wide * wide * wide
    share = (b.math('POWER', cube + (cube_wide - cube) * rise, 1 / 3) - radius) / (wide - radius)
    share = b.switch('FLOAT', b.less(wide - radius, radius * 1e-3 + 1e-5), share, rise)
    disc = b.switch('VECTOR', get("Cone From"), disc, disc + cone * (length * share))
    r = [b.random(seed, k, -0.5, 0.5) for k in (4, 5, 6)]
    box = b.choose('VECTOR', get("Box From"), [b.xyz(*r) * get("Box Size"), *_on_box(b, get, r)])

    # Mesh: lay the triangle areas end to end as a line, so a uniform pick along it is area weighted.
    tris = b.out(b.node('GeometryNodeTriangulate', {"Mesh": source_mesh}))
    area = b.node('GeometryNodeInputMeshFaceArea')
    total = b.node('GeometryNodeAccumulateField', {"Value": b.out(area)}, data_type='FLOAT', domain='FACE')
    faces = b.f(b.node('GeometryNodeAttributeDomainSize', {"Geometry": tris}, component='MESH'), "Face Count")
    index = b.f(b.node('GeometryNodeInputIndex'))
    upto = b.sample(tris, b.out(total, "Leading"), index - 1.0, 'FLOAT', 'FACE')
    line = b.out(b.node('GeometryNodeMeshLine', {"Count": faces + 1.0}))
    line = b.out(b.node('GeometryNodeSetPosition', {
        "Geometry": line, "Position": b.xyz(b.switch('FLOAT', b.less(index, 0.5), upto, 0.0), 0.0, 0.0)}))
    curve = b.out(b.node('GeometryNodeMeshToCurve', {"Mesh": line}))
    position = b.v(b.node('GeometryNodeInputPosition'))

    def on_face(chance, r1, r2):
        """A place on the surface, and the normal there."""
        pick = b.node('GeometryNodeSampleCurve', {"Curves": curve, "Value": index, "Factor": chance},
                      data_type='FLOAT', mode='FACTOR', use_all_curves=True)
        face = b.math('MINIMUM', b.math('FLOOR', b.f(pick, "Value")), faces - 1.0)
        corner = [b.sample(tris, position, face * 3.0 + float(k), 'FLOAT_VECTOR', 'CORNER') for k in range(3)]
        root = b.math('SQRT', r1)
        return (corner[0] * (1.0 - root) + corner[1] * (root * (1.0 - r2)) + corner[2] * (root * r2),
                b.sample(tris, b.v(b.node('GeometryNodeInputNormal')), face, 'FLOAT_VECTOR', 'FACE'))

    on_mesh, normal = on_face(b.random(seed, 7), r1, r2)
    found = {}

    def another(turn):
        """The place for one round of the search."""
        if not isinstance(turn, _S):
            return on_mesh, normal
        if "place" not in found:
            found["place"] = on_face(*(b.random(seed + turn * 7.0, k) for k in (65, 66, 67)))
        return found["place"]

    inside = b.math('COMPARE', get("Shape"), 4.0, 0.1) * get("Mesh From")
    new = b.switch('GEOMETRY', inside, new, _inside(b, get, new, tris, lambda t: another(t)[0], lambda t: another(t)[1])).socket
    # From the inside they head for the side that is nearest.
    outwards = b.v(b.node('GeometryNodeSampleNearestSurface', {
        "Mesh": tris, "Value": b.v(b.node('GeometryNodeInputNormal')), "Sample Position": b.attribute("inside", 'FLOAT_VECTOR')},
        data_type='FLOAT_VECTOR'), "Value")
    on_mesh = b.switch('VECTOR', inside, on_mesh, b.attribute("inside", 'FLOAT_VECTOR'))
    normal = b.switch('VECTOR', inside, normal, outwards)

    shape, up = get("Shape"), (0.0, 0.0, 1.0)
    start = b.choose('VECTOR', shape, [disc, ball * depth, dome * depth, box, on_mesh])
    heading = b.choose('VECTOR', shape, [cone, ball, dome, up, normal])
    z = b.random(seed, 8, -1.0, 1.0)
    angle = b.random(seed, 9, 0.0, 6.2831853)
    ring = b.math('SQRT', b.math('MAXIMUM', 1.0 - z * z, 0.0))
    anywhere = b.xyz(ring * b.math('COSINE', angle), ring * b.math('SINE', angle), z)
    amount = get("Randomize Direction")
    return new, start, b.vmath('NORMALIZE', heading * (1.0 - amount) + anywhere * amount)


def _curl_noise(b, get, scrolled, strength):
    """Divergence-free turbulence, so particles swirl instead of clumping together."""
    step = 0.05
    where = b.v(b.node('GeometryNodeInputPosition')) * get("Noise Frequency")

    def field(offset):
        n = b.node('ShaderNodeTexNoise', {"Vector": where + offset, "W": scrolled + get("Seed") * 7.3,
                                          "Scale": 1.0, "Detail": get("Noise Octaves")}, noise_dimensions='4D')
        return b.v(n, "Color")

    base = field((0.0, 0.0, 0.0))
    parts = []
    for axis in range(3):
        slope = field(tuple(step if i == axis else 0.0 for i in range(3))) - base
        n = b.node('ShaderNodeSeparateXYZ', {0: slope})
        parts.append([_S(b, s) for s in n.outputs])
    dx, dy, dz = parts
    curl = b.xyz(dy[2] - dz[1], dz[0] - dx[2], dx[1] - dy[0])
    return curl * (strength / step)


def _pattern_place(b, get, start, velocity, birth):
    """Where a new particle belongs in the dissolve pattern: a position, and a distance along the stream.

    Neighbours in the liquid must get neighbouring places. Those born together are told apart by where they
    head for, those born one after the other by how far the stream has moved on in the meantime. That distance
    uses the settings and not the speed of the particle, or small differences would add up over time.
    Measured on several presets: looking further ahead than a tenth of a second, or along the stream at
    full length, puts neighbours in different cells and turns the pattern into grain.
    """
    slow, fast = _bounds(b, get, "Speed")
    pace = b.math('MAXIMUM', b.math('ABSOLUTE', slow + fast) * 0.5, 1.0)
    return start + velocity * 0.1, birth * pace * 0.5


def _timeline(b):
    """How much of the timeline has passed, from 0 to 1. Drivers know its range, so it follows without any code."""
    node = b.node('ShaderNodeMapRange', {"Value": b.f(b.node('GeometryNodeInputSceneTime'), "Frame")})
    node.name = "Timeline"
    for name, path in TIMELINE_RANGE.items():
        driver = node.inputs[name].driver_add("default_value").driver
        driver.type = 'SUM'
        variable = driver.variables.new()
        variable.type = 'CONTEXT_PROP'
        variable.targets[0].context_property, variable.targets[0].data_path = 'ACTIVE_SCENE', path
    return b.f(node)


def _dissolve(b, get, points, life):
    """Shrink the particles by a cell pattern, so that the liquid really breaks up before it is wrapped."""
    scale = b.math('DIVIDE', 1.0, get("Pattern Size"))
    warp = get("Distortion")

    def cells(where, along, dimensions, content):
        """From 0 in the middle of a cell to 1 far from every middle, with all values about equally common."""
        where, along = where * scale, along * scale if along else None
        extra = {"W": along} if along else {}
        noise = b.node('ShaderNodeTexNoise', {"Vector": where, "Scale": 1.0, "Detail": 1.0, **extra}, noise_dimensions=dimensions)
        where = where + (b.v(noise, "Color") - (0.5, 0.5, 0.5)) * (warp * 2.0)
        cell = b.node('ShaderNodeTexVoronoi', {"Vector": where, "Scale": 1.0, **extra}, voronoi_dimensions=dimensions)
        # The chance that a ball of this radius holds none of the randomly placed middles is exp(-volume).
        volume = b.math('POWER', b.f(cell, "Distance"), float(dimensions[0])) * content
        return 1.0 - b.math('EXPONENT', -volume)

    moving = cells(b.attribute("pattern", 'FLOAT_VECTOR'), b.attribute("pattern_along"), '4D', math.pi ** 2 / 2)
    still = cells(b.v(b.node('GeometryNodeInputPosition')), None, '3D', math.pi * 4 / 3)
    cell = b.switch('FLOAT', get("Dissolve Follow"), moving, still)
    cell = b.switch('FLOAT', get("Dissolve Pattern"), 1.0 - cell, cell)
    amount = b.param(get, "Dissolve Strength", _timeline(b)) - get("Dissolve by Age") * life * 2.0
    amount = b.math('MINIMUM', b.math('MAXIMUM', cell + amount, 0.0), 1.0)
    # Kept inside 0 to 1, so that strength 1 always leaves everything and -1 nothing.
    edge, soft = get("Dissolve Edge"), get("Dissolve Softness")
    low = b.math('MINIMUM', b.math('MAXIMUM', edge - soft, 0.0), 0.999)
    high = b.math('MAXIMUM', b.math('MINIMUM', edge + soft, 1.0), low + 0.001)
    keep = b.f(b.node('ShaderNodeMapRange', {"Value": amount, "From Min": low, "From Max": high},
                      interpolation_type='SMOOTHSTEP'))
    points = b.store(points, "dissolve", keep)
    points = b.out(b.node('GeometryNodeDeleteGeometry', {
        "Geometry": points, "Selection": b.less(b.attribute("dissolve"), 0.02)}, domain='POINT'))
    return b.store(points, "size", b.attribute("size") * b.attribute("dissolve"))


class _Numbers:
    """Plain number version of _Build.math, so that panel and nodes share one formula."""

    @staticmethod
    def math(op, a, b=0.0, c=0.0):
        if op == 'DIVIDE':
            return a / b if b else 0.0  # like the node
        if op == 'COMPARE':
            return float(abs(a - b) <= c)
        return {'MINIMUM': min, 'MAXIMUM': max, 'FLOOR': lambda x, _: math.floor(x), 'CEIL': lambda x, _: math.ceil(x)}[op](a, b)


def _bounds(m, get, name):
    """Lowest and highest value of a parameter. A curve counts as its multiplier, as it stays between -1 and 1."""
    p = PARAMS[name]
    main, chance = get(p.main), m.math('COMPARE', get(p.mode), float(RANDOM), 0.1)
    # Pairs are taken as they are. The second constant of the others may still have any value.
    other = main + (get(p.other) - main) * chance
    return other, (main if p.main.endswith(" Max") else m.math('MAXIMUM', main, other))


def _peak_particles(m, get):
    """Most particles alive at one time, for settings that do not change during the animation."""
    (shortest, longest), duration, loop = _bounds(m, get, "Lifetime"), get("Duration"), get("Looping")
    average = (shortest + longest) * 0.5
    steady = _bounds(m, get, "Rate")[1] * (average * loop + m.math('MINIMUM', average, duration) * (1.0 - loop))
    interval = get("Burst Interval")
    per_loop = m.math('MINIMUM', get("Burst Cycles"), m.math('CEIL', m.math('DIVIDE', duration, interval)))
    together = m.math('MINIMUM', per_loop, m.math('FLOOR', m.math('DIVIDE', longest, interval)) + 1.0)
    loops = m.math('FLOOR', m.math('DIVIDE', longest, duration)) * loop + 1.0
    total = (steady + _bounds(m, get, "Burst Count")[1] * together * loops) * get("Use Emission")
    return m.math('MAXIMUM', m.math('MINIMUM', total, get("Max Particles")), 0.0)


def _faces(m, get, count):
    """Faces of the liquid if no particles overlapped; overlap only lowers it.

    A sphere built from voxel sized quads has 6 pi r^2 of them, half more than its smooth area.
    """
    low, high = _bounds(m, get, "Size")
    square = (low * low + low * high + high * high) * (1 / 3)
    ratio = m.math('DIVIDE', get("Surface Radius") * 0.5, get("Voxel Size"))
    grown = _bounds(m, get, "Size Multiplier")[1] * get("Use Size Curve") + (1.0 - get("Use Size Curve"))
    # A tail adds the side of a cylinder. Falling makes drops faster than they were born, 5 m/s stands for that.
    slowest, fastest = _bounds(m, get, "Speed")
    length = get("Speed Stretch") * (m.math('MAXIMUM', fastest, slowest * -1.0) + 5.0)
    width = (low + high) * get("Surface Radius") * 0.5
    tail = m.math('MINIMUM', m.math('DIVIDE', length, width), surface.STREAK * surface.STEP / 2) + 1.0
    return count * square * ratio * ratio * (6 * math.pi) * (grown * grown) * tail


def _too_heavy(b, get, points):
    """Whether to show points instead of the liquid."""
    # The formula misses keyframed settings, the real count sees them.
    alive = b.f(b.node('GeometryNodeAttributeDomainSize', {"Geometry": points}, component='POINTCLOUD'), "Point Count")
    faces = _faces(b, get, b.math('MAXIMUM', _peak_particles(b, get), alive))
    return b.less(b.math('MAXIMUM', get(APPROVED), LIMIT), faces)


def new_tree():
    """A tree of the current version. Building one takes seconds, so a finished one is loaded when there is one."""
    return store.load(GROUP) or store.save(build_tree())


def build_tree():
    tree = bpy.data.node_groups.new(GROUP, 'GeometryNodeTree')
    tree.is_modifier = True
    _fill(tree)
    return tree


def _fill(tree):
    """Create the inputs and nodes of the current version in an empty tree."""
    tree[VERSION_KEY] = VERSION
    _interface(tree)
    b = _Build(tree)
    source = b.node('NodeGroupInput')

    def get(name):
        s = source.outputs[name]
        return _S(b, s, s.type == 'VECTOR')

    # matrix: emitter space -> simulation space. Identity when simulating locally.
    this = b.out(b.node('GeometryNodeObjectInfo', {"Object": b.out(b.node('GeometryNodeSelfObject'))}), "Transform")
    identity = b.out(b.node('FunctionNodeCombineTransform'))
    matrix = b.switch('MATRIX', get("Space"), this, identity)
    inverse = b.out(b.node('FunctionNodeInvertMatrix', {"Matrix": matrix}), "Matrix")
    to_local = b.out(b.node('FunctionNodeInvertMatrix', {"Matrix": this}), "Matrix")
    origin = b.point((0.0, 0.0, 0.0), matrix)

    begin = b.node('GeometryNodeSimulationInput')
    end = b.node('GeometryNodeSimulationOutput')
    begin.pair_with_output(end)
    for kind, name in (('FLOAT', "Time"), ('FLOAT', "Carry"), ('INT', "Next ID"), ('VECTOR', "Origin"),
                       ('FLOAT', "Turns"), ('FLOAT', "Scrolled")):
        end.state_items.new(kind, name)
    b.set(begin, "Origin", origin)
    dt, time = b.f(begin, "Delta Time"), b.f(begin, "Time")
    now = time + dt

    def clock(when):
        """How much of the Duration has passed, from 0 to 1. Starts over when looping."""
        part = when / get("Duration")
        return b.switch('FLOAT', get("Looping"), b.math('MINIMUM', part, 1.0), b.math('FRACT', part))

    middle = time + dt * 0.5  # of the frame, which adds up to the right total for a rate that changes
    loop = b.math('FLOOR', middle / get("Duration")) * get("Looping")

    def of_system(name, number=loop):
        return b.param(get, name, clock(middle), b.draw(get, name, number))

    def travelled(name, state, until):
        """How far something moving at this speed has come. Added up only when the speed is not a constant."""
        speed = of_system(name)
        b.set(end, state, b.f(begin, state) + speed * dt)
        return b.switch('FLOAT', b.less(get(PARAMS[name].mode), 0.5), b.f(begin, state) + speed * (until - time), until * get(name))

    # --- Emission: whole particles from the rate, with the fraction carried to the next frame.
    duration = get("Duration")
    active = b.switch('FLOAT', get("Looping"),
                      b.math('MINIMUM', now, duration) - b.math('MINIMUM', time, duration), dt)
    due = b.math('MAXIMUM', of_system("Rate"), 0.0) * active + b.f(begin, "Carry")
    steady = b.math('FLOOR', due + 1e-4)
    fired = _emitted_bursts(b, get, time)
    size = b.math('FLOOR', b.math('MAXIMUM', of_system("Burst Count", fired), 0.0) + 0.5)
    bursts = (_emitted_bursts(b, get, now) - fired) * size
    old = b.out(begin, "Geometry")
    alive = b.f(b.node('GeometryNodeAttributeDomainSize', {"Geometry": old}, component='POINTCLOUD'), "Point Count")
    room = b.math('MAXIMUM', get("Max Particles") - alive, 0.0)
    count = b.math('MINIMUM', (steady + bursts) * get("Use Emission"), room)
    b.set(end, "Time", now)
    b.set(end, "Carry", (due - steady) * get("Use Emission"))
    b.set(end, "Next ID", b.f(begin, "Next ID") + count)
    b.set(end, "Origin", origin)

    # --- Birth. A particle born part way through the frame only moves for the rest of it ("step").
    new = b.out(b.node('GeometryNodePoints', {"Count": count}))
    new = b.out(b.node('GeometryNodeSetID', {"Geometry": new, "ID": b.f(begin, "Next ID") + b.f(b.node('GeometryNodeInputIndex'))}))
    shape_object = b.out(b.node('GeometryNodeObjectInfo', {"Object": get("Shape Object")}, transform_space='RELATIVE'), "Geometry")
    seed, born = get("Seed"), b.random(get("Seed"), 10)
    order = b.f(b.node('GeometryNodeInputIndex')) / count
    birth = now - born * dt
    new, start, heading = _shape(b, get, new, b.out(b.node('GeometryNodeRealizeInstances', {"Geometry": shape_object})),
                                 travelled("Arc Speed", "Turns", birth), order)
    speed = b.param(get, "Speed", clock(birth))
    moved = origin - b.v(begin, "Origin")
    velocity = b.vmath('NORMALIZE', b.direction(heading, matrix)) * speed + moved * (b.param(get, "Inherit Velocity", clock(birth)) / dt)
    new = b.store(new, "velocity", velocity, 'FLOAT_VECTOR')
    new = b.store(new, "age", 0.0)
    new = b.store(new, "lifetime", b.param(get, "Lifetime", clock(birth)))
    new = b.store(new, "start_size", b.param(get, "Size", clock(birth)))
    new = b.store(new, "step", born * dt)
    trail = (b.v(begin, "Origin") - origin) * born  # where a moving emitter was at that moment
    new = b.out(b.node('GeometryNodeSetPosition', {"Geometry": new, "Position": b.point(start, matrix) + trail}))
    place, along = _pattern_place(b, get, b.v(b.node('GeometryNodeInputPosition')), b.attribute("velocity", 'FLOAT_VECTOR'), birth)
    new = b.store(b.store(new, "pattern", place, 'FLOAT_VECTOR'), "pattern_along", along)
    join = b.node('GeometryNodeJoinGeometry')
    b.set(join, 0, new)
    b.set(join, 0, b.store(old, "step", dt))
    points = b.out(join)

    # --- Forces, then drag.
    step, life = b.attribute("step"), b.attribute("age") / b.attribute("lifetime")
    push = b.xyz(0.0, 0.0, b.param(get, "Gravity", clock(middle)) * -9.81) + b.param(get, "Force", life)
    push = b.switch('VECTOR', get("Space"), push, b.direction(push, to_local))
    push = push + b.switch('VECTOR', get("Use Noise"), (0.0, 0.0, 0.0), _curl_noise(
        b, get, travelled("Noise Scroll", "Scrolled", now), b.param(get, "Noise Strength", life)))
    before = b.node('GeometryNodeCaptureAttribute', {"Geometry": points}, domain='POINT')
    before.capture_items.new('VECTOR', "Velocity")
    b.set(before, "Velocity", b.attribute("velocity", 'FLOAT_VECTOR'))
    points = b.out(before, "Geometry")
    velocity = (b.attribute("velocity", 'FLOAT_VECTOR') + push * step) * b.math('EXPONENT', -(b.param(get, "Drag", life) * step))
    points = b.store(points, "velocity", velocity, 'FLOAT_VECTOR')

    # --- Motion and collision.
    velocity = b.attribute("velocity", 'FLOAT_VECTOR')
    position = b.v(b.node('GeometryNodeInputPosition'))
    # Averaging the speeds before and after the step makes constant acceleration exact at any frame rate.
    move = (velocity + b.v(before, "Velocity")) * 0.5
    turned, extra, speed = _velocity(b, get, matrix, to_local, origin, position, step, life)
    use = get("Use Velocity over Lifetime")
    # What the module adds only moves the particle and does not pile up in its own velocity. Orbiting turns that along.
    move = b.switch('VECTOR', use, move, turned(move) + extra) * (step * b.switch('FLOAT', use, 1.0, speed))
    collection = b.out(b.node('GeometryNodeCollectionInfo', {"Collection": get("Colliders")}, transform_space='RELATIVE'))
    walls = b.transform(b.out(b.node('GeometryNodeRealizeInstances', {"Geometry": collection})), matrix)
    walls = b.switch('GEOMETRY', get("Use Collision"), None, walls)
    radius = b.attribute("start_size") * 0.5 * get("Radius Scale")
    # Travel to the first contact, then spend the rest of the step along the deflected path. Stopping at
    # each contact is what keeps fast particles from sliding out through corners.
    slow = b.vmath('LENGTH', push) * dt * 2.0
    gain = velocity - b.v(before, "Velocity")  # speed the forces add during the part of the step still ahead
    hits, bounces = 0.0, 3
    bounce, friction = b.param(get, "Bounce", life), b.param(get, "Friction", life)
    for i in range(bounces):
        # Look a few radii past the step: a grazing path touches the surface long before its centre does.
        ray = b.node('GeometryNodeRaycast', {"Target Geometry": walls, "Source Position": position, "Ray Direction": move,
                                             "Ray Length": b.vmath('LENGTH', move) + radius * 4.0})
        normal = b.v(ray, "Hit Normal")
        normal = normal * -b.math('SIGN', b.vmath('DOT_PRODUCT', normal, move))
        near = b.vmath('DOT_PRODUCT', position - b.v(ray, "Hit Position"), normal)
        approach = -b.vmath('DOT_PRODUCT', move, normal)
        hit = b.f(ray, "Is Hit") * b.less(near - approach, radius)
        part = b.math('MINIMUM', b.math('MAXIMUM', (near - radius) / approach, 0.0), 1.0)
        contact = position + move * part + normal * b.math('MAXIMUM', radius - near, 0.0)
        after = gain * (1.0 - part)
        arriving = velocity - after
        into = b.vmath('DOT_PRODUCT', arriving, normal)
        # Pushed into the wall by the module while its own velocity already leads away: there is nothing to turn around.
        into = b.switch('FLOAT', use, into, b.math('MINIMUM', into, 0.0))
        # Below the speed gravity adds in two steps the particle is resting, and bouncing would jitter.
        rebound = bounce * b.less(slow, b.math('ABSOLUTE', into))
        rest = move * (1.0 - part)
        rest = rest + normal * (approach * (1.0 - part) * (rebound + 1.0)) if i < bounces - 1 else (0.0, 0.0, 0.0)
        bounced = (arriving - normal * into) * (1.0 - friction) - normal * (into * rebound) + after
        position = b.switch('VECTOR', hit, position + (move if i == bounces - 1 else (0.0, 0.0, 0.0)), contact)
        # Without a hit the untouched move is carried to the last round, which applies it.
        move = b.switch('VECTOR', hit, move, rest)
        velocity = b.switch('VECTOR', hit, velocity, bounced)
        gain = b.switch('VECTOR', hit, gain, after)
        hits = hit + hits
    capture = b.node('GeometryNodeCaptureAttribute', {"Geometry": points}, domain='POINT')
    for kind, name, value in (('VECTOR', "P", position), ('VECTOR', "V", velocity), ('FLOAT', "Hit", hits)):
        capture.capture_items.new(kind, name)
        b.set(capture, name, value)
    # Orbiting turns the velocity as well, so the path is a spiral and not a ring that falls back.
    velocity = b.switch('VECTOR', use, b.v(capture, "V"), turned(b.v(capture, "V")))
    points = b.store(b.out(capture, "Geometry"), "velocity", velocity, 'FLOAT_VECTOR')
    points = b.out(b.node('GeometryNodeSetPosition', {"Geometry": points, "Position": b.v(capture, "P")}))

    # --- Death.
    points = b.store(points, "age", b.attribute("age") + step)
    dead = b.less(b.attribute("lifetime"), b.attribute("age")) + b.f(capture, "Hit") * get("Kill on Hit")
    points = b.out(b.node('GeometryNodeDeleteGeometry', {"Geometry": points, "Selection": dead}, domain='POINT'))
    b.set(end, "Geometry", points)

    # --- Look: evaluated after the simulation, so these changes need no replay.
    points = b.out(end, "Geometry")
    size = b.attribute("start_size") * b.switch('FLOAT', get("Use Size Curve"), 1.0, b.param(get, "Size Multiplier", life))
    points = b.store(points, "size", size)
    points = b.switch('GEOMETRY', get("Use Dissolve"), points, _dissolve(b, get, points, life)).socket
    ramp = b.node('ShaderNodeValToRGB', {"Factor": life}, name="Color Ramp", label="Color Ramp")
    color = b.switch('RGBA', get("Use Color Ramp"), (1.0, 1.0, 1.0, 1.0), b.out(ramp, "Color"))
    points = b.store(points, "color", color, 'FLOAT_COLOR')  # the name before 0.4.0, which Cycles reads as black
    points = b.store(points, look.COLOR, color, 'FLOAT_COLOR')
    size = b.attribute("size")
    dots = b.out(b.node('GeometryNodeSetPointRadius', {"Points": points, "Radius": size * 0.5}))
    turn = b.xyz(*(b.random(seed, k, 0.0, 6.2831853) for k in (14, 15, 16)))
    turn = b.switch('VECTOR', get("Random Rotation"), (0.0, 0.0, 0.0), turn)
    piece = b.out(b.node('GeometryNodeObjectInfo', {"Object": get("Mesh Object"), "As Instance": True}), "Geometry")
    copies = b.out(b.node('GeometryNodeInstanceOnPoints', {
        "Points": points, "Instance": piece, "Rotation": b.out(b.node('FunctionNodeEulerToRotation', {"Euler": turn})),
        "Scale": size}))
    liquid = surface.wrap(tree, points, (size * (get("Surface Radius") * 0.5)).socket, source.outputs)
    # The liquid takes the color of the particle nearest to each of its vertices.
    nearest = b.f(b.node('GeometryNodeSampleNearest', {"Geometry": points}, domain='POINT'))
    color = b.sample(points, b.attribute(look.COLOR, 'FLOAT_COLOR'), nearest, 'FLOAT_COLOR', 'POINT')
    color = b.switch('RGBA', get("Use Color Ramp"), (1.0, 1.0, 1.0, 1.0), color)
    liquid = b.store(liquid, look.COLOR, color, 'FLOAT_COLOR')
    # What the playback panel reports, as the particles themselves are gone from a liquid.
    speeds = b.node('GeometryNodeAttributeStatistic', {
        "Geometry": points, "Attribute": b.vmath('LENGTH', b.attribute("velocity", 'FLOAT_VECTOR'))}, domain='POINT')
    alive = b.f(b.node('GeometryNodeAttributeDomainSize', {"Geometry": points}, component='POINTCLOUD'), "Point Count")
    liquid = b.store(liquid, STATS, b.xyz(alive, b.f(speeds, "Min"), b.f(speeds, "Max")), 'FLOAT_VECTOR', 'FACE')
    # A switch only computes the side it shows, so a blocked liquid costs nothing. Neither do the frames
    # that a replay only passes through.
    passing = b.f(b.node('FunctionNodeInputBool', name=PASSING_NODE, label=PASSING_NODE))
    liquid = b.switch('GEOMETRY', b.math('MAXIMUM', _too_heavy(b, get, points), passing), liquid, dots)
    # Only the smoke of these particles belongs in a picture.
    feed = b.switch('GEOMETRY', b.f(b.node('GeometryNodeIsViewport')), None, dots)
    shown = b.choose('GEOMETRY', get("Render As"), [dots, copies, liquid, feed])
    material = get("Material")
    shown = b.out(b.node('GeometryNodeSetMaterial', {"Geometry": shown, "Material": material}))
    # Mesh copies keep their own materials.
    shown = b.choose('GEOMETRY', get("Render As"), [shown, copies, shown, shown])
    b.set(b.node('NodeGroupOutput'), 0, b.transform(shown, inverse))

    for p in PARAMS.values():
        signed = _row(p.module, p.main)[3] is not None and _row(p.module, p.main)[3] < 0
        for name, height in zip(p.curves, (1.0, 0.5)):
            mapping = tree.nodes[name].mapping
            mapping.clip_min_x, mapping.clip_max_x, mapping.clip_min_y, mapping.clip_max_y = 0.0, 1.0, -1.0 if signed else 0.0, 1.0
            for curve in mapping.curves:
                curve.points[0].location, curve.points[-1].location = (0.0, height), (1.0, height)
            mapping.update()
            mapping.reset_view()
    points = tree.nodes["Size Curve"].mapping.curves[0].points
    points[0].location, points[1].location = (0.0, 1.0), (1.0, 0.0)
    points.new(0.6, 0.9)
    tree.nodes["Size Curve"].mapping.update()
    # From whole to gone, either over the timeline or in half of it.
    for name, middle in zip(PARAMS["Dissolve Strength"].curves, (0.0, -1.0)):
        mapping = tree.nodes[name].mapping
        points = mapping.curves[0].points
        points[0].location, points[1].location = (0.0, 1.0), (1.0, -1.0)
        points.new(0.5, middle)
        for point in points:
            point.handle_type = 'VECTOR'
        mapping.update()
    ramp = tree.nodes["Color Ramp"].color_ramp.elements
    ramp[0].color, ramp[1].color = (0.6, 0.9, 1.0, 1.0), (0.05, 0.2, 0.7, 1.0)


def _read_curves(tree):
    out = {}
    for name in CURVES:
        node = tree.nodes.get(name)
        if node is None:
            continue
        if node.type == 'VALTORGB':
            ramp = node.color_ramp
            out[name] = (ramp.color_mode, ramp.interpolation, ramp.hue_interpolation,
                         [(e.position, tuple(e.color)) for e in ramp.elements])
        else:
            out[name] = (node.mapping.extend, [[(tuple(p.location), p.handle_type) for p in c.points] for c in node.mapping.curves])
    return out


def _write_curves(tree, saved):
    for name, data in saved.items():
        node = tree.nodes[name]
        if node.type == 'VALTORGB':
            ramp = node.color_ramp
            ramp.color_mode, ramp.interpolation, ramp.hue_interpolation, wanted = data
            while len(ramp.elements) > 1:
                ramp.elements.remove(ramp.elements[0])
            ramp.elements[0].position, ramp.elements[0].color = wanted[0]
            for position, color in wanted[1:]:
                ramp.elements.new(position).color = color
        else:
            mapping, (mapping.extend, wanted) = node.mapping, data
            for curve, each in zip(mapping.curves, wanted):
                points = curve.points
                while len(points) > 2:
                    points.remove(points[1])
                while len(points) < len(each):
                    points.new(0.5, 0.5)
                for point, (location, handle) in zip(points, each):
                    point.location, point.handle_type = location, handle
            mapping.update()


# After changing the nodes: raise VERSION, add the counts of the version before to RELEASED, run tools/package.py.
VERSION_KEY, VERSION = "vfxp_version", 6
OLD_KEYS = ("avat_version", "mfb_particles")
RENAMED = {"Volume": "Radius Thickness",  # in 0.9.0
           "Speed over Lifetime": "Velocity over Lifetime", "Use Speed Curve": "Use Velocity over Lifetime"}  # became its Speed Modifier
# Node and link counts of trees made by Advanced VAT 0.2.x, 0.3.0, 0.4.0, 0.5.0 to 0.6.3, 0.7.0, 0.8.0, 0.9.0 to 0.10.1 and 0.11.x,
# by Manta Flipbook 0.1.0 to 0.5.0, and by 1.0.0 to 2.0.0 and 2.1.0 to 2.5.0 of this add-on. Anything else was edited by hand.
RELEASED = {(517, 857), (559, 929), (584, 967), (573, 950), (616, 1005), (692, 1149), (708, 1177), (775, 1268),
            (483, 797), (1391, 2368), (1444, 2456), (1458, 2481), (1460, 2482), (1476, 2506)}




def _move_paths(moved):
    """Point keyframes and drivers at inputs that got another identifier. moved: {(object, modifier name): {old: new}}

    Those of inputs that are gone are removed, as they would move whatever has their place now.
    """
    gone = "removed_input"

    def rewrite(path, obj, start=""):
        for (owner, name), names in moved.items():
            head = f'{start}modifiers["{bpy.utils.escape_identifier(name)}"].properties.inputs.'
            if owner == obj and path.startswith(head):
                key, rest = path[len(head):].split(".", 1)
                return f"{head}{names.get(key, gone)}.{rest}"
        return path

    done = set()  # actions may be shared
    for obj in {owner for owner, _ in moved}:
        data = obj.animation_data
        for user in [data] + [s for t in data.nla_tracks for s in t.strips] if data else ():
            if user.action_slot and (user.action, user.action_slot.handle) not in done:
                done.add((user.action, user.action_slot.handle))
                for curve in fcurves(user):
                    curve.data_path = rewrite(curve.data_path, obj)
                    if gone in curve.data_path:
                        action_get_channelbag_for_slot(user.action, user.action_slot).fcurves.remove(curve)
    for name in dir(bpy.data):
        found = getattr(bpy.data, name)
        if not isinstance(found, bpy.types.bpy_prop_collection):
            continue
        for owner in found:
            data = getattr(owner, "animation_data", None)
            for curve in list(data.drivers) if data else ():
                curve.data_path = rewrite(curve.data_path, owner)
                if gone in curve.data_path:
                    data.drivers.remove(curve)
                    continue
                for target in (t for v in curve.driver.variables for t in v.targets if t.id and v.type == 'SINGLE_PROP'):
                    target.data_path = rewrite(target.data_path, target.id)


def _outdated(tree):
    return tree.get(VERSION_KEY, 0) < VERSION and (len(tree.nodes), len(tree.links)) in RELEASED


def needs_upgrade():
    """Whether the open file has particles of an older version."""
    return any(not t.library and _is_ours(t) and _outdated(t) for t in bpy.data.node_groups)


def _upgrade(tree):
    """Put a tree of the current version in place of an older one. Values, keyframes, drivers and curves are kept."""
    if not _outdated(tree):
        return
    curves = _read_curves(tree)
    new = new_tree()  # another name than the old groups, so the old add-ons leave the particles to us
    _write_curves(new, curves)
    before = {i.name: i.identifier for i in tree.interface.items_tree if i.item_type == 'SOCKET' and i.in_out == 'INPUT'}
    inputs = [i for i in new.interface.items_tree if i.item_type == 'SOCKET' and i.in_out == 'INPUT' and i.socket_type != 'NodeSocketGeometry']
    moved = {}
    for obj in bpy.data.objects:
        for mod in obj.modifiers:
            if obj.library or mod.type != 'NODES' or mod.node_group != tree:
                continue
            values = {name: slot(mod, key).value for name, key in before.items() if hasattr(slot(mod, key), "value")}
            values = {name: tuple(v) if hasattr(v, "__len__") and not isinstance(v, str) else v for name, v in values.items()}
            if "Speed Curve" in curves and "Speed Modifier Mode" not in before:
                values["Speed Modifier Mode"] = CURVE
            values.setdefault("Volume Smooth", 0)  # the liquid stays as it was
            mod.node_group = new
            for item in inputs:
                default = getattr(item, "default_value", None)
                value = values.get(item.name, default)
                slot(mod, item.identifier).value = tuple(value) if hasattr(value, "__len__") else value
            moved[obj, mod.name] = {before[i.name]: i.identifier for i in inputs if i.name in before}
    tree.user_remap(new)
    fake = tree.use_fake_user
    bpy.data.node_groups.remove(tree)
    new.use_fake_user = fake
    _move_paths(moved)


def _leave_billboards():
    """Advanced VAT 0.4.0 could show billboards. Objects that do become points again."""
    for obj in bpy.data.objects:
        # That number means MantaFlow in our own trees.
        if modifier(obj) and VERSION_KEY not in modifier(obj).node_group and value(obj, "Render As", 0) > 2:
            set_inputs(obj, **{"Render As": 0})
            match_material(obj)


def _clean_up():
    """What Advanced VAT left on objects and in the file."""
    for obj in bpy.data.objects:
        if "avat_hidden" in obj:
            del obj["avat_hidden"]
            obj["vfxp_hidden"] = True
        if look.OLD_BILLBOARD in obj:
            del obj[look.OLD_BILLBOARD]
    view = bpy.data.objects.get(look.OLD_VIEW)
    if view and not view.users:
        bpy.data.objects.remove(view)


def upgrade_trees():
    """Give trees saved by older versions the current slider ranges and features. Values are left alone."""
    _leave_billboards()
    ranges = {name: (low, high) for _, inputs in MODULES.values() for name, _, _, low, high in inputs if low is not None}
    for tree in list(bpy.data.node_groups):
        if tree.library or not _is_ours(tree):
            continue
        for item in tree.interface.items_tree:
            if item.name in RENAMED:
                item.name = RENAMED[item.name]
        _upgrade(tree)
    for tree in bpy.data.node_groups:
        if tree.library or not _is_ours(tree):
            continue
        for item in tree.interface.items_tree:
            if item.item_type == 'SOCKET' and item.in_out == 'INPUT' and item.name in ranges:
                low, high = ranges[item.name]
                if abs(item.min_value - low) > 1e-5 or abs(item.max_value - high) > 1e-5:
                    item.min_value, item.max_value = low, high
    _clean_up()


def _is_ours(tree):
    """The name alone is not enough: before 0.6.3 the preview of a bake called "Particles..." had such a name too."""
    return (tree.bl_idname == 'GeometryNodeTree' and tree.name.startswith((GROUP, *OLD_GROUPS))
            and (any(k in tree for k in (VERSION_KEY, *OLD_KEYS)) or "Render As" in tree.interface.items_tree))


def modifier(obj):
    """The particle modifier of an object, or None."""
    if obj is None or obj.type != 'MESH':
        return None
    return next((m for m in obj.modifiers if m.type == 'NODES' and m.node_group
                 and _is_ours(m.node_group)), None)


def identifiers(mod):
    return {i.name: i.identifier for i in mod.node_group.interface.items_tree
            if i.item_type == 'SOCKET' and i.in_out == 'INPUT'}


def slot(mod, identifier):
    """What holds the `value` of an input on the modifier."""
    return getattr(mod.properties.inputs, identifier)


def path(mod, identifier):
    """Where keyframes and drivers of the object find the value of an input."""
    return slot(mod, identifier).path_from_id("value")


def fcurves(user):
    """The curves that move something. user: its animation data, or a strip of it."""
    bag = action_get_channelbag_for_slot(user.action, user.action_slot) if user.action else None
    return list(bag.fcurves) if bag else []


def set_inputs(obj, **values):
    mod = modifier(obj)
    ids = identifiers(mod)
    for name, value in values.items():
        slot(mod, ids[name]).value = value
    obj.update_tag()  # Blender only does this for changes made in its interface


def curve_nodes(obj):
    """{name: node} of all curves that exist in the tree of the object."""
    nodes = modifier(obj).node_group.nodes
    return {name: nodes[name] for p in PARAMS.values() for name in p.curves if name in nodes}


def value(obj, name, missing=None):
    """`missing` stands in for an input that a tree lacks because it could not be upgraded."""
    mod = modifier(obj)
    ids = identifiers(mod)
    return slot(mod, ids[name]).value if missing is None or name in ids else missing


def active(context):
    """The particle object the panels are about: the active one, or the one behind the active part of the fluid."""
    obj, s = context.active_object, context.scene.vfx_particles
    if modifier(obj):
        return obj
    return s.particles if obj is not None and obj in (s.domain, s.camera, s.light) and modifier(s.particles) else None


def _highest(obj, name):
    """The value of an input, or its highest key when it is animated."""
    mod = modifier(obj)
    identifier = identifiers(mod)[name]
    found = [float(slot(mod, identifier).value)]
    if obj.animation_data:
        place = path(mod, identifier)
        found += [k.co.y for c in fcurves(obj.animation_data) if c.data_path == place for k in c.keyframe_points]
    return max(found)


def slots_needed(obj):
    """How many particles can be born during the longest lifetime. Alive ones then never share a slot."""
    if not value(obj, "Use Emission") and _highest(obj, "Use Emission") <= 0:
        return 2
    def most(name):
        p, modes = PARAMS[name], _highest(obj, f"{name} Mode")
        return max(_highest(obj, p.main), _highest(obj, p.other) if modes >= RANDOM else 0.0)

    longest = most("Lifetime")
    bursts = most("Burst Count") * min(
        _highest(obj, "Burst Cycles"), math.floor(longest / max(value(obj, "Burst Interval"), 1e-3)) + 1)
    if value(obj, "Looping"):
        bursts *= math.floor(longest / max(value(obj, "Duration"), 1e-3)) + 1
    return int(math.ceil(most("Rate") * longest * 1.1 + bursts)) + 2


def liquid_cost(obj):
    """Estimated faces of the liquid at its fullest, without computing it."""
    mod = modifier(obj)
    ids = identifiers(mod)

    def get(name):
        return slot(mod, ids[name]).value if name in ids else 0.0  # a tree edited by hand stays at its version

    return _faces(_Numbers, get, _peak_particles(_Numbers, get))


def seconds(obj, cost):
    """Estimated time of one frame."""
    return cost / 1e6 * (SECONDS * (1 + value(obj, "Volume Smooth", 0) / 16) + (SECONDS_THIN if value(obj, "Min Thickness", 0) > 0 else 0))


def level(cost):
    return next(name for limit, name in LEVELS if cost <= limit)


def is_blocked(obj):
    """The liquid was asked for, but points are shown because it is too heavy."""
    return value(obj, "Render As") == 2 and liquid_cost(obj) > max(LIMIT, value(obj, APPROVED))


def shows_points(obj, depsgraph):
    return any(i.object.type == 'POINTCLOUD' and i.parent and i.parent.original == obj for i in depsgraph.object_instances)


def create(context, preset='FOUNTAIN'):
    label, _, values = PRESETS[preset]
    return new_object(f"Particles {label}", context.collection, context.scene.cursor.location, values)


def new_object(name, collection, location, values):
    obj = bpy.data.objects.new(name, bpy.data.meshes.new("Particles"))
    collection.objects.link(obj)
    obj.location = location
    mod = obj.modifiers.new("Particles", 'NODES')
    mod.node_group = new_tree()
    set_inputs(obj, **values)
    match_material(obj)
    return obj


def match_material(obj):
    """Give the object a material that shows its particle colors, unless it has one of the user's."""
    set_inputs(obj, Material=look.suggest_material(obj, value(obj, "Material")))


def _choice(name, items):
    """An enum on the object that reads and writes an integer input of the modifier."""
    def read(obj):
        return value(obj, name) if modifier(obj) else 0

    def write(obj, index):
        if modifier(obj):
            set_inputs(obj, **{name: index})
            if name == "Dissolve Strength Mode" and index in {CURVE, RANDOM_CURVES} and value(obj, "Dissolve Strength") == 0:
                set_inputs(obj, **{"Dissolve Strength": 1.0})  # it multiplies the curve now, which 0 would switch off

    return bpy.props.EnumProperty(name=name, items=items, get=read, set=write, options={'SKIP_SAVE'})


CHOICES = {p.mode: ("vfxp_mode_" + name.lower().replace(" ", "_"), MODES) for name, p in PARAMS.items()} | {
           "Cone From": ("vfxp_cone_from", CONE_FROM), "Box From": ("vfxp_box_from", BOX_FROM), "Mesh From": ("vfxp_mesh_from", MESH_FROM),
           "Velocity Space": ("vfxp_velocity_space", VELOCITY_SPACES),
           "Space": ("vfxp_space", SPACES), "Shape": ("vfxp_shape", SHAPES),
           "Arc Mode": ("vfxp_arc_mode", ARC_MODES),
           "Dissolve Pattern": ("vfxp_pattern", PATTERNS), "Dissolve Follow": ("vfxp_follow", FOLLOWS),
           "Render As": ("vfxp_render", RENDERS)}


def register():
    for name, (attr, items) in CHOICES.items():
        setattr(bpy.types.Object, attr, _choice(name, items))


def unregister():
    for attr, _ in CHOICES.values():
        delattr(bpy.types.Object, attr)
