# SPDX-License-Identifier: GPL-3.0-or-later
"""The nodes that wrap points in a liquid-looking mesh.

Volume Smooth averages the distance to the surface before there is a mesh, so that drops flow together into sheets
and strands. That alone would swallow small drops, so slightly smaller balls are added to the result again. Blender has
nodes that smooth a distance grid properly as well, but they took 20 to 100 times as long.

Min Thickness leaves out whole pieces that are too small or too thin, once the mesh is smooth.
"""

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

    def choose(kind, condition, no, yes):
        n = node('GeometryNodeSwitch', input_type=kind)
        link(condition, n.inputs["Switch"])
        link(no, n.inputs["False"])
        link(yes, n.inputs["True"])
        return n.outputs[0]

    voxel = settings["Voxel Size"]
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

    normal = node('GeometryNodeInputNormal').outputs[0]

    def keep(geometry, **values):
        """Evaluate fields now. Returns the geometry that carries the results, and the results."""
        n = node('GeometryNodeCaptureAttribute', domain='POINT')
        link(geometry, n.inputs["Geometry"])
        for name, value in values.items():
            n.capture_items.new('VECTOR' if value.type == 'VECTOR' else 'INT' if value.type == 'INT' else 'FLOAT', name)
            link(value, n.inputs[name])
        return [n.outputs["Geometry"]] + [n.outputs[name] for name in values]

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

    place[:] = place[0], 0
    smooth = node('GeometryNodeSetShadeSmooth')
    link(surface, smooth.inputs["Geometry"])
    return smooth.outputs[0]
