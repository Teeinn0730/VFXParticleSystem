# SPDX-License-Identifier: GPL-3.0-or-later
"""blender -b --factory-startup -P tools/package.py

Writes vfx_particles/tree.blend and the zip for Install from Disk in dist. Run it after every change of emitter.py, surface.py or look.py; a file that does not match is ignored.
"""
import os
import sys
import tomllib
import zipfile

sys.dont_write_bytecode = True
import bpy

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
bpy.ops.wm.read_factory_settings(use_empty=True)
import vfx_particles
from vfx_particles import emitter, store

vfx_particles.register()
tree = emitter.build_tree()
store.save(tree, store.SHIPPED)
assert store.COUNT == len(tree.nodes) or print("Set COUNT in store.py to", len(tree.nodes))
print("BUILT", len(tree.nodes), len(tree.links), os.path.getsize(store.SHIPPED))

source = os.path.join(ROOT, "vfx_particles")
with open(os.path.join(source, "blender_manifest.toml"), "rb") as f:
    version = tomllib.load(f)["version"]
os.makedirs(os.path.join(ROOT, "dist"), exist_ok=True)
target = os.path.join(ROOT, "dist", f"VFXParticleSystem-Blender-{version}.zip")
with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
    for name in sorted(os.listdir(source)):
        if name.endswith((".py", ".toml", ".blend")):
            z.write(os.path.join(source, name), name)
    z.write(os.path.join(ROOT, "LICENSE"), "LICENSE")
print("PACKED", target, os.path.getsize(target))
