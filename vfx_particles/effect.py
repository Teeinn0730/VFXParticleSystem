# SPDX-License-Identifier: GPL-3.0-or-later
"""Builds the scene of an effect: particles -> source mesh -> MantaFlow domain, with a camera and a light.

MantaFlow reads a source as a mesh, and takes its velocity by comparing vertices of two frames. That only works
while the number of vertices stays the same, so the source has a fixed number of balls, the slots. A particle
occupies slot (id modulo count) for its whole life. When a slot changes hands its ball jumps, which would look
like enormous speed; the vertex group "emit" is 0 on that frame, and MantaFlow scales the velocity by it.
"""

import math

import bmesh
import bpy
import numpy as np

from . import emitter

GROUP = "VFX Fluid Source"
COLLECTION = "VFX Fluid"
RAMPS = "VFX Fire Ramp"
MAX_SLOTS = 4000
WEIGHT = "emit"

# particles: inputs that differ from their defaults, flow, domain: native MantaFlow settings, scene: ours
# What all of these particles have in common. Smoke wants few, large and short lived ones.
BASE = {"Render As": emitter.MANTA, "Lifetime Min": 0.3, "Lifetime Max": 0.8, "Speed Min": 1.0, "Speed Max": 2.0, "Size Min": 0.2,
        "Size Max": 0.35, "Gravity": 0.0, "Rate": 60.0, "Radius": 0.25, "Max Particles": MAX_SLOTS}
MARK = "vfxp_effect"  # on particles that were made for an effect, and go when it is replaced
PRESETS = {
    'EXPLOSION': {
        "name": "Explosion", "info": "One blast that turns into dark smoke",
        "particles": {
            "Rate": 0.0, "Looping": False, "Shape": 1, "Radius": 0.2, "Burst Count": 90, "Lifetime Min": 0.2, "Lifetime Max": 0.6, "Speed Min": 1.0, "Speed Max": 4.5,
            "Size Min": 0.25, "Size Max": 0.45, "Gravity": 0.1, "Drag": 2.5},
        "flow": {"flow_type": 'BOTH', "density": 1.0, "fuel_amount": 1.0, "temperature": 1.5},
        "domain": {"alpha": 0.6, "beta": 1.0, "vorticity": 0.03, "burning_rate": 0.75, "flame_smoke": 1.0,
                   "flame_vorticity": 0.5, "use_dissolve_smoke": True, "dissolve_speed": 40},
        "size": (8.0, 8.0, 8.0), "above": 1.2, "scene": {"first_frame": 2, "fade_out": 10}},
    'FIRE': {
        "name": "Fire", "info": "Steady flames",
        "particles": {
            "Rate": 120.0, "Lifetime Min": 0.2, "Lifetime Max": 0.5, "Speed Min": 0.5, "Speed Max": 1.5,
            "Size Min": 0.15, "Size Max": 0.3, "Radius": 0.4, "Angle": 10.0},
        "flow": {"flow_type": 'FIRE', "fuel_amount": 1.0, "temperature": 2.0},
        "domain": {"alpha": 0.5, "beta": 1.0, "vorticity": 0.1, "burning_rate": 0.7, "flame_smoke": 0.4,
                   "flame_vorticity": 0.6, "use_dissolve_smoke": True, "dissolve_speed": 15},
        "size": (5.0, 5.0, 7.0), "above": 2.2, "scene": {"first_frame": 30, "fade_out": 0}},
    'SMOKE': {
        "name": "Smoke", "info": "Rising plume without fire",
        "particles": {
            "Rate": 60.0, "Lifetime Min": 0.3, "Lifetime Max": 0.8, "Speed Min": 1.0, "Speed Max": 2.5, "Use Noise": True, "Noise Strength": 6.0,
            "Size Min": 0.2, "Size Max": 0.35},
        "flow": {"flow_type": 'SMOKE', "density": 1.0, "temperature": 1.0},
        "domain": {"alpha": 0.4, "beta": 1.6, "vorticity": 0.04, "use_dissolve_smoke": True, "dissolve_speed": 45},
        "size": (6.0, 6.0, 9.0), "above": 3.5, "scene": {"first_frame": 45, "fade_out": 0}},
}


# --- Source

def _ball(subdivisions):
    bm = bmesh.new()
    bmesh.ops.create_icosphere(bm, subdivisions=subdivisions, radius=1.0)
    bm.verts.ensure_lookup_table()
    verts = np.array([v.co for v in bm.verts], np.float32)
    faces = np.array([[v.index for v in f.verts] for f in bm.faces], np.int32)
    bm.free()
    return verts, faces


def _fill_source_mesh(obj, slots):
    mesh = obj.data
    if mesh.get("vfxp_slots") == slots:
        return
    verts, faces = _ball(2 if slots <= 600 else 1)
    count = len(verts)
    every = (np.tile(faces, (slots, 1)) + np.repeat(np.arange(slots, dtype=np.int32), len(faces))[:, None] * count).ravel()
    mesh.clear_geometry()
    mesh.vertices.add(slots * count)
    mesh.loops.add(len(every))
    mesh.polygons.add(len(every) // 3)
    mesh.vertices.foreach_set("co", np.zeros(slots * count * 3, np.float32))
    mesh.loops.foreach_set("vertex_index", every)
    mesh.polygons.foreach_set("loop_start", np.arange(0, len(every), 3, dtype=np.int32))
    mesh.update()
    slot = mesh.attributes.new("slot", 'INT', 'POINT')
    slot.data.foreach_set("value", np.repeat(np.arange(slots, dtype=np.int32), count))
    out = mesh.attributes.new("out", 'FLOAT_VECTOR', 'POINT')
    out.data.foreach_set("vector", np.tile(verts, (slots, 1)).ravel())
    group = obj.vertex_groups.get(WEIGHT) or obj.vertex_groups.new(name=WEIGHT)
    group.add(range(slots * count), 1.0, 'REPLACE')
    mesh["vfxp_slots"] = slots


def _source_tree():
    tree = bpy.data.node_groups.get(GROUP)
    if tree:
        return tree
    tree = bpy.data.node_groups.new(GROUP, 'GeometryNodeTree')
    tree.is_modifier = True
    face = tree.interface
    face.new_socket("Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
    for name, kind in (("Geometry", 'Geometry'), ("Particles", 'Object'), ("Slots", 'Int'), ("Smallest Radius", 'Float'),
                       ("Size Scale", 'Float'), ("Frame Time", 'Float')):
        face.new_socket(name, in_out='INPUT', socket_type='NodeSocket' + kind)
    link_ = tree.links.new

    def node(kind, inputs=None, **props):
        n = tree.nodes.new(kind)
        n.location = (len(tree.nodes) // 5 * 200, -(len(tree.nodes) % 5) * 220)
        for k, v in props.items():
            setattr(n, k, v)
        for k, v in (inputs or {}).items():
            s = n.inputs[k] if isinstance(k, int) else next(i for i in n.inputs if i.name == k and i.enabled)
            if isinstance(v, bpy.types.NodeSocket):
                link_(v, s)
            else:
                s.default_value = v
        return n

    def out(n, name=None):
        return next(s for s in n.outputs if s.enabled and (name is None or s.name == name))

    def math_(op, *args):
        return out(node('ShaderNodeMath', dict(enumerate(args)), operation=op))

    def vector(op, a, b):
        return out(node('ShaderNodeVectorMath', {0: a, "Scale" if op == 'SCALE' else 1: b}, operation=op))

    def attribute(name, kind='FLOAT'):
        return out(node('GeometryNodeInputNamedAttribute', {"Name": name}, data_type=kind), "Attribute")

    def xyz(x):
        return out(node('ShaderNodeCombineXYZ', {0: x}))

    given = node('NodeGroupInput').outputs
    info = node('GeometryNodeObjectInfo', {"Object": given["Particles"]}, transform_space='RELATIVE')
    # Shrunk to nothing is as good as dead.
    particles = out(node('GeometryNodeDeleteGeometry', {"Geometry": out(info, "Geometry"), "Selection": math_('LESS_THAN', attribute("size"), 2e-4)},
                         domain='POINT'))
    # Particles laid out along a line at the number of their slot, so the nearest one answers "who is in slot n".
    key = math_('FLOORED_MODULO', out(node('GeometryNodeInputID')), given["Slots"])
    line = out(node('GeometryNodeSetPosition', {"Geometry": particles, "Position": xyz(key)}))
    slot = attribute("slot", 'INT')
    who = out(node('GeometryNodeSampleNearest', {"Geometry": line, "Sample Position": xyz(slot)}, domain='POINT'))

    def of_particle(value, kind='FLOAT', geometry=particles):
        return out(node('GeometryNodeSampleIndex', {"Geometry": geometry, "Value": value, "Index": who}, data_type=kind, domain='POINT'))

    place = out(node('GeometryNodeInputPosition'))
    gap = vector('DISTANCE', of_particle(place, 'FLOAT_VECTOR', line), xyz(slot))
    # An empty slot hides as a point inside the ball of some living particle. Even a point with weight 0 fills a voxel
    # when it lies exactly on the grid, so it must not lie in the open. Without any particles the mesh is removed.
    some = math_('GREATER_THAN', out(node('GeometryNodeAttributeDomainSize', {"Geometry": particles}, component='POINTCLOUD'), "Point Count"), 0.5)
    taken = math_('MULTIPLY', math_('LESS_THAN', gap, 0.5), some)
    settled = math_('MULTIPLY', taken, math_('GREATER_THAN', of_particle(attribute("age")), math_('MULTIPLY', given["Frame Time"], 1.0001)))

    radius = math_('MULTIPLY', of_particle(attribute("size")), math_('MULTIPLY', given["Size Scale"], 0.5))
    # Thinner than a voxel a ball would slip between the grid points.
    radius = math_('MAXIMUM', radius, given["Smallest Radius"])
    away = attribute("out", 'FLOAT_VECTOR')
    # Stretch along the path of one frame, so fast particles leave a streak instead of separate puffs.
    speed = of_particle(attribute("velocity", 'FLOAT_VECTOR'), 'FLOAT_VECTOR')
    along = vector('DOT_PRODUCT', away, vector('NORMALIZE', speed, (0, 0, 0)))
    streak = vector('SCALE', speed, math_('MULTIPLY', math_('MULTIPLY', along, given["Frame Time"]), 0.5))
    shape = vector('ADD', vector('SCALE', away, radius), streak)
    centre = of_particle(place, 'FLOAT_VECTOR')
    hideout = out(node('GeometryNodeSampleIndex', {"Geometry": particles, "Value": place, "Index": 0}, data_type='FLOAT_VECTOR', domain='POINT'))
    target = out(node('GeometryNodeSwitch', {"Switch": taken, "False": hideout, "True": vector('ADD', centre, shape)},
                      input_type='VECTOR'))
    # Weight first: it must be read before anything moves.
    mesh = out(node('GeometryNodeStoreNamedAttribute', {"Geometry": given["Geometry"], "Name": WEIGHT, "Value": settled},
                    data_type='FLOAT', domain='POINT'))
    mesh = out(node('GeometryNodeSetPosition', {"Geometry": mesh, "Position": target}))
    mesh = out(node('GeometryNodeSwitch', {"Switch": some, "True": mesh}, input_type='GEOMETRY'))
    link_(mesh, node('NodeGroupOutput').inputs[0])
    return tree


def cell_size(domain, resolution):
    return max(domain.dimensions) / resolution


def update_source(scene, resolution):
    """Match the source to the current particle settings. Returns a warning or None."""
    s = scene.vfx_particles
    needed = emitter.slots_needed(s.particles)
    slots = min(needed, MAX_SLOTS)
    source = s.source
    _fill_source_mesh(source, slots)
    flow_settings(s).density_vertex_group = WEIGHT  # Blender ignores the name of a group that does not exist yet
    mod = next(m for m in source.modifiers if m.type == 'NODES')
    ids = {i.name: i.identifier for i in mod.node_group.interface.items_tree if i.in_out == 'INPUT'}
    values = {"Particles": s.particles, "Slots": slots, "Smallest Radius": cell_size(s.domain, resolution) * 0.7,
              "Size Scale": s.source_scale, "Frame Time": scene.render.fps_base / scene.render.fps}
    for name, value in values.items():
        mod[ids[name]] = value
    mod.node_group = mod.node_group  # makes Blender notice the particle object
    source.update_tag()
    if needed > MAX_SLOTS:
        return f"Up to {needed} particles are alive, only {MAX_SLOTS} can feed the fluid. Lower Rate or Lifetime"
    return None


# --- Scene

def _collection(scene):
    found = bpy.data.collections.get(COLLECTION) or bpy.data.collections.new(COLLECTION)
    if found.name not in scene.collection.children:
        scene.collection.children.link(found)
    return found


def _smoke_material(obj):
    """What the viewport shows. The render replaces the colors to measure light and fire separately."""
    mat = bpy.data.materials.new("VFX Smoke")
    mat.use_nodes = True
    nodes, links = mat.node_tree.nodes, mat.node_tree.links
    nodes.clear()
    out, volume = nodes.new('ShaderNodeOutputMaterial'), nodes.new('ShaderNodeVolumePrincipled')
    flame, scale = nodes.new('ShaderNodeAttribute'), nodes.new('ShaderNodeMath')
    for i, n in enumerate((flame, scale, volume, out)):
        n.location = (i * 220, 0)
    volume.name = "VFX Volume"
    volume.inputs["Color"].default_value = (0.5, 0.5, 0.5, 1)
    volume.inputs["Density"].default_value = 5.0
    volume.inputs["Emission Color"].default_value = (1.0, 0.3, 0.05, 1)
    flame.attribute_name = "flame"
    scale.operation, scale.inputs[1].default_value = 'MULTIPLY', 8.0
    links.new(flame.outputs["Fac"], scale.inputs[0])
    links.new(scale.outputs[0], volume.inputs["Emission Strength"])
    links.new(volume.outputs[0], out.inputs["Volume"])
    obj.data.materials.append(mat)


def ramp_node(settings, create=False):
    tree = settings.ramps
    if tree is None and create:
        tree = settings.ramps = bpy.data.node_groups.new(RAMPS, 'ShaderNodeTree')
        tree.nodes.new('ShaderNodeValToRGB').name = "Ramp"
    return tree.nodes.get("Ramp") if tree else None


def _apply(target, values):
    for name, value in values.items():
        setattr(target, name, value)


def _box_mesh(size):
    mesh = bpy.data.meshes.new("Fluid Domain")
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1.0)
    bmesh.ops.scale(bm, vec=size, verts=bm.verts)
    bm.to_mesh(mesh)
    bm.free()
    return mesh


def _delete(obj):
    if obj:
        data = obj.data
        bpy.data.objects.remove(obj)
        if data and not data.users:
            bpy.data.batch_remove([data])


def remove(scene):
    """Delete everything but the particles."""
    s = scene.vfx_particles
    for name in ("source", "domain", "camera", "light"):
        _delete(getattr(s, name))
    s.baked = ""


def create(context, preset, particles=None):
    """Set up a whole effect in place of the one before, for the given particles or for new ones."""
    scene = context.scene
    s, p = scene.vfx_particles, PRESETS[preset]
    remove(scene)
    old = s.particles if emitter.modifier(s.particles) and s.particles.name in scene.objects else None
    place = scene.cursor.location.copy()
    if old and old != particles:
        if old.get(MARK) and emitter.value(old, "Render As") == emitter.MANTA:
            place = old.location.copy()
            _delete(old)
        elif emitter.value(old, "Render As") == emitter.MANTA:
            emitter.set_inputs(old, **{"Render As": 0})
    if particles is None:
        particles = emitter.new_object(f"{p['name']} Particles", _collection(scene), place, {**BASE, **p["particles"]})
        particles[MARK] = True
    else:
        emitter.set_inputs(particles, **{"Render As": emitter.MANTA})
    context.view_layer.update()
    s.particles = particles
    where = particles.matrix_world.translation.copy()
    group = _collection(scene)

    def add(name, data):
        obj = bpy.data.objects.new(name, data)
        group.objects.link(obj)
        return obj

    source = s.source = add("Fluid Source", bpy.data.meshes.new("Fluid Source"))
    source.modifiers.new("Source", 'NODES').node_group = _source_tree()
    mod = source.modifiers.new("Fluid", 'FLUID')
    mod.fluid_type = 'FLOW'
    _apply(mod.flow_settings, {"flow_behavior": 'INFLOW', "surface_distance": 0.5, "volume_density": 1.0, "use_initial_velocity": True, **p["flow"]})
    source.hide_render = source.hide_viewport = source.hide_select = True

    domain = s.domain = add("Fluid Domain", _box_mesh(p["size"]))
    domain.location = where
    domain.location.z += p["above"]
    domain.display_type = 'WIRE'
    mod = domain.modifiers.new("Fluid", 'FLUID')
    mod.fluid_type = 'DOMAIN'
    _apply(mod.domain_settings, {"domain_type": 'GAS', "cache_type": 'ALL', "resolution_max": s.preview_resolution,
                                 "use_adaptive_domain": False, **p["domain"]})
    _smoke_material(domain)

    camera = s.camera = add("Flipbook Camera", bpy.data.cameras.new("Flipbook Camera"))
    camera.data.type = 'ORTHO'
    camera.data.ortho_scale = max(p["size"])
    camera.location = domain.location
    camera.location.y -= max(p["size"]) * 2
    camera.rotation_euler = (math.pi / 2, 0, 0)
    light = s.light = add("Flipbook Light", bpy.data.lights.new("Flipbook Light", 'SUN'))
    light.location = domain.location
    light.location.z += p["size"][2] * 0.7
    light.rotation_euler = (math.radians(20), math.radians(50), 0)  # from the upper right, a little in front
    light.data.energy = 4.0

    for name, value in p["scene"].items():
        setattr(s, name, value)
    s.show_smoke = True
    ramp_node(s, create=True)
    if not s.look_ready:
        s.look = 'NATURAL'
    s.asset_name = p["name"]
    scene.frame_end = max(scene.frame_end, s.last_frame())
    context.view_layer.update()
    update_source(scene, s.preview_resolution)
    return particles


def problems(scene):
    """Why nothing can be simulated right now, or an empty text."""
    s = scene.vfx_particles
    if not (s.source and s.domain and s.camera and s.light):
        return "Create an effect first"
    missing = [o.name for o in (s.source, s.domain, s.camera, s.light) if o.name not in scene.objects]
    if missing:
        return f"{missing[0]} is not in this scene"
    if not emitter.modifier(s.particles) or s.particles.name not in scene.objects:
        return "The particles are missing, create the effect again"
    if emitter.value(s.particles, "Render As") != emitter.MANTA:
        return f"Set Render As of {s.particles.name} to MantaFlow"
    if not domain_settings(s) or not flow_settings(s):
        return "The Fluid modifier is missing, create the effect again"
    if s.first_frame <= scene.frame_start:
        return f"First Frame must be after {scene.frame_start}, where the particles start"
    return ""


def domain_settings(s):
    return next((m.domain_settings for m in s.domain.modifiers if m.type == 'FLUID' and m.fluid_type == 'DOMAIN'), None) if s.domain else None


def flow_settings(s):
    return next((m.flow_settings for m in s.source.modifiers if m.type == 'FLUID' and m.fluid_type == 'FLOW'), None) if s.source else None
