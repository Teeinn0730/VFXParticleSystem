# SPDX-License-Identifier: GPL-3.0-or-later
import textwrap

import bpy

from . import effect, emitter, jobs, preview, store


def _text(layout, text, icon='INFO'):
    for i, line in enumerate(textwrap.wrap(text, 42)):
        layout.label(text=line, icon=icon if i == 0 else 'BLANK1')


def _progress(layout, share, text):
    """Stands in for the button that started the work, with a cross to cancel."""
    row = layout.row(align=True)
    row.progress(factor=share, text=text)
    row.operator("vfx_particles.cancel", text="", icon='X')


def _reading(layout):
    layout.progress(factor=preview.loading, text=f"Reading cells {preview.loading:.0%}")


def _running(bake, render):
    """Whether the current job came from the button for these steps."""
    return jobs.job is not None and (jobs.job.bake, jobs.job.render) == (bake, render)


class _Panel:
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "VFX Particles"


class _Step(_Panel):
    bl_parent_id = "VFXP_PT_effect"

    @classmethod
    def poll(cls, context):
        s, obj = context.scene.vfx_particles, emitter.active(context)
        return "convert" not in store.waiters and s.domain is not None and obj in (None, s.particles)

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        self.body(context, layout, context.scene.vfx_particles)


class VFXP_MT_fluid(bpy.types.Menu):
    bl_label = "Set Up Fluid"

    def draw(self, context):
        for key, preset in effect.PRESETS.items():
            op = self.layout.operator("vfx_particles.create", text=preset["name"])
            op.preset, op.keep_particles = key, True


class VFXP_PT_effect(_Panel, bpy.types.Panel):
    bl_label = "Smoke and Fire (MantaFlow)"
    bl_order = 20

    @classmethod
    def poll(cls, context):
        """Shown for particles that feed MantaFlow and for the parts of the effect, not beside other particles."""
        if "convert" in store.waiters:
            return False
        obj = emitter.active(context)
        return emitter.value(obj, "Render As") == emitter.MANTA if obj else context.scene.vfx_particles.domain is not None

    def draw(self, context):
        layout, s, obj = self.layout, context.scene.vfx_particles, emitter.active(context)
        if s.domain is None or obj is not None and obj != s.particles:
            if s.domain and s.particles:
                _text(layout, f"The fluid of this scene belongs to {s.particles.name}. Setting it up here replaces it")
            else:
                _text(layout, "These particles need a fluid to feed")
            layout.operator_context = 'EXEC_DEFAULT'
            layout.menu("VFXP_MT_fluid", icon='OUTLINER_OB_VOLUME')
            return
        reason = effect.problems(context.scene)
        if reason:
            _text(layout, reason, 'ERROR')
        row = layout.row()
        row.scale_y = 1.4
        if _running(True, True):
            _progress(row, *jobs.job.progress())
        else:
            op = row.operator("vfx_particles.run", text="Simulate and Render", icon='RENDER_ANIMATION')
            op.bake = op.render = op.final = True
        layout.prop(s, "source_scale")
        if jobs.message:
            _text(layout.box().column(align=True), jobs.message, 'ERROR')


class VFXP_PT_fluid(_Step, bpy.types.Panel):
    bl_label = "1. Fluid"

    def body(self, context, layout, s):
        flow, domain = effect.flow_settings(s), effect.domain_settings(s)
        if flow is None or domain is None:
            return
        layout.prop(flow, "flow_type", text="Type")
        smoke, fire = flow.flow_type != 'FIRE', flow.flow_type != 'SMOKE'
        col = layout.column(align=True)
        if smoke:
            col.prop(flow, "density", text="Smoke Amount")
        if fire:
            col.prop(flow, "fuel_amount", text="Fuel")
        col.prop(flow, "temperature", text="Heat")
        col.prop(flow, "velocity_factor", text="Particle Speed")
        col = layout.column(align=True)
        col.prop(domain, "alpha", text="Rise by Density")
        col.prop(domain, "beta", text="Rise by Heat")
        col.prop(domain, "vorticity", text="Swirl")
        col.prop(domain, "time_scale", text="Time Scale")
        if fire:
            col = layout.column(align=True)
            col.prop(domain, "burning_rate", text="Burn Speed")
            col.prop(domain, "flame_smoke", text="Smoke from Fire")
            col.prop(domain, "flame_vorticity", text="Fire Swirl")
        row = layout.row(heading="Dissolve")
        row.prop(domain, "use_dissolve_smoke", text="")
        sub = row.row()
        sub.active = domain.use_dissolve_smoke
        sub.prop(domain, "dissolve_speed", text="Frames")
        row = layout.row(align=True)
        row.label(text="Scale the box if smoke gets cut off")
        row.operator("vfx_particles.select", text="", icon='RESTRICT_SELECT_OFF').part = "domain"
        layout.separator()
        col = layout.column(align=True)
        col.prop(s, "preview_resolution")
        col.prop(s, "final_resolution", text="Final")
        if _running(True, False):
            share, text = jobs.job.progress()
            _progress(layout, share, f"{'Final' if jobs.job.final else 'Preview'}: {text}")
        else:
            row = layout.row(align=True)
            row.operator("vfx_particles.run", text="Simulate Preview", icon='PLAY').bake = True
            op = row.operator("vfx_particles.run", text="Final")
            op.bake = op.final = True
        if s.baked:
            fresh = jobs.cache_in_use(s)
            layout.label(text=s.baked if fresh else "Settings changed, simulate again", icon='CHECKMARK' if fresh else 'ERROR')


class VFXP_PT_render(_Step, bpy.types.Panel):
    bl_label = "2. Render"
    bl_options = {'DEFAULT_CLOSED'}

    def body(self, context, layout, s):
        col = layout.column(align=True)
        col.prop(s, "columns")
        col.prop(s, "rows")
        col.prop(s, "sheet_width")
        col = layout.column(align=True)
        col.prop(s, "first_frame")
        col.prop(s, "frame_step", text="Step")
        size = s.cell_pixels()
        layout.label(text=f"{s.cells()} cells of {size} px, frames {s.first_frame} - {s.last_frame()}")
        if int(s.sheet_width) % s.columns or any(n & (n - 1) for n in (size * s.columns, size * s.rows)):
            _text(layout, f"{size * s.columns} x {size * s.rows} is no power of two, engines may not compress it", 'ERROR')
        layout.prop(s, "smoke_density")
        col = layout.column(align=True)
        col.prop(s, "samples")
        col.prop(s, "bounces")
        layout.prop(s, "auto_frame")
        sub = layout.row()
        sub.active = s.auto_frame
        sub.prop(s, "margin")
        row = layout.row(align=True)
        row.label(text="Rotate to change the view:")
        for part, icon in (("camera", 'OUTLINER_OB_CAMERA'), ("light", 'LIGHT_SUN')):
            row.operator("vfx_particles.select", text="", icon=icon).part = part
        if _running(False, True):
            _progress(layout, *jobs.job.progress())
        else:
            layout.operator("vfx_particles.run", text="Render Cells", icon='RENDER_STILL').render = True
        if s.rendered:
            layout.label(text=s.rendered, icon='CHECKMARK')


class _Grade:
    def body(self, context, layout, s):
        row = layout.row(align=True)
        row.prop(s, "look")
        row.operator("vfx_particles.reset_look", text="", icon='LOOP_BACK')
        layout.label(text="Smoke")
        col = layout.column(align=True)
        for name in ("smoke_color", "opacity", "smoke_contrast", "light_color", "light_strength", "ambient_color", "ambient_strength"):
            col.prop(s, name)
        layout.label(text="Fire")
        node = effect.ramp_node(s)
        if node:
            layout.template_color_ramp(node, "color_ramp", expand=False)
        col = layout.column(align=True)
        for name in ("fire_intensity", "fire_contrast", "glow", "glow_size"):
            col.prop(s, name)
        layout.label(text="Everything")
        col = layout.column(align=True)
        for name in ("exposure", "saturation", "hue"):
            col.prop(s, name)
        col = layout.column(align=True)
        col.prop(s, "fade_in")
        col.prop(s, "fade_out")
        layout.prop(s, "backdrop")


class VFXP_PT_grade(_Grade, _Step, bpy.types.Panel):
    bl_label = "3. Color Grading"
    bl_options = {'DEFAULT_CLOSED'}

    def body(self, context, layout, s):
        if preview.loading is None or jobs.exporting is not None:
            layout.operator("vfx_particles.preview", icon='IMAGE_DATA')
        else:
            _reading(layout)
        _Grade.body(self, context, layout, s)


class VFXP_PT_preview(_Grade, _Step, bpy.types.Panel):
    """The same settings beside the picture they change."""
    bl_label = "Color Grading"
    bl_space_type = 'IMAGE_EDITOR'
    bl_parent_id = ""

    @classmethod
    def poll(cls, context):
        return context.scene.vfx_particles.domain is not None and preview.is_preview(context.space_data)

    def body(self, context, layout, s):
        if preview.loading is not None:
            _reading(layout)
        _Grade.body(self, context, layout, s)


class VFXP_PT_output(_Step, bpy.types.Panel):
    bl_label = "4. Flipbook"
    bl_options = {'DEFAULT_CLOSED'}

    def body(self, context, layout, s):
        layout.prop(s, "output_directory", text="Directory")
        layout.prop(s, "asset_name")
        col = layout.column(heading="Write")
        col.prop(s, "save_color")
        col.prop(s, "save_data")
        col.prop(s, "save_motion")
        if s.save_motion and s.columns != s.rows:
            _text(layout, "Unreal's motion vector function needs as many Columns as Rows")
        col.prop(s, "save_frames")
        layout.prop(s, "alpha_mode")
        row = layout.row()
        row.scale_y = 1.4
        if jobs.exporting is None:
            row.operator("vfx_particles.export", icon='EXPORT')
        else:
            reading = preview.loading is not None
            share = preview.loading if reading else jobs.exporting
            _progress(row, share, f"{'Reading cells' if reading else 'Exporting'} {share:.0%}")
        if s.report:
            layout.label(text=s.report, icon='CHECKMARK')
            if s.motion_intensity:
                layout.prop(s, "motion_intensity", text="Motion Intensity")
        layout.operator("vfx_particles.open_folder", icon='FILE_FOLDER')


classes = (VFXP_MT_fluid, VFXP_PT_effect, VFXP_PT_fluid, VFXP_PT_render, VFXP_PT_grade, VFXP_PT_output, VFXP_PT_preview)
