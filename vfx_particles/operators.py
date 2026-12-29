# SPDX-License-Identifier: GPL-3.0-or-later
import bpy

from . import emitter, jobs, playback, store


class Prepared:
    """An operator that adds particles. When their nodes have to be made first, it waits for the hidden Blender and
    leaves the interface free. Scripts get the result at once instead, however long that takes."""

    @staticmethod
    def free(cls):
        if store.waiters:
            cls.poll_message_set("Wait until the nodes are prepared")
        return not store.waiters

    def builds(self, context):
        return True

    def invoke(self, context, event):
        if not self.builds(context) or store.ready(emitter.GROUP):
            return self.execute(context)
        store.request("add")
        self.timer = context.window_manager.event_timer_add(0.1, window=context.window)
        context.window_manager.modal_handler_add(self)
        jobs.redraw()
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        if event.type == 'ESC' or "add" not in store.waiters:  # the cancel button was pressed
            self.cancel(context)
            self.report({'WARNING'}, "Cancelled")
            return {'CANCELLED'}
        if event.type != 'TIMER':
            return {'PASS_THROUGH'}
        jobs.redraw()
        if store.running():
            return {'PASS_THROUGH'}
        self.cancel(context)
        if not self.poll(context):  # the user went on working
            self.report({'WARNING'}, "The particles are ready. Return to Object Mode and add them again")
            return {'CANCELLED'}
        return self.execute(context)

    def cancel(self, context):
        """Also called by Blender when it closes the window."""
        context.window_manager.event_timer_remove(self.timer)
        store.release("add")
        jobs.redraw()


class VFXP_OT_add_particles(Prepared, bpy.types.Operator):
    bl_idname = "vfx_particles.add"
    bl_label = "Add Particle System"
    bl_description = "Add a particle object at the 3D cursor"
    bl_options = {'REGISTER', 'UNDO'}

    preset: bpy.props.EnumProperty(name="Preset", items=[(k, v[0], v[1]) for k, v in emitter.PRESETS.items()])

    @classmethod
    def poll(cls, context):
        return cls.free(cls) and context.mode == 'OBJECT'

    def execute(self, context):
        obj = emitter.create(context, self.preset)
        for o in context.selected_objects:
            o.select_set(False)
        obj.select_set(True)
        context.view_layer.objects.active = obj
        return {'FINISHED'}


class _OnParticles:
    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT' and emitter.active(context) is not None


class VFXP_OT_restart(_OnParticles, bpy.types.Operator):
    bl_idname = "vfx_particles.restart"
    bl_label = "Restart"
    bl_description = "Jump to the first frame and play, which applies changed settings to the whole simulation"

    def execute(self, context):
        playback.restart(context.scene)
        return {'FINISHED'}


class VFXP_OT_playback_value(bpy.types.Operator):
    bl_idname = "vfx_particles.playback_value"
    bl_label = "Type a Value"
    bl_options = {'INTERNAL'}

    name: bpy.props.StringProperty(options={'SKIP_SAVE'})

    def invoke(self, context, event):
        self.before = getattr(context.scene.vfx_particles, self.name)
        return context.window_manager.invoke_props_dialog(self, width=240)

    def cancel(self, context):
        setattr(context.scene.vfx_particles, self.name, self.before)

    def draw(self, context):
        row = self.layout.row()
        row.activate_init = True
        row.prop(context.scene.vfx_particles, self.name)

    def execute(self, context):
        return {'FINISHED'}


class VFXP_OT_particle_material(_OnParticles, bpy.types.Operator):
    bl_idname = "vfx_particles.material"
    bl_label = "Add Color Material"
    bl_description = "Particles have no material, so Color and Alpha are not visible. Add one that shows them"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        emitter.match_material(emitter.active(context))
        return {'FINISHED'}


class VFXP_OT_compute_anyway(_OnParticles, bpy.types.Operator):
    bl_idname = "vfx_particles.compute_anyway"
    bl_label = "Compute Anyway"
    bl_description = ("Compute the liquid although it may freeze Blender. Save your file first. "
                      "Making it heavier than it is now brings the protection back")
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        obj = emitter.active(context)
        # A little headroom for rounding between Python and the nodes.
        emitter.set_inputs(obj, **{emitter.APPROVED: emitter.liquid_cost(obj) * 1.01})
        return {'FINISHED'}


class VFXP_OT_protect_again(_OnParticles, bpy.types.Operator):
    bl_idname = "vfx_particles.protect_again"
    bl_label = "Protect Again"
    bl_description = "Withdraw Compute Anyway: show points whenever the liquid is dangerously heavy"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        emitter.set_inputs(emitter.active(context), **{emitter.APPROVED: 0.0})
        return {'FINISHED'}


class VFXP_OT_unique_particles(_OnParticles, bpy.types.Operator):
    bl_idname = "vfx_particles.unique"
    bl_label = "Make Curves Unique"
    bl_description = "This object shares its curves with a duplicate. Give it a copy of its own"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        mod = emitter.modifier(emitter.active(context))
        mod.node_group = mod.node_group.copy()
        return {'FINISHED'}


class VFXP_OT_particles_to_vat(_OnParticles, bpy.types.Operator):
    bl_idname = "vfx_particles.to_vat"
    bl_label = "Set Up Fluid VAT"
    bl_description = "Point the panels of Advanced VAT at this particle object. Then choose a directory and press Bake VAT"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return super().poll(context) and hasattr(context.scene, "advanced_vat")

    def execute(self, context):
        obj, s = emitter.active(context), context.scene.advanced_vat
        obj.select_set(True)
        context.view_layer.objects.active = obj
        s.mode, s.target, s.asset_name = 'FLUID', 'SELECTION', obj.name
        self.report({'INFO'}, "Fluid VAT is set up. Press Bake VAT in the Advanced VAT tab")
        return {'FINISHED'}


classes = (VFXP_OT_add_particles, VFXP_OT_restart, VFXP_OT_playback_value, VFXP_OT_particle_material, VFXP_OT_compute_anyway,
           VFXP_OT_protect_again, VFXP_OT_unique_particles, VFXP_OT_particles_to_vat)
