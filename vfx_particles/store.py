# SPDX-License-Identifier: GPL-3.0-or-later
"""Keeps a finished node tree in a file. Building one from Python takes seconds, loading it does not.

The shipped file suits the Blender it was made with and later ones. For others a hidden Blender makes one, once,
while the panel shows its progress.
"""

import hashlib
import os
import subprocess

import bpy

FOLDER = os.path.dirname(os.path.abspath(__file__))
SHIPPED = os.path.join(FOLDER, "tree.blend")  # made by tools/package.py
SOURCES = ("emitter.py", "surface.py", "look.py")
MARK = "vfxp_source"  # which code and Blender made the tree
_fingerprint = None


def fingerprint():
    global _fingerprint
    if _fingerprint is None:
        digest = hashlib.sha1()
        for name in SOURCES:
            with open(os.path.join(FOLDER, name), "rb") as f:
                digest.update(f.read())
        _fingerprint = digest.hexdigest()
    return _fingerprint


def _own():
    """Made on this computer, for a Blender that is older than the shipped file."""
    try:
        folder = bpy.utils.extension_path_user(__package__, create=True)
    except (ValueError, OSError):  # not installed as an extension
        folder = bpy.app.tempdir
    return os.path.join(folder, "tree_{}.{}.blend".format(*bpy.app.version))


def load(name):
    """The stored tree, or None when there is none that this code and this Blender can use."""
    for path in (SHIPPED, _own()):
        if not os.path.exists(path):
            continue
        before = set(bpy.data.libraries)
        try:
            with bpy.data.libraries.load(path) as (there, here):
                here.node_groups = [n for n in there.node_groups if n == name]
        except (OSError, RuntimeError):
            continue
        for library in set(bpy.data.libraries) - before:  # everything in it was copied into this file
            bpy.data.libraries.remove(library)
        for tree in here.node_groups:
            made = tree.get(MARK, "")
            if made and made.split()[0] == fingerprint() and tuple(map(int, made.split()[1].split("."))) <= bpy.app.version[:2]:
                del tree[MARK]
                return tree
            bpy.data.node_groups.remove(tree)
    return None


def save(tree, path=None):
    """Store a tree nobody has changed yet. Returns it, also when it cannot be written."""
    tree[MARK] = f"{fingerprint()} {bpy.app.version[0]}.{bpy.app.version[1]}"
    try:
        bpy.data.libraries.write(path or _own(), {tree}, fake_user=True, compress=True)
    except (OSError, RuntimeError) as ex:
        print("VFX Particle System: the node tree is not kept:", ex)
    del tree[MARK]
    return tree


# --- Making one in the background

COUNT = 1458  # nodes of a finished tree, for the progress
waiters = set()  # who waits for the tree: "add", "convert"
_process = _log = None
_ready = False


def ready(name):
    """Whether a tree can be had at once."""
    global _ready
    if not _ready:
        tree = load(name)
        if tree:
            bpy.data.node_groups.remove(tree)
        _ready = tree is not None
    return _ready


def request(who):
    """Start making the tree, unless that is going on already."""
    global _process, _log
    waiters.add(who)
    if _process is None:
        _log = os.path.join(bpy.app.tempdir, "vfx_particles_prepare.txt")
        try:
            with open(_log, "w", encoding="utf-8") as out:
                _process = subprocess.Popen(
                    [bpy.app.binary_path, "-b", "--factory-startup", "--python-exit-code", "1",
                     "-P", os.path.join(FOLDER, "prepare.py"), "--", _own()],
                    stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as ex:  # whoever waits then builds the tree itself
            print("VFX Particle System: cannot prepare the nodes in the background:", ex)


def running():
    return _process is not None and _process.poll() is None


def release(who):
    """Stop waiting. The work ends when nobody else needs it."""
    global _process
    waiters.discard(who)
    if _process is None or waiters:
        return
    if _process.poll() is None:
        _process.kill()
        _process.wait()
    elif _process.returncode:
        print(f"VFX Particle System: preparing the nodes failed. Details: {_log}")
    _process = None


def progress():
    """Share of the work done. Nodes take longer the more there are."""
    try:
        with open(_log, encoding="utf-8", errors="replace") as f:
            counts = [int(line[6:]) for line in f if line.startswith("[VFX] ") and line.endswith("\n")]
    except (OSError, TypeError, ValueError):
        return 0.0
    return min((counts[-1] / COUNT) ** 2, 0.99) if counts else 0.0
