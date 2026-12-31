# SPDX-License-Identifier: GPL-3.0-or-later
import bpy

from . import emitter, playback, store


class VFXP_MT_add(bpy.types.Menu):
    bl_label = "Add Particle System"

    def draw(self, context):
        layout = self.layout
        layout.operator_enum("vfx_particles.add", "preset")
        layout.separator()
        layout.label(text="Smoke and Fire (MantaFlow)")
        layout.operator_enum("vfx_particles.create", "preset")


class _Panel:
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "VFX Particles"


def _draw_cost(layout, obj):
    if emitter.APPROVED not in emitter.identifiers(emitter.modifier(obj)):
        return  # a tree the upgrade could not handle has no guard to report on
    cost = emitter.liquid_cost(obj)
    level = emitter.level(cost)
    blocked = emitter.is_blocked(obj)
    dangerous = cost > emitter.LIMIT
    box = layout.box().column(align=True)
    row = box.row()
    row.alert = dangerous
    icon = 'ERROR' if dangerous else 'INFO' if level == "Heavy" else 'CHECKMARK'
    row.label(text=f"Liquid Cost: {level}", icon=icon)
    millions = cost / 1e6
    box.label(text=f"Up to {millions:,.2f} M faces")
    box.label(text=f"About {emitter.seconds(obj, cost):,.1f} s per frame")
    if dangerous:
        box.label(text=f"About {millions * emitter.GIGABYTES:,.1f} GB of memory")
    if blocked:
        box.label(text="Not computed, showing points instead")
        box.operator("vfx_particles.compute_anyway", icon='PLAY')
    elif emitter.value(obj, emitter.APPROVED) > emitter.LIMIT:
        box.operator("vfx_particles.protect_again", icon='LOCKED')


class VFXP_PT_particles(_Panel, bpy.types.Panel):
    bl_label = "Particle System"

    def draw(self, context):
        layout = self.layout
        if store.waiters:
            share, converting = store.progress(), "convert" in store.waiters
            row = layout.row(align=True)
            row.progress(factor=share, text=f"{'Converting old particles' if converting else 'Preparing nodes'} {share:.0%}")
            if not converting:
                row.operator("vfx_particles.cancel", text="", icon='X').nodes = True
            col = layout.column(align=True)
            col.label(text="Only once for this Blender version", icon='INFO')
            col.label(text="Please wait before editing them" if converting else "You can keep working", icon='BLANK1')
            if converting:
                return
        else:
            layout.menu("VFXP_MT_add", icon='PARTICLES')
        obj = emitter.active(context)
        mod = emitter.modifier(obj)
        if mod is None:
            layout.label(text="Add one, or select a particle object")
            return
        row = layout.row(align=True)
        share = playback.progress()
        if share is None:
            row.operator("vfx_particles.restart", icon='PLAY')
        else:
            row.progress(factor=share, text=f"Resimulating {share:.0%}")
        row.operator("object.simulation_nodes_cache_bake", text="Cache", icon='FILE_CACHE').selected = True
        row.operator("object.simulation_nodes_cache_delete", text="", icon='TRASH').selected = True
        layout.prop(context.scene.vfx_particles, "show_controls")
        _draw_cost(layout, obj)
        if mod.node_group.users > 1:
            layout.operator("vfx_particles.unique", icon='DUPLICATE')


LABELS = {"Cone From": "Emit From", "Box From": "Emit From", "Mesh From": "Emit From", "Velocity Space": "Space",
          "Orbital Offset": "Offset", "Size Multiplier": "Size",
          "Arc Mode": "Mode", "Arc Speed": "Speed", "Arc Spread": "Spread",  # they stand below Arc, like in Unity
          "Dissolve Strength": "Strength", "Dissolve by Age": "By Age", "Dissolve Pattern": "Pattern",
          "Dissolve Follow": "Follow", "Dissolve Edge": "Edge", "Dissolve Softness": "Softness"}


def _unused(obj, name):
    """Inputs that do nothing with the current choices are hidden."""
    shape = emitter.SHAPES[emitter.value(obj, "Shape")][0]
    render = emitter.RENDERS[emitter.value(obj, "Render As")][0]
    return ((name in {"Radius", "Radius Thickness", "Arc", "Arc Mode", "Arc Speed", "Arc Spread"} and shape not in emitter.ROUND)
            or (name == "Arc Speed" and emitter.ARC_MODES[emitter.value(obj, "Arc Mode")][0] not in {'LOOP', 'PING_PONG'})
            or (name == "Angle" and shape != 'CONE') or (name == "Box Size" and shape != 'BOX')
            or (name in {"Shape Object", "Mesh From"} and shape != 'MESH') or (name == "Box From" and shape != 'BOX')
            or (name == "Cone From" and shape != 'CONE') or (name == "Length" and (shape != 'CONE' or not emitter.value(obj, "Cone From")))
            or name in emitter.HIDDEN
            or (name in {"Mesh Object", "Random Rotation"} and render != 'MESH')
            or (name == "Material" and render in {'MESH', 'MANTA'})
            or (name == "Threshold" and emitter.value(obj, "Volume Smooth", 0) > 0)
            or (name in {"Surface Radius", "Speed Stretch", "Volume Smooth", "Voxel Size", "Threshold", "Adaptivity", "Smooth Iterations", "Min Thickness", "Curvature Smooth",
                         "Curvature Size"} and render != 'SURFACE'))


def _draw_param(layout, obj, mod, ids, name):
    """A value with a menu for its mode, and below what this mode needs."""
    p = emitter.PARAMS[name]
    mode, label = emitter.slot(mod, ids[p.mode]).value, LABELS.get(name, name)
    pair = p.main.endswith(" Max")
    col = layout.column(align=True)
    row = col.row(align=True)
    first, second = (p.other, p.main) if pair else (p.main, p.other)
    if mode == emitter.RANDOM:
        row.prop(emitter.slot(mod, ids[first]), "value", text=f"{label} Min")
    elif mode == emitter.CONSTANT:
        row.prop(emitter.slot(mod, ids[p.main]), "value", text=label)
    else:
        row.prop(emitter.slot(mod, ids[p.main]), "value", text=f"{label} Multiplier" if name != "Size Multiplier" else "Multiplier")
    menu = row.row(align=True)
    menu.ui_units_x = 1
    menu.prop(obj, emitter.CHOICES[p.mode][0], text="", icon_only=True)  # Blender draws the arrow itself
    if mode == emitter.RANDOM:
        col.prop(emitter.slot(mod, ids[second]), "value", text="Max")
    elif mode != emitter.CONSTANT:
        nodes = mod.node_group.nodes
        for node in [nodes.get(n) for n in p.curves[:1 if mode == emitter.CURVE else 2]]:
            if node:
                col.template_curve_mapping(node, "mapping", type='VECTOR' if node.type == 'CURVE_VEC' else 'NONE')
        col.label(text=CLOCKS[p.clock], icon='TIME')


CLOCKS = {emitter.SYSTEM: "From 0 to Duration", emitter.LIFE: "From birth to death", emitter.TIMELINE: "From Timeline Start to End"}


def _draw_timeline(layout, scene):
    """The range that is played, the same one as in Blender's own timeline."""
    kind = "frame_preview_" if scene.use_preview_range else "frame_"
    first, last = playback.limits(scene)
    col = layout.column(align=True)
    col.prop(scene, kind + "start", text="Preview Start" if scene.use_preview_range else "Timeline Start")
    col.prop(scene, kind + "end", text="End")
    fps = scene.render.fps / scene.render.fps_base
    row = layout.row()
    row.alignment = 'RIGHT'  # under the fields, not under their names
    row.label(text=f"{(last - first + 1) / fps:.2f} s at {fps:g} fps", icon='TIME')


class _Module(_Panel):
    bl_parent_id = "VFXP_PT_particles"
    bl_options = {'DEFAULT_CLOSED'}
    module = ""

    @classmethod
    def poll(cls, context):
        return "convert" not in store.waiters and emitter.modifier(emitter.active(context)) is not None

    def draw_header(self, context):
        toggle = emitter.MODULES[self.module][0]
        if toggle:
            mod = emitter.modifier(emitter.active(context))
            self.layout.prop(emitter.slot(mod, emitter.identifiers(mod)[toggle]), "value", text="")

    def draw(self, context):
        layout, obj = self.layout, emitter.active(context)
        layout.use_property_split = True
        layout.use_property_decorate = False
        mod = emitter.modifier(obj)
        ids = emitter.identifiers(mod)
        toggle, inputs = emitter.MODULES[self.module]
        if self.module == "Main":
            _draw_timeline(layout, context.scene)
        if self.module == "Shape":
            layout.prop(context.scene.vfx_particles, "show_shape")
        layout.active = toggle is None or emitter.slot(mod, ids[toggle]).value
        done = set()
        for name, kind, *_ in inputs:
            if name not in ids or _unused(obj, name):
                continue
            slot, param = emitter.slot(mod, ids[name]), emitter.PARAM_OF.get(name)
            if param and emitter.PARAMS[param].mode in ids:
                if param not in done:
                    done.add(param)
                    _draw_param(layout, obj, mod, ids, param)
                continue
            if name in emitter.CHOICES:
                layout.prop(obj, emitter.CHOICES[name][0], text=LABELS.get(name, name))
            elif kind in {'Object', 'Collection', 'Material'}:
                layout.prop_search(slot, "value", bpy.data, kind.lower() + "s", text=name)
            else:
                layout.prop(slot, "value", text=LABELS.get(name, name))
        ramp = mod.node_group.nodes.get("Color Ramp") if self.module == "Color over Lifetime" else None
        if ramp:
            layout.template_color_ramp(ramp, "color_ramp", expand=True)
        render = emitter.RENDERS[emitter.value(obj, "Render As")][0]
        if self.module in {"Render", "Color over Lifetime"} and render in {'POINTS', 'SURFACE'}:
            material = emitter.value(obj, "Material")
            if material is None:
                layout.operator("vfx_particles.material", icon='MATERIAL')
            if context.scene.render.engine == 'CYCLES' and context.scene.cycles.transparent_max_bounces < 32:
                layout.label(text="Dark spots? Raise this:", icon='INFO')
                layout.prop(context.scene.cycles, "transparent_max_bounces", text="Transparent Bounces")
            shading = context.space_data.shading.type if context.space_data.type == 'VIEW_3D' else ""
            if shading in {'SOLID', 'WIREFRAME'}:
                layout.label(text="Colors show in Material Preview", icon='INFO')
        if self.module == "Render" and render in {'MESH', 'SURFACE'} and hasattr(context.scene, "advanced_vat"):
            layout.operator("vfx_particles.to_vat", icon='EXPORT')


module_panels = tuple(
    type("VFXP_PT_module_" + name.replace(" ", "_").lower(), (_Module, bpy.types.Panel),
         {"bl_label": name, "module": name, "bl_options": set() if name in {"Main", "Emission", "Shape"} else {'DEFAULT_CLOSED'}})
    for name in emitter.MODULES)


classes = (VFXP_MT_add, VFXP_PT_particles, *module_panels)
