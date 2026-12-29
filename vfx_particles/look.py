# SPDX-License-Identifier: GPL-3.0-or-later
"""The material that shows particle colors and their alpha."""

import bpy

KIND, OLD_KIND = "vfxp_particles", "avat_particles"  # marks our materials
COLOR = "particle_color"  # not "color": Cycles keeps that name for itself
OLD_BILLBOARD, OLD_VIEW = "avat_material_billboard", "AVAT View"  # left behind by 0.4.0


def _material(name):
    material = bpy.data.materials.new(name)
    material[KIND] = 'SURFACE'
    material.use_nodes = True
    # Dithered transparency sorts correctly inside one mesh, which blending does not.
    material.surface_render_method = 'DITHERED'
    tree = material.node_tree
    tree.nodes.clear()
    color = tree.nodes.new('ShaderNodeAttribute')
    color.attribute_name, color.location = COLOR, (-300, 0)
    shader = tree.nodes.new('ShaderNodeBsdfPrincipled')
    output = tree.nodes.new('ShaderNodeOutputMaterial')
    output.location = (300, 0)
    tree.links.new(color.outputs["Color"], shader.inputs["Base Color"])
    tree.links.new(color.outputs["Alpha"], shader.inputs["Alpha"])
    tree.links.new(shader.outputs[0], output.inputs["Surface"])
    return material


def suggest_material(obj, current):
    """The material an object should use. The user's own materials are never replaced."""
    if current is not None and current.get(KIND, current.get(OLD_KIND, 'SURFACE')) == 'SURFACE':
        return current
    key = "vfxp_material"
    material = obj.get(key) or obj.get("avat_material_surface")
    if material is None:
        material = obj[key] = _material(f"{obj.name} Color")
    return material
