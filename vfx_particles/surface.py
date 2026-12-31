# SPDX-License-Identifier: GPL-3.0-or-later
"""The nodes that wrap points in a liquid-looking mesh.

Volume Smooth averages the distance to the surface before there is a mesh, so that drops flow together into sheets
and strands. That alone would swallow small drops, so slightly smaller balls are added to the result again. Blender has
nodes that smooth a distance grid properly as well, but they took 20 to 100 times as long.

Smoothing pulls every vertex towards its neighbours. Where a strand of liquid tears, that leaves a needle which
hardly gets shorter, as its vertices crowd at the tip. The curvature step finds such places by how thin the
liquid is there, holds everything else still, and lets them sink back until they are level with their
surroundings. A strand that is attached at both ends has nowhere to go and stays, so nothing comes apart.
A piece that is thin all over would vanish that way. When small it becomes a round droplet of the same volume
instead, and when large, like a web of strands, it is left as it is.
"""

from math import pi

ITERATIONS = 250  # of each round of the curvature step at full strength
ROUNDS = 3  # finding the thin places again catches those that got thin in between
LOOSE = 0.3, 0.6  # average thinness from which a separate piece starts to count, and counts, as thin all over
LOST = 0.25, 0.45  # part of its volume a piece may lose before it starts to count, and counts, as thin all over
SMALL = 1.8, 1.3  # radius of the droplet, in voxels, from which it starts to form, and forms
SPREAD = 3  # iterations that blend it into the surroundings
KEEP = 0.8  # size of the balls that are added again after smoothing the volume
STREAK, STEP, TAIL = 8, 0.7, 0.5  # most balls behind a fast drop, their distance in radii, and the size of the last one


def wrap(tree, points, radius, settings, x=0):
    """Nodes that turn points into a liquid mesh. `settings` maps names to sockets; returns the mesh socket."""
    link = tree.links.new
    place = [x, 0]

    def node(kind, **props):
        n = tree.nodes.new(kind)
        n.location = place
        place[0] += 180
        for k, v in props.items():
            setattr(n, k, v)
        return n

    def feed(socket, value):
        if hasattr(value, "links"):
            link(value, socket)
        else:
            socket.default_value = value

    def used(sockets, kind):
        return next(s for s in sockets if s.enabled and s.type == kind)

    def math(operation, a, b):
        n = node('ShaderNodeMath', operation=operation)
        feed(n.inputs[0], a)
        feed(n.inputs[1], b)
        return n.outputs[0]

    def vector(operation, a, b):
        n = node('ShaderNodeVectorMath', operation=operation)
        link(a, n.inputs[0])
        feed(n.inputs["Scale"] if operation == 'SCALE' else n.inputs[1], b)
        return n.outputs[0]

    def average(value, iterations, kind='VECTOR', weight=1.0):
        n = node('GeometryNodeBlurAttribute', data_type='FLOAT_VECTOR' if kind == 'VECTOR' else 'FLOAT')
        link(value, used(n.inputs, kind))
        feed(n.inputs["Iterations"], iterations)
        feed(n.inputs["Weight"], weight)
        return used(n.outputs, kind)

    def move(geometry, position):
        n = node('GeometryNodeSetPosition')
        link(geometry, n.inputs["Geometry"])
        link(position, n.inputs["Position"])
        return n.outputs[0]

    def doubled(value):
        return math('MINIMUM', math('MULTIPLY', value, 2.0), 1.0)

    def choose(kind, condition, no, yes):
        n = node('GeometryNodeSwitch', input_type=kind)
        link(condition, n.inputs["Switch"])
        link(no, n.inputs["False"])
        link(yes, n.inputs["True"])
        return n.outputs[0]

    voxel, strength = settings["Voxel Size"], settings["Curvature Smooth"]
    position = node('GeometryNodeInputPosition').outputs[0]

    # Fast drops pull a tail of smaller balls behind them.
    velocity = node('GeometryNodeInputNamedAttribute', data_type='FLOAT_VECTOR')
    velocity.inputs["Name"].default_value = "velocity"
    tail = vector('SCALE', velocity.outputs["Attribute"], settings["Speed Stretch"])
    length = node('ShaderNodeVectorMath', operation='LENGTH')
    link(tail, length.inputs[0])
    wanted = math('DIVIDE', length.outputs["Value"], math('MULTIPLY', radius, STEP))
    balls = math('CEIL', math('MINIMUM', wanted, float(STREAK)), 0.0)
    copies = node('GeometryNodeDuplicateElements', domain='POINT')
    link(points, copies.inputs["Geometry"])
    link(math('ADD', balls, 1.0), copies.inputs["Amount"])
    along = math('DIVIDE', copies.outputs["Duplicate Index"], balls)
    reach = math('MULTIPLY', along, math('DIVIDE', math('MINIMUM', wanted, float(STREAK)), wanted))
    streaks = move(copies.outputs["Geometry"], vector('SUBTRACT', position, vector('SCALE', tail, reach)))
    points = choose('GEOMETRY', math('GREATER_THAN', settings["Speed Stretch"], 0.0), points, streaks)
    radius = math('MULTIPLY', radius, math('SUBTRACT', 1.0, math('MULTIPLY', along, 1.0 - TAIL)))

    volume = node('GeometryNodePointsToVolume')
    volume.inputs["Resolution Mode"].default_value = "Size"
    link(points, volume.inputs["Points"])
    link(voxel, volume.inputs["Voxel Size"])
    link(radius, volume.inputs["Radius"])
    mesh = node('GeometryNodeVolumeToMesh')
    link(volume.outputs[0], mesh.inputs["Volume"])
    link(settings["Threshold"], mesh.inputs["Threshold"])
    link(settings["Adaptivity"], mesh.inputs["Adaptivity"])

    def distance(radius):
        """Distance to the nearest ball, in voxels. Blender only knows it up to one voxel from the surface."""
        n = node('GeometryNodePointsToSDFGrid')
        link(points, n.inputs["Points"])
        link(voxel, n.inputs["Voxel Size"])
        link(radius, n.inputs["Radius"])
        return n.outputs[0]

    amount = settings["Volume Smooth"]
    spread = math('POWER', amount, 0.5)
    wider = node('GeometryNodeGridDilateAndErode', data_type='FLOAT')  # room for the surface to move
    link(distance(radius), wider.inputs["Grid"])
    link(math('CEIL', spread, 0.0), wider.inputs["Steps"])
    smooth = node('GeometryNodeGridMean', data_type='FLOAT')
    link(wider.outputs[0], smooth.inputs["Grid"])
    link(amount, smooth.inputs["Iterations"])
    level = math('MINIMUM', math('MULTIPLY', spread, 0.15), 0.4)  # makes up for what thin parts lose
    small = math('MAXIMUM', math('MULTIPLY', radius, KEEP), math('MINIMUM', radius, voxel))
    both = node('GeometryNodeSDFGridBoolean', operation='UNION')
    grids = next(s for s in both.inputs if s.enabled)
    link(smooth.outputs[0], grids)
    link(distance(math('SUBTRACT', small, math('MULTIPLY', level, voxel))), grids)
    flowing = node('GeometryNodeGridToMesh')
    link(both.outputs[0], flowing.inputs["Grid"])
    link(level, flowing.inputs["Threshold"])
    link(settings["Adaptivity"], flowing.inputs["Adaptivity"])
    surface = choose('GEOMETRY', math('GREATER_THAN', amount, 0.0), mesh.outputs[0], flowing.outputs[0])
    surface = move(surface, average(position, settings["Smooth Iterations"]))

    # Thickness: how far it is from a vertex straight through the liquid to the other side.
    limit = math('MULTIPLY', voxel, settings["Curvature Size"])
    iterations = math('MULTIPLY', math('MULTIPLY', strength, strength), float(ITERATIONS))
    normal = node('GeometryNodeInputNormal').outputs[0]

    def keep(geometry, **values):
        """Evaluate fields now. Returns the geometry that carries the results, and the results."""
        n = node('GeometryNodeCaptureAttribute', domain='POINT')
        link(geometry, n.inputs["Geometry"])
        for name, value in values.items():
            n.capture_items.new('VECTOR' if value.type == 'VECTOR' else 'INT' if value.type == 'INT' else 'FLOAT', name)
            link(value, n.inputs[name])
        return [n.outputs["Geometry"]] + [n.outputs[name] for name in values]

    def ramp(value, limits):
        n = node('ShaderNodeMapRange', interpolation_type='SMOOTHSTEP')
        link(value, n.inputs["Value"])
        n.inputs["From Min"].default_value, n.inputs["From Max"].default_value = limits
        return n.outputs["Result"]

    def blend(a, b, factor):
        n = node('ShaderNodeMix', data_type='VECTOR')
        link(factor, used(n.inputs, 'VALUE'))
        for socket, value in zip([s for s in n.inputs if s.enabled and s.type == 'VECTOR'], (a, b)):
            link(value, socket)
        return used(n.outputs, 'VECTOR')

    def thinness(surface):
        """The surface, and an attribute from 0 to 1 on it."""
        inward = vector('SCALE', normal, -1.0)
        ray = node('GeometryNodeRaycast')
        link(surface, ray.inputs["Target Geometry"])
        link(vector('ADD', position, vector('SCALE', inward, math('MULTIPLY', voxel, 0.01))), ray.inputs["Source Position"])
        link(inward, ray.inputs["Ray Direction"])
        link(limit, ray.inputs["Ray Length"])
        thin = math('SUBTRACT', 1.0, math('DIVIDE', ray.outputs["Hit Distance"], limit))
        thin = math('MULTIPLY', doubled(thin), ray.outputs["Is Hit"])
        return keep(surface, Thin=doubled(average(thin, SPREAD, 'VALUE')))

    def of_piece(value, kind='VALUE', domain='POINT'):
        """Sum over everything in the same piece."""
        n = node('GeometryNodeAccumulateField', data_type='FLOAT_VECTOR' if kind == 'VECTOR' else 'FLOAT', domain=domain)
        feed(used(n.inputs, kind), value)
        link(piece, n.inputs["Group ID"])
        return next(s for s in n.outputs if s.enabled and s.name == "Total")

    def volume_of_piece():
        """Three times the volume: the faces make cones with the origin."""
        height = node('ShaderNodeVectorMath', operation='DOT_PRODUCT')
        link(position, height.inputs[0])
        link(normal, height.inputs[1])
        return of_piece(math('MULTIPLY', height.outputs["Value"], node('GeometryNodeInputMeshFaceArea').outputs[0]), domain='FACE')

    # Leave out what is too small or too thin. A ball counts with its diameter, a long strand with 1.5 times that.
    place[:] = x, 400
    pieces, piece = keep(surface, Piece=node('GeometryNodeInputMeshIsland').outputs["Island Index"])
    skin = of_piece(node('GeometryNodeInputMeshFaceArea').outputs[0], domain='FACE')
    thickness = math('ABSOLUTE', math('DIVIDE', math('MULTIPLY', volume_of_piece(), 2.0), skin), 0.0)
    pieces, thickness = keep(pieces, Thickness=thickness)
    without = node('GeometryNodeDeleteGeometry', domain='POINT')
    link(pieces, without.inputs["Geometry"])
    link(math('LESS_THAN', thickness, settings["Min Thickness"]), without.inputs["Selection"])
    surface = choose('GEOMETRY', math('GREATER_THAN', settings["Min Thickness"], 0.0), surface, without.outputs[0])

    place[:] = x, -400
    rounded, piece = keep(surface, Piece=node('GeometryNodeInputMeshIsland').outputs["Island Index"])
    share = math('DIVIDE', 1.0, of_piece(1.0))
    center = vector('SCALE', of_piece(position, 'VECTOR'), share)

    volume = math('MAXIMUM', volume_of_piece(), 0.0)
    size = math('POWER', math('MULTIPLY', volume, 1 / (4 * pi)), 1 / 3)
    small = ramp(math('DIVIDE', size, voxel), SMALL)
    out = vector('NORMALIZE', vector('SUBTRACT', position, center), (0, 0, 0))
    rounded, start, share, center, out, small, volume = keep(
        rounded, Start=position, Share=share, Center=center, Out=out, Small=small, Volume=volume)
    loose = 0.0
    for i in range(ROUNDS):
        place[:] = x, -400 * (i + 2)
        rounded, thin = thinness(rounded)
        rounded, loose = keep(rounded, Loose=math('MAXIMUM', loose, ramp(math('MULTIPLY', of_piece(thin), share), LOOSE)))
        weight = math('MULTIPLY', thin, math('SUBTRACT', 1.0, loose))
        rounded = move(rounded, average(position, iterations, weight=weight))
    lost = math('SUBTRACT', 1.0, math('DIVIDE', volume_of_piece(), volume))
    rounded, loose = keep(rounded, Loose=math('MAXIMUM', loose, ramp(lost, LOST)))
    # Turn every piece into a ball of radius 1 to see how much that holds, which is less than a true sphere.
    ball, here = keep(rounded, Here=position)
    ball = move(ball, out)
    size = math('POWER', math('DIVIDE', volume, math('MAXIMUM', volume_of_piece(), 3.0)), 1 / 3)
    ball_here = vector('ADD', center, vector('SCALE', position, size))
    rounded = move(ball, blend(here, blend(start, ball_here, small), math('MULTIPLY', loose, doubled(strength))))

    place[:] = x + 1800, 0
    chosen = choose('GEOMETRY', math('GREATER_THAN', strength, 0.0), surface, rounded)
    smooth = node('GeometryNodeSetShadeSmooth')
    link(chosen, smooth.inputs["Geometry"])
    return smooth.outputs[0]
