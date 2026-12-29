# SPDX-License-Identifier: GPL-3.0-or-later
import bpy
from bpy.props import BoolProperty, EnumProperty

from . import effect, emitter, export, jobs, preview, store
from .operators import Prepared

_presets = [(k, v["name"], v["info"]) for k, v in effect.PRESETS.items()]


class _Idle:
    @classmethod
    def poll(cls, context):
        if jobs.job or jobs.exporting is not None:
            cls.poll_message_set("Wait until the current job is done")
            return False
        return context.mode == 'OBJECT'


class VFXP_OT_create(Prepared, _Idle, bpy.types.Operator):
    bl_idname = "vfx_particles.create"
    bl_label = "Add Smoke and Fire"
    bl_description = "Set up fluid, camera and light, and particles that feed them. A scene has one effect, an earlier one is replaced"
    bl_options = {'REGISTER', 'UNDO'}

    preset: EnumProperty(name="Preset", items=_presets)
    keep_particles: BoolProperty(name="Keep Particles", description="Use the active particles, or those of the current effect, "
                                 "instead of new ones", options={'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return cls.free(cls) and super().poll(context)

    def kept(self, context):
        s = context.scene.vfx_particles
        return (emitter.active(context) or (s.particles if emitter.modifier(s.particles) else None)) if self.keep_particles else None

    def builds(self, context):
        return self.kept(context) is None

    def execute(self, context):
        obj = effect.create(context, self.preset, self.kept(context))
        for o in context.selected_objects:
            o.select_set(False)
        obj.select_set(True)
        context.view_layer.objects.active = obj
        return {'FINISHED'}


class VFXP_OT_run(_Idle, bpy.types.Operator):
    bl_idname = "vfx_particles.run"
    bl_label = "Run"

    bake: BoolProperty(options={'SKIP_SAVE'})
    render: BoolProperty(options={'SKIP_SAVE'})
    final: BoolProperty(options={'SKIP_SAVE'})

    @classmethod
    def description(cls, context, p):
        if p.bake and p.render:
            return "Simulate at the final resolution, then render all cells. Runs in the background, you can keep working"
        if p.bake:
            return "Simulate the smoke in the background. Then play the timeline to watch it"
        return "Render all cells from the finished simulation in the background"

    def execute(self, context):
        try:
            jobs.start(context.scene, self.bake, self.render, self.final)
            if bpy.app.background:
                jobs.wait()
        except jobs.JobError as ex:
            self.report({'ERROR'}, str(ex))
            return {'CANCELLED'}
        return {'FINISHED'}


class VFXP_OT_cancel(bpy.types.Operator):
    bl_idname = "vfx_particles.cancel"
    bl_label = "Cancel"
    bl_description = "Stop this work. Earlier results are kept"

    nodes: BoolProperty(options={'SKIP_SAVE'})

    def execute(self, context):
        if self.nodes:
            store.release("add")  # the operator that waits notices
            jobs.redraw()
            return {'FINISHED'}
        jobs.exporting = None  # the export notices on its next step
        jobs.cancel()
        jobs.redraw()
        return {'FINISHED'}


class VFXP_OT_preview(bpy.types.Operator):
    bl_idname = "vfx_particles.preview"
    bl_label = "Open Preview"
    bl_description = "Open a window with the graded flipbook, all color settings and a timeline"

    def invoke(self, context, event):
        try:
            if preview.advance(context.scene.vfx_particles):
                return self.execute(context)
        except OSError as ex:
            self.report({'ERROR'}, str(ex))
            return {'CANCELLED'}
        self.timer = context.window_manager.event_timer_add(0.001, window=context.window)
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        if event.type == 'ESC':
            self.cancel(context)
            return {'CANCELLED'}
        if event.type != 'TIMER':
            return {'PASS_THROUGH'}
        jobs.redraw()
        try:
            if not preview.advance(context.scene.vfx_particles):
                return {'PASS_THROUGH'}
        except OSError as ex:
            self.cancel(context)
            self.report({'ERROR'}, str(ex))
            return {'CANCELLED'}
        self.cancel(context)
        return self.execute(context)

    def cancel(self, context):
        context.window_manager.event_timer_remove(self.timer)
        preview.pause()
        jobs.redraw()

    def execute(self, context):
        try:
            image = preview.update(context.scene)
        except OSError as ex:
            self.report({'ERROR'}, str(ex))
            return {'CANCELLED'}
        if image is None:
            self.report({'ERROR'}, "Render the cells first")
            return {'CANCELLED'}
        if bpy.app.background:
            return {'FINISHED'}
        window, area = next(iter(preview._editors()), (None, None))
        if area is None:
            before = set(context.window_manager.windows)
            bpy.ops.wm.window_new()
            window = next(w for w in context.window_manager.windows if w not in before)
            area = window.screen.areas[0]
            area.type = 'IMAGE_EDITOR'
            area.spaces.active.image = image
        preview.arrange(window, area)
        return {'FINISHED'}


class VFXP_OT_reset_look(bpy.types.Operator):
    bl_idname = "vfx_particles.reset_look"
    bl_label = "Reset Look"
    bl_description = "Return to the colors of the chosen look"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        s = context.scene.vfx_particles
        s.look = s.look
        return {'FINISHED'}


class VFXP_OT_export(_Idle, bpy.types.Operator):
    bl_idname = "vfx_particles.export"
    bl_label = "Export Flipbook"
    bl_description = "Grade all cells and write the flipbook. Takes seconds, nothing is rendered again. Esc cancels"

    def begin(self, context):
        s = context.scene.vfx_particles
        self.files, self.folder = {}, jobs.output_folder(s)
        cells = preview.cells(s)
        if cells is None:
            raise jobs.JobError("Render the cells first")
        if not (s.save_color or s.save_data or s.save_motion or s.save_frames):
            raise jobs.JobError("Choose at least one kind of flipbook")
        if (len(cells.data), cells.info["pixels"]) != (s.cells(), s.cell_pixels()):
            raise jobs.JobError(f"The rendered cells ({len(cells.data)} of {cells.info['pixels']} px) do not match the layout "
                                f"({s.cells()} of {s.cell_pixels()} px). Render again, or restore the layout")
        self.size = f"{s.cell_pixels() * s.columns} x {s.cell_pixels() * s.rows}"
        self.cut = export.crowded(cells, preview.grade.snapshot(s))
        self.steps = export.write(s, cells, self.folder, jobs.file_name(s), self.files)

    def finish(self, context):
        if self.cut:
            self.report({'WARNING'}, f"The border cuts off cell {self.cut[0]}" + (f" and {len(self.cut) - 1} more" if self.cut[1:] else "")
                        + ". Use Auto Frame or raise Margin, then render again")
        context.scene.vfx_particles.report = f"{self.size}, {len(self.files) - 1} output(s) + JSON"
        self.report({'INFO'}, f"Written to {self.folder}")
        return {'FINISHED'}

    def fail(self, ex):
        self.report({'ERROR'}, str(ex))
        return {'CANCELLED'}

    def execute(self, context):
        try:
            self.begin(context)
            for _ in self.steps:
                pass
        except (jobs.JobError, OSError) as ex:
            return self.fail(ex)
        return self.finish(context)

    def invoke(self, context, event):
        try:
            jobs.output_folder(context.scene.vfx_particles)
        except jobs.JobError as ex:
            return self.fail(ex)
        self.steps = None
        self.timer = context.window_manager.event_timer_add(0.001, window=context.window)
        jobs.exporting = 0.0
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        if event.type == 'ESC' or jobs.exporting is None:  # None: the cancel button was pressed
            self.cancel(context)
            self.report({'WARNING'}, "Export cancelled")
            return {'CANCELLED'}
        if event.type != 'TIMER':
            return {'PASS_THROUGH'}
        try:
            if self.steps is None:
                if preview.advance(context.scene.vfx_particles):
                    self.begin(context)
            else:
                jobs.exporting = next(self.steps)
        except StopIteration:
            self.cancel(context)
            return self.finish(context)
        except (jobs.JobError, OSError) as ex:
            self.cancel(context)
            return self.fail(ex)
        except Exception:
            self.cancel(context)
            raise
        jobs.redraw()
        return {'PASS_THROUGH'}

    def cancel(self, context):
        """Also called by Blender when it closes the window."""
        if self.steps:
            self.steps.close()
        preview.pause()
        context.window_manager.event_timer_remove(self.timer)
        jobs.exporting = None
        jobs.redraw()


class VFXP_OT_open_folder(bpy.types.Operator):
    bl_idname = "vfx_particles.open_folder"
    bl_label = "Open Output Folder"

    def execute(self, context):
        try:
            bpy.ops.wm.path_open(filepath=jobs.output_folder(context.scene.vfx_particles))
        except (jobs.JobError, RuntimeError) as ex:
            self.report({'ERROR'}, str(ex))
            return {'CANCELLED'}
        return {'FINISHED'}


class VFXP_OT_select(bpy.types.Operator):
    bl_idname = "vfx_particles.select"
    bl_label = "Select"
    bl_description = "Select this object in the viewport"
    bl_options = {'REGISTER', 'UNDO'}

    part: bpy.props.StringProperty()

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT'

    def execute(self, context):
        obj = getattr(context.scene.vfx_particles, self.part)
        if obj is None or obj.name not in context.view_layer.objects:
            return {'CANCELLED'}
        for o in context.selected_objects:
            o.select_set(False)
        obj.select_set(True)
        context.view_layer.objects.active = obj
        return {'FINISHED'}


classes = (VFXP_OT_create, VFXP_OT_run, VFXP_OT_cancel, VFXP_OT_preview, VFXP_OT_reset_look, VFXP_OT_export, VFXP_OT_open_folder,
           VFXP_OT_select)
