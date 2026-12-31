# SPDX-License-Identifier: GPL-3.0-or-later
"""Runs in a second, hidden Blender on a copy of the file: simulates and renders. Needs no add-ons.

blender -b --factory-startup job.blend -P worker.py -- job.json

Each frame becomes one RGBA picture that holds measurements instead of colors. The light is pure red, the fire
pure green and the surrounding light pure blue. Cycles calculates the three separately, so afterwards each can
be given any color and strength, including the glow of the fire on the smoke. A is the opacity of the smoke.
"""

import json
import os
import sys

import bpy
import numpy as np
from mathutils import Vector

FAINT = 0.03  # opacity of the smoke, or flame, from which something counts as part of the picture


def say(text):
    print("[VFX] " + text, flush=True)


def fluid(obj, kind):
    return next(m for m in obj.modifiers if m.type == 'FLUID' and m.fluid_type == kind)


def collect(scene, names):
    """Bring the objects into plain sight, however the user arranged or hid them."""
    out = {}
    for key, name in names.items():
        obj = out[key] = scene.objects[name]
        if obj.name not in scene.collection.objects:
            scene.collection.objects.link(obj)
        obj.hide_viewport = False
        obj.hide_set(False)
    return out


def add_colliders(name):
    """What the particles bounce off also blocks the smoke."""
    group = bpy.data.collections.get(name)
    for obj in group.all_objects if group else ():
        if obj.type != 'MESH' or any(m.type == 'FLUID' for m in obj.modifiers):
            continue
        mod = obj.modifiers.new("Fluid", 'FLUID')
        mod.fluid_type = 'EFFECTOR'
        uses = {}
        for polygon in obj.data.polygons:
            for key in polygon.edge_keys:
                uses[key] = uses.get(key, 0) + 1
        mod.effector_settings.use_plane_init = any(n == 1 for n in uses.values())  # open meshes have no inside


def pin_timeline(scene):
    """The dissolving smoke source follows the range of the timeline (see emitter._timeline), which is about to change."""
    for tree in bpy.data.node_groups:
        node = tree.nodes.get("Timeline")
        if node and node.type == 'MAP_RANGE':
            for name, value in (("From Min", scene.frame_start), ("From Max", scene.frame_end)):
                node.inputs[name].driver_remove("default_value")
                node.inputs[name].default_value = value


def bake(scene, job, parts):
    if job["colliders"]:
        add_colliders(job["colliders"])
    domain = parts["domain"]
    s = fluid(domain, 'DOMAIN').domain_settings
    # The folder first: MantaFlow deletes the files of the current one as soon as any setting is touched.
    s.cache_directory = job["cache"]
    s.cache_type = 'ALL'
    s.use_adaptive_domain = False
    s.resolution_max = job["resolution"]
    s.cache_frame_start, s.cache_frame_end = scene.frame_start, job["last"]
    pin_timeline(scene)
    scene.frame_end = job["last"]
    bpy.context.view_layer.objects.active = domain
    domain.select_set(True)
    say("Simulating")
    result = bpy.ops.fluid.bake_all()
    count = len([n for n in os.listdir(os.path.join(job["cache"], "data")) if n.startswith("fluid_data_")])
    if result != {'FINISHED'} or count < job["last"] - scene.frame_start + 1:
        raise RuntimeError("MantaFlow stopped early. The disk or memory may be full")


def smoke_points(domain, density):
    """World positions of all visible voxels, and whether they touch the walls of the domain."""
    evaluated = domain.evaluated_get(bpy.context.evaluated_depsgraph_get())
    s = fluid(evaluated, 'DOMAIN').domain_settings
    resolution = tuple(s.domain_resolution)
    seen, dense = np.zeros(resolution[::-1], bool), np.zeros(resolution[::-1], bool)
    # Thin smoke adds up along the view, here over half the domain.
    thin = FAINT / max(density * max(domain.dimensions) / 2, 0.1)
    for name, limit in (("density_grid", thin), ("flame_grid", FAINT)):
        grid = getattr(s, name)
        if len(grid) == seen.size:
            values = np.empty(seen.size, np.float32)
            grid.foreach_get(values)
            values = values.reshape(seen.shape)
            seen |= values > limit
            dense |= values > limit * 8  # a faint haze that leaves the domain is nothing to warn about
    index = np.argwhere(seen)[:, ::-1]
    if not len(index):
        return None, False
    walls = any(side.any() for grid in (dense, dense.transpose(1, 0, 2), dense.transpose(2, 0, 1)) for side in (grid[:2], grid[-2:]))
    corner = Vector(domain.bound_box[0])
    size = Vector(domain.bound_box[6]) - corner
    size = np.array([size[i] * abs(domain.matrix_world.to_scale()[i]) for i in range(3)])
    cell = size.max() / s.resolution_max / np.array([abs(v) for v in domain.matrix_world.to_scale()])
    local = np.array(corner) + (index + 0.5) * cell
    matrix = np.array(domain.matrix_world)
    return local @ matrix[:3, :3].T + matrix[:3, 3], walls


def aim(scene, job, parts):
    """Fit the camera to everything visible during the flipbook."""
    camera, domain = parts["camera"], parts["domain"]
    turn = np.array(camera.matrix_world.to_3x3().normalized())  # columns: right, up, back
    low, high, touched = np.full(3, np.inf), np.full(3, -np.inf), []
    for number, frame in enumerate(job["frames"]):
        scene.frame_set(frame)
        points, walls = smoke_points(domain, job["density"])
        if points is not None:
            seen = points @ turn
            low, high = np.minimum(low, seen.min(0)), np.maximum(high, seen.max(0))
        if walls:
            touched.append(number + 1)
        say(f"Framing {number + 1}/{len(job['frames'])}")
    if not np.isfinite(low).all():
        raise RuntimeError("There is no smoke in these frames. Simulate again, or check First Frame and the particles")
    fitted = job["auto_frame"] and camera.data.type == 'ORTHO'
    if fitted:
        voxel = max(domain.dimensions) / job["resolution"]
        width = (max(high[:2] - low[:2]) + voxel * 2) / (1 - 2 * job["margin"])
        depth = max(high[2] - low[2], width)
        place = turn @ np.array([*(low + high)[:2] / 2, high[2] + depth])
        camera.parent = None
        camera.constraints.clear()
        camera.animation_data_clear()
        matrix = camera.matrix_world.to_3x3().normalized().to_4x4()
        matrix.translation = place
        camera.matrix_world = matrix
        camera.data.ortho_scale = width
        camera.data.shift_x = camera.data.shift_y = 0
        camera.data.clip_start, camera.data.clip_end = depth * 0.01, depth * 10
    return fitted, touched


def use_gpu(scene, wanted):
    prefs = bpy.context.preferences.addons["cycles"].preferences
    for kind in [k for k in (wanted, 'OPTIX', 'CUDA', 'HIP', 'METAL', 'ONEAPI') if k and k != 'NONE']:
        try:
            prefs.compute_device_type = kind
            prefs.get_devices()
        except TypeError:
            continue  # not offered on this system
        found = [d for d in prefs.devices if d.type == kind]
        for device in prefs.devices:
            device.use = device.type == kind
        if found:
            scene.cycles.device = 'GPU'
            return f"{found[0].name} ({kind})"
    scene.cycles.device = 'CPU'
    return "CPU"


def data_material(density):
    mat = bpy.data.materials.new("VFX Data")
    nodes, links = mat.node_tree.nodes, mat.node_tree.links
    nodes.clear()
    out, volume = nodes.new('ShaderNodeOutputMaterial'), nodes.new('ShaderNodeVolumePrincipled')
    flame = nodes.new('ShaderNodeAttribute')
    flame.attribute_name = "flame"
    volume.inputs["Color"].default_value = (0.8, 0.8, 0.8, 1)
    volume.inputs["Density"].default_value = density
    volume.inputs["Emission Color"].default_value = (0, 1, 0, 1)
    links.new(flame.outputs["Factor"], volume.inputs["Emission Strength"])
    links.new(volume.outputs[0], out.inputs["Volume"])
    return mat


def denoise_opacity(scene):
    """Cycles only cleans up the colors, so the grain of the opacity is removed by the compositor."""
    tree = scene.compositing_node_group = bpy.data.node_groups.new("VFX Data", 'CompositorNodeTree')
    tree.interface.new_socket("Image", in_out='OUTPUT', socket_type='NodeSocketColor')
    layers, split = tree.nodes.new('CompositorNodeRLayers'), tree.nodes.new('CompositorNodeDenoise')
    layers.scene, layers.layer = scene, bpy.context.view_layer.name
    gray, back = tree.nodes.new('CompositorNodeCombineColor'), tree.nodes.new('CompositorNodeSeparateColor')
    alpha, out = tree.nodes.new('CompositorNodeSetAlpha'), tree.nodes.new('NodeGroupOutput')
    alpha.inputs["Type"].default_value = "Replace Alpha"  # the colors stay as they are
    split.inputs["HDR"].default_value = False
    link = tree.links.new
    for i in range(3):
        link(layers.outputs["Alpha"], gray.inputs[i])
    link(gray.outputs[0], split.inputs["Image"])
    link(split.outputs[0], back.inputs[0])
    link(layers.outputs["Image"], alpha.inputs["Image"])
    link(back.outputs[0], alpha.inputs["Alpha"])
    link(alpha.outputs[0], out.inputs["Image"])


def set_up_render(scene, job, parts):
    for obj in scene.objects:
        obj.hide_render = obj not in (parts["domain"], parts["light"], parts["camera"])
    for layer in scene.view_layers:
        layer.use = layer == bpy.context.view_layer
    bpy.context.view_layer.material_override = None
    bpy.context.view_layer.samples = 0
    domain, light = parts["domain"], parts["light"].data
    domain.data.materials.clear()
    domain.data.materials.append(data_material(job["density"]))
    for slot in domain.material_slots:
        slot.link = 'DATA'
    light.use_nodes = False
    light.color = (1, 0, 0)
    world = scene.world = bpy.data.worlds.new("VFX Data")
    world.node_tree.nodes["Background"].inputs[0].default_value = (0, 0, 1, 1)
    r = scene.render
    r.engine = 'CYCLES'
    r.resolution_x = r.resolution_y = job["pixels"]
    r.resolution_percentage, r.pixel_aspect_x, r.pixel_aspect_y = 100, 1, 1
    r.film_transparent, r.use_motion_blur, r.use_border = True, False, False
    denoise_opacity(scene)
    r.use_compositing = True
    r.use_sequencer = r.use_multiview = r.use_stamp = r.use_simplify = False
    r.image_settings.file_format, r.image_settings.color_mode, r.image_settings.color_depth = 'OPEN_EXR', 'RGBA', '16'
    r.image_settings.color_management = 'FOLLOW_SCENE'
    r.use_file_extension = r.use_overwrite = True
    r.use_persistent_data = False
    scene.camera = parts["camera"]
    c = scene.cycles
    c.samples, c.use_adaptive_sampling, c.use_denoising = job["samples"], True, True
    c.max_bounces, c.volume_bounces = max(job["bounces"], 1), job["bounces"]
    c.sample_clamp_indirect = 10
    say("Device " + use_gpu(scene, job["device"]))


def render(scene, job, parts):
    # The user's file has the cache of the last simulation, a fresh one was set by bake().
    fitted, touched = aim(scene, job, parts)
    set_up_render(scene, job, parts)
    os.makedirs(job["pictures"], exist_ok=True)
    for number, frame in enumerate(job["frames"]):
        scene.frame_set(frame)
        scene.render.filepath = os.path.join(job["pictures"], f"cell_{number:04}.exr")
        bpy.ops.render.render(write_still=True)
        say(f"Rendering {number + 1}/{len(job['frames'])}")
    camera, start = parts["camera"], parts["particles"].matrix_world.translation
    offset = camera.matrix_world.inverted() @ start
    return {"frames": len(job["frames"]), "pixels": job["pixels"], "touched": touched, "fitted": fitted,
            "matrix": [list(row) for row in camera.matrix_world], "ortho": camera.data.type == 'ORTHO',
            "width": camera.data.ortho_scale, "emitter": [offset.x, offset.y],
            "fps": scene.render.fps / scene.render.fps_base / job["step"]}


def main():
    with open(sys.argv[-1], encoding="utf-8") as f:
        job = json.load(f)
    scene = bpy.data.scenes[job["scene"]]
    bpy.context.window.scene = scene
    parts = collect(scene, job["objects"])
    for name in job["idle"]:
        scene.objects[name].hide_viewport = True
    result = {}
    if job["bake"]:
        bake(scene, job, parts)
    if job["render"]:
        result = render(scene, job, parts)
    with open(job["result"], "w", encoding="utf-8") as f:
        json.dump(result, f)
    say("Done")


if __name__ == "__main__":
    try:
        main()
    except Exception as ex:
        import traceback
        traceback.print_exc()
        say(f"Error {ex}")
        sys.stdout.flush()
        os._exit(1)
