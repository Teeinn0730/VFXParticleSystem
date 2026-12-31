# SPDX-License-Identifier: GPL-3.0-or-later
"""blender -b --factory-startup -P tests/test_particles.py -- <output folder> [names...]

Names are the test_ functions below. Run them in parallel processes to save time. Tests that bake use Advanced VAT 0.12 or later
from the folder AVAT_ROOT, by default ../AdvancedVAT beside this project, installed side by side with this add-on.
"""
import json
import os
import sys
import tempfile
import time

sys.dont_write_bytecode = True
import bpy
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.environ.get("AVAT_ROOT") or os.path.join(os.path.dirname(ROOT), "AdvancedVAT")]
import advanced_vat
import vfx_particles
from advanced_vat import bake, encode, sampler
from vfx_particles import emitter

advanced_vat.register()
vfx_particles.register()
args = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
OUT = os.path.abspath(args[0]) if args else tempfile.mkdtemp()
os.makedirs(OUT, exist_ok=True)
failures = []


def check(label, ok, detail=""):
    print(f"[{'PASS' if ok else 'FAIL'}] {label} {detail}")
    if not ok:
        failures.append(label)


def reset(end):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.frame_start, scene.frame_end = 1, end
    scene.advanced_vat.output_directory = OUT
    return scene


def select(*objects):
    bpy.ops.object.select_all(action='DESELECT')
    for o in objects:
        o.select_set(True)
    bpy.context.view_layer.objects.active = objects[0]


def load(folder, name):
    """Read a texture back with Blender's own decoder; row 0 at the bottom."""
    img = bpy.data.images.load(os.path.join(folder, name))
    img.colorspace_settings.name = 'Non-Color'
    img.alpha_mode = 'CHANNEL_PACKED'
    px = np.empty(len(img.pixels), np.float32)
    img.pixels.foreach_get(px)
    px = px.reshape(img.size[1], img.size[0], 4)
    bpy.data.images.remove(img)
    return px


def run(name, **settings):
    s = bpy.context.scene.advanced_vat
    s.asset_name = name
    for k, v in settings.items():
        setattr(s, k, v)
    outcome = {}
    for _ in bake.bake(bpy.context, s, outcome):
        pass
    print("   ", name, {k: outcome["info"][k] for k in ("frames", "elements", "triangles", "width", "rows", "lutWidth", "lutRows")},
          outcome["warnings"])
    return outcome


def read_normals(info, folder, pos):
    """All normals in engine space, laid out like the position texture. Own decoder, not the add-on's."""
    if not info.get("packedNormal"):
        return load(folder, info["normalTexture"])[..., :3] * 2 - 1
    levels, scale, bias = info["packedNormal"]
    code = np.round(pos[..., 3].astype(np.float64) * scale + bias)
    x, y = (v / (levels - 1) * 2 - 1 for v in np.divmod(code, levels))
    z = 1 - abs(x) - abs(y)
    lower = z < 0
    x, y = (np.where(lower, (1 - abs(y)) * np.where(x < 0, -1, 1), x), np.where(lower, (1 - abs(x)) * np.where(y < 0, -1, 1), y))
    return sampler.normalize(np.stack([x, y, z], axis=-1).reshape(-1, 3)).reshape(*pos.shape[:2], 3)


def decode_fluid(outcome):
    """Independent numpy decode, back to Blender space. Returns corner positions and normals per frame."""
    i, folder = outcome["info"], outcome["folder"]
    pos, lut = load(folder, i["positionTexture"]), load(folder, i["lutTexture"])
    nrm = read_normals(i, folder, pos)
    lo, hi = np.array(i["posMin"]), np.array(i["posMax"])
    inv = np.linalg.inv(encode.ENGINES[i["engine"]])
    n = i["triangles"] * 3
    for f in range(i["frames"]):
        rgb = np.round(lut[f * i["lutRows"]:(f + 1) * i["lutRows"]].reshape(-1, 4)[:n, :3] * 255).astype(np.int64)
        idx = rgb @ np.array([1, 256, 65536])
        rows = slice(f * i["rows"], (f + 1) * i["rows"])
        p = pos[rows].reshape(-1, 4)[idx, :3] * (hi - lo) + lo
        yield p @ inv.T, sampler.normalize(nrm[rows].reshape(-1, 3)[idx] @ inv.T)


def write_truth(outcome, frames, normals=None):
    """Source positions, and normals of fluids, in engine space for tests/unity. {output index: (N,3) in Blender space}."""
    axis = encode.ENGINES[outcome["info"]["engine"]]
    with open(os.path.join(outcome["folder"], outcome["info"]["name"] + "_truth.bytes"), "wb") as f:
        f.write(np.int32(len(frames)).tobytes())
        for index, points in frames.items():
            f.write(np.array([index, len(points)], np.int32).tobytes())
            f.write((points @ axis.T).astype(np.float32).tobytes())
            turned = sampler.normalize(normals[index] @ axis.T) if normals else np.zeros((0, 3))
            f.write(np.int32(len(turned)).tobytes())
            f.write(turned.astype(np.float32).tobytes())


TRUTH_FRAMES = (0, 9, 17, 23)


def preview_shading(obj):
    """Part of the corners whose shading normal points away from the face, which shows as black specks."""
    mesh = obj.evaluated_get(bpy.context.evaluated_depsgraph_get()).data
    corner, face = np.empty(len(mesh.loops) * 3, np.float32), np.empty(len(mesh.polygons) * 3, np.float32)
    mesh.corner_normals.foreach_get("vector", corner)
    mesh.polygons.foreach_get("normal", face)
    return float(((corner.reshape(-1, 3, 3) * face.reshape(-1, 1, 3)).sum(axis=2) < 0).mean())


def check_fluid(name, target, outcome, tolerance, preview_tolerance=0.0):
    """preview_tolerance, in metres: the preview welds its corners, which can swallow the tiniest droplets."""
    info = outcome["info"]
    scene = bpy.context.scene
    decoded = list(decode_fluid(outcome))
    extent = np.ptp([info["posMin"], info["posMax"]], axis=0).max() / np.linalg.norm(encode.ENGINES[info["engine"]][0])
    worst = worst_n = preview_worst = 0.0
    stale, counts, truth, truth_n, shading = 0, [], {}, {}, []
    for index in bake.play(bpy.context, scene.advanced_vat):
        if index is None:
            continue
        geo = sampler.sample_geometry(bpy.context, [target], True)
        n = len(geo["tris"]) if geo else 0
        counts.append(n)
        if index in TRUTH_FRAMES:
            truth[index] = geo["points"][geo["tris"].ravel()] if n else np.zeros((0, 3))
            truth_n[index] = geo["normals"][geo["tris"].ravel()] if n else np.zeros((0, 3))
        p, nor = decoded[index]
        if n:
            corner = geo["tris"].ravel()
            worst = max(worst, np.abs(p[:n * 3] - geo["points"][corner]).max())
            worst_n = max(worst_n, np.linalg.norm(nor[:n * 3] - geo["normals"][corner], axis=1).max())
        rest = p[n * 3:].reshape(-1, 3, 3)
        stale += int((np.abs(rest - rest[:, :1]) > 0).any(axis=(1, 2)).sum())
        shown = sampler.sample_geometry(bpy.context, [outcome["object"]], True)
        if n:
            a, b = geo["points"], shown["points"]
            shading.append(preview_shading(outcome["object"]))
            preview_worst = max(preview_worst, np.abs(a.min(0) - b.min(0)).max(), np.abs(a.max(0) - b.max(0)).max())
        elif shown is not None:
            preview_worst = max(preview_worst, np.ptp(shown["points"], axis=0).max())
    write_truth(outcome, truth, truth_n)
    print(f"    tris min {min(counts)} max {max(counts)}, extent {extent:.2f}")
    check(f"{name}: topology really changes", len(set(counts)) > 1)
    check(f"{name}: mesh holds the busiest frame", max(counts) == info["triangles"])
    mesh = outcome["object"].data
    rest = np.empty(len(mesh.vertices) * 3, np.float32)
    mesh.vertices.foreach_get("co", rest)
    rest = rest.reshape(-1, 3, 3)
    shortest = min(np.linalg.norm(rest[:, i] - rest[:, i - 1], axis=1).min() for i in range(3))
    lo, hi = np.array(info["posMin"]), np.array(info["posMax"])
    turned = rest.reshape(-1, 3) @ encode.ENGINES[info["engine"]].T
    check(f"{name}: mesh has the bounds of the animation", np.abs(turned.min(0) - lo).max() < (hi - lo).max() * 1e-4
          and np.abs(turned.max(0) - hi).max() < (hi - lo).max() * 1e-4)
    check(f"{name}: no triangle an importer would drop", shortest > 0, f"shortest edge {shortest:.2g}")
    check(f"{name}: positions", worst <= extent * tolerance, f"max error {worst:.6f}")
    check(f"{name}: normals", worst_n < (0.047 if info.get("packedNormal") and info["packedNormal"][0] < 100 else 0.02), f"max error {worst_n:.4f}")
    check(f"{name}: unused triangles collapse", stale == 0, f"{stale} stale")
    check(f"{name}: preview is shaded by its own faces", max(shading) < 0.02, f"{max(shading):.3f} of the corners face away")
    check(f"{name}: preview matches", preview_worst <= max(extent * tolerance * 1.5, preview_tolerance), f"bounds error {preview_worst:.6f}")


def new_emitter(end=24, preset='FOUNTAIN', fps=24, **values):
    scene = reset(end)
    scene.render.fps = fps
    obj = emitter.create(bpy.context, preset)
    emitter.set_inputs(obj, **{k.replace("_", " "): v for k, v in values.items()})
    return scene, obj


# One unmoving-forces particle recipe: everything random is switched off.
PLAIN = {"Gravity": 0.0, "Speed Min": 2.0, "Speed Max": 2.0, "Lifetime Min": 100.0, "Lifetime Max": 100.0,
         "Size Min": 0.1, "Size Max": 0.1, "Radius": 0.0, "Angle": 0.0, "Use Size Curve": False}


def cloud(obj):
    """World positions and attributes of the points on the current frame."""
    for inst in bpy.context.evaluated_depsgraph_get().object_instances:
        if inst.object.type == 'POINTCLOUD' and inst.object.original == obj or (inst.parent and inst.parent.original == obj):
            data, m = inst.object.data, np.array(inst.matrix_world)
            n, out = len(data.points), {}
            for name in ("position", "velocity", "age", "lifetime", "start_size", "size", "id", "color"):
                a = data.attributes[name]
                field, width = {'FLOAT_VECTOR': ("vector", 3), 'FLOAT_COLOR': ("color", 4)}.get(a.data_type, ("value", 1))
                buf = np.empty(n * width, np.int32 if a.data_type == 'INT' else np.float32)
                a.data.foreach_get(field, buf)
                out[name] = buf.reshape(-1, width) if width > 1 else buf
            out["position"] = out["position"] @ m[:3, :3].T + m[:3, 3]
            return out
    return {"position": np.zeros((0, 3)), "id": np.zeros(0, int), "age": np.zeros(0)}


def simulate(scene, obj, end=None):
    frames = {}
    for frame in range(scene.frame_start, (end or scene.frame_end) + 1):
        scene.frame_set(frame)
        frames[frame] = cloud(obj)
    return frames


def set_curve(obj, name, *lines, second=False):
    """Give a parameter straight lines, each (start, end); a vector takes three."""
    tree = emitter.modifier(obj).node_group
    mapping = tree.nodes[emitter.PARAMS[name].curves[second]].mapping
    for curve, (start, end) in zip(mapping.curves, lines):
        while len(curve.points) > 2:
            curve.points.remove(curve.points[1])
        curve.points[0].location, curve.points[-1].location = (0.0, start), (1.0, end)
        for point in curve.points:
            point.handle_type = 'VECTOR'
    mapping.update()
    tree.update_tag()


def test_modes():
    """Every parameter in every mode. Particles are weightless and fly straight up unless a line says otherwise."""
    single = {**PLAIN, "Rate": 0.0, "Burst Count": 400}

    def after(frame=25, setup=lambda o: None, **values):
        scene, obj = new_emitter(frame, **{**single, **values})
        setup(obj)
        return simulate(scene, obj)[frame]

    missing = [n for n, p in emitter.PARAMS.items() for s in (p.main, p.other, p.mode) if s not in {r[0] for r in emitter.MODULES[p.module][1]}]
    check("all parameters have their inputs", not missing, str(missing))

    # Start values: constants, random, and curves over the Duration.
    c = after(2, **{"Speed Mode": 0, "Speed Min": 1.0, "Speed Max": 3.0, "Size Mode": 0, "Size Min": 0.1, "Size Max": 0.3})
    check("constant: takes the one value", np.allclose(c["velocity"][:, 2], 3) and np.allclose(c["start_size"], 0.3))
    c = after(2, **{"Speed Mode": 2, "Speed Min": 1.0, "Speed Max": 3.0})
    v = c["velocity"][:, 2]
    check("random: between the two", 1 <= v.min() < 1.05 and 2.95 < v.max() <= 3 and abs(v.mean() - 2) < 0.1, f"{v.min():.2f} {v.max():.2f}")
    stream = {**PLAIN, "Rate": 100.0, "Duration": 2.0}
    for loop in (False, True):
        scene, obj = new_emitter(73, **{**stream, "Looping": loop, "Speed Mode": 1, "Speed Max": 4.0, "Size Mode": 1, "Size Max": 0.2,
                                        "Lifetime Mode": 1, "Lifetime Max": 100.0})
        set_curve(obj, "Speed", (0.0, 1.0))
        set_curve(obj, "Size", (1.0, 0.5))
        set_curve(obj, "Lifetime", (0.5, 1.0))
        c = simulate(scene, obj)[73]
        t = (3.0 - c["age"]) / 2.0 % 1.0
        sure = (t > 0.01) & (t < 0.99)
        check(f"curve over the Duration, looping {loop}", len(t) == (300 if loop else 200) and np.allclose(c["velocity"][sure, 2], 4 * t[sure], atol=0.02)
              and np.allclose(c["start_size"][sure], 0.2 * (1 - t[sure] / 2), atol=2e-3)
              and np.allclose(c["lifetime"][sure], 50 + 50 * t[sure], atol=0.5), f"{len(t)} particles")

    def two(obj):
        set_curve(obj, "Speed", (1.0, 1.0))
        set_curve(obj, "Speed", (0.5, 0.5), second=True)

    v = after(2, two, **{"Speed Mode": 3, "Speed Max": 4.0})["velocity"][:, 2]
    check("random between two curves", 2 <= v.min() < 2.05 and 3.95 < v.max() <= 4.001, f"{v.min():.2f} {v.max():.2f}")

    # Emission.
    scene, obj = new_emitter(49, **{**stream, "Looping": False, "Rate Mode": 1})
    set_curve(obj, "Rate", (0.0, 1.0))
    runs = simulate(scene, obj)
    count = len(runs[25]["id"]), len(runs[49]["id"])
    check("rate: curve adds up", abs(count[0] - 25) <= 1 and abs(count[1] - 100) <= 1, str(count))
    scene, obj = new_emitter(97, **{**stream, "Duration": 0.5, "Rate Mode": 2, "Rate": 20.0, "Rate Max": 200.0})
    runs = simulate(scene, obj)
    births = np.diff([len(runs[f]["id"]) for f in range(1, 98, 12)])
    check("rate: random for every loop", births.min() >= 9 and births.max() <= 101 and np.ptp(births) > 20, str(births))
    scene, obj = new_emitter(49, **{**PLAIN, "Rate": 0.0, "Burst Count Mode": 2, "Burst Count": 10, "Burst Count Max": 60, "Burst Cycles": 8,
                                    "Burst Interval": 0.25})
    runs = simulate(scene, obj)
    births = np.diff([0] + [len(runs[f]["id"]) for f in range(2, 50, 6)])
    check("bursts: random size", births.min() >= 10 and births.max() <= 60 and len(set(births)) > 4, str(births))

    # Forces, by age.
    fall = lambda o: set_curve(o, "Gravity", (1.0, 0.0))
    c = after(25, fall, **{"Duration": 1.0, "Looping": False, "Speed Min": 0.0, "Speed Max": 0.0, "Gravity": 1.0, "Gravity Mode": 1})
    check("gravity: curve", np.allclose(c["velocity"][:, 2], -9.81 * c["age"] ** 2 / 2, atol=0.02), f"{c['velocity'][:, 2].mean():.2f}")
    v = after(25, **{"Gravity": 0.0, "Gravity Max": 1.0, "Gravity Mode": 2, "Speed Min": 0.0, "Speed Max": 0.0})
    pull = v["velocity"][:, 2] / v["age"] / -9.81
    check("gravity: random for every particle", 0 <= pull.min() < 0.05 and 0.95 < pull.max() < 1.001, f"{pull.min():.2f} {pull.max():.2f}")
    life = {"Lifetime Min": 2.0, "Lifetime Max": 2.0}
    c = after(25, lambda o: set_curve(o, "Force", (0.0, 1.0), (1.0, 1.0), (-1.0, -1.0)), **life, **{"Force": (4.0, 2.0, 1.0), "Force Mode": 1, "Speed Min": 0.0, "Speed Max": 0.0})
    a = c["age"][:, None]
    ideal = np.hstack([a * a, 2 * a, -a])
    check("force: a curve for every axis, over the life", np.abs(c["velocity"] - ideal).max() < 0.12, f"off by {np.abs(c['velocity'] - ideal).max():.3f}")
    c = after(25, **{"Force": (0, 0, 0), "Force Max": (1.0, 2.0, 0.0), "Force Mode": 2, "Speed Min": 0.0, "Speed Max": 0.0})
    f = c["velocity"] / c["age"][:, None]
    check("force: random on every axis", f[:, 0].max() > 0.95 and f[:, 1].max() > 1.9 and abs(np.corrcoef(f[:, 0], f[:, 1])[0, 1]) < 0.15 and np.abs(f[:, 2]).max() < 1e-4)
    c = after(25, lambda o: set_curve(o, "Drag", (0.0, 1.0)), **life, Drag=2.0, **{"Drag Mode": 1, "Speed Min": 10.0, "Speed Max": 10.0})
    check("drag: curve over the life", np.allclose(c["velocity"][:, 2], 10 * np.exp(-c["age"] ** 2 / 2), rtol=0.05), f"{c['velocity'][:, 2].mean():.2f}")
    noise = {"Use Noise": True, "Noise Strength": 6.0, "Speed Min": 0.0, "Speed Max": 0.0, "Radius": 1.0}
    speeds = [np.linalg.norm(after(13, (lambda o: set_curve(o, "Noise Strength", (0.0, 0.0))) if mode == 1 else (lambda o: None),
                                   **noise, **{"Noise Strength Mode": mode})["velocity"], axis=1).mean() for mode in (0, 1)]
    check("noise: curve", speeds[0] > 0.1 and speeds[1] < 1e-5, str(speeds))
    same = [after(13, **noise, **{"Noise Scroll": 0.5, "Noise Scroll Max": 0.5, "Noise Scroll Mode": mode})["position"] for mode in (0, 1, 2)]
    check("noise scroll: adding up equals the constant", all(np.allclose(same[0], s, atol=1e-3) for s in same[1:]))
    for mode in (1, 2):
        scene, obj = new_emitter(49, **{**PLAIN, "Rate": 100.0, "Speed Min": 0.0, "Speed Max": 0.0, "Radius": 1.0, "Arc Mode": 1, "Arc Speed": 0.4,
                                        "Arc Speed Max": 0.4, "Arc Speed Mode": mode})
        c = simulate(scene, obj)[49]
        off = np.abs(np.arctan2(c["position"][:, 1], c["position"][:, 0]) / (2 * np.pi) % 1 - (2.0 - c["age"]) * 0.4 % 1)
        check(f"arc speed: adding up equals the constant, mode {mode}", np.minimum(off, 1 - off).max() < 2e-3)

    # Looks.
    c = after(25, **life, **{"Use Size Curve": True, "Size Multiplier Mode": 2, "Size Multiplier": 1.0, "Size Multiplier Max": 3.0})
    grown = c["size"] / 0.1
    check("size over lifetime: random", 1 <= grown.min() < 1.1 and 2.9 < grown.max() < 3.001)
    c = after(25, lambda o: set_curve(o, "Size Multiplier", (1.0, 0.0)), **life, **{"Use Size Curve": True, "Size Multiplier": 2.0})
    check("size over lifetime: curve", np.allclose(c["size"], 0.2 * (1 - c["age"] / 2), atol=3e-3))

    # What only the panel and the guard compute.
    scene, obj = new_emitter(5)
    for name, p in emitter.PARAMS.items():
        for key, *_ in emitter.MODES:
            setattr(obj, emitter.CHOICES[p.mode][0], key)
    check("modes can be chosen", all(emitter.value(obj, p.mode) == 3 for p in emitter.PARAMS.values()))
    emitter.set_inputs(obj, **{p.mode: 0 for p in emitter.PARAMS.values()})
    one = emitter.slots_needed(obj)
    emitter.set_inputs(obj, **{"Rate Mode": 2, "Rate Max": 2000.0})
    check("fluid source: random rates count at their highest", emitter.slots_needed(obj) > one * 8)
    emitter.set_inputs(obj, **{"Rate Mode": 0, "Use Size Curve": True, "Size Multiplier Mode": 0, "Size Multiplier": 1.0})
    cost = emitter.liquid_cost(obj)
    emitter.set_inputs(obj, **{"Size Multiplier": 3.0})
    check("guard: knows larger particles", abs(emitter.liquid_cost(obj) / cost - 9) < 0.01)


def test_modes_resimulate():
    from vfx_particles import playback
    scene, obj = new_emitter(30)
    playback._on_load()
    simulate(scene, obj, 20)

    def replays():
        started, original = [], playback.replay
        playback.replay = lambda s: (started.append(1), original(s))
        for _ in range(60):
            bpy.context.view_layer.update()
            playback.tick()
            time.sleep(0.01)
        playback.replay = original
        return len(started)

    replays()
    set_curve(obj, "Gravity", (0.0, 1.0))
    check("a curve that is not in use starts no replay", replays() == 0)
    emitter.set_inputs(obj, **{"Gravity Mode": 1})
    check("changing the mode does", replays() == 1)
    set_curve(obj, "Gravity", (1.0, 0.0))
    check("and so does the curve now", replays() == 1)
    set_curve(obj, "Size Multiplier", (0.2, 0.9))
    check("the size shows without one", replays() == 0)
    age = cloud(obj)["age"].max()
    scene.frame_end = 90
    check("a longer timeline starts no replay", replays() == 0)
    scene.frame_start = 11
    count, later = replays(), cloud(obj)["age"].max()
    check("another first frame does", count == 1 and scene.frame_current == 20 and np.isclose(age - later, 10 / 24, atol=1e-3), f"{count} replays, oldest {age:.3f} s, then {later:.3f} s")


def test_velocity():
    from mathutils import Euler, Vector
    base = {**PLAIN, "Rate": 0.0, "Burst Count": 200, "Speed Min": 0.0, "Speed Max": 0.0, "Use Velocity over Lifetime": True}

    def end(frame=25, place=None, setup=lambda o: None, **values):
        scene, obj = new_emitter(frame, **{**base, **values})
        if place:
            obj.location, obj.rotation_euler = place
        setup(obj)
        return simulate(scene, obj)[frame], obj

    c, _ = end(Linear=(1.0, 2.0, 3.0))
    check("linear", np.allclose(c["position"], c["age"][:, None] * (1, 2, 3), atol=1e-3))
    check("linear is not kept as velocity", np.abs(c["velocity"]).max() < 1e-6)
    turn = ((1.0, 2.0, 3.0), (0.4, 0.9, 1.3))
    for space in (0, 1):
        for sim in (0, 1):
            c, obj = end(place=turn, Linear=(1.0, 0.0, 0.0), **{"Velocity Space": space, "Space": sim})
            way = np.array(Euler(turn[1]).to_matrix() @ Vector((1, 0, 0))) if space == 0 else np.array((1, 0, 0))
            check(f"linear: {emitter.VELOCITY_SPACES[space][1]} axes, simulated in {emitter.SPACES[sim][1]}",
                  np.allclose(c["position"] - turn[0], c["age"][:, None] * way, atol=2e-3))
    c, _ = end(Linear=(2.0, 0.0, 0.0), **{"Linear Mode": 1, "Lifetime Min": 2.0, "Lifetime Max": 2.0}, setup=lambda o: set_curve(o, "Linear", (0.0, 1.0), (0, 0), (0, 0)))
    check("linear: curve over the life", np.allclose(c["position"][:, 0], c["age"] ** 2 / 2, atol=0.05))

    ring = {"Radius": 1.0, "Radius Thickness": 0.0}
    c, _ = end(1 + 24, Orbital=(0.0, 0.0, 2.0), **ring)
    first, _ = end(2, Orbital=(0.0, 0.0, 2.0), **ring)
    r = np.linalg.norm(c["position"], axis=1)
    check("orbital: stays on the circle", np.abs(r - 1).max() < 1e-3, f"{r.min():.4f} to {r.max():.4f}")
    a, b = (np.arctan2(p["position"][np.argsort(p["id"])][:, 1], p["position"][np.argsort(p["id"])][:, 0]) for p in (first, c))
    turned = (b - a) % (2 * np.pi)
    check("orbital: radians per second", np.allclose(turned, 2.0 * 23 / 24, atol=1e-2), f"{turned.mean():.3f}")
    c, _ = end(Orbital=(0.0, 0.0, 2.0), Orbital_Offset=(3.0, 0.0, 0.0))
    check("orbital: around the offset", np.allclose(np.linalg.norm(c["position"] - (3, 0, 0), axis=1), 3, atol=5e-3) and np.ptp(c["position"][:, 1]) < 1 and np.abs(c["position"]).max() > 0.5)
    c, _ = end(Orbital=(0.0, 0.0, 3.0), Shape=1, Radius=0.1, Speed_Min=2.0, Speed_Max=2.0, Radius_Thickness=0.0)
    out = np.linalg.norm(c["position"], axis=1)
    check("orbital: an outward stream spirals out", np.allclose(out, 0.1 + 2 * c["age"], atol=0.02), f"off by {np.abs(out - 0.1 - 2 * c['age']).max():.4f}")
    c, _ = end(Radial=2.0, **ring)
    check("radial", np.allclose(np.linalg.norm(c["position"], axis=1), 1 + 2 * c["age"], atol=1e-3))
    for extra in ({"Speed_Min": 2.0, "Speed_Max": 2.0}, {"Linear": (0.0, 0.0, 2.0)}):
        c, _ = end(**{"Speed Modifier": 0.5}, **extra)
        check("speed modifier: half the way", np.allclose(c["position"][:, 2], c["age"], atol=1e-3))
    c, _ = end(Orbital=(0.0, 0.0, 2.0), **{"Speed Modifier": 0.0}, **ring)
    check("speed modifier 0 stands still", np.isfinite(c["position"]).all() and np.abs(np.linalg.norm(c["position"], axis=1) - 1).max() < 1e-4)
    off, _ = end(Orbital=(1.0, 2.0, 3.0), Linear=(5.0, 5.0, 5.0), Use_Velocity_over_Lifetime=False)
    check("switched off", np.abs(off["position"]).max() < 1e-5)

    scene, obj = new_emitter(49, **{**base, "Linear": (0.0, 0.0, -3.0), "Use Collision": True, "Speed Min": 1.0, "Speed Max": 1.0, "Radius": 0.5})
    obj.location.z = 2
    bpy.ops.mesh.primitive_plane_add(size=20)
    walls = bpy.data.collections.new("walls")
    walls.objects.link(bpy.context.object)
    emitter.set_inputs(obj, Colliders=walls)
    low = min(r["position"][:, 2].min() for r in simulate(scene, obj).values() if len(r["id"]))
    check("pushed onto a floor it stays above", low > 0.049, f"{low:.4f}")


def test_volumes():
    still = {**PLAIN, "Rate": 0.0, "Burst Count": 8000, "Speed Min": 0.0, "Speed Max": 0.0}

    def born(setup=lambda o: None, **extra):
        scene, obj = new_emitter(2, **{**still, **extra})
        setup(obj)
        return simulate(scene, obj)[2]

    p = born(Radius=1.0, Angle=30.0, Length=3.0, **{"Cone From": 1})["position"]
    r, wide = np.hypot(p[:, 0], p[:, 1]), 1 + p[:, 2].clip(0) * np.tan(np.radians(30))
    far = 3 * np.cos(np.radians(30))
    check("cone volume: inside, full length", (r <= wide + 1e-3).all() and p[:, 2].min() >= -1e-4 and 2.9 < p[:, 2].max() <= 3.001, f"up to {p[:, 2].max():.2f}")
    low = (p[:, 2] < far / 2).mean()
    half, whole = ((1 + z * np.tan(np.radians(30))) ** 3 - 1 for z in (far / 2, far))
    check("cone volume: evenly along the way", abs(low - half / whole) < 0.06, f"{low:.3f} in the lower half, {half / whole:.3f} of the space")
    p = born(Radius=1.0, Angle=0.0, Length=2.0, **{"Cone From": 1, "Radius Thickness": 0.0})["position"]
    check("cone volume: shell of a cylinder", np.allclose(np.hypot(p[:, 0], p[:, 1]), 1, atol=1e-3) and np.histogram(p[:, 2], 4, (0, 2))[0].min() > 1800)

    size = np.array((1.0, 2.0, 4.0))
    p = born(Shape=3, **{"Box Size": tuple(size), "Box From": 1})["position"]
    on = np.abs(np.abs(p) - size / 2) < 1e-4
    share = on.mean(0)
    check("box shell: on the sides, by area", on.any(1).all() and np.allclose(share, np.array((8, 4, 2)) / 14, atol=0.03), str(share.round(3)))
    p = born(Shape=3, **{"Box Size": tuple(size), "Box From": 2})["position"]
    on = np.abs(np.abs(p) - size / 2) < 1e-4
    along = (~on).mean(0)
    check("box edge: on the edges, by length", (on.sum(1) >= 2).all() and np.allclose(along, size / 7, atol=0.03), str(along.round(3)))

    def cube(obj):
        bpy.ops.mesh.primitive_cube_add(size=2, location=(5, 0, 0))
        emitter.set_inputs(obj, **{"Shape Object": bpy.context.object})

    c = born(cube, Shape=4, **{"Mesh From": 1})
    p = c["position"] - (5, 0, 0)
    counts = np.histogramdd(p, 3, ((-1, 1),) * 3)[0] / len(p) * 27
    check("mesh volume: fills a cube evenly", np.abs(p).max() <= 1.0001 and 0.75 < counts.min() and counts.max() < 1.3, f"{counts.min():.2f} to {counts.max():.2f} of the average")

    def torus(obj):
        bpy.ops.mesh.primitive_torus_add(major_radius=1.0, minor_radius=0.3, major_segments=96, minor_segments=32)
        emitter.set_inputs(obj, **{"Shape Object": bpy.context.object})

    c = born(torus, Shape=4, **{"Mesh From": 1, "Speed Min": 1.0, "Speed Max": 1.0})
    p = c["position"] - c["velocity"] * c["age"][:, None]
    tube = np.hypot(np.hypot(p[:, 0], p[:, 1]) - 1, p[:, 2])
    check("mesh volume: a hole stays empty", tube.max() < 0.301 and abs((tube < 0.15).mean() - 0.25) < 0.05, f"{tube.max():.3f}, {(tube < 0.15).mean():.3f} in the core")
    middle = np.dstack([p[:, 0], p[:, 1], p[:, 2] * 0])[0]
    middle /= np.linalg.norm(middle, axis=1, keepdims=True)
    outward = ((p - middle) * c["velocity"]).sum(1) / np.maximum(tube, 1e-6)
    check("mesh volume: they head for the nearest side", (outward[tube > 0.05] > 0.9).mean() > 0.95)

    def sheet(obj):
        bpy.ops.mesh.primitive_plane_add(size=2, location=(0, 0, 1))
        emitter.set_inputs(obj, **{"Shape Object": bpy.context.object})

    p = born(sheet, Shape=4, **{"Mesh From": 1})["position"]
    check("mesh volume: an open mesh keeps its surface", np.allclose(p[:, 2], 1, atol=1e-3) and np.isfinite(p).all())
    p = born(Shape=4, **{"Mesh From": 1})["position"]
    check("mesh volume: nothing chosen", np.isfinite(p).all())

    from vfx_particles import gizmo
    lines = np.array(gizmo.shape_lines('CONE', 1.0, 30.0, 1.0, (1, 1, 1), length=3.0))
    check("outline: shows the length", abs(lines[:, 2].max() - 3 * np.cos(np.radians(30))) < 1e-3)


def test_upgrade_paths():
    """Keyframes, drivers, shared trees and shared actions of an old file follow the inputs to their new places."""
    path = os.path.join(ROOT, "tests", "old_files", "v0101.blend")
    from vfx_particles import convert
    bpy.app.handlers.load_post.remove(convert._on_load)
    bpy.ops.wm.open_mainfile(filepath=path)
    bpy.app.handlers.load_post.append(convert._on_load)
    obj = next(o for o in bpy.data.objects if emitter.modifier(o))
    mod = emitter.modifier(obj)
    ids = emitter.identifiers(mod)
    twin = obj.copy()
    bpy.context.scene.collection.objects.link(twin)
    emitter.slot(mod, ids["Speed Max"]).value = 7.5
    for frame, rate in ((1, 10.0), (20, 50.0)):
        emitter.slot(mod, ids["Rate"]).value = rate
        emitter.slot(mod, ids["Rate"]).keyframe_insert("value", frame=frame)
    twin.animation_data_create().action = obj.animation_data.action
    twin.animation_data.action_slot = obj.animation_data.action_slot
    own = emitter.slot(mod, ids["Drag"]).driver_add("value").driver
    own.expression = "2.5"
    other = bpy.data.objects.new("Reader", None)
    bpy.context.scene.collection.objects.link(other)
    reader = other.driver_add("location", 0).driver
    variable = reader.variables.new()
    variable.targets[0].id, variable.targets[0].data_path = obj, emitter.path(mod, ids["Speed Max"])
    reader.expression = variable.name
    start = time.perf_counter()
    emitter.upgrade_trees()
    print(f"    {time.perf_counter() - start:.2f} s for {len(bpy.data.objects) - 1} particle objects")
    mod, second = emitter.modifier(obj), emitter.modifier(twin)
    ids = emitter.identifiers(mod)
    check("upgrade: values", emitter.slot(mod, ids["Speed Max"]).value == 7.5 and emitter.VERSION_KEY in mod.node_group)
    check("upgrade: a shared tree stays shared", mod.node_group == second.node_group)
    bpy.context.scene.frame_set(20)
    bpy.context.view_layer.update()
    deps = bpy.context.evaluated_depsgraph_get()
    rates = [emitter.slot(o.evaluated_get(deps).modifiers[mod.name], ids["Rate"]).value for o in (obj, twin)]
    check("upgrade: keyframes, also of a shared action", np.allclose(rates, 50), str(rates))
    check("upgrade: drivers", abs(emitter.slot(obj.evaluated_get(deps).modifiers[mod.name], ids["Drag"]).value - 2.5) < 1e-6
          and abs(other.evaluated_get(deps).location.x - 7.5) < 1e-6)
    check("upgrade: no old trees left", not [t.name for t in bpy.data.node_groups if t.name.startswith(emitter.OLD_GROUPS)] and not bpy.data.libraries)


class _Layout:
    """Takes the calls of a panel and checks that what it asks for exists. Blender draws nothing in the background."""

    def __init__(self, seen):
        object.__setattr__(self, "seen", seen)

    def __setattr__(self, name, value):
        assert name in bpy.types.UILayout.bl_rna.properties, name

    def __getattr__(self, name):
        assert name in bpy.types.UILayout.bl_rna.functions or name in {"introspect"}, name

        def call(*args, **kw):
            known = bpy.types.UILayout.bl_rna.functions[name].parameters
            assert not set(kw) - set(known.keys()), (name, kw)
            if name in {"prop", "prop_search"}:
                assert args[1] in args[0].bl_rna.properties, args[1]
                self.seen.append((kw.get("text") or args[1]))
            elif name in {"operator", "operator_enum", "operator_menu_enum"}:
                module, function = args[0].split(".")
                getattr(getattr(bpy.ops, module), function).get_rna_type()
                self.seen.append(args[0])
                return type("Properties", (), {})()
            elif name == "menu":
                assert hasattr(bpy.types, args[0]), args[0]
            elif name == "template_curve_mapping":
                assert args[1] in args[0].bl_rna.properties
                self.seen.append("curve " + args[0].name)
            elif name in {"label", "progress"}:
                self.seen.append(kw.get("text", ""))
            return _Layout(self.seen)
        return call


def drawn(space='VIEW_3D'):
    """{panel: what it shows} for everything that would be on screen now."""
    from types import SimpleNamespace
    from vfx_particles import fluid_panels, panels
    real, out = bpy.context, {}
    context = SimpleNamespace(scene=real.scene, active_object=real.view_layer.objects.active, mode='OBJECT',
                              space_data=SimpleNamespace(type=space, shading=SimpleNamespace(type='SOLID'), image=None))
    for cls in panels.classes + fluid_panels.classes:
        if issubclass(cls, bpy.types.Panel) and cls.bl_space_type != space or "poll" in dir(cls) and not getattr(cls, "poll", lambda c: True)(context):
            continue
        seen = []
        this = SimpleNamespace(layout=_Layout(seen), module=getattr(cls, "module", ""))
        body = getattr(cls, "body", None)
        this.body = lambda *a, body=body: body(this, *a)
        for part in ("draw_header", "draw"):
            if hasattr(cls, part) and part in dir(cls):
                getattr(cls, part)(this, context)
        out[cls.__name__] = seen
    return out


def _without_nodes():
    """As in a Blender that is older than the shipped nodes, before it has made its own."""
    from vfx_particles import store
    store.SHIPPED = os.path.join(OUT, "missing.blend")
    own = os.path.join(OUT, "own.blend")
    store._own, store._ready = lambda: own, False
    if os.path.exists(own):
        os.remove(own)
    return store


class _Pressed:
    """Runs an operator the way a button does. In the background Blender has no events."""

    def __init__(self, cls, **values):
        from types import SimpleNamespace
        self.cls, self.said, self.timers = cls, [], 0
        manager = SimpleNamespace(event_timer_add=self._timer, event_timer_remove=self._timer_gone, modal_handler_add=lambda op: None)
        self.context = SimpleNamespace(window_manager=manager, window=None, scene=bpy.context.scene, mode='OBJECT', selected_objects=[],
                                       collection=bpy.context.collection, view_layer=bpy.context.view_layer)
        self.__dict__.update(values)
        self.result = self.invoke(self.context, None)

    def __getattr__(self, name):
        found = getattr(self.__dict__["cls"], name)
        return found.__get__(self) if type(found).__name__ == "function" and name not in {"free"} else found

    def _timer(self, *args, **kw):
        self.timers += 1
        return self.timers

    def _timer_gone(self, timer):
        self.timers -= 1

    def report(self, kind, text):
        self.said.append(text)

    def turn(self, kind='TIMER'):
        from types import SimpleNamespace
        self.result = self.modal(self.context, SimpleNamespace(type=kind))
        return self.result


def test_waiting():
    """What takes long shows its progress and leaves the interface free."""
    from vfx_particles import fluid_operators, operators
    reset(10)
    store = _without_nodes()
    start = time.perf_counter()
    add = _Pressed(operators.VFXP_OT_add_particles, preset='FOUNTAIN')
    check("waiting: adding returns at once", add.result == {'RUNNING_MODAL'} and time.perf_counter() - start < 1 and not bpy.data.node_groups)
    shares, longest = [], 0.0
    while add.result != {'FINISHED'} and time.perf_counter() - start < 200:
        begin = time.perf_counter()
        shares.append(store.progress())
        shown = drawn()["VFXP_PT_particles"]
        add.turn()
        longest = max(longest, time.perf_counter() - begin)
        if len(shares) == 5:
            check("waiting: the panel shows it", any(s.startswith("Preparing nodes") for s in shown) and "vfx_particles.cancel" in shown, str(shown))
            check("waiting: no second press", not bpy.ops.vfx_particles.add.poll() and not bpy.ops.vfx_particles.create.poll())
        time.sleep(0.1)
    took = time.perf_counter() - start
    check("waiting: the particles arrive", add.result == {'FINISHED'} and emitter.modifier(bpy.context.view_layer.objects.active) and not add.said, f"{took:.0f} s")
    check("waiting: progress only grows", shares == sorted(shares) and shares[-1] > 0.9 and len(set(shares)) > 20, f"{len(set(shares))} steps up to {shares[-1]:.2f}")
    middle = shares[len(shares) // 2]
    check("waiting: progress is about even", 0.2 < middle < 0.75, f"{middle:.2f} at half time")
    check("waiting: never held up", longest < 0.5, f"{longest:.2f} s")
    check("waiting: everything is put away", not store.waiters and store._process is None and not add.timers and not any(
        s.startswith("Preparing") for s in drawn()["VFXP_PT_particles"]))
    store._ready = False
    again = _Pressed(operators.VFXP_OT_add_particles, preset='BURST')
    check("waiting: only once", again.result == {'FINISHED'})

    for how in ("button", "escape", "window"):
        store = _without_nodes()
        smoke = _Pressed(fluid_operators.VFXP_OT_create, preset='FIRE', keep_particles=False)
        process = store._process
        smoke.turn()
        if how == "button":
            bpy.ops.vfx_particles.cancel(nodes=True)
            smoke.turn()
        elif how == "escape":
            smoke.turn('ESC')
        else:
            smoke.cancel(smoke.context)
        check(f"waiting: cancelled by {how}", process.poll() is not None and not store.waiters and not smoke.timers
              and bpy.context.scene.vfx_particles.domain is None and bpy.ops.vfx_particles.add.poll())
    store.FOLDER, folder = OUT, store.FOLDER  # there is no prepare.py
    failing = _Pressed(operators.VFXP_OT_add_particles, preset='BURST')
    store._process.wait()
    store.FOLDER = folder
    check("waiting: a failure is noticed", store._process.returncode != 0)
    count = len(bpy.data.objects)
    failing.turn()
    check("waiting: and Blender builds them itself", failing.result == {'FINISHED'} and len(bpy.data.objects) == count + 1)


def test_waiting_old_file():
    from vfx_particles import convert, playback
    reset(10)
    store, convert.LIVE = _without_nodes(), True
    path = os.path.join(ROOT, "tests", "old_files", "v0101.blend")
    start = time.perf_counter()
    bpy.ops.wm.open_mainfile(filepath=path)
    check("old file: opens at once", time.perf_counter() - start < 2 and store.waiters == {"convert"} and emitter.needs_upgrade())
    obj = next(o for o in bpy.data.objects if emitter.modifier(o))
    select(obj)
    shown = drawn()
    check("old file: the panel says so and shows nothing else", [n for n in shown if "_PT_" in n] == ["VFXP_PT_particles"]
          and any(s.startswith("Converting") for s in shown["VFXP_PT_particles"]) and "vfx_particles.cancel" not in shown["VFXP_PT_particles"], str(shown))
    frame = bpy.context.scene.frame_current
    playback.play()
    playback._turn()
    playback.pause()
    check("old file: the clock waits", bpy.context.scene.frame_current == frame)
    bpy.ops.wm.read_homefile(use_empty=True)
    check("old file: a new file ends it", not store.waiters and store._process is None and convert._watch() is None)
    bpy.ops.wm.open_mainfile(filepath=path)
    while convert._watch() is not None and time.perf_counter() - start < 200:
        time.sleep(0.1)
    check("old file: converted", not emitter.needs_upgrade() and all(emitter.VERSION_KEY in emitter.modifier(o).node_group for o in playback.systems(bpy.context.scene)),
          f"{time.perf_counter() - start:.0f} s")
    select(next(iter(playback.systems(bpy.context.scene))))
    check("old file: the panels are back", "VFXP_PT_module_main" in drawn())


def test_waiting_replay():
    from vfx_particles import playback
    scene, obj = new_emitter(200, Rate=2000.0, Max_Particles=20000)
    select(obj)
    slice_, playback.SLICE = playback.SLICE, 0.02
    check("replay: no progress without one", playback.progress() is None and "vfx_particles.restart" in drawn()["VFXP_PT_particles"])
    playback.seek(scene, 200)
    shares = []
    while playback.is_replaying():
        shares.append(playback.progress())
        shown = drawn()["VFXP_PT_particles"]
        playback._replay(scene)
    playback.SLICE = slice_
    check("replay: shows its progress", len(shares) > 3 and shares == sorted(shares) and 0 <= shares[0] and shares[-1] <= 1
          and any(s.startswith("Resimulating") for s in shown), f"{len(shares)} slices")
    check("replay: the button returns", "vfx_particles.restart" in drawn()["VFXP_PT_particles"] and scene.frame_current == 200)


def test_waiting_cells():
    import json
    from types import SimpleNamespace
    from vfx_particles import fluid_operators, grade, jobs, preview
    scene = reset(10)
    bpy.ops.vfx_particles.create(preset='FIRE')
    s, folder, size = scene.vfx_particles, os.path.join(OUT, "cells"), 256
    s.output_directory, s.cells_folder = OUT, folder
    s.columns = s.rows = 6
    s.sheet_width = str(1024)
    size = s.cell_pixels()
    os.makedirs(folder, exist_ok=True)
    image = bpy.data.images.new("Cell", size, size, float_buffer=True, alpha=True)
    image.pixels.foreach_set(np.random.default_rng(1).random(size * size * 4).astype(np.float32))
    style = scene.render.image_settings
    style.file_format, style.color_mode, style.color_depth = 'OPEN_EXR', 'RGBA', '16'
    for i in range(36):
        image.save_render(os.path.join(folder, f"cell_{i:04}.exr"), scene=scene)
    with open(os.path.join(folder, "info.json"), "w") as f:
        json.dump({"frames": 36, "pixels": size, "fps": 24, "ortho": False}, f)
    check("cells: drawing the timeline reads nothing", preview.count(scene) == 0 and preview.loading is None)
    shares = []
    while not preview.advance(s, 0.0001):
        shares.append(preview.loading)
        shown = drawn()["VFXP_PT_grade"]
    check("cells: progress", len(shares) > 60 and shares == sorted(shares) and any(t.startswith("Reading cells") for t in shown)
          and "vfx_particles.preview" not in shown, f"{len(shares)} steps")
    check("cells: read", preview.count(scene) == 36 and preview.loading is None and "vfx_particles.preview" in drawn()["VFXP_PT_grade"])
    preview.forget()
    opened = _Pressed(fluid_operators.VFXP_OT_preview)
    while opened.result != {'FINISHED'}:
        opened.turn()
    check("cells: Open Preview", preview.IMAGE in bpy.data.images and not opened.timers)
    preview.forget()
    export = _Pressed(fluid_operators.VFXP_OT_export)
    texts = set()
    while export.result != {'FINISHED'}:
        texts |= {t.split()[0] for t in drawn()["VFXP_PT_output"] if t.startswith(("Reading", "Exporting"))}
        export.turn()
    check("cells: Export", texts == {"Reading", "Exporting"} and jobs.exporting is None and not export.timers, str(texts))
    preview.forget()
    stopped = _Pressed(fluid_operators.VFXP_OT_export)
    stopped.turn()
    bpy.ops.vfx_particles.cancel()
    check("cells: export cancelled while reading", stopped.turn() == {'CANCELLED'} and preview.loading is None and jobs.exporting is None)
    os.remove(os.path.join(folder, "cell_0020.exr"))
    preview.forget()
    broken = _Pressed(fluid_operators.VFXP_OT_preview)
    while broken.result not in ({'FINISHED'}, {'CANCELLED'}):
        broken.turn()
    check("cells: a missing file is reported", broken.result == {'CANCELLED'} and broken.said and preview.loading is None and not broken.timers, str(broken.said))


def test_panels():
    reset(10)
    shown = drawn()
    check("panels: an empty scene", "VFXP_PT_particles" in shown and "VFXP_PT_effect" not in shown, str(list(shown)))
    scene, obj = new_emitter(5)
    select(obj)
    for mode in range(4):
        emitter.set_inputs(obj, **{p.mode: mode for p in emitter.PARAMS.values()})
        for shape in range(5):
            for render in range(4):
                emitter.set_inputs(obj, **{"Shape": shape, "Render As": render, "Cone From": 1})
                shown = drawn()
        main, velocity = shown["VFXP_PT_module_main"], shown["VFXP_PT_module_velocity_over_lifetime"]
        curves = sum(s.startswith("curve") for s in main)
        check(f"panels: {emitter.MODES[mode][1]}", curves == (0, 7, 0, 14)[mode] and any("Orbital" in s for s in velocity) and main.count("Max") == (7 if mode == 2 else 0),
              f"{curves} curves in Main")
    scene.frame_start, scene.frame_end = 1, 48
    main = drawn()["VFXP_PT_module_main"]
    check("panels: timeline", main[:3] == ["Timeline Start", "End", "2.00 s at 24 fps"], str(main[:4]))
    scene.use_preview_range, scene.frame_preview_start, scene.frame_preview_end = True, 11, 22
    main = drawn()["VFXP_PT_module_main"]
    check("panels: preview range", main[:3] == ["Preview Start", "End", "0.50 s at 24 fps"], str(main[:4]))
    scene.use_preview_range = False
    check("panels: particles without fluid offer one", "VFXP_PT_effect" in shown and "VFXP_PT_fluid" not in shown)
    emitter.set_inputs(obj, **{"Render As": 2})
    shown = drawn()
    check("panels: Set Up Fluid VAT", "vfx_particles.to_vat" in shown["VFXP_PT_module_render"] and "VFXP_PT_effect" not in shown)
    emitter.set_inputs(obj, **{"Voxel Size": 0.001})
    check("panels: a heavy liquid warns", "vfx_particles.compute_anyway" in drawn()["VFXP_PT_particles"])
    bpy.ops.vfx_particles.create(preset='EXPLOSION')
    s = scene.vfx_particles
    fluid = {"VFXP_PT_effect", "VFXP_PT_fluid", "VFXP_PT_render", "VFXP_PT_grade", "VFXP_PT_output"}
    for part in (s.particles, s.domain, s.camera, s.light):
        select(part)
        shown = drawn()
        check(f"panels: {part.name}", fluid <= set(shown) and "VFXP_PT_module_main" in shown)
    select(obj)
    check("panels: other particles hide the fluid", not fluid & set(drawn()))
    advanced_vat.unregister()
    try:
        select(obj)
        emitter.set_inputs(obj, **{"Render As": 2})
        check("panels: without Advanced VAT there is no button for it", "vfx_particles.to_vat" not in drawn()["VFXP_PT_module_render"]
              and not bpy.ops.vfx_particles.to_vat.poll())
        from vfx_particles import playback
        playback._turn()
        check("panels: the clock runs without Advanced VAT", not playback._busy())
    finally:
        advanced_vat.register()

    # The floating panel, with the drawing itself taken out.
    from types import SimpleNamespace
    from vfx_particles import controls
    texts, kept = [], {n: getattr(controls, n) for n in ("_rect", "_shapes", "_text", "gpu")}
    controls._rect = controls._shapes = lambda *a, **k: None
    controls._text = lambda rect, text, *a, **k: texts.append(text)
    controls.gpu = SimpleNamespace(state=SimpleNamespace(blend_set=lambda v: 0, depth_test_set=lambda v: 0, line_width_set=lambda v: 0))
    region = SimpleNamespace(width=1200, height=900, type='WINDOW')
    try:
        for active, smoke in ((obj, False), (s.particles, True), (s.domain, True)):
            texts.clear()
            system = SimpleNamespace(ui_scale=1.0, use_region_overlap=False)
            context = SimpleNamespace(scene=scene, active_object=active, region=region, area=SimpleNamespace(regions=[region]),
                                      preferences=SimpleNamespace(system=system), evaluated_depsgraph_get=bpy.context.evaluated_depsgraph_get)
            controls.VFXP_GT_playback.draw(SimpleNamespace(part=None, is_highlight=False, is_modal=False), context)
            parts = controls.layout(context)
            rows = [r for n, r in parts.items() if n not in {"panel", "fold", "header", "play", "restart", "stop"}]
            check(f"playback panel: {active.name}", ("Show Smoke" in texts) == ("Not simulated" in texts) == smoke
                  and len({r[1] for r in rows}) == len(rows) and min(r[1] for r in rows) >= parts["panel"][1], str(len(rows)))
    finally:
        for name, value in kept.items():
            setattr(controls, name, value)


def test_emission():
    scene, obj = new_emitter(49, **{**PLAIN, "Rate": 100.0})
    runs = simulate(scene, obj)
    count = [len(runs[f]["id"]) for f in (1, 25, 49)]
    check("rate: 100 per second", count == [0, 100, 200], str(count))
    check("ids are unique", len(set(runs[49]["id"])) == 200)
    again = simulate(scene, obj)
    check("replay is identical", all(np.array_equal(runs[f]["position"], again[f]["position"]) for f in runs))
    emitter.set_inputs(obj, **{"Rate": 10.0, "Seed": 5})
    changed = simulate(scene, obj)
    check("changed settings apply on replay", len(changed[49]["id"]) == 20, str(len(changed[49]["id"])))
    emitter.set_inputs(obj, **{"Rate": 1000.0, "Max Particles": 150})
    check("max particles", len(simulate(scene, obj)[49]["id"]) == 150)

    scene, obj = new_emitter(73, **{**PLAIN, "Rate": 0.0, "Duration": 1.0, "Looping": False, "Burst Count": 10,
                                    "Burst Time": 0.25, "Burst Cycles": 3, "Burst Interval": 0.25})
    runs = simulate(scene, obj)
    count = [len(runs[f]["id"]) for f in (7, 8, 14, 20, 73)]
    check("bursts: 3 cycles, once", count == [0, 10, 20, 30, 30], str(count))
    emitter.set_inputs(obj, Looping=True)
    check("bursts: repeat when looping", len(simulate(scene, obj)[73]["id"]) == 90)
    emitter.set_inputs(obj, **{"Looping": False, "Rate": 100.0, "Burst Count": 0})
    check("rate stops after the duration", len(simulate(scene, obj)[73]["id"]) == 100)

    scene, obj = new_emitter(73, **{**PLAIN, "Rate": 100.0, "Lifetime Min": 0.5, "Lifetime Max": 1.0})
    last = simulate(scene, obj)[73]
    check("lifetime: particles die", 60 <= len(last["id"]) <= 90 and (last["age"] <= last["lifetime"]).all(), str(len(last["id"])))


def test_shapes():
    bpy_count = {"Rate": 0.0, "Burst Count": 4000, "Speed Min": 0.0, "Speed Max": 0.0}

    def born(**extra):
        scene, obj = new_emitter(2, **{**PLAIN, **bpy_count, **extra})
        return simulate(scene, obj)[2]["position"]

    r = np.linalg.norm(born(Shape=1, Radius=2.0, **{"Radius Thickness": 0.0}), axis=1)
    check("sphere shell", np.abs(r - 2).max() < 1e-3)
    p = born(Shape=1, Radius=2.0, **{"Radius Thickness": 1.0})
    r = np.linalg.norm(p, axis=1)
    check("sphere volume is even", r.max() < 2.001 and abs((r < 1).mean() - 0.125) < 0.02 and np.abs(p.mean(0)).max() < 0.08, f"{(r < 1).mean():.3f}")
    check("hemisphere", born(Shape=2, Radius=2.0)[:, 2].min() > -1e-4)
    p = born(Shape=3, **{"Box Size": (1.0, 2.0, 3.0)})
    check("box", np.allclose(np.ptp(p, axis=0), (1, 2, 3), atol=0.02), str(np.ptp(p, axis=0)))

    # Part of the way around. Angles are in turns of the whole circle.
    def turns(p):
        return np.arctan2(p[:, 1], p[:, 0]) / (2 * np.pi) % 1.0

    for shape in range(3):
        p = born(Shape=shape, Radius=1.0, Arc=90.0, **{"Radius Thickness": 0.5})
        t, r = turns(p), np.linalg.norm(p, axis=1)
        check(f"{emitter.SHAPES[shape][1]}: arc and thickness", t.max() < 0.2501 and np.histogram(t, 5, (0, 0.25))[0].min() > 700
              and 0.499 < r.min() < 0.52 and 0.98 < r.max() < 1.001, f"turns {t.min():.3f} to {t.max():.3f}, radius {r.min():.3f} to {r.max():.3f}")
    t = turns(born(Radius=1.0, **{"Arc Spread": 0.25}))
    check("arc spread: four places", np.allclose(np.unique(np.round(t, 4) % 1), (0, 0.25, 0.5, 0.75)), str(np.unique(np.round(t, 4) % 1)))
    t = np.sort(turns(born(Radius=1.0, Arc=180.0, **{"Arc Mode": 3})))
    check("burst spread: even", np.allclose(np.diff(t), 0.5 / 4000, atol=2e-5), f"{np.diff(t).min():.6f} to {np.diff(t).max():.6f}")
    for mode, speed in ((1, 0.8), (1, -0.8), (2, 0.8)):
        scene, obj = new_emitter(49, **{**PLAIN, "Rate": 100.0, "Speed Min": 0.0, "Speed Max": 0.0, "Radius": 1.0, "Arc": 180.0,
                                        "Arc Mode": mode, "Arc Speed": speed})
        c = simulate(scene, obj)[49]
        travel = (2.0 - c["age"]) * speed
        expected = travel % 1.0 if mode == 1 else 1.0 - np.abs(travel % 2.0 - 1.0)
        off = np.abs(turns(c["position"]) * 2 - expected)
        off = np.minimum(off, np.abs(off - 1) if mode == 1 else off)
        check(f"arc {emitter.ARC_MODES[mode][1]}, speed {speed}", len(off) > 150 and off.max() < 2e-3, f"off by {off.max():.5f} of the arc")

    scene, obj = new_emitter(2, **{**PLAIN, **bpy_count, "Radius": 0.5, "Angle": 30.0, "Speed Min": 2.0, "Speed Max": 2.0})
    v = simulate(scene, obj)[2]["velocity"]
    lean = np.degrees(np.arccos(np.clip(v[:, 2] / 2, -1, 1)))
    check("cone angle and speed", 29 < lean.max() < 30.1 and np.allclose(np.linalg.norm(v, axis=1), 2, atol=1e-3), f"{lean.max():.2f}")

    # Two quads, one three times larger, seen from a moved and rotated emitter.
    scene, obj = new_emitter(2, **{**PLAIN, **bpy_count, "Speed Min": 1.0, "Speed Max": 1.0})
    mesh = bpy.data.meshes.new("areas")
    mesh.from_pydata([(0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1), (2, 0, 1), (5, 0, 1), (5, 1, 1), (2, 1, 1)], [], [(0, 1, 2, 3), (4, 5, 6, 7)])
    area = bpy.data.objects.new("areas", mesh)
    scene.collection.objects.link(area)
    obj.location, obj.rotation_euler = (3, 2, 1), (0.4, 0.2, 1.0)
    emitter.set_inputs(obj, **{"Shape": 4, "Shape Object": area})
    c = simulate(scene, obj)[2]
    p = c["position"]
    on = (p[:, 2] > 0.999) & (p[:, 2] < 1.05) & (((p[:, 0] >= -1e-3) & (p[:, 0] < 1.001)) | ((p[:, 0] > 1.999) & (p[:, 0] < 5.001)))
    share = (p[:, 0] > 1.5).mean()
    check("mesh: on the surface, by area", on.all() and abs(share - 0.75) < 0.03, f"{on.mean():.3f} on, share {share:.3f}")
    check("mesh: along the normals", np.allclose(c["velocity"], (0, 0, 1), atol=1e-3), str(c["velocity"][0]))


def test_motion():
    burst = {"Rate": 0.0, "Burst Count": 50}
    scene, obj = new_emitter(49, **{**PLAIN, **burst, "Gravity": 1.0, "Speed Min": 10.0, "Speed Max": 10.0})
    c = simulate(scene, obj)[49]
    exact = 10 * c["age"] - 0.5 * 9.81 * c["age"] ** 2
    error = np.abs(c["position"][:, 2] - exact).max()
    check("gravity follows the parabola", error < 0.01, f"max error {error:.3f} m after 2 s")
    check("gravity: speed", np.allclose(c["velocity"][:, 2], 10 - 9.81 * c["age"], atol=1e-2))
    emitter.set_inputs(obj, Gravity=0.0, Drag=1.5)
    c = simulate(scene, obj)[49]
    check("drag decays exponentially", np.allclose(c["velocity"][:, 2], 10 * np.exp(-1.5 * c["age"]), rtol=1e-3))
    emitter.set_inputs(obj, Drag=0.0, Force=(3.0, 0.0, 0.0))
    c = simulate(scene, obj)[49]
    check("constant force", np.allclose(c["velocity"][:, 0], 3 * c["age"], atol=1e-2))

    scene, obj = new_emitter(49, 'BURST', **{"Use Noise": True})
    a = simulate(scene, obj)[49]["position"]
    emitter.set_inputs(obj, **{"Use Noise": False})
    b = simulate(scene, obj)[49]["position"]
    moved = np.linalg.norm(a - b, axis=1)
    check("noise pushes particles around", 0.05 < moved.mean() < 5 and np.isfinite(a).all(), f"mean {moved.mean():.2f} m")

    scene, obj = new_emitter(25, **{**PLAIN, **burst, "Lifetime Min": 2.0, "Lifetime Max": 2.0, "Use Size Curve": True, "Use Color Ramp": True})
    curve = obj.modifiers[0].node_group.nodes["Size Curve"].mapping
    while len(curve.curves[0].points) > 2:
        curve.curves[0].points.remove(curve.curves[0].points[1])
    curve.curves[0].points[0].location, curve.curves[0].points[1].location = (0, 1), (1, 0)
    curve.update()
    c = simulate(scene, obj)[25]
    check("size curve", np.allclose(c["size"], 0.1 * (1 - c["age"] / 2), atol=2e-3))
    check("color ramp", np.ptp(c["color"][:, 0]) < 0.05 and 0.1 < c["color"][0, 0] < 0.55, str(c["color"][0]))
    emitter.set_inputs(obj, **{"Use Velocity over Lifetime": True, "Speed Modifier Mode": 1})
    curve = emitter.modifier(obj).node_group.nodes["Speed Curve"].mapping
    curve.curves[0].points[1].location = (1.0, 0.2)
    curve.update()
    emitter.modifier(obj).node_group.update_tag()
    slow = simulate(scene, obj)[25]["position"][:, 2].mean()
    check("speed curve", slow < c["position"][:, 2].mean() * 0.95)

    # A moving emitter: world particles stay behind, local ones follow.
    for space, spread in ((0, 4.0), (1, 0.0)):
        scene, obj = new_emitter(25, **{**PLAIN, "Rate": 240.0, "Speed Min": 0.0, "Speed Max": 0.0, "Space": space})
        for frame, x in ((1, 0.0), (25, 4.0)):
            obj.location.x = x
            obj.keyframe_insert("location", frame=frame)
        for curve in emitter.fcurves(obj.animation_data):
            for k in curve.keyframe_points:
                k.interpolation = 'LINEAR'
        x = np.sort(simulate(scene, obj)[25]["position"][:, 0])
        check(f"space {emitter.SPACES[space][1]}", abs(np.ptp(x) - spread) < 0.05 and x.max() < 4.01, f"x {x.min():.2f} to {x.max():.2f}")
        if space == 0:
            check("moving emitter leaves no gaps", np.diff(x).max() < 0.12, f"largest gap {np.diff(x).max():.3f}")


def test_collision():
    values = {**PLAIN, "Rate": 0.0, "Burst Count": 300, "Gravity": 1.0, "Shape": 3, "Box Size": (1.5, 1.5, 0.0), "Speed Min": 0.0,
              "Speed Max": 0.0, "Use Collision": True, "Bounce": 0.5, "Friction": 0.2}
    scene, obj = new_emitter(97, **values)
    obj.location.z = 2
    walls = bpy.data.collections.new("walls")
    scene.collection.children.link(walls)
    bpy.ops.mesh.primitive_plane_add(size=4)
    plane = bpy.context.object
    scene.collection.objects.unlink(plane)
    walls.objects.link(plane)
    emitter.set_inputs(obj, Colliders=walls)
    runs = simulate(scene, obj)
    low = min(r["position"][:, 2].min() for r in runs.values() if len(r["id"]))
    check("floor: nothing gets through", low > 0.05 - 1e-3, f"lowest centre {low:.4f}, radius 0.05")
    after = max(runs[f]["position"][:, 2].max() for f in range(22, 34))
    check("floor: bounces back to about a quarter of the height", abs(after - 0.54) < 0.08, f"{after:.2f}, ideal 0.54")
    still = np.abs(runs[97]["position"] - runs[90]["position"]).max()
    check("floor: comes to rest", still < 1e-3, f"moved {still:.5f}")

    plane.rotation_euler.y = 0.5
    normal = np.array([np.sin(0.5), 0, np.cos(0.5)])
    runs = simulate(scene, obj, 60)
    last = runs[60]["position"]
    height = min((p[np.abs(p[:, 0]) < 1.6] @ normal).min(initial=9) for p in (r["position"] for r in runs.values()))
    check("slope: slides down without sinking in", height > 0.045 and last[:, 0].mean() > 1, f"clearance {height:.4f}, x {last[:, 0].mean():.2f}")

    plane.rotation_euler.y = 0
    emitter.set_inputs(obj, **{"Kill on Hit": True})
    check("kill on hit", len(simulate(scene, obj, 30)[30]["id"]) == 0)

    # Fast particles inside a closed box, from a transformed emitter.
    bpy.ops.mesh.primitive_cube_add(size=4)
    box = bpy.context.object
    scene.collection.objects.unlink(box)
    walls.objects.link(box)
    walls.objects.unlink(plane)
    obj.location, obj.rotation_euler = (0.5, 0.2, 0), (0.3, 0.8, 0)
    emitter.set_inputs(obj, **{"Kill on Hit": False, "Shape": 1, "Radius": 0.1, "Speed Min": 20.0, "Speed Max": 40.0, "Bounce": 0.9})
    runs = simulate(scene, obj, 60)
    out = np.abs(runs[60]["position"]).max(1) > 2.001
    check("closed box holds fast particles", out.mean() <= 0.01, f"{out.sum()} of {len(out)} escaped")


def test_emitter_vat():
    scene, obj = new_emitter(24, **{"Rate": 300.0, "Render As": 0})
    select(obj)
    try:
        run("Bad", mode='FLUID')
        check("points are refused with advice", False)
    except bake.BakeError as ex:
        check("points are refused with advice", "shows points" in str(ex), str(ex))
    emitter.set_inputs(obj, **{"Render As": 2, "Curvature Smooth": 1.0})
    check("operator: set up VAT", bpy.ops.vfx_particles.to_vat() == {'FINISHED'} and scene.advanced_vat.asset_name == obj.name)
    scene.frame_set(15)  # baking has to start over wherever the timeline is
    check_fluid("EmitterFluid", obj, run("EmitterFluid", precision='EXR16', engine='UNITY'), 1 / 3500)
    bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=1, location=(5, 0, 0))
    piece = bpy.context.object
    emitter.set_inputs(obj, **{"Render As": 1, "Mesh Object": piece, "Rate": 60.0})
    select(obj)
    out = run("EmitterMesh", precision='EXR16', engine='UNITY')
    check_fluid("EmitterMesh", obj, out, 1 / 3500)


def slider(mod, name):
    ui = emitter.slot(mod, emitter.identifiers(mod)[name]).bl_rna.properties["value"]
    return ui.soft_min, ui.soft_max, ui.hard_min, ui.hard_max


def test_sliders():
    scene, obj = new_emitter(5, **{"Render As": 2})
    mod = emitter.modifier(obj)
    wrong = [n for _, inputs in emitter.MODULES.values() for n, kind, _, low, high in inputs
             if low is not None and not np.allclose(slider(mod, n)[:2], (low, high))]
    check("sliders: dragging is limited", not wrong, str(wrong))
    typed = [n for _, inputs in emitter.MODULES.values() for n, kind, _, low, high in inputs
             if low is not None and not (slider(mod, n)[2] < -1e6 and slider(mod, n)[3] > 1e6)]
    check("sliders: typing is not", not typed, str(typed))
    outside = [n for k, (_, _, values) in emitter.PRESETS.items() for n, v in values.items()
               for _, inputs in emitter.MODULES.values() for m, _, _, low, high in inputs
               if m == n and low is not None and not low <= v <= high]
    check("sliders: presets lie inside", not outside, str(outside))
    emitter.set_inputs(obj, **{"Voxel Size": 0.025})
    scene.frame_set(1)
    scene.frame_set(3)
    check("typed value is kept", abs(emitter.value(obj, "Voxel Size") - 0.025) < 1e-6)

    # A file saved by 0.2.0, with its wide sliders.
    for item in mod.node_group.interface.items_tree:
        if item.item_type == 'SOCKET' and item.name == "Voxel Size":
            item.min_value, item.max_value = 0.001, 10.0
    path, name = os.path.join(OUT, "old.blend"), obj.name
    check("old file: starts wide", np.isclose(slider(mod, "Voxel Size")[0], 0.001))
    bpy.ops.wm.save_as_mainfile(filepath=path)
    bpy.ops.wm.open_mainfile(filepath=path)
    obj = bpy.data.objects[name]
    check("old file: limited on load", np.isclose(slider(emitter.modifier(obj), "Voxel Size")[0], 0.03))
    check("old file: values kept", abs(emitter.value(obj, "Voxel Size") - 0.025) < 1e-6)


def test_guard():
    def shown(obj):
        depsgraph = bpy.context.evaluated_depsgraph_get()
        return "points" if emitter.shows_points(obj, depsgraph) else "liquid" if len(obj.evaluated_get(depsgraph).data.polygons) else "nothing"

    def play(scene, last=12):
        for frame in range(1, last + 1):
            scene.frame_set(frame)

    # The estimate against real peaks: never far below, and the count itself close.
    for label, preset, values, last in (("fountain", 'FOUNTAIN', {}, 72), ("burst", 'BURST', {}, 30),
                                        ("cycles", 'BURST', {"Burst Count": 100, "Burst Cycles": 4, "Burst Interval": 0.25}, 30),
                                        ("looping bursts", 'BURST', {"Burst Count": 50, "Looping": True, "Duration": 0.5}, 96)):
        scene, obj = new_emitter(last, preset, **values)
        ids = emitter.identifiers(emitter.modifier(obj))
        guess = emitter._peak_particles(emitter._Numbers, lambda n: emitter.slot(emitter.modifier(obj), ids[n]).value)
        real = max(len(c["id"]) for c in simulate(scene, obj).values())
        check(f"estimate {label}: particle count", 0.93 * real <= guess <= 1.8 * real, f"{guess:.0f} for {real}")
    scene, obj = new_emitter(72, **{"Render As": 2, "Voxel Size": 0.02, "Use Size Curve": False})
    play(scene, 72)
    real = len(obj.evaluated_get(bpy.context.evaluated_depsgraph_get()).data.polygons)
    guess = emitter.liquid_cost(obj)
    check("estimate: faces", 0.9 * real < guess < 2 * real, f"{guess:.0f} for {real}")

    import time
    scene, obj = new_emitter(24, **{"Render As": 2})
    play(scene)
    check("normal liquid is computed", shown(obj) == "liquid" and emitter.level(emitter.liquid_cost(obj)) == "Light")
    t = time.perf_counter()
    emitter.set_inputs(obj, **{"Voxel Size": 0.001})
    bpy.context.view_layer.update()
    check("dangerous: points, at once", shown(obj) == "points" and time.perf_counter() - t < 1 and emitter.is_blocked(obj), f"{time.perf_counter() - t:.2f} s")
    check("dangerous: level", emitter.level(emitter.liquid_cost(obj)) == "Dangerous", f"{emitter.liquid_cost(obj) / 1e6:.0f} M faces")
    check("curvature is off by default", emitter.value(obj, "Curvature Smooth") == 0.0)
    emitter.set_inputs(obj, **{"Curvature Smooth": 1.0})
    slow = emitter.seconds(obj, 1e6)
    emitter.set_inputs(obj, **{"Curvature Smooth": 0.0})
    check("estimate: curvature takes longer", slow > emitter.seconds(obj, 1e6) > 0)
    emitter.set_inputs(obj, **{"Curvature Smooth": 1.0})
    select(obj)
    try:
        run("Bad", mode='FLUID')
        check("dangerous: bake refuses", False)
    except bake.BakeError as ex:
        check("dangerous: bake refuses", "shows points" in str(ex))

    # Just past the limit, light enough to really compute here because only a few frames have passed.
    emitter.set_inputs(obj, **{"Voxel Size": 0.0055})
    bpy.context.view_layer.update()
    check("past the limit: blocked", shown(obj) == "points", f"{emitter.liquid_cost(obj) / 1e6:.2f} M")
    check("compute anyway", bpy.ops.vfx_particles.compute_anyway() == {'FINISHED'})
    bpy.context.view_layer.update()
    check("compute anyway: liquid", shown(obj) == "liquid" and not emitter.is_blocked(obj))
    emitter.set_inputs(obj, **{"Voxel Size": 0.004})
    bpy.context.view_layer.update()
    check("heavier than approved: blocked again", shown(obj) == "points" and emitter.is_blocked(obj))
    emitter.set_inputs(obj, **{"Voxel Size": 0.0055})
    bpy.ops.vfx_particles.protect_again()
    bpy.context.view_layer.update()
    check("protect again", shown(obj) == "points")

    # Panel and nodes have to agree right around the limit.
    agree = True
    for voxel in np.linspace(0.0055, 0.0061, 9):
        emitter.set_inputs(obj, **{"Voxel Size": float(voxel)})
        bpy.context.view_layer.update()
        agree &= (shown(obj) == "points") == emitter.is_blocked(obj)
    check("panel and nodes agree", agree)

    # Keyframes can make it heavy half way through.
    emitter.set_inputs(obj, **{"Voxel Size": 0.07})
    mod = emitter.modifier(obj)
    animated = emitter.slot(mod, emitter.identifiers(mod)["Voxel Size"])
    for frame, voxel in ((1, 0.07), (10, 0.07), (12, 0.001)):
        emitter.set_inputs(obj, **{"Voxel Size": voxel})
        animated.keyframe_insert("value", frame=frame)
    scene.frame_set(1)
    try:
        run("Bad", mode='FLUID')
        check("keyframed danger: bake refuses", False)
    except bake.BakeError as ex:
        check("keyframed danger: bake refuses", "shows points" in str(ex))


def test_gizmo():
    from vfx_particles import gizmo
    placed = {"Rate": 0.0, "Burst Count": 4000, "Speed Min": 0.0, "Speed Max": 0.0}
    for index, extra in ((0, {"Radius": 0.7}), (1, {"Radius": 1.3}), (2, {"Radius": 0.9}), (0, {"Radius": 0.7, "Arc": 70.0}),
                         (1, {"Radius": 1.3, "Arc": 200.0, "Radius Thickness": 0.4}), (2, {"Radius": 0.9, "Arc": 120.0}), (3, {"Box Size": (1.0, 2.0, 3.0)})):
        name = emitter.SHAPES[index][1]
        scene, obj = new_emitter(2, **{**PLAIN, **placed, "Shape": index, **extra})
        obj.location, obj.rotation_euler = (1, 2, 3), (0.3, 0.5, 0.9)
        born = simulate(scene, obj)[2]["position"]
        lines = np.array(gizmo.world_lines(obj, bpy.context.evaluated_depsgraph_get()))
        inverse = np.linalg.inv(np.array(obj.matrix_world))
        born, lines = (p @ inverse[:3, :3].T + inverse[:3, 3] for p in (born, lines))
        if index == 0:
            lines = lines[np.abs(lines[:, 2]) < 1e-4]  # particles start on the lower disc
        if index == 3:
            lines = lines[np.abs(lines[:, 2]) < 1.5001]  # without the arrow
        error = max(np.abs(born.min(0) - lines.min(0)).max(), np.abs(born.max(0) - lines.max(0)).max())
        check(f"outline {name}, arc {extra.get('Arc', 360.0):.0f}: encloses the particles exactly", error < 0.06, f"off by {error:.3f}")
    # The side lines of the cone are the paths of its outermost particles.
    scene, obj = new_emitter(2, **{**PLAIN, "Rate": 0.0, "Burst Count": 4000, "Radius": 0.5, "Angle": 30.0, "Radius Thickness": 0.0})
    v = simulate(scene, obj)[2]["velocity"][0]
    lines = np.array(gizmo.shape_lines('CONE', 0.5, 30.0, 0.0, (1, 1, 1)))
    side = next(b - a for a, b in lines.reshape(-1, 2, 3) if abs(a[2] - b[2]) > 0.1)
    check("outline Cone: angle", abs(side[2] / np.linalg.norm(side) - v[2] / np.linalg.norm(v)) < 1e-3)
    bpy.ops.mesh.primitive_monkey_add(location=(4, 0, 0))
    source = bpy.context.object
    emitter.set_inputs(obj, **{"Shape": 4, "Shape Object": source})
    lines = np.array(gizmo.world_lines(obj, bpy.context.evaluated_depsgraph_get()))
    check("outline Mesh Surface: around the source", abs(lines[:, 0].mean() - 4) < 0.5, f"{len(lines) // 2} edges")
    emitter.set_inputs(obj, **{"Shape Object": None})
    check("outline Mesh Surface: nothing chosen", gizmo.world_lines(obj, bpy.context.evaluated_depsgraph_get()) == [])


def test_look():
    from vfx_particles import look
    from mathutils import Euler

    def rendered(scene, name):
        scene.render.engine, scene.cycles.samples, scene.cycles.use_denoising = 'CYCLES', 16, False
        scene.cycles.transparent_max_bounces = 64  # the default 8 turns piles of transparent particles black
        scene.render.resolution_x, scene.render.resolution_y, scene.render.film_transparent = 160, 120, True
        scene.render.filepath = os.path.join(OUT, name + ".png")
        scene.render.image_settings.color_mode = 'RGBA'
        bpy.ops.render.render(write_still=True)
        return load(OUT, name + ".png")

    # Color and alpha reach the picture, for every kind of particle.
    for kind in ('POINTS', 'SURFACE'):
        scene, obj = new_emitter(12, 'BURST', **{"Burst Count": 60, "Size Min": 0.5, "Size Max": 0.5, "Speed Min": 1.0, "Speed Max": 2.0,
                                                 "Use Color Ramp": True, "Use Size Curve": False})
        obj.vfxp_render = kind
        camera = bpy.data.objects.new("Camera", bpy.data.cameras.new("Camera"))
        camera.location, camera.rotation_euler = (0, -8, 0), (np.pi / 2, 0, 0)
        light = bpy.data.objects.new("Sun", bpy.data.lights.new("Sun", 'SUN'))
        light.rotation_euler, light.data.energy = (0.9, 0, 0), 4
        for o in (camera, light):
            scene.collection.objects.link(o)
        scene.camera = camera
        for frame in range(1, 13):
            scene.frame_set(frame)
        ramp = emitter.modifier(obj).node_group.nodes["Color Ramp"].color_ramp.elements
        cover = {}
        for alpha in (1.0, 0.4, 0.0):
            for e in ramp:
                e.color = (1.0, 0.05, 0.05, alpha)
            image = rendered(scene, f"look_{kind}_{alpha}")
            cover[alpha] = image[..., 3].sum()
            if alpha == 1.0:
                seen = image[image[..., 3] > 0.5]
                check(f"{kind}: color shows", len(seen) > 50 and seen[:, 0].mean() > seen[:, 1].mean() * 2, str(seen.mean(0).round(2)))
        check(f"{kind}: alpha fades", cover[0.0] < 1 < cover[0.4] < cover[1.0] * 0.9, str({k: round(float(v)) for k, v in cover.items()}))

    # The user's material is never replaced.
    scene, obj = new_emitter(3)
    mine = bpy.data.materials.new("Mine")
    emitter.set_inputs(obj, Material=mine)
    emitter.match_material(obj)
    check("own material is kept", emitter.value(obj, "Material") == mine)


def test_playback():
    from vfx_particles import playback
    state = playback._state

    def settle(limit=60):
        """Let the clock run until nothing is left to replay. Returns the number of replays started."""
        started, original = [], playback.replay
        playback.replay = lambda scene: (started.append(1), original(scene))
        try:
            for _ in range(limit):
                bpy.context.view_layer.update()
                playback.tick()
                if state.changed is None and not playback.is_replaying():
                    bpy.context.view_layer.update()
                    if not state.dirty:
                        break
                time.sleep(0.01)
        finally:
            playback.replay = original
        return len(started)

    def look(obj):
        return playback.stats(bpy.context, obj)

    def cloud(obj):
        for i in bpy.context.evaluated_depsgraph_get().object_instances:
            if i.object.type == 'POINTCLOUD' and i.parent and i.parent.original == obj:
                p = np.empty(len(i.object.data.points) * 3, np.float32)
                i.object.data.points.foreach_get("co", p)
                matrix = np.array(i.matrix_world)
                return p.reshape(-1, 3) @ matrix[:3, :3].T + matrix[:3, 3]

    def from_start(scene, frame):
        for f in range(1, frame + 1):
            scene.frame_set(f)

    def fresh(**values):
        scene, obj = new_emitter(60, **values)
        playback._on_load()
        from_start(scene, 40)
        settle()
        return scene, obj

    # Resimulate: the same particles as playing from the start, on the same frame.
    scene, obj = fresh()
    before = cloud(obj)
    emitter.set_inputs(obj, **{"Speed Min": 9.0, "Speed Max": 9.0, "Rate": 90.0})
    count = settle()
    after = cloud(obj)
    from_start(scene, 40)
    check("resimulate: equals playing from the start", count == 1 and scene.frame_current == 40 and len(after) != len(before)
          and np.array_equal(after, cloud(obj)), f"{count} replays, {len(before)} -> {len(after)} particles")
    points = emitter.modifier(obj).node_group.nodes["Speed Curve"].mapping
    emitter.set_inputs(obj, **{"Use Velocity over Lifetime": True, "Speed Modifier Mode": 1})
    settle()
    before = cloud(obj)
    points.curves[0].points[1].location = (1.0, 0.9)
    points.update()
    emitter.modifier(obj).node_group.update_tag()
    check("resimulate: speed curve", settle() == 1 and not np.allclose(before, cloud(obj)))
    obj.location.x = 3
    check("resimulate: moved emitter", settle() == 1 and cloud(obj)[:, 0].mean() > 2)
    emitter.set_inputs(obj, **{"Voxel Size": 0.2, "Use Color Ramp": True, "Use Size Curve": False})
    check("resimulate: looks need no replay", settle() == 0)
    scene.vfx_particles.resimulate = False
    settle()
    emitter.set_inputs(obj, Gravity=-1.0)
    off = settle()
    scene.vfx_particles.resimulate = True
    check("resimulate: off waits, on catches up", off == 0 and settle() == 1)

    # Animated values change on every frame. That must not start replays, new keyframes must.
    scene, obj = new_emitter(60)
    mod = emitter.modifier(obj)
    animated = emitter.slot(mod, emitter.identifiers(mod)["Rate"])
    for frame, rate in ((1, 10.0), (60, 200.0)):
        animated.value = rate
        animated.keyframe_insert("value", frame=frame)
        obj.location.x = frame / 20
        obj.keyframe_insert("location", frame=frame)
    playback._on_load()
    from_start(scene, 20)
    settle()
    replays = 0
    for frame in range(21, 41):
        scene.frame_set(frame)
        state.dirty = True
        replays += settle()
    check("resimulate: animation does not trigger it", replays == 0, f"{replays} replays")
    emitter.fcurves(obj.animation_data)[0].keyframe_points[1].co.y += 50
    state.dirty = True
    check("resimulate: an edited keyframe does", settle() == 1)

    # Liquids: only the last frame is wrapped, with the same result.
    scene, obj = fresh(**{"Render As": 2, "Voxel Size": 0.04})
    start = time.perf_counter()
    from_start(scene, 40)
    emitter.set_inputs(obj, Seed=5)
    settle()
    vertices = evaluated_points(obj)
    numbers = look(obj)
    start = time.perf_counter()
    emitter.set_inputs(obj, Seed=6)
    settle()
    fast = time.perf_counter() - start
    emitter.set_inputs(obj, Seed=5)
    settle()
    scene.vfx_particles.resimulate = False
    scene.frame_set(1)
    emitter.set_inputs(obj, Seed=6)
    start = time.perf_counter()
    from_start(scene, 40)
    slow = time.perf_counter() - start
    emitter.set_inputs(obj, Seed=5)
    from_start(scene, 40)
    check("liquid: same surface as playing", len(vertices) > 1000 and vertices.shape == evaluated_points(obj).shape
          and np.allclose(vertices, evaluated_points(obj)), f"{len(vertices)} vertices, replay {fast:.2f} s, playing {slow:.2f} s")
    obj.vfxp_render = 'POINTS'
    bpy.context.view_layer.update()
    dots = look(obj)
    check("stats: liquid and points agree", numbers.count == dots.count > 100 and abs(numbers.fastest - dots.fastest) < 1e-3, str(dots[:3]))
    obj.vfxp_render = 'MESH'
    emitter.set_inputs(obj, **{"Mesh Object": bpy.data.objects.new("Bit", bpy.data.meshes.new_from_object(cube_object()))})
    bpy.context.view_layer.update()
    check("stats: mesh copies are counted", look(obj).count == dots.count, str(look(obj)[:3]))
    scene.vfx_particles.show_bounds = True
    spans = []
    for kind in ('POINTS', 'SURFACE', 'MESH'):
        obj.vfxp_render = kind
        bpy.context.view_layer.update()
        spans.append(np.ptp(look(obj).bounds, axis=0))
    check("bounds: all three kinds agree", np.ptp(spans, axis=0).max() < 0.35, str(np.round(spans, 2).tolist()))

    # Transport.
    scene, obj = fresh()
    settings = scene.vfx_particles
    settings.playback_time = 20 / 24
    there = cloud(obj)
    from_start(scene, 21)
    check("seek back", scene.frame_current == 21 and np.array_equal(there, cloud(obj)))
    playback.stop(scene)
    settings.playback_time = 50 / 24
    while playback.is_replaying():  # in slices, when the computer is busy
        playback.tick()
    there = cloud(obj)
    from_start(scene, 51)
    check("seek ahead", scene.frame_current == 51 and np.array_equal(there, cloud(obj)) and abs(settings.playback_time - 50 / 24) < 1e-4)
    # Dragging the time shows stored frames, and never outdated ones.
    def truth(frames):
        """The particles on these frames when everything is computed again from the start."""
        emitter.modifier(obj).node_group.update_tag()
        emitter.set_inputs(obj, Seed=emitter.value(obj, "Seed"))
        bpy.context.view_layer.update()
        scene.frame_set(1)
        out = {}
        for f in range(1, max(frames) + 1):
            scene.frame_set(f)
            if f in frames:
                out[f] = cloud(obj)
        return out

    def matches(label, prepare, visits=(48, 30, 12, 40, 5, 55), quick=False):
        prepare()
        got, stepped = {}, []
        count = lambda s, d=None: stepped.append(s.frame_current)
        bpy.app.handlers.frame_change_post.append(count)
        for f in visits:
            settings.playback_time = (f - 1) / 24
            while playback.is_replaying():
                playback.tick()
            got[f] = cloud(obj)
        bpy.app.handlers.frame_change_post.remove(count)
        good = truth(visits)
        ok = all(np.array_equal(got[f], good[f]) for f in visits)
        check(f"drag time, {label}", ok and (not quick or len(stepped) == len(visits)),
              f"{len(stepped)} frames set for {len(visits)} visits")
        playback._on_load()
        playback.stop(scene)

    def play_to(frame):
        playback.stop(scene)
        settings.playback_time = (frame - 1) / 24
        while playback.is_replaying():  # in slices, when the computer is busy
            playback.tick()

    collider = cube_object()
    collider.scale, collider.location = (4, 4, 0.2), (0, 0, -0.5)
    walls = bpy.data.collections.new("Walls")
    walls.objects.link(collider)
    emitter.set_inputs(obj, **{"Use Collision": True, "Colliders": walls})
    settle()

    def deform():
        for v in collider.data.vertices:
            v.co.z += 2.0
        collider.data.update()
        bpy.context.view_layer.update()

    def parent():
        obj.parent = holder = bpy.data.objects.new("Holder", None)
        scene.collection.objects.link(holder)
        play_to(58)
        settle()
        holder.location.x = 2
        bpy.context.view_layer.update()

    def off(then):
        settings.resimulate = False
        play_to(58)
        settle()
        then()

    def preview():
        scene.use_preview_range, scene.frame_preview_start, scene.frame_preview_end = True, 5, 58
        play_to(58)

    matches("played before", lambda: play_to(58), quick=True)
    matches("nothing played", lambda: None)
    matches("timeline jumped ahead", lambda: (play_to(20), scene.frame_set(45)))
    matches("jumped, then played on", lambda: (play_to(20), scene.frame_set(45), scene.frame_set(46), scene.frame_set(47)))
    matches("jumped, then looped", lambda: (play_to(20), scene.frame_set(45), from_start(scene, 50)))
    matches("back to the first frame", lambda: (play_to(58), emitter.set_inputs(obj, **{"Voxel Size": 0.3}), scene.frame_set(1)))
    matches("setting changed just now", lambda: (play_to(58), emitter.set_inputs(obj, **{"Speed Max": 8.0})))
    matches("resimulate off", lambda: off(lambda: emitter.set_inputs(obj, **{"Speed Max": 6.0})))
    matches("collider mesh edited", lambda: off(deform))
    matches("collider moved", lambda: off(lambda: setattr(collider, "location", (0, 0, -1.5))))
    matches("parent moved", lambda: parent())
    settings.resimulate = True
    matches("render in between", lambda: (play_to(30), rendered_frame(scene, 40)))
    matches("preview range", preview)
    scene.use_preview_range = False
    play_to(30)
    settle()
    deform()
    check("resimulate: edited collider", settle() == 1)
    play_to(50)
    obj.vfxp_render = 'SURFACE'
    settings.playback_time = 1.0
    seen = evaluated_points(obj)
    truth([25])
    check("drag time, liquid", len(seen) > 100 and np.array_equal(seen, evaluated_points(obj)))
    obj.vfxp_render = 'POINTS'

    for speed in (0.5, 2.0):
        settings.playback_speed = speed
        playback.restart(scene)
        begin, frames = time.perf_counter(), 0
        last = scene.frame_current
        while time.perf_counter() - begin < 1.0:
            time.sleep(min(playback.tick(), 0.05))
            frames += (scene.frame_current - last) % 60
            last = scene.frame_current
        check(f"speed {speed}: frames per second", abs(frames - 24 * speed) < 3 + speed, str(frames))
    playback.stop(scene)
    check("stop: first frame", scene.frame_current == 1 and not playback.is_playing())

    # Show Only Selected gives back what it hid, and leaves alone what the user hid.
    scene, first = fresh()
    others = [emitter.create(bpy.context) for _ in range(2)]
    others[1].hide_set(True)
    select(first)
    scene.vfx_particles.only_selected = True
    settle()
    hidden = [o.hide_get() for o in (first, *others)]
    first.select_set(False)
    bpy.context.view_layer.objects.active = others[0]
    settle()
    swapped = [o.hide_get() for o in (first, *others)]
    scene.vfx_particles.only_selected = False
    settle()
    check("only selected", hidden == [False, True, True] and swapped == [True, False, True]
          and [o.hide_get() for o in (first, *others)] == [False, False, True], f"{hidden} {swapped}")
    check("shown again: simulated", len(cloud(first)) == len(cloud(others[0])) > 100)

    # The clock keeps out of a bake.
    scene.frame_set(30)
    bpy.context.window_manager.advanced_vat_progress = 0.5
    emitter.set_inputs(first, Seed=9)
    playback.play()
    settled = settle(5)
    check("idle while baking", settled == 0 and scene.frame_current == 30)
    bpy.context.window_manager.advanced_vat_progress = -1.0


def rendered_frame(scene, frame):
    camera = bpy.data.objects.new("Camera", bpy.data.cameras.new("Camera"))
    scene.collection.objects.link(camera)
    scene.camera, scene.render.engine, scene.cycles.samples = camera, 'CYCLES', 1
    scene.render.resolution_x = scene.render.resolution_y = 16
    scene.render.filepath, scene.frame_end = os.path.join(OUT, "between_"), frame
    begin, scene.frame_start = scene.frame_start, frame - 1
    bpy.ops.render.render(animation=True)
    scene.frame_start, scene.frame_end = begin, 60


def cube_object():
    bpy.ops.mesh.primitive_cube_add(size=1)
    return bpy.context.object


def evaluated_points(obj):
    mesh = obj.evaluated_get(bpy.context.evaluated_depsgraph_get()).data
    out = np.empty(len(mesh.vertices) * 3, np.float32)
    mesh.vertices.foreach_get("co", out)
    return out.reshape(-1, 3)


def test_smooth():
    """The curvature step takes away thin tips and leaves the rest of the liquid alone."""
    from mathutils.bvhtree import BVHTree

    def shape(**values):
        emitter.set_inputs(obj, **values)
        bpy.context.view_layer.update()
        geo = sampler.sample_geometry(bpy.context, [obj], True)
        points, tris = geo["points"], geo["tris"]
        corners = points[tris]
        cross = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
        area = np.linalg.norm(cross, axis=1) / 2
        volume = np.einsum("ij,ij->", corners[:, 0], np.cross(corners[:, 1], corners[:, 2])) / 6
        tree = BVHTree.FromPolygons(points.tolist(), tris.tolist())
        needles = 0.0  # area of the surface where the liquid is thinner than a third of a voxel
        for middle, inward, a in zip(corners.mean(1), -sampler.normalize(cross), area):
            if a > 1e-9 and tree.ray_cast(middle + inward * 1e-4, inward, voxel / 3)[0] is not None:
                needles += a
        mesh = obj.evaluated_get(bpy.context.evaluated_depsgraph_get()).data
        return volume, needles / area.sum(), points, [tuple(p.vertices) for p in mesh.polygons]

    voxel = 0.05
    for preset, radius, adaptivity in (('FOUNTAIN', 1.0, 0.0), ('FOUNTAIN', 3.0, 0.95), ('DRIFT', 1.0, 0.5), ('DRIFT', 1.25, 0.95), ('DRIFT', 1.5, 0.95)):
        label, before, after, kept, kept_usual = f"curvature {preset} radius {radius}, adaptivity {adaptivity}", [], [], [], []
        whole = finite = True
        # One thin web more or less decides about a single DRIFT, so what counts is the middle one of several.
        for seed in range(8 if preset == 'DRIFT' else 1):
            scene, obj = new_emitter(24, preset, **{"Render As": 2, "Voxel Size": voxel, "Threshold": 0.26, "Surface Radius": radius,
                                                    "Adaptivity": adaptivity, "Smooth Iterations": 12, "Seed": seed, "Volume Smooth": 0})
            for frame in range(1, 21):
                scene.frame_set(frame)
            plain = shape(**{"Curvature Smooth": 0.0})
            usual = shape(**{"Curvature Smooth": 1.0})
            full = shape(**{"Curvature Size": 1.0})
            before.append(plain[1])
            after.append(full[1] / max(plain[1], 0.01))
            kept.append(full[0] / plain[0])
            kept_usual.append(usual[0] / plain[0])
            whole &= plain[3] == full[3]
            finite &= bool(np.isfinite(full[2]).all())
        if (preset, radius) != ('FOUNTAIN', 1.0):  # droplets smaller than a voxel are thin, but round
            # Webs that are thin all over are left alone on purpose. Radius 1 has loose tips and shards.
            most = 0.75 if (preset, radius) == ('DRIFT', 1.0) else 1.0
            check(f"{label}: fewer needles", np.median(after) <= most, f"{np.median(before):.1%} of the surface before, {np.median(after):.0%} of that after")
        check(f"{label}: nothing comes apart", whole)
        check(f"{label}: volume", np.median(kept) > 0.7 and np.median(kept_usual) > 0.75, f"{np.median(kept_usual):.0%}, size 1: {np.median(kept):.0%}")
        check(f"{label}: finite", finite)


def test_flow():
    """Smoothing the volume and stretching fast drops."""
    def liquid(**values):
        """Vertices, number of separate pieces, faces."""
        emitter.set_inputs(obj, **values)
        bpy.context.view_layer.update()
        mesh = obj.evaluated_get(bpy.context.evaluated_depsgraph_get()).data
        points = np.empty(len(mesh.vertices) * 3, np.float32)
        mesh.vertices.foreach_get("co", points)
        edges = np.empty(len(mesh.edges) * 2, np.int32)
        mesh.edges.foreach_get("vertices", edges)
        first, a, b = np.arange(len(mesh.vertices)), edges[::2], edges[1::2]
        while True:
            before, low = first.copy(), np.minimum(first[a], first[b])
            np.minimum.at(first, a, low)
            np.minimum.at(first, b, low)
            first = first[first]
            if (first == before).all():
                return points.reshape(-1, 3), len(np.unique(first)), len(mesh.polygons)

    scene, obj = new_emitter(40, **{"Render As": 2, "Rate": 600.0, "Voxel Size": 0.04})
    check("flow: on for new particles", emitter.value(obj, "Volume Smooth") == 4 and emitter.value(obj, "Speed Stretch") == 0)
    for frame in range(1, 31):
        scene.frame_set(frame)
    rough, soft, softer = (liquid(**{"Volume Smooth": n})[1] for n in (0, 4, 16))
    check("flow: drops join", soft < 0.8 * rough, f"{rough} pieces, {soft} with 4, {softer} with 16")
    check("flow: nothing breaks without smoothing the mesh", all(np.isfinite(liquid(**{"Volume Smooth": n, "Smooth Iterations": 0})[0]).all() for n in (1, 16)))

    # Far apart, so that every drop is a piece of its own. From one voxel on none may get lost.
    scene, obj = new_emitter(5, 'BURST', **{"Render As": 2, "Burst Count": 60, "Speed Min": 80.0, "Speed Max": 80.0, "Drag": 0.0, "Use Size Curve": False, "Voxel Size": 0.05})
    scene.frame_set(1)
    scene.frame_set(4)
    for radius in (0.6, 1.0, 1.5, 3.0):
        size = {"Size Min": radius * 0.05, "Size Max": radius * 0.05}
        for frame in (1, 2, 3, 4):
            emitter.set_inputs(obj, **size)
            scene.frame_set(frame)
        # Two may touch. Below a voxel some fall between the points of the grid, but not more than without smoothing.
        enough = 58 if radius >= 1 else liquid(**{"Volume Smooth": 0, "Smooth Iterations": 0})[1]
        lost = [n for n in (1, 4, 16) if liquid(**{"Volume Smooth": n, "Smooth Iterations": 0})[1] < enough]
        check(f"flow: drops of {radius} voxels survive", not lost, str(lost))

    # Small ones are left out, whole pieces at a time. The volume of the mesh is a little below that of the ball.
    for size, smooth in ((0.1, 0), (0.1, 4), (0.2, 4)):
        for frame in (1, 2, 3, 4):
            emitter.set_inputs(obj, **{"Size Min": size, "Size Max": size, "Volume Smooth": smooth, "Smooth Iterations": 0, "Min Thickness": 0.0})
            scene.frame_set(frame)
        every = liquid()
        counts = [liquid(**{"Min Thickness": 2 * size * f})[1] for f in (0.01, 0.6, 1.4)]
        check(f"min thickness: balls of {2 * size} m, smooth {smooth}", counts == [every[1], every[1], 0], f"{every[1]} pieces, then {counts}")
    for frame in (1, 2, 3, 4):
        emitter.set_inputs(obj, **{"Size Min": 0.05, "Size Max": 0.3})
        scene.frame_set(frame)
    counts = [liquid(**{"Min Thickness": t})[1] for t in (0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.7)]
    check("min thickness: the small ones go first", counts == sorted(counts, reverse=True) and counts[0] > counts[3] > 0 == counts[-1], str(counts))

    # One drop falling fast: the tail points up, is as long as asked for and stays below the estimate.
    scene, obj = new_emitter(20, **{"Render As": 2, "Rate": 0.0, "Burst Count": 1, "Size Min": 0.2, "Size Max": 0.2, "Speed Min": -10.0, "Speed Max": -10.0, "Angle": 0.0,
                                    "Radius": 0.0, "Gravity": 0.0, "Use Size Curve": False, "Voxel Size": 0.03, "Smooth Iterations": 0})
    for frame in range(1, 6):
        scene.frame_set(frame)
    for smooth in (0, 4):
        plain, _, faces = liquid(**{"Volume Smooth": smooth, "Speed Stretch": 0.0})
        longer, pieces, _ = liquid(**{"Speed Stretch": 0.03})
        above, below = longer[:, 2].max() - plain[:, 2].max(), abs(longer[:, 2].min() - plain[:, 2].min())
        check(f"stretch: a tail behind the drop, smooth {smooth}", 0.12 < above < 0.3 and below < 0.02 and pieces == 1, f"{above:.3f} m behind, {below:.3f} ahead, {pieces} pieces")
        far, pieces, _ = liquid(**{"Speed Stretch": 5.0})
        check(f"stretch: has an end, smooth {smooth}", np.ptp(far[:, 2]) < 2 and pieces == 1, f"{np.ptp(far[:, 2]):.2f} m in {pieces} pieces")
    scene, obj = new_emitter(30, 'BURST', **{"Render As": 2, "Voxel Size": 0.05, "Burst Count": 3000})
    for frame in range(1, 21):
        scene.frame_set(frame)
    for stretch in (0.0, 0.05, 0.2):
        faces = liquid(**{"Speed Stretch": stretch})[2]
        check(f"stretch {stretch}: estimate is not exceeded", faces <= emitter.liquid_cost(obj) * 1.05, f"{faces / 1e6:.2f} of {emitter.liquid_cost(obj) / 1e6:.2f} M")
    emitter.set_inputs(obj, **{"Burst Count": 0})
    for frame in (1, 2, 3):
        scene.frame_set(frame)
    check("flow: nothing without particles", liquid()[2] == 0)


def test_dissolve():
    """The pattern takes particles away before they are wrapped."""
    from vfx_particles import playback

    def left(**values):
        emitter.set_inputs(obj, **values)
        bpy.context.view_layer.update()
        c = cloud(obj)
        return dict(zip(c["id"].tolist(), c["size"].tolist())) if len(c["id"]) else {}

    def liquid():
        bpy.context.view_layer.update()
        geo = sampler.sample_geometry(bpy.context, [obj], True)
        if geo is None or not len(geo["tris"]):
            return 0.0
        a, b, c = geo["points"][geo["tris"]].transpose(1, 0, 2)
        return float(np.einsum("ij,ij->", a, np.cross(b, c)) / 6)

    scene, obj = new_emitter(60, **{"Rate": 1000.0, "Speed Min": 3.0})
    for frame in range(1, 41):
        scene.frame_set(frame)
    whole = left()
    for pattern in (0, 1):
        for follow in (0, 1):
            label = f"dissolve {emitter.PATTERNS[pattern][1]}, {emitter.FOLLOWS[follow][1]}"
            values = {"Use Dissolve": True, "Dissolve Pattern": pattern, "Dissolve Follow": follow, "Dissolve by Age": 0.0}
            ends = True
            for edge, soft in ((0.5, 0.2), (0.0, 0.0), (1.0, 0.0), (0.0, 0.5), (1.0, 0.5), (0.3, 0.0)):
                values.update({"Dissolve Edge": edge, "Dissolve Softness": soft})
                ends &= left(**values, **{"Dissolve Strength": 1.0}) == whole and not left(**{"Dissolve Strength": -1.0})
            check(f"{label}: 1 keeps all, -1 nothing", ends)
            values.update({"Dissolve Edge": 0.5, "Dissolve Softness": 0.2})
            steps = [left(**values, **{"Dissolve Strength": float(s)}) for s in np.linspace(-1, 1, 21)]
            check(f"{label}: only grows with strength", all(k in b and b[k] >= v - 1e-6 for a, b in zip(steps, steps[1:]) for k, v in a.items()))
            total = np.array([sum(s.values()) for s in steps]) / sum(whole.values())
            check(f"{label}: gradual", np.diff(total).max() < 0.25 and 0.25 < total[10] < 0.75, f"half way {total[10]:.0%} left")
    hard = left(**{"Dissolve Follow": 0, "Dissolve Pattern": 0, "Dissolve Strength": 0.0, "Dissolve Softness": 0.0})
    partly = sum(abs(v - whole[k]) > 1e-6 for k, v in hard.items())
    check("dissolve: hard edge", partly <= len(hard) * 0.005 and 0 < len(hard) < len(whole), f"{partly} of {len(hard)} in between")
    old = left(**{"Dissolve by Age": 1.0, "Dissolve Strength": 1.0})
    emitter.set_inputs(obj, **{"Use Dissolve": False})
    bpy.context.view_layer.update()
    c = cloud(obj)
    part = dict(zip(c["id"].tolist(), (c["age"] / c["lifetime"]).tolist()))
    check("dissolve by age: young stay, old go", all(k in old for k, v in part.items() if v < 0.2) and not any(part[k] > 0.8 for k in old))

    # On the water the pattern has to stick: whoever is left stays until its life ends, and nobody comes back.
    emitter.set_inputs(obj, **{"Use Dissolve": True, "Dissolve by Age": 0.0, "Dissolve Strength": 0.0, "Dissolve Softness": 0.0})
    frames = []
    for frame in range(1, 41):
        scene.frame_set(frame)
        frames.append(set(cloud(obj)["id"].tolist()))
    seen, back, newest = set(), 0, -1
    for a, b in zip(frames, frames[1:]):
        seen, newest = seen | a, max(a | {newest})
        back += len({i for i in b - a if i <= newest})
    check("dissolve: the pattern sticks to the water", back == 0 and len(seen) > 100, f"{back} of {len(seen)} came back")

    # The liquid itself fades without jumps, however small the particles get.
    emitter.set_inputs(obj, **{"Render As": 2, "Dissolve Softness": 0.2})
    amounts = []
    for s in np.linspace(1, -1, 41):
        emitter.set_inputs(obj, **{"Dissolve Strength": float(s)})
        amounts.append(liquid())
    amounts = np.array(amounts) / amounts[0]
    check("dissolve: the liquid fades", amounts[-1] == 0 and np.diff(amounts).max() < 0.02 and -np.diff(amounts).min() < 0.15,
          " ".join(f"{v:.2f}" for v in amounts[::4]))
    # Strength in the other modes, chosen like in the panel.
    emitter.set_inputs(obj, **{"Render As": 0, "Dissolve Softness": 0.0, "Dissolve Strength": 0.0})
    before = left()
    obj.vfxp_mode_dissolve_strength = 'CURVE'
    check("dissolve curve: works at once", emitter.value(obj, "Dissolve Strength") == 1)

    # Over the timeline: the same as the constant that the curve has at this moment. The end is moved, not the particles.
    set_curve(obj, "Dissolve Strength", (1.0, -1.0))
    now, equal, counts = scene.frame_current, True, []
    for start, end in ((1, 2 * now - 1), (1, 3 * now - 2), (1, now), (1, now - 5), (now - 10, now + 30)):
        scene.frame_start, scene.frame_end = start, end
        part_of = min(max((now - start) / (end - start), 0.0), 1.0)
        curve = left(**{"Dissolve Strength Mode": 1, "Dissolve Strength": 1.0})
        constant = left(**{"Dissolve Strength Mode": 0, "Dissolve Strength": 1.0 - 2.0 * part_of})
        same = len(set(curve) ^ set(constant)) <= len(whole) * 0.005
        equal &= same
        counts.append(len(curve))
        if not same:
            print("  timeline", start, end, len(curve), len(constant))
    check("dissolve curve: runs over the timeline", equal and counts[2] == 0 and len(whole) > counts[1] > counts[0] > 0, str(counts))
    emitter.set_inputs(obj, **{"Dissolve Strength Mode": 1, "Dissolve Strength": 1.0})
    scene.frame_start, scene.frame_end = 1, 2 * now - 1
    half = left()
    scene.use_preview_range, scene.frame_preview_start, scene.frame_preview_end = True, 1, now
    check("dissolve curve: a preview range changes nothing", left() == half and 0 < len(half) < len(whole))
    scene.use_preview_range = False
    kept_tree = emitter.modifier(obj).node_group
    emitter.modifier(obj).node_group = kept_tree.copy()
    scene.frame_end = now
    check("dissolve curve: a copied tree follows too", not left())
    copied, emitter.modifier(obj).node_group = emitter.modifier(obj).node_group, kept_tree
    bpy.data.node_groups.remove(copied)
    scene.frame_end = 2 * now - 1
    from vfx_particles import worker
    worker.pin_timeline(scene)
    scene.frame_end = 4 * now
    check("dissolve curve: stays when pinned for a simulation", left() == half)
    set_curve(obj, "Dissolve Strength", (0.0, 0.0))
    check("dissolve curve: flat equals the constant", left() == before)
    set_curve(obj, "Dissolve Strength", (1.0, 1.0))
    set_curve(obj, "Dissolve Strength", (-1.0, -1.0), second=True)
    spread = left(**{"Dissolve Strength Mode": 3})
    check("dissolve: random between two curves", 0.3 < len(spread) / len(whole) < 0.7, f"{len(spread)} of {len(whole)}")
    spread = left(**{"Dissolve Strength Mode": 2, "Dissolve Strength": -1.0, "Dissolve Strength Max": 1.0})
    check("dissolve: random between two constants", 0.3 < len(spread) / len(whole) < 0.7, f"{len(spread)} of {len(whole)}")
    check("dissolve: the ends of random", left(**{"Dissolve Strength": 1.0}) == whole and not left(**{"Dissolve Strength": -1.0, "Dissolve Strength Max": -1.0}))
    emitter.set_inputs(obj, **{"Dissolve Strength Mode": 0})
    check("dissolve: changes need no replay", {"Use Dissolve", "Dissolve Strength", "Pattern Size"} <= playback.LOOK)

    # Baked with a keyframed strength, down to empty frames at the end.
    scene, obj = new_emitter(24, **{"Render As": 2, "Use Dissolve": True})
    mod = emitter.modifier(obj)
    animated = emitter.slot(mod, emitter.identifiers(mod)["Dissolve Strength"])
    for frame, strength in ((12, 1.0), (22, -1.0)):
        emitter.set_inputs(obj, **{"Dissolve Strength": strength})
        animated.keyframe_insert("value", frame=frame)
    select(obj)
    outcome = run("FluidDissolve", mode='FLUID', engine='UNITY', precision='PNG16')
    check_fluid("FluidDissolve", obj, outcome, 1 / 60000, preview_tolerance=5e-4)


def test_names():
    """A bake called like the particles must not be taken for a particle system."""
    from vfx_particles import playback
    scene, obj = new_emitter(12, **{"Render As": 2})
    select(obj)
    preview = run("Particles_Drift", mode='FLUID', engine='UNITY', precision='PNG16')["object"]
    tree = next(m.node_group for m in preview.modifiers if m.type == 'NODES')
    check("names: new previews have a name of their own", not tree.name.startswith(emitter.GROUP), tree.name)
    tree.name = "AVAT Particles_Drift"  # what 0.6.2 and earlier made
    path = os.path.join(OUT, "names.blend")
    bpy.ops.wm.save_as_mainfile(filepath=path)
    bpy.ops.wm.open_mainfile(filepath=path)
    scene, layer = bpy.context.scene, bpy.context.view_layer
    preview = next(o for o in bpy.data.objects if o.get("advanced_vat_preview"))
    check("names: only the emitter counts", emitter.modifier(preview) is None and len(playback.systems(scene)) == 1)
    emitter.upgrade_trees()
    for active in (preview, playback.systems(scene)[0]):
        layer.objects.active = active
        active.update_tag()
        layer.update()
        playback._turn()
    playback.restart(scene)
    end = time.time() + 5
    while scene.frame_current < 5 and time.time() < end:
        playback.tick()
        time.sleep(0.01)
    check("names: restart plays", scene.frame_current >= 5, f"frame {scene.frame_current}")
    playback.pause()

    original, playback._turn = playback._turn, lambda: 1 / 0
    try:
        wait = playback.tick()
    finally:
        playback._turn = original
    check("names: an error does not stop the clock", wait is not None and playback.tick() is not None)


def old_file(name):
    """Saved by an early Advanced VAT, holding a liquid particle object with a keyframe and curves of its own."""
    path = os.path.join(ROOT, "tests", "old_files", name + ".blend")
    bpy.ops.wm.open_mainfile(filepath=path)
    obj = next(o for o in bpy.data.objects if emitter.modifier(o))
    check("old file: values and keyframes survive", abs(emitter.value(obj, "Rate") - 300) < 1e-3 and obj.animation_data is not None
          and any(emitter.identifiers(emitter.modifier(obj))["Gravity"] in c.data_path for c in emitter.fcurves(obj.animation_data)))
    ramp = [(round(e.position, 2), tuple(np.round(e.color, 2))) for e in emitter.modifier(obj).node_group.nodes["Color Ramp"].color_ramp.elements]
    curve = [tuple(np.round(p.location, 2)) for p in emitter.modifier(obj).node_group.nodes["Size Curve"].mapping.curves[0].points]
    check("old file: curves survive", ramp == [(0.0, (0.6, 0.9, 1.0, 1.0)), (0.3, (0.0, 0.0, 1.0, 0.0)), (0.7, (1.0, 0.0, 0.0, 0.5))]
          and curve == [(0.0, 1.0), (0.3, 0.25), (0.6, 0.9), (1.0, 0.0)], str(curve))
    check("old file: billboards are gone", emitter.value(obj, "Render As") <= 2 and "Random Roll" not in emitter.identifiers(emitter.modifier(obj))
          and "AVAT View" not in bpy.data.objects and (emitter.value(obj, "Material") is None
          or emitter.value(obj, "Material").get("avat_particles", 'SURFACE') == 'SURFACE'))
    check("old file: gets the guard", emitter.APPROVED in emitter.identifiers(emitter.modifier(obj)))
    check("old file: gets the curvature step, turned off", emitter.value(obj, "Curvature Smooth") == 0.0 and abs(emitter.value(obj, "Curvature Size") - 0.4) < 1e-6)
    check("old file: dissolve is off, with useful settings", not emitter.value(obj, "Use Dissolve") and all(
        abs(emitter.value(obj, n) - d) < 1e-6 for n, _, d, *_ in emitter.MODULES["Dissolve"][1]))
    nodes = len(emitter.modifier(obj).node_group.nodes)
    emitter.upgrade_trees()
    check("old file: upgraded once", nodes == len(emitter.modifier(obj).node_group.nodes))
    emitter.set_inputs(obj, **{"Render As": 2})
    for frame in range(1, 8):
        bpy.context.scene.frame_set(frame)
    depsgraph = bpy.context.evaluated_depsgraph_get()
    check("old file: liquid still works", len(obj.evaluated_get(depsgraph).data.polygons) > 100)
    emitter.set_inputs(obj, **{"Voxel Size": 0.001})
    bpy.context.view_layer.update()
    check("old file: danger is blocked", emitter.shows_points(obj, bpy.context.evaluated_depsgraph_get()))


def test_old_020(): old_file("old020")
def test_old_030(): old_file("old030")
def test_old_040(): old_file("old040")


def test_old_results():
    """Files saved by Advanced VAT 0.10.1 and by 1.0.1 of this add-on in Blender 4.3, with the numbers beside them. Every particle has to be
    where it was. Liquids may differ by less than a voxel, as this Blender places the vertices a little differently."""
    for name in ("v0101", "v101"):
        path = os.path.join(ROOT, "tests", "old_files", name + ".blend")
        bpy.ops.wm.open_mainfile(filepath=path)
        scene, found = bpy.context.scene, {}
        objects = [o for o in bpy.data.objects if emitter.modifier(o)]
        check(f"{name}: taken over", len(objects) >= 3 and all(emitter.VERSION_KEY in emitter.modifier(o).node_group for o in objects))
        for frame in range(1, 31):
            scene.frame_set(frame)
        for i in bpy.context.evaluated_depsgraph_get().object_instances:
            data = i.object.data
            if i.object.type == 'POINTCLOUD':
                for part in ("position", "velocity", "age", "size", "id"):
                    a = data.attributes[part]
                    wide = a.data_type == 'FLOAT_VECTOR'
                    found[i.parent.name + part] = out = np.empty(len(data.points) * (3 if wide else 1), np.int32 if part == "id" else np.float32)
                    a.data.foreach_get("vector" if wide else "value", out)
            elif i.object.type == 'MESH' and len(data.vertices):
                found[i.object.name + "mesh"] = out = np.empty(len(data.vertices) * 3, np.float32)
                data.vertices.foreach_get("co", out)
        wanted = np.load(path + ".npz")
        points = [k for k in wanted if not k.endswith("mesh")]
        off = {k: float(np.abs(wanted[k] - found[k]).max(initial=0)) if k in found and len(found[k]) == len(wanted[k]) else 9 for k in points}
        check(f"{name}: particles identical", points and max(off.values()) == 0, str(max(off.items(), key=lambda v: v[1])))
        for k in set(wanted) - set(points):
            a, b = wanted[k].reshape(-1, 3), found.get(k, np.zeros((1, 3))).reshape(-1, 3)
            corners = max(np.abs(a.min(0) - b.min(0)).max(), np.abs(a.max(0) - b.max(0)).max())
            check(f"{name}: {k}", abs(len(a) / len(b) - 1) < 0.05 and corners < 0.07, f"{len(a)} vertices, now {len(b)}, corners off by {corners:.3f}")
    s = scene.vfx_particles
    check("1.0.1: smoke settings", (s.columns, s.rows, s.first_frame, s.preview_resolution) == (3, 2, 4, 24) and None not in (s.domain, s.source, s.particles, s.camera),
          str((s.columns, s.rows, s.first_frame, s.preview_resolution)))
    curves = emitter.fcurves(bpy.data.objects["Curves"].animation_data)
    mod = emitter.modifier(bpy.data.objects["Curves"])
    check("1.0.1: keyframes", [c.data_path for c in curves] == [emitter.path(mod, emitter.identifiers(mod)["Rate"])])


def test_emitter_speed():
    import time
    for amount in (10000, 100000):
        scene, obj = new_emitter(20, 'DRIFT', **{"Rate": 0.0, "Burst Count": amount, "Max Particles": amount})
        scene.frame_set(1)
        scene.frame_set(2)
        t = time.perf_counter()
        for frame in range(3, 21):
            scene.frame_set(frame)
        ms = (time.perf_counter() - t) / 18 * 1000
        check(f"speed: {amount:,} particles with noise", ms < (100 if amount == 10000 else 500), f"{ms:.1f} ms per frame")


NAMES = args[1:] or [n[5:] for n in list(globals()) if n.startswith("test_")]
for test in NAMES:
    print("==", test, flush=True)
    try:
        globals()["test_" + test]()
    except Exception as ex:
        import traceback
        traceback.print_exc()
        failures.append(f"{test}: {ex}")
print("RESULT", "FAILED: " + ", ".join(failures) if failures else "ALL PASSED", OUT)
sys.stdout.flush()
os._exit(bool(failures))
