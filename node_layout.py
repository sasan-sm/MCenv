# SPDX-License-Identifier: GPL-3.0-or-later
"""Editor-independent, deterministic layout for MCenv-owned shader graphs.

Frames are visual groups/comments, not opaque ShaderNodeGroups: every original
node and socket remains directly editable and saved drivers keep their paths.
Only topology changes trigger layout, so animation never resets manual edits.
"""

LAYOUT_VERSION = 1


def node_height(node):
    # RNA dimensions are zero until an editor draws a node. Use conservative
    # socket-based bounds instead (including expanded Principled panels).
    minimum = {
        "TEX_IMAGE": 420,
        "TEX_ENVIRONMENT": 380,
        "TEX_COORD": 360,
        "RGB": 390,
        "BSDF_PRINCIPLED": 1350,
        "VOLUME_PRINCIPLED": 1000,
        "NEW_GEOMETRY": 430,
        "VECTOR_ROTATE": 430,
        "MIX": 420,
        "MIX_RGB": 320,
        "GROUP": 300,
    }.get(node.type, 220)
    sockets = sum(not s.hide and getattr(s, "enabled", True) for s in node.inputs)
    return max(minimum, 150 + 36 * sockets, float(node.dimensions.y))


def arrange(nodes, links):
    """Layout a DAG subset; ignore cross-frame inputs, leave cycles finite."""
    nodes = list(nodes)
    incoming = {n: [] for n in nodes}
    for edge in links:
        if edge.from_node in incoming and edge.to_node in incoming:
            incoming[edge.to_node].append(edge.from_node)
    levels = {}

    def level(n, visiting):
        if n in levels:
            return levels[n]
        if n in visiting:
            return 0
        levels[n] = max((level(p, visiting | {n}) + 1 for p in incoming[n]), default=0)
        return levels[n]

    columns = {}
    for n in nodes:
        columns.setdefault(level(n, set()), []).append(n)
    width = height = 0
    for column, items in sorted(columns.items()):
        y = 0
        for n in sorted(items, key=lambda n: (n.type, n.name)):
            n.width = 260
            n.location = (column * 400, -y)
            y += node_height(n) + 110
        height = max(height, y)
        width = max(width, column * 400 + 260)
    return width, height


def signature(tree):
    return str(
        (
            LAYOUT_VERSION,
            sorted(
                (n.name, n.bl_idname, n.parent.name if n.parent else "")
                for n in tree.nodes
            ),
            sorted(
                (
                    e.from_node.name,
                    e.from_socket.identifier,
                    e.to_node.name,
                    e.to_socket.identifier,
                )
                for e in tree.links
            ),
        )
    )


def layout_material(mat):
    tree = mat.node_tree
    if not tree:
        return
    key = signature(tree)
    if tree.get("mcenv_layout_signature") == key:
        return
    # Keep user-created frames and their members intact on editable copies.
    roots = [n for n in tree.nodes if n.type != "FRAME" and n.parent is None]
    arrange(roots, tree.links)
    tree["mcenv_layout_signature"] = signature(tree)


WORLD_SECTIONS = (
    (
        "Coordinates",
        "01 Coordinates | shared direction / background rotation",
        (0.22, 0.32, 0.40),
    ),
    (
        "Background",
        "02 Background | biome sky, custom image and panorama",
        (0.25, 0.35, 0.46),
    ),
    ("End", "03 End | directional sky texture and dimension tint", (0.33, 0.24, 0.40)),
    (
        "Stars",
        "04 Stars | UV, mask, celestial occlusion and star color",
        (0.25, 0.28, 0.42),
    ),
    ("Sun", "05 Sun | projection, texture, visibility and blend", (0.43, 0.33, 0.15)),
    ("Moon", "06 Moon | projection, texture, visibility and blend", (0.29, 0.34, 0.43)),
    (
        "Lighting",
        "07 Lighting / Output | camera sky vs ambient + sky light",
        (0.25, 0.39, 0.29),
    ),
)


def world_section(n):
    name = n.name
    if name.startswith("Sun sprite "):
        return "Sun"
    if name.startswith("Moon sprite "):
        return "Moon"
    if name.startswith("Star "):
        return "Stars"
    if name.startswith("End "):
        return "End"
    if name in {"Coordinates", "Rotation"}:
        return "Coordinates"
    if name in {"Base sky", "Flat image", "Box image", "Panorama", "Image aspect"}:
        return "Background"
    return "Lighting"


def layout_world(tree):
    key = signature(tree)
    if tree.get("mcenv_layout_signature") == key:
        return
    frames = {}
    for section, comment, color in WORLD_SECTIONS:
        name = "MCenv Layout " + section
        frame = tree.nodes.get(name)
        if frame is None:
            frame = tree.nodes.new("NodeFrame")
            frame.name = name
            frame["mcenv_layout_frame"] = True
        frame.label = comment
        frame.use_custom_color = True
        frame.color = color
        frame.label_size = 28
        frame.shrink = True
        frames[section] = frame
    groups = {section: [] for section in frames}
    for n in tree.nodes:
        if n.type == "FRAME":
            continue
        # Do not reparent nodes inside user-authored frames.
        if n.parent and not n.parent.get("mcenv_layout_frame"):
            continue
        section = world_section(n)
        n.parent = frames[section]
        groups[section].append(n)
    x = 0
    for section, _, _ in WORLD_SECTIONS:
        frame = frames[section]
        frame.location = (x, 0)
        width, height = arrange(groups[section], tree.links)
        # Generous margins prevent auto-shrinking frames touching each other.
        x += max(1100, width) + 340
    tree["mcenv_layout_signature"] = signature(tree)
