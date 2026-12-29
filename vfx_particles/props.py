# SPDX-License-Identifier: GPL-3.0-or-later
import bpy
from bpy.props import (BoolProperty, EnumProperty, FloatProperty, FloatVectorProperty, IntProperty, PointerProperty,
                       StringProperty)

from . import emitter, grade, playback


def _use_look(self, context):
    grade.apply_look(self, self.look)


def _show_smoke(self, context):
    if self.domain and self.domain.name in context.view_layer.objects:
        self.domain.hide_set(not self.show_smoke)


def _color(name, value, text=""):
    return FloatVectorProperty(name=name, description=text, subtype='COLOR', size=3, min=0, max=1, default=value)


class VFXP_Settings(bpy.types.PropertyGroup):
    # Playback and viewport
    show_shape: BoolProperty(
        name="Show Shape", default=True, description="Outline the emission shape of the selected particle object in the viewport")

    show_controls: BoolProperty(
        name="Playback Panel", default=True, description="Floating playback controls while a particle object is active")
    playback_speed: FloatProperty(
        name="Playback Speed", default=1.0, min=0.01, soft_max=5.0, max=100.0,
        description="Speed of the preview. Does not change the simulation or renders")
    playback_time: FloatProperty(
        name="Playback Time", options={'SKIP_SAVE'}, min=0.0, get=playback.get_time, set=playback.set_time,
        description="Seconds since the first frame")
    resimulate: BoolProperty(
        name="Resimulate", default=True, update=playback.catch_up, description="Replay up to the current frame whenever a particle setting changes")
    show_bounds: BoolProperty(name="Show Bounds", description="Box around the particles", update=playback.touch)
    only_selected: BoolProperty(
        name="Show Only Selected", description="Hide the other particle objects in the viewport", update=playback.touch)
    controls_offset: bpy.props.IntVectorProperty(size=2, default=(12, 12))
    controls_closed: BoolProperty()
    show_smoke: BoolProperty(name="Show Smoke", description="Show the simulated smoke in the viewport. Does not affect rendering",
                             default=True, update=_show_smoke)

    # Parts of the MantaFlow effect
    particles: PointerProperty(name="Particles", type=bpy.types.Object, poll=lambda self, o: emitter.modifier(o) is not None,
                               description="Particles that feed the fluid")
    source: PointerProperty(type=bpy.types.Object)
    domain: PointerProperty(type=bpy.types.Object)
    camera: PointerProperty(type=bpy.types.Object)
    light: PointerProperty(type=bpy.types.Object)
    ramps: PointerProperty(type=bpy.types.NodeTree)

    # Simulation
    source_scale: FloatProperty(name="Source Size", description="Size of the smoke each particle emits, relative to the particle",
                                default=1.0, min=0.05, soft_max=4.0, max=20.0)
    preview_resolution: IntProperty(name="Preview Resolution", description="Voxels along the longest side of the domain for quick tests",
                                    default=56, min=16, max=512)
    final_resolution: IntProperty(name="Final Resolution", description="Voxels along the longest side of the domain. Doubling takes about "
                                  "8 times the memory and over 10 times as long", default=128, min=16, soft_max=256, max=1024)

    # Frames
    first_frame: IntProperty(name="First Frame", description="Scene frame shown in the first cell. Later values skip the build-up of "
                             "steady smoke or fire", default=2, min=1)
    frame_step: IntProperty(name="Frame Step", description="Scene frames from one cell to the next", default=1, min=1, soft_max=8)
    columns: IntProperty(name="Columns", default=8, min=1, max=32)
    rows: IntProperty(name="Rows", default=8, min=1, max=32)
    sheet_width: EnumProperty(name="Sheet Width", description="Width of the flipbook in pixels", default='2048',
                              items=[(str(n), str(n), "") for n in (256, 512, 1024, 2048, 4096, 8192)])

    # Render
    smoke_density: FloatProperty(name="Smoke Density", description="How thick the smoke is when rendered. Needs a new render, unlike "
                                 "Opacity in the grading", default=9.0, min=0.0, soft_max=30.0)
    samples: IntProperty(name="Samples", default=48, min=1, soft_max=512)
    bounces: IntProperty(name="Light Bounces", description="How often light scatters inside the smoke. Lets fire light up the smoke around "
                         "it", default=2, min=0, max=12)
    auto_frame: BoolProperty(name="Auto Frame", description="Fit the camera to the smoke of all frames. The camera keeps its direction. "
                             "Orthographic cameras only", default=True)
    margin: FloatProperty(name="Margin", description="Empty border around the smoke, against bleeding between cells", subtype='FACTOR',
                          default=0.05, min=0.0, max=0.4)

    # Grading, applied to the rendered frames
    look: EnumProperty(name="Look", description="Colors to start from. Replaces the settings below",
                       items=[(k, v["name"], "") for k, v in grade.LOOKS.items()], update=_use_look)
    look_ready: BoolProperty()
    smoke_color: _color("Smoke Color", (0.4, 0.4, 0.4))
    light_color: _color("Light Color", (1.0, 0.95, 0.88))
    light_strength: FloatProperty(name="Light", default=1.0, min=0.0, soft_max=4.0)
    ambient_color: _color("Ambient Color", (0.6, 0.75, 1.0))
    ambient_strength: FloatProperty(name="Ambient", default=0.3, min=0.0, soft_max=4.0)
    smoke_contrast: FloatProperty(name="Contrast", description="Difference between lit and shaded smoke", default=1.4, min=0.1, soft_max=3.0)
    opacity: FloatProperty(name="Opacity", description="Thins or thickens the smoke", default=1.0, min=0.0, soft_max=4.0)
    fire_intensity: FloatProperty(name="Intensity", description="Shifts the fire towards the hot end of its colors", default=1.0, min=0.0,
                                  soft_max=5.0)
    fire_contrast: FloatProperty(name="Contrast", description="Higher values keep only the hottest parts", default=1.0, min=0.1, soft_max=4.0)
    glow: FloatProperty(name="Glow", description="Soft halo around the fire", default=0.25, min=0.0, soft_max=2.0)
    glow_size: FloatProperty(name="Glow Size", description="Relative to the cell", subtype='FACTOR', default=0.05, min=0.005, max=0.25)
    exposure: FloatProperty(name="Exposure", default=0.0, soft_min=-3.0, soft_max=3.0)
    saturation: FloatProperty(name="Saturation", default=1.0, min=0.0, soft_max=2.0)
    hue: FloatProperty(name="Hue Shift", description="Turns all colors around the color wheel", subtype='ANGLE', default=0.0,
                       soft_min=-3.14159, soft_max=3.14159)
    fade_in: IntProperty(name="Fade In", description="Cells over which the effect appears", default=0, min=0)
    fade_out: IntProperty(name="Fade Out", description="Cells over which the effect disappears, so that it ends on an empty cell", default=0,
                          min=0)
    backdrop: _color("Backdrop", (0.03, 0.03, 0.035), "Background of the preview, not part of the flipbook")

    # Output
    output_directory: StringProperty(name="Output Directory", subtype='DIR_PATH', default="//flipbook/")
    asset_name: StringProperty(name="Asset Name", default="Effect")
    alpha_mode: EnumProperty(name="Alpha", items=[
        ('STRAIGHT', "Straight", "For ordinary alpha blending"),
        ('PREMULTIPLIED', "Premultiplied", "For premultiplied blending, where fire glows brighter")])
    save_color: BoolProperty(name="Color Flipbook", description="Finished colors, ready to use in any engine", default=True)
    save_data: BoolProperty(name="Data Flipbook", description="Light, fire, ambient light and opacity in R, G, B and A, for a shader that "
                            "colors the effect in the engine", default=True)
    save_motion: BoolProperty(name="Motion Vectors", description="Where everything moves from cell to cell, for smooth blending with "
                              "FlipBook_MotionVectors in Unreal. Red is right, green is up", default=True)
    motion_intensity: FloatProperty(name="Intensity", description="Enter this as Motion Vector Intensity of FlipBook_MotionVectors in Unreal. "
                                    "It belongs to the last export", precision=4, options={'SKIP_SAVE'})
    save_frames: BoolProperty(name="Single Frames", description="Also write every graded cell as its own PNG", default=False)

    baked: StringProperty()  # what the current cache holds, as shown in the panel
    baked_key: StringProperty()  # the particle settings that cache was made with
    rendered: StringProperty()
    cells_folder: StringProperty(subtype='DIR_PATH')
    report: StringProperty()

    def cells(self):
        return self.columns * self.rows

    def last_frame(self):
        return self.first_frame + (self.cells() - 1) * self.frame_step

    def cell_pixels(self):
        return int(self.sheet_width) // self.columns



classes = (VFXP_Settings,)
