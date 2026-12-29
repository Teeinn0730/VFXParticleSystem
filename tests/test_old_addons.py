# SPDX-License-Identifier: GPL-3.0-or-later
"""blender -b --factory-startup -P tests/test_old_addons.py -- <folder with advanced_vat 0.11.x> <folder with manta_flipbook> first|last

Old files, with the add-ons that made them still installed beside this one, which is registered before or after them.
"""
import os
import sys

sys.dont_write_bytecode = True
import bpy

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
vat, manta, order = sys.argv[-3:]
sys.path[:0] = [ROOT, vat, manta]
bpy.ops.wm.read_factory_settings(use_empty=True)
import advanced_vat
import manta_flipbook
import vfx_particles
from vfx_particles import effect, emitter, playback

for addon in (vfx_particles, advanced_vat, manta_flipbook) if order == "first" else (advanced_vat, manta_flipbook, vfx_particles):
    addon.register()
bad = 0


def check(label, ok, detail=""):
    global bad
    bad += not ok
    print(f"[{'PASS' if ok else 'FAIL'}] {label} {detail}")


for name in ("old020", "old040", "v0101", "mfb_0.1.0", "mfb_0.5.0"):
    bpy.ops.wm.open_mainfile(filepath=os.path.join(ROOT, "tests", "old_files", name + ".blend"))
    scene = bpy.context.scene
    found = playback.systems(scene)
    check(f"{name}: ours", found and all(emitter.VERSION_KEY in emitter.modifier(o).node_group for o in found))
    theirs = [o.name for o in scene.objects if advanced_vat.emitter.modifier(o) or manta_flipbook.particles.modifier(o)]
    check(f"{name}: the old add-ons let go", not theirs, str(theirs))
    if name.startswith("mfb"):
        check(f"{name}: one owner of the smoke", scene.manta_flipbook.domain is None and effect.problems(scene) == "", effect.problems(scene))
    for frame in range(1, 6):
        scene.frame_set(frame)
        for clock in (advanced_vat.playback, manta_flipbook.playback, playback):
            clock._turn()
print("FAILED" if bad else "ALL PASSED")
sys.stdout.flush()
os._exit(bool(bad))
