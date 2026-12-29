# SPDX-License-Identifier: GPL-3.0-or-later
"""VFX Particle System: particles in the manner of Unity, shown as liquid or feeding MantaFlow smoke and fire."""

import bpy

from . import (controls, convert, emitter, fluid_operators, fluid_panels, gizmo, jobs, operators, panels, playback, preview, props,
               scrubber)

classes = (props.classes + operators.classes + fluid_operators.classes + panels.classes + fluid_panels.classes + controls.classes
           + scrubber.classes)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.vfx_particles = bpy.props.PointerProperty(type=props.VFXP_Settings)
    emitter.register()
    gizmo.register()
    playback.register()
    preview.register()
    convert.register()


def unregister():
    jobs.cancel()
    convert.unregister()
    preview.unregister()
    playback.unregister()
    gizmo.unregister()
    emitter.unregister()
    del bpy.types.Scene.vfx_particles
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
