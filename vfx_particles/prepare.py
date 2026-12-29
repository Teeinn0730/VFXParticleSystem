# SPDX-License-Identifier: GPL-3.0-or-later
"""Runs in a hidden Blender: builds the node tree for this version of Blender and stores it. Started by store.py."""

import importlib
import os
import sys

sys.dont_write_bytecode = True
FOLDER = os.path.dirname(os.path.abspath(__file__))
sys.path.append(os.path.dirname(FOLDER))
emitter = importlib.import_module(os.path.basename(FOLDER) + ".emitter")
store = emitter.store

target = sys.argv[sys.argv.index("--") + 1]
add = emitter._Build.node


def node(self, *args, **kw):
    made = add(self, *args, **kw)
    print("[VFX]", len(self.tree.nodes), flush=True)
    return made


emitter._Build.node = node
unfinished = f"{target}.{os.getpid()}"
store.save(emitter.build_tree(), unfinished)
os.replace(unfinished, target)  # so that nobody ever reads half a file
