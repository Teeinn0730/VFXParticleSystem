# SPDX-License-Identifier: GPL-3.0-or-later
"""blender -b --factory-startup -P tests/test_fluid.py -- <output folder> [names...]

Names: particles playback source grade explosion fire smoke moving errors    (run them in parallel processes to save time)
"""
import json
import os
import sys

sys.dont_write_bytecode = True
import bpy
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
bpy.ops.wm.read_factory_settings(use_empty=True)
import vfx_particles
from vfx_particles import effect, export, grade, jobs, motion, preview
from vfx_particles import emitter

vfx_particles.register()
args = sys.argv[sys.argv.index("--") + 1:]
OUT, NAMES = os.path.abspath(args[0]), args[1:] or ["particles", "playback", "source", "grade", "motion", "explosion", "fire", "smoke", "moving", "switching", "takeover", "errors"]
failures = []


def check(label, ok, detail=""):
    print(f"[{'PASS' if ok else 'FAIL'}] {label} {detail}", flush=True)
    if not ok:
        failures.append(label)


def reset(name):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    s = bpy.context.scene.vfx_particles
    s.output_directory = os.path.join(OUT, name)
    return bpy.context.scene, s


def read_png(path):
    image = bpy.data.images.load(path)
    image.colorspace_settings.name, image.alpha_mode = 'Non-Color', 'CHANNEL_PACKED'
    px = np.empty(len(image.pixels), np.float32)
    image.pixels.foreach_get(px)
    return px.reshape(image.size[1], image.size[0], 4)[::-1]


def find_peaks(data):
    """grade._peaks reports its progress on the way."""
    steps = grade._peaks(data)
    while True:
        try:
            next(steps)
        except StopIteration as done:
            return done.value


def cloud_at(scene, frame):
    """Attributes of the particles in world space."""
    scene.frame_set(frame)
    dg = bpy.context.evaluated_depsgraph_get()
    out = None
    # Run through all instances: Blender leaves an error behind when the iteration is abandoned.
    for i in dg.object_instances:
        if i.object.type != 'POINTCLOUD' or not len(i.object.data.points):
            continue
        data, matrix, out = i.object.data, np.array(i.matrix_world), {}
        for name, field, width in (("position", "vector", 3), ("velocity", "vector", 3), ("age", "value", 1), ("size", "value", 1)):
            out[name] = np.empty(len(data.points) * width, np.float32)
            data.attributes[name].data.foreach_get(field, out[name])
        out["id"] = np.empty(len(data.points), np.int32)
        data.attributes["id"].data.foreach_get("value", out["id"])
        out["position"] = out["position"].reshape(-1, 3) @ matrix[:3, :3].T + matrix[:3, 3]
        out["velocity"] = out["velocity"].reshape(-1, 3)
    return out


def run_to(scene, last):
    for frame in range(scene.frame_start, last):
        scene.frame_set(frame)
    return cloud_at(scene, last)


def test_particles():
    scene, s = reset("particles")
    base = {"Lifetime Min": 9.0, "Lifetime Max": 9.0, "Speed Min": 2.0, "Speed Max": 2.0, "Use Noise": False}

    def fresh(**values):
        bpy.ops.vfx_particles.create(preset='SMOKE')
        s.particles.location = (1, 2, 3)
        emitter.set_inputs(s.particles, **{**base, **{k.replace("_", " "): v for k, v in values.items()}})
        return s.particles

    fresh(Rate=48.0)
    c = run_to(scene, 25)
    check("rate", abs(len(c["age"]) - 48) <= 1, str(len(c["age"])))
    fresh(Rate=0.0, Burst_Count=30, Burst_Cycles=3, Burst_Interval=0.25, Looping=False)
    check("bursts", len(run_to(scene, 40)["age"]) == 90)
    still = {"Rate": 0.0, "Burst_Count": 400, "Speed_Min": 0.0, "Speed_Max": 0.0}
    centre = np.array((1, 2, 3))
    fresh(**still, Shape=1, Radius=2.0, Radius_Thickness=0.0)
    r = np.linalg.norm(run_to(scene, 3)["position"] - centre, axis=1)
    check("sphere shell", abs(r - 2).max() < 1e-3)
    fresh(**still, Shape=2, Radius=1.0)
    d = run_to(scene, 3)["position"] - centre
    check("hemisphere", d[:, 2].min() > -1e-4 and np.linalg.norm(d, axis=1).max() < 1.001)
    fresh(**still, Shape=3, Box_Size=(1.0, 2.0, 3.0))
    d = abs(run_to(scene, 3)["position"] - centre).max(0)
    check("box", (d < (0.501, 1.001, 1.501)).all() and (d > (0.45, 0.9, 1.35)).all(), str(d))
    fresh(**still, Shape=0, Radius=1.0, Arc=90.0)
    d = run_to(scene, 3)["position"] - centre
    check("cone with a quarter arc", d[:, :2].min() > -1e-4 and abs(d[:, 2]).max() < 1e-4)
    bpy.ops.mesh.primitive_torus_add(location=(5, 0, 0))
    torus = bpy.context.object
    fresh(**still, Shape=4, Shape_Object=torus)
    points = run_to(scene, 3)["position"] - np.array((5, 0, 0))
    off = max((torus.closest_point_on_mesh(p)[1] - __import__("mathutils").Vector(p)).length for p in points)
    check("mesh surface", off < 1e-3, f"{off:.5f}")
    fresh(Rate=0.0, Burst_Count=50, Speed_Min=0.0, Speed_Max=0.0, Radius=0.0, Gravity=1.0)
    c = run_to(scene, 13)
    error = abs((c["position"][:, 2] - 3) + 9.81 / 2 * c["age"] ** 2).max()
    check("gravity is exact", error < 1e-3, f"{error:.6f}")
    p = fresh(Rate=100.0, Speed_Min=0.0, Speed_Max=0.0, Inherit_Velocity=0.5)
    for frame, x in ((1, 0), (25, 6)):
        p.location.x = x
        p.keyframe_insert("location", frame=frame)
    for curve in p.animation_data.action.fcurves:
        for key in curve.keyframe_points:
            key.interpolation = 'LINEAR'
    v = run_to(scene, 12)["velocity"][:, 0]
    check("inherits half the speed of the emitter", abs(v - 3).max() < 0.05, f"{v.min():.2f} {v.max():.2f}")
    bpy.ops.mesh.primitive_plane_add(size=50, location=(0, 0, 2))
    walls = bpy.data.collections.new("Walls")
    walls.objects.link(bpy.context.object)
    fresh(Rate=0.0, Burst_Count=100, Shape=1, Gravity=1.0, Use_Collision=True, Colliders=walls)
    low = run_to(scene, 40)["position"][:, 2].min()
    check("collision", low > 1.99, f"{low:.3f}")
    fresh(Rate=0.0, Burst_Count=100, Speed_Min=0.0, Speed_Max=0.0, Use_Noise=True)
    v = run_to(scene, 10)["velocity"]
    check("noise pushes", 0.05 < np.linalg.norm(v, axis=1).mean() < 50 and np.isfinite(v).all())
    p = fresh()
    from vfx_particles import gizmo
    for i, (key, *_) in enumerate(emitter.SHAPES[:4]):
        p.vfxp_shape = key
        check(f"outline {key}", emitter.value(p, "Shape") == i and len(gizmo.world_lines(p, bpy.context.evaluated_depsgraph_get())) > 8)


def test_playback():
    import time
    from vfx_particles import playback
    state = playback._state

    def settle():
        """Let the clock run until nothing is left to replay. Returns the number of replays."""
        started, original = [], playback.replay
        playback.replay = lambda scene: (started.append(1), original(scene))
        try:
            for _ in range(80):
                bpy.context.view_layer.update()
                playback.tick()
                if state.changed is None and not playback.is_replaying() and not state.dirty:
                    break
                time.sleep(0.01)
        finally:
            playback.replay = original
        return len(started)

    def same(a, b):
        return a is not None and b is not None and len(a["age"]) == len(b["age"]) and np.allclose(a["position"], b["position"], atol=1e-5)

    def now():
        return cloud_at(scene, scene.frame_current)

    scene, s = reset("playback")
    bpy.ops.vfx_particles.create(preset='SMOKE')
    p = s.particles
    playback._on_load()
    run_to(scene, 30)
    settle()
    before = now()
    emitter.set_inputs(p, **{"Speed Min": 6.0, "Speed Max": 6.0, "Rate": 90.0})
    count = settle()
    after = now()
    check("resimulate equals playing from the start", count == 1 and scene.frame_current == 30 and not same(before, after)
          and same(after, run_to(scene, 30)), f"{count} replays")
    check("smoke is shown again after a replay", not s.domain.hide_viewport)
    s.playback_time = 0.5
    settle()
    check("dragging the time back", scene.frame_current == 13 and abs(s.playback_time - 0.5) < 1e-6 and same(now(), run_to(scene, 13)))
    playback._on_load()
    scene.frame_set(1)
    s.playback_time = 1.5
    settle()
    check("dragging the time ahead computes what is missing", scene.frame_current == 37 and same(now(), run_to(scene, 37)))
    s.resimulate = False
    settle()
    emitter.set_inputs(p, Gravity=1.0)
    off = settle()
    s.resimulate = True
    check("resimulate off waits, on catches up", off == 0 and settle() == 1)
    playback.play()
    for _ in range(40):
        playback.tick()
        time.sleep(0.01)
    check("play moves on, pause stops", scene.frame_current > 37 and playback.is_playing())
    playback.stop(scene)
    check("stop returns to the start", scene.frame_current == 1 and not playback.is_playing())
    playback.play((5, 8))
    seen = set()
    for _ in range(40):
        playback.tick()
        time.sleep(0.01)
        if not playback.is_replaying():
            seen.add(scene.frame_current)
    playback.pause()
    check("play loops over the cells only", seen <= {1, 5, 6, 7, 8} and {5, 8} <= seen, str(seen))
    playback._on_load()
    scene.frame_set(1)
    playback.show(scene, 20)
    playback.seek(scene, scene.frame_current)
    heading = playback.heading(scene)
    settle()
    check("particles catch up after scrubbing", heading == scene.frame_current == 20 and same(now(), run_to(scene, 20)))
    s.show_bounds = True
    run_to(scene, 20)
    stats = playback.stats(bpy.context, p)
    check("statistics", stats.count == len(now()["age"]) and stats.slowest <= stats.fastest and stats.bounds.shape == (8, 3), str(stats[:3]))
    check("smoke state: none", playback.smoke_state(s) == "Not simulated")
    s.columns, s.rows, s.first_frame, s.preview_resolution = 2, 2, 2, 24
    bpy.ops.vfx_particles.run(bake=True)
    check("smoke state: fresh", playback.smoke_state(s) == "Up to date", playback.smoke_state(s))
    scene.frame_set(4)
    check("smoke state: not changed by the time", playback.smoke_state(s) == "Up to date")
    emitter.set_inputs(p, Rate=33.0)
    check("smoke state: old", playback.smoke_state(s) == "Outdated")
    settle()
    check("a replay does not cost the cache", jobs.cache_in_use(s) is not None)
    s.show_smoke = False
    hidden = s.domain.hide_get()
    s.show_smoke = True
    check("smoke can be hidden", hidden and not s.domain.hide_get())


def test_source():
    scene, s = reset("source")
    bpy.ops.vfx_particles.create(preset='FIRE')
    p, src = s.particles, s.source
    s.domain.modifiers.clear()  # MantaFlow leaves an error behind when it sees a source before anything is simulated
    src.hide_viewport = False
    emitter.set_inputs(p, **{"Rate": 200.0, "Speed Max": 9.0})
    effect.update_source(scene, 64)
    slots = src.data["vfxp_slots"]
    per, first, wrong, late, before = len(src.data.vertices) // slots, 0, [], [], None
    fastest = 0
    for frame in range(1, 60):
        cloud = cloud_at(scene, frame)
        dg = bpy.context.evaluated_depsgraph_get()
        mesh = src.evaluated_get(dg).data
        co = np.empty(len(mesh.vertices) * 3, np.float32); mesh.vertices.foreach_get("co", co)
        if not len(co):
            if cloud and (cloud["size"] > 2e-4).any():
                failures.append(f"no balls on frame {frame}")
            before = None
            continue
        co = co.reshape(slots, per, 3)
        weight = np.array([v.groups[0].weight if v.groups else 0 for v in mesh.vertices]).reshape(slots, per)[:, 0]
        used = np.ptp(co, axis=1).max(1) > 1e-4
        if cloud:
            pos, ids, size = cloud["position"], cloud["id"], cloud["size"]
            n = len(ids)
            real = size > 2e-4
            centre = co[ids % slots].mean(1)
            wrong.append(abs(centre - pos).max())
            if len(set(ids % slots)) != n or used.sum() != real.sum():
                failures.append(f"slots on frame {frame}: {used.sum()} of {real.sum()}")
        elif used.any():
            failures.append("balls without particles")
        if before is not None:
            speed = np.linalg.norm(co - before, axis=2).max(1) * 24
            fastest = max(fastest, speed[weight > 0.5].max(initial=0))
        before = co
    check("balls sit on their particles", max(wrong) < 1e-3, f"{max(wrong):.5f}")
    check("no jump counts as speed", fastest < 16, f"{fastest:.1f} m/s, particles up to 9 plus streak")
    check("vertex count constant", len(mesh.vertices) == slots * per)
    key = emitter.identifiers(emitter.modifier(p))["Rate"]
    mod = emitter.modifier(p)
    needed = emitter.slots_needed(p)
    mod[key] = 10.0
    p.keyframe_insert(f'modifiers["{mod.name}"]["{key}"]', frame=1)
    mod[key] = 200.0
    p.keyframe_insert(f'modifiers["{mod.name}"]["{key}"]', frame=30)
    mod[key] = 10.0
    check("animated rate counts at its highest", emitter.slots_needed(p) == needed)


def test_motion():
    n = 128
    y, x = (np.mgrid[:n, :n] + 0.5) / n

    def puff(cx, cy):
        """Smoke with some structure, its middle at cx, cy. y points down."""
        r = np.hypot(x - cx, y - cy)
        a = (1 - r / 0.22).clip(0, 1) ** 0.7 * (0.75 + 0.25 * np.sin((x - cx) * 60) * np.cos((y - cy) * 45))
        return np.dstack([a * 0.5, a * a * 2, a * 0.2, a]).astype(np.float16)

    step = np.float32((0.03, -0.02))  # to the right and up
    data = np.stack([puff(0.35 + i * step[0], 0.6 + i * step[1]) for i in range(5)])
    cells = grade.Cells(data, find_peaks(data), {})
    v = [v for _, v in motion.vectors(cells)]
    solid = data[2][..., 3] > 0.3
    error = np.hypot(*(np.median(v[2][solid], axis=0) - step)) / np.hypot(*step)
    check("vectors match the movement", error < 0.1, f"{np.median(v[2][solid], axis=0)}")
    intensity = motion.strength(v)
    pixels = motion.encode(v[2], intensity)
    check("red is right, green is up", np.median(pixels[solid][:, 0]) > 150 and np.median(pixels[solid][:, 1]) > 150)
    check("no motion is gray", abs(motion.encode(np.zeros((2, 2, 2), np.float32), 0.1)[0, 0, :2].astype(int) - 127.5).max() <= 0.5)
    # Decoded like Unreal does, the cell halfway is the true one, and not a double image.
    back = [(motion.encode(w, intensity)[..., :2] / 127.5 - 1) * intensity * (1, -1) for w in v]
    true = puff(0.35 + 2.5 * step[0], 0.6 + 2.5 * step[1]).astype(np.float32)
    a, b = data[2].astype(np.float32), data[3].astype(np.float32)
    ours, fade = abs(motion.blend(a, b, back[2], back[3], 0.5) - true).mean(), abs((a + b) / 2 - true).mean()
    check("blending gives the picture in between", ours < fade * 0.35, f"{ours / fade:.2f} of the error of a cross-fade")
    still = grade.Cells(data[:1], cells.peaks, {})
    check("a single cell and empty cells", not next(motion.vectors(still))[1].any()
          and all(np.isfinite(w).all() for _, w in motion.vectors(grade.Cells(data * 0, cells.peaks, {}))))


def test_grade():
    scene, s = reset("grade")
    s.look = 'NATURAL'
    n = 64
    y, x = np.mgrid[:n, :n] / (n - 1) * 2 - 1
    ball = (1 - (x * x + y * y) * 2.5).clip(0, 1)
    alpha = 1 - np.exp(-3 * ball)
    cell = np.dstack([alpha * 0.3 * (x + 1) / 2, ball * ball * 7, alpha * 0.2, alpha]).astype(np.float16)
    data = np.stack([cell * 0, cell, cell, cell])
    peaks = find_peaks(data)
    p = grade.snapshot(s)
    color, cover = grade.color_cell(cell, peaks, p)
    check("empty cell stays empty", not grade.color_pixels(data[0], peaks, p, 1)[..., 3].any())
    check("cover within 0 and 1", 0 <= cover.min() and cover.max() <= 1, f"{cover.max():.3f}")
    straight = grade.spread(color, cover)
    solid = cover > 0.02
    error = abs(np.minimum(straight, 1)[solid] * cover[solid][:, None] - np.minimum(color, 1)[solid]).max()
    check("straight alpha gives the same picture", error < 0.12, f"{error:.3f}")
    rim = (cover < 1 / 255) & (np.hypot(x, y) < 0.75)
    check("no black rim", straight[rim].max(-1).min() > 0.001 if rim.any() else True)
    s.fire_intensity = 0
    s.glow = 0
    gray = grade.color_cell(cell, peaks, grade.snapshot(s))[0]
    check("fire can be switched off", gray.max() < 0.75)
    s.opacity = 0
    check("smoke can be switched off", grade.color_cell(cell, peaks, grade.snapshot(s))[1].max() < 1e-6)
    for look in grade.LOOKS:
        s.look = look
        color, cover = grade.color_cell(cell, peaks, grade.snapshot(s))
        check(f"look {look}", np.isfinite(color).all() and len(effect.ramp_node(s).color_ramp.elements) == len(grade.LOOKS[look]["ramp"]))
    s.hue = 2.1
    s.saturation = 0
    c = grade.color_cell(cell, peaks, grade.snapshot(s))[0]
    check("saturation 0 is gray", np.ptp(c, axis=-1).max() < 1e-3)
    fades = [grade.fade({"fade_in": 0, "fade_out": 2}, i, 5) for i in range(5)]
    check("fade ends on nothing", fades == [1, 1, 1, 0.5, 0], str(fades))
    a = np.random.default_rng(0).integers(0, 256, (16, 16, 4), np.uint8)
    os.makedirs(OUT, exist_ok=True)
    path = os.path.join(OUT, "check.png")
    export.write_png(path, export.assemble([a, a[::-1], a, a, a, a], 3, 2), False)
    back = (read_png(path) * 255).round().astype(np.uint8)
    check("PNG and order", (back[:16, :16] == a).all() and (back[:16, 16:32] == a[::-1]).all())


def effect_run(preset, change=lambda s: None, **settings):
    scene, s = reset(preset.lower())
    bpy.ops.vfx_particles.create(preset=preset)
    s.preview_resolution, s.columns, s.rows, s.sheet_width, s.samples = 48, 4, 4, '512', 16
    s.frame_step = 3
    for k, v in settings.items():
        setattr(s, k, v)
    change(s)
    check("no complaints", effect.problems(scene) == "", effect.problems(scene))
    result = bpy.ops.vfx_particles.run(bake=True, render=True)
    check("run", result == {'FINISHED'}, f"{s.baked} | {s.rendered} | {jobs.message}")
    cells = preview.cells(s)
    alpha = cells.data[..., 3].astype(np.float32)
    fire = cells.data[..., 1].astype(np.float32)
    check("every cell but fading ones shows something", all((a.max() > 0.05 or f.max() > 0.05) for a, f in zip(alpha, fire)),
          f"{alpha.max():.2f} {fire.max():.2f}")
    check("nothing is cut off", not export.crowded(cells, grade.snapshot(s)), str(export.crowded(cells, grade.snapshot(s))))
    seen = (np.maximum(alpha, fire) > 0.03).any(0)
    span = max(np.ptp(np.nonzero(seen.any(0))[0]), np.ptp(np.nonzero(seen.any(1))[0])) / len(seen)
    check("the cell is well filled", span > 0.6, f"{span:.2f}")
    check("light and ambient are separate", abs(cells.data[..., 0].astype(np.float32) - cells.data[..., 2]).max() > 0.01, str(cells.peaks))
    s.save_frames = True
    check("export", bpy.ops.vfx_particles.export() == {'FINISHED'}, s.report)
    folder = jobs.output_folder(s)
    info = json.load(open(os.path.join(folder, f"{jobs.file_name(s)}_flipbook.json"), encoding="utf-8"))
    sheet = read_png(os.path.join(folder, info["files"]["color"]))
    data = read_png(os.path.join(folder, info["files"]["data"]))
    check("size", sheet.shape == data.shape == (512, 512, 4), str(sheet.shape))
    moves = read_png(os.path.join(folder, info["files"]["motion"]))
    check("motion vectors", moves.shape == (512, 512, 4) and info["motion"]["intensity"] > 0.001 and np.ptp(moves[..., :2]) > 0.5,
          str(info["motion"]))
    check("single frames", len(os.listdir(os.path.join(folder, info["files"]["frames"]))) == 16)
    # The shader of a game can rebuild a cell from the data flipbook.
    a = abs(data[:128, 128:256, 3] - cells.data[1][..., 3].astype(np.float32) * grade.fade(grade.snapshot(s), 1, 16)).max()
    check("data flipbook holds the opacity", a < 0.01, f"{a:.4f}")
    old = jobs.cache_in_use(s)
    check("viewport uses the cache", old is not None and s.domain.modifiers[0].domain_settings.resolution_max == s.preview_resolution)
    return scene, s, cells, info


def test_explosion():
    scene, s, cells, info = effect_run('EXPLOSION', fade_out=4)
    check("fire comes before smoke", cells.data[1][..., 1].max() > cells.data[-1][..., 1].max())
    old = jobs.cache_in_use(s)
    s.camera.rotation_euler.x -= 0.5
    s.asset_name = "Renamed"
    check("renaming keeps the cells", preview.cells(s) is not None)
    check("render alone", bpy.ops.vfx_particles.run(render=True) == {'FINISHED'} and jobs.cache_in_use(s) == old)
    check("bake replaces the old cache", bpy.ops.vfx_particles.run(bake=True) == {'FINISHED'} and not os.path.exists(old)
          and jobs.cache_in_use(s) is not None)
    kept = jobs.cache_in_use(s)
    count = len(os.listdir(os.path.join(kept, "data")))
    jobs.start(scene, bake=True)
    while not jobs.job.progress()[0]:
        pass
    jobs.cancel()
    check("cancel keeps the earlier simulation", jobs.cache_in_use(s) == kept and len(os.listdir(os.path.join(kept, "data"))) == count)
    s.rows = 6
    try:
        bpy.ops.vfx_particles.export()
        check("changed layout is refused", False)
    except RuntimeError as ex:
        check("changed layout is refused", "do not match" in str(ex))
    try:
        bpy.ops.vfx_particles.run(render=True)
        check("too short simulation is refused", False)
    except RuntimeError as ex:
        check("too short simulation is refused", "ends at frame" in str(ex))
    image = preview.update(scene)
    check("preview", image is not None and image.size[0] == 128)


def test_fire():
    *_, cells, info = effect_run('FIRE', frame_step=1)
    check("fire preset burns", cells.data[..., 1].max() > 0.05)


def test_smoke():
    *_, cells, info = effect_run('SMOKE', frame_step=1)
    fire = max(grade.color_cell(c, cells.peaks, dict(grade.snapshot(bpy.context.scene.vfx_particles), smoke_color=(0, 0, 0)))[0].max()
               for c in cells.data)
    scene, s = bpy.context.scene, bpy.context.scene.vfx_particles
    check("weights are in use", effect.flow_settings(s).density_vertex_group == effect.WEIGHT)
    scene.frame_set(40)
    d = s.domain.evaluated_get(bpy.context.evaluated_depsgraph_get()).modifiers[0].domain_settings
    n = tuple(d.domain_resolution)[::-1]
    layers = np.array(d.density_grid).reshape(n).sum((1, 2))
    height = (np.arange(n[0]) + 0.5) * s.domain.dimensions.z / n[0] + s.domain.location.z - s.domain.dimensions.z / 2
    below = layers[height < -0.5].sum() / layers.sum()
    check("steady smoke rises", below < 0.05 and height[layers > layers.max() * 0.05].max() > 1.5, f"{below:.3f} below")
    check("smoke has no fire", fire < 0.01, f"{fire:.4f}")


def test_moving():
    """An emitter that moves above a floor, hidden by the user, with the fluid replaced but the particles kept."""
    scene, s = reset("moving")
    bpy.ops.vfx_particles.create(preset='SMOKE')
    p = s.particles
    emitter.set_inputs(p, **{"Rate": 0.0, "Shape": 1, "Speed Max": 5.0, "Burst Count": 40, "Size Min": 0.2, "Size Max": 0.3})
    p.location = (3, 1, 1)
    p.keyframe_insert("location", frame=1)
    p.location.x = 4
    p.keyframe_insert("location", frame=30)
    p.rotation_euler.z = 0.6
    bpy.ops.mesh.primitive_plane_add(size=8, location=(3, 1, 0.5))
    walls = bpy.data.collections.new("Walls")
    walls.objects.link(bpy.context.object)
    emitter.set_inputs(p, **{"Use Collision": True, "Colliders": walls})
    bpy.ops.vfx_particles.create(preset='EXPLOSION', keep_particles=True)
    check("particles kept", s.particles == p and emitter.value(p, "Burst Count") == 40)
    s.preview_resolution, s.columns, s.rows, s.sheet_width, s.samples = 48, 4, 2, '512', 8
    s.frame_step = 3
    p.hide_viewport = True
    check("run", bpy.ops.vfx_particles.run(bake=True, render=True) == {'FINISHED'}, jobs.message)
    check("user file untouched", p.hide_viewport and len(bpy.context.scene.collection.objects) <= 3
          and scene.render.engine != 'CYCLES')
    below = 0
    for frame in (5, 12, 20):
        scene.frame_set(frame)
        d = s.domain.evaluated_get(bpy.context.evaluated_depsgraph_get()).modifiers[0].domain_settings
        res = tuple(d.domain_resolution)
        grid = np.array(d.density_grid).reshape(res[::-1])
        cell = max(s.domain.dimensions) / d.resolution_max
        floor = int((0.5 - (s.domain.location.z - s.domain.dimensions.z / 2)) / cell) - 1
        below = max(below, grid[:floor].sum() / max(grid.sum(), 1e-6))
    check("smoke stays above the floor", below < 0.02, f"{below:.4f}")
    check("export", bpy.ops.vfx_particles.export() == {'FINISHED'})


def test_switching():
    """One particle system goes from liquid to smoke and back, and keeps the settings of both."""
    scene, s = reset("switching")
    bpy.ops.vfx_particles.add(preset='FOUNTAIN')
    p = bpy.context.active_object
    emitter.set_inputs(p, **{"Render As": 2, "Voxel Size": 0.09, "Rate": 60.0, "Size Min": 0.2, "Size Max": 0.3, "Lifetime Max": 1.0, "Lifetime Min": 0.5})
    bpy.ops.vfx_particles.create(preset='SMOKE', keep_particles=True)
    check("the same particles feed the smoke", s.particles == p and p.vfxp_render == 'MANTA' and emitter.value(p, "Rate") == 60)
    s.columns, s.rows, s.first_frame, s.preview_resolution = 2, 2, 4, 24
    check("smoke", bpy.ops.vfx_particles.run(bake=True) == {'FINISHED'} and jobs.cache_in_use(s) is not None, jobs.message)
    p.vfxp_render = 'SURFACE'
    check("liquid: smoke waits", "Render As" in effect.problems(scene), effect.problems(scene))
    run_to(scene, 10)
    mesh = p.evaluated_get(bpy.context.evaluated_depsgraph_get()).data
    check("liquid again", len(mesh.polygons) > 100 and abs(emitter.value(p, "Voxel Size") - 0.09) < 1e-6)
    from vfx_particles import playback
    p.vfxp_render = 'MANTA'
    check("back to smoke: still up to date", playback.smoke_state(s) == "Up to date" and effect.problems(scene) == "", playback.smoke_state(s))
    bpy.ops.vfx_particles.create(preset='FIRE')
    check("a new effect leaves your particles alone", p.name in scene.objects and p.vfxp_render == 'POINTS' and s.particles != p)
    made = s.particles.name
    s.particles.vfxp_render = 'SURFACE'
    bpy.ops.vfx_particles.create(preset='FIRE')
    check("and those that became a liquid", made in scene.objects)


def test_takeover():
    """Files saved by Manta Flipbook, with a keyframed rate, a curve, and smoke that was simulated. The numbers were made with it."""
    folder = os.path.join(ROOT, "tests", "old_files")
    for version in ("0.1.0", "0.5.0"):
        path = os.path.join(folder, f"mfb_{version}.blend")
        bpy.ops.wm.open_mainfile(filepath=path)
        scene = bpy.context.scene
        s = scene.vfx_particles
        p = s.particles
        check(f"{version}: settings", s.preview_resolution == 24 and s.first_frame == 8 and s.smoke_density == 7.5 and s.columns == 2
              and "manta_flipbook" not in scene and s.domain and effect.ramp_node(s) is not None)
        check(f"{version}: becomes MantaFlow", emitter.value(p, "Render As") == emitter.MANTA and emitter.VERSION_KEY in emitter.modifier(p).node_group)
        c, wanted = run_to(scene, 20), np.load(path + ".npz")
        check(f"{version}: same particles", len(c["size"]) == len(wanted["size"]) > 20 and np.array_equal(c["velocity"].ravel(), wanted["velocity"])
              and np.array_equal(c["size"], wanted["size"]))
        check(f"{version}: can go on", effect.problems(scene) == "", effect.problems(scene))
        effect.update_source(scene, 24)
        check(f"{version}: source", s.source.data["vfxp_slots"] == emitter.slots_needed(p))


def test_errors():
    scene, s = reset("errors")

    def refused(text, call):
        try:
            call()
            check(text, False)
        except RuntimeError as ex:
            check(text, text in str(ex), str(ex).strip())

    run = bpy.ops.vfx_particles.run
    refused("Create an effect first", lambda: run(bake=True))
    bpy.ops.vfx_particles.create(preset='SMOKE')
    refused("Simulate first", lambda: run(render=True))
    refused("Render the cells first", bpy.ops.vfx_particles.export)
    s.output_directory = "//x/"
    refused("Save the .blend file first", lambda: run(bake=True))
    s.output_directory = os.path.join(OUT, "errors")
    s.first_frame = 1
    refused("First Frame must be after", lambda: run(bake=True))
    s.first_frame, s.columns, s.rows, s.preview_resolution = 2, 2, 1, 24
    emitter.set_inputs(s.particles, **{"Rate": 0.0})
    refused("There is no smoke", lambda: run(bake=True, render=True))
    left = [n for n in os.listdir(jobs.work_folder(s)) if n.startswith(("cache_", "cells"))]
    check("failed run leaves nothing", not left, str(left))
    emitter.set_inputs(s.particles, **{"Rate": 60.0})
    s.preview_resolution, s.rows = 128, 16
    jobs.start(scene, bake=True)
    import time
    time.sleep(6)
    share, text = jobs.job.progress()
    jobs.cancel()
    left = [n for n in os.listdir(jobs.work_folder(s)) if n.startswith("cache_")]
    check("cancel", jobs.job is None and not left and text.startswith("Simulating"), f"{text} {left}")
    bpy.data.objects.remove(s.domain)
    refused("Create an effect first", lambda: run(bake=True))
    bpy.ops.vfx_particles.create(preset='FIRE')
    bpy.ops.vfx_particles.create(preset='FIRE')
    check("creating again replaces", len([o for o in scene.objects if o.name.startswith("Fluid Domain")]) == 1)
    vfx_particles.unregister()
    vfx_particles.register()


for name in NAMES:
    print("==", name)
    try:
        globals()["test_" + name]()
    except Exception as ex:
        import traceback
        traceback.print_exc()
        failures.append(f"{name}: {ex}")
print("FAILED: " + "; ".join(failures) if failures else "ALL PASSED")
sys.stdout.flush()
os._exit(bool(failures))
