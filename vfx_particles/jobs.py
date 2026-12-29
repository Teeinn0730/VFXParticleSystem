# SPDX-License-Identifier: GPL-3.0-or-later
"""Starts the hidden Blender of worker.py, follows its progress and takes over the result."""

import json
import os
import shutil
import subprocess
import time

import bpy

from . import effect, emitter, playback

WORKER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "worker.py")
job = None  # the running job, only one at a time
exporting = None  # share done while a flipbook is written
message = ""  # the last error, shown in the panel


class JobError(Exception):
    pass


def output_folder(s):
    if not s.output_directory:
        raise JobError("Set an Output Directory")
    if s.output_directory.startswith("//") and not bpy.data.filepath:
        raise JobError("Save the .blend file first, or choose an absolute Output Directory")
    return os.path.normpath(bpy.path.abspath(s.output_directory))


def file_name(s):
    return bpy.path.clean_name(s.asset_name.strip()) or "Effect"


def work_folder(s):
    return os.path.join(output_folder(s), file_name(s) + "_work")


def pictures(s):
    """Folder of the rendered cells. Remembered, so that renaming the asset does not lose them."""
    return bpy.path.abspath(s.cells_folder) if s.cells_folder else os.path.join(work_folder(s), "cells")


def cache_in_use(s):
    """Folder of the finished simulation the domain shows, or None. Blender deletes the files when a setting changes."""
    settings = effect.domain_settings(s)
    if settings is None or not s.baked:
        return None
    folder = bpy.path.abspath(settings.cache_directory)
    return folder if _files(os.path.join(folder, "data"), "fluid_data_") else None


def _files(folder, prefix):
    try:
        return len([n for n in os.listdir(folder) if n.startswith(prefix)])
    except FileNotFoundError:
        return 0


def _idle(scene):
    """Names of the other particle objects. The hidden Blender need not compute them, unless something refers to them."""
    systems = playback.systems(scene)
    used = {scene.vfx_particles.particles}
    for obj in systems:
        used.add(emitter.value(obj, "Shape Object"))
        colliders = emitter.value(obj, "Colliders")
        used |= set(colliders.all_objects) if colliders else set()
    return [o.name for o in systems if o not in used]


class _Job:
    def __init__(self, scene, bake, render, final):
        s = scene.vfx_particles
        reason = effect.problems(scene)
        if reason:
            raise JobError(reason)
        folder = work_folder(s)
        self.scene, self.file = scene.name, bpy.data.filepath
        self.bake, self.render, self.final = bake, render, final
        self.resolution = s.final_resolution if final else s.preview_resolution
        self.last, self.first = s.last_frame(), scene.frame_start
        self.warning, self.key = None, playback.fluid_key(s)
        cache = cache_in_use(s)
        if bake:
            self.warning = effect.update_source(scene, self.resolution)
            cache = os.path.join(folder, f"cache_{int(time.time() * 1000)}")
        else:
            if cache is None:
                raise JobError("Simulate first" + (", the fluid settings have changed" if s.baked else ""))
            settings = effect.domain_settings(s)
            self.resolution = settings.resolution_max
            if settings.cache_frame_end < self.last:
                raise JobError(f"The simulation ends at frame {settings.cache_frame_end}, but the last cell needs {self.last}. Simulate again")
        self.cache, self.pictures = cache, os.path.join(folder, "cells_new")
        colliders = emitter.value(s.particles, "Colliders") if emitter.value(s.particles, "Use Collision") else None
        cycles = bpy.context.preferences.addons.get("cycles")
        data = {
            "scene": scene.name, "bake": bake, "render": render, "resolution": self.resolution, "cache": cache, "last": self.last,
            "objects": {k: getattr(s, k).name for k in ("particles", "source", "domain", "camera", "light")},
            "colliders": colliders.name if colliders else "",
            "idle": _idle(scene),
            "frames": [s.first_frame + i * s.frame_step for i in range(s.cells())], "step": s.frame_step,
            "pixels": s.cell_pixels(), "density": s.smoke_density, "samples": s.samples, "bounces": s.bounces,
            "auto_frame": s.auto_frame, "margin": s.margin, "pictures": self.pictures,
            "device": cycles.preferences.compute_device_type if cycles else "",
            "result": os.path.join(folder, "result.json")}
        self.count, self.result = len(data["frames"]), data["result"]
        self.log = os.path.join(folder, "log.txt")
        try:
            os.makedirs(folder, exist_ok=True)
            shutil.rmtree(self.pictures, ignore_errors=True)
            if os.path.exists(self.result):
                os.remove(self.result)
            with open(os.path.join(folder, "job.json"), "w", encoding="utf-8") as f:
                json.dump(data, f)
            copy = os.path.join(folder, "job.blend")
            bpy.ops.wm.save_as_mainfile(filepath=copy, copy=True, check_existing=False)
            self._output = open(self.log, "w", encoding="utf-8", errors="replace")
        except (OSError, RuntimeError) as ex:
            raise JobError(f"Cannot write to the Output Directory: {ex}") from ex
        self.process = subprocess.Popen(
            [bpy.app.binary_path, "-b", "--factory-startup", copy, "-P", WORKER, "--", os.path.join(folder, "job.json")],
            stdout=self._output, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.started = time.time()

    def lines(self):
        try:
            with open(self.log, encoding="utf-8", errors="replace") as f:
                return [line[6:].strip() for line in f if line.startswith("[VFX] ")]
        except OSError:
            return []

    def progress(self):
        """(share done, text)"""
        if self.render:
            done = _files(self.pictures, "cell_")
            if done:
                share, text = done / self.count, f"Rendering {done} / {self.count}"
                return (0.5 + share / 2 if self.bake else share), text
        if self.bake:
            total = self.last - self.first + 1
            done = _files(os.path.join(self.cache, "data"), "fluid_data_")
            if done < total:
                return done / total * (0.5 if self.render else 1.0), f"Simulating {done} / {total}"
        return (0.5 if self.bake else 0.0), "Preparing render" if self.render else "Finishing"

    def close(self):
        self._output.close()
        for end in ("job.blend", "job.blend1"):
            try:
                os.remove(os.path.join(os.path.dirname(self.log), end))
            except OSError:
                pass

    def discard(self):
        """Remove what an unfinished job left behind."""
        if self.bake:
            shutil.rmtree(self.cache, ignore_errors=True)
        shutil.rmtree(self.pictures, ignore_errors=True)


def _finish(done):
    """Hand the results to the scene. Raises JobError when the job failed."""
    global message
    done.close()
    if done.process.returncode or not os.path.exists(done.result):
        errors = [line[6:] for line in done.lines() if line.startswith("Error ")]
        done.discard()
        raise JobError(errors[-1] if errors else f"The hidden Blender stopped unexpectedly. Details: {done.log}")
    scene = bpy.data.scenes.get(done.scene)
    if scene is None or bpy.data.filepath != done.file:
        raise JobError("Another file was opened meanwhile, the result was not taken over")
    s = scene.vfx_particles
    if done.bake and s.domain:
        settings = effect.domain_settings(s)
        old = os.path.normpath(bpy.path.abspath(settings.cache_directory))
        settings.cache_type = 'ALL'
        settings.use_adaptive_domain = False
        settings.resolution_max = done.resolution
        settings.cache_frame_start, settings.cache_frame_end = done.first, done.last
        settings.cache_directory = done.cache  # last, as every change above deletes the files of the folder in use
        s.baked = f"{done.resolution} voxels, frames {done.first} - {done.last}"
        s.baked_key = done.key
        s.domain.update_tag()
        scene.frame_set(scene.frame_current)
        bpy.context.view_layer.update()
        # The domain let go of the old files only now.
        # Only folders this add-on made, and never the one just written.
        if os.path.basename(old).startswith("cache_") and os.path.dirname(old).endswith("_work") and \
                os.path.normcase(old) != os.path.normcase(done.cache):
            shutil.rmtree(old, ignore_errors=True)
    if done.render:
        from . import preview
        final = os.path.join(os.path.dirname(done.pictures), "cells")
        shutil.rmtree(final, ignore_errors=True)
        with open(done.result, encoding="utf-8") as f:
            info = json.load(f)
        with open(os.path.join(done.pictures, "info.json"), "w", encoding="utf-8") as f:
            json.dump(info, f)
        os.replace(done.pictures, final)
        s.cells_folder = final
        s.rendered = f"{info['frames']} cells, {info['pixels']} px"
        if info["fitted"] and s.camera:
            import mathutils
            s.camera.matrix_world = mathutils.Matrix(info["matrix"])
            s.camera.data.ortho_scale = info["width"]
            s.camera.data.clip_end = max(s.camera.data.clip_end, info["width"] * 20)
        if info["touched"]:
            done.warning = (f"Smoke reaches the edge of the domain from cell {info['touched'][0]} on. "
                            "Enlarge the Fluid Domain if it looks cut off")
        preview.forget()
    message = done.warning or ""


def start(scene, bake=False, render=False, final=False):
    global job, message
    if job or exporting is not None:
        raise JobError("Already running")
    message = ""
    job = _Job(scene, bake, render, final)
    if not bpy.app.background:
        bpy.app.timers.register(_watch, first_interval=0.3, persistent=True)


def wait():
    """For scripts: block until the job is done."""
    global job
    done, job = job, None
    done.process.wait()
    _finish(done)


def cancel():
    global job, message
    if job is None:
        return
    done, job = job, None
    done.process.kill()
    done.process.wait()
    done.close()
    done.discard()
    message = "Cancelled"


def redraw():
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type in {'VIEW_3D', 'IMAGE_EDITOR'}:
                area.tag_redraw()


def _watch():
    global job, message
    if job is None:
        return None
    redraw()
    if job.process.poll() is None:
        return 0.3
    done, job = job, None
    try:
        _finish(done)
    except (JobError, OSError) as ex:
        message = str(ex)
        print("VFX Particle System:", ex)
    return None
