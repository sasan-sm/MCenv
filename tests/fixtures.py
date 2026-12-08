# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic worlds/assets; no Minecraft assets are bundled with tests."""

from pathlib import Path
import gzip
import json
import math
import struct
import zlib
import zipfile


def text(value):
    raw = value.encode("utf-8")
    return struct.pack(">H", len(raw)) + raw


def payload(tag, value):
    if tag in (1, 2, 3, 4, 5, 6):
        return struct.pack(
            ">" + {1: "b", 2: "h", 3: "i", 4: "q", 5: "f", 6: "d"}[tag], value
        )
    if tag == 8:
        return text(value)
    if tag == 7:
        return struct.pack(">i", len(value)) + value
    if tag in (11, 12):
        return struct.pack(">i", len(value)) + b"".join(
            struct.pack(">i" if tag == 11 else ">q", n) for n in value
        )
    if tag == 9:
        subtype, items = value
        return struct.pack(">Bi", subtype, len(items)) + b"".join(
            payload(subtype, item) for item in items
        )
    if tag == 10:
        return (
            b"".join(
                bytes([kind]) + text(name) + payload(kind, item)
                for name, (kind, item) in value.items()
            )
            + b"\0"
        )
    raise ValueError(tag)


def nbt(root):
    return b"\x0a\x00\x00" + payload(10, root)


def pack_indices(indices, palette_size, padded):
    bits = max(4, (palette_size - 1).bit_length())
    per = 64 // bits
    count = (
        math.ceil(len(indices) / per) if padded else math.ceil(len(indices) * bits / 64)
    )
    words = [0] * count
    for i, value in enumerate(indices):
        word, shift = (i // per, (i % per) * bits) if padded else divmod(i * bits, 64)
        words[word] |= (value << shift) & ((1 << 64) - 1)
        if not padded and shift + bits > 64:
            words[word + 1] |= value >> (64 - shift)
    return [value if value < 1 << 63 else value - (1 << 64) for value in words]


def create_world(
    folder, blocks, version=3955, compression=2, external=False, palette_format="legacy"
):
    folder = Path(folder)
    region = folder / "region"
    region.mkdir(parents=True, exist_ok=True)
    (folder / "level.dat").write_bytes(
        gzip.compress(
            nbt(
                {
                    "Data": (
                        10,
                        {
                            "LevelName": (8, "Synthetic MCenv Test"),
                            "SpawnX": (3, 0),
                            "SpawnY": (3, 0),
                            "SpawnZ": (3, 0),
                            "Version": (10, {"Name": (8, "1.21")}),
                        },
                    )
                }
            )
        )
    )
    chunks = {}
    for (x, y, z), name in blocks.items():
        chunks.setdefault((x // 16, z // 16), {}).setdefault(y // 16, {})[
            (x % 16, y % 16, z % 16)
        ] = name
    regions = {}
    for (cx, cz), sections in chunks.items():
        section_data = []
        for sy, entries in sorted(sections.items()):
            palette_names = ["minecraft:air"] + sorted(
                set(entries.values()) - {"minecraft:air"}
            )
            if palette_format == "strings":
                palette = (8, palette_names)
            elif palette_format == "modern":
                palette = (10, [{"id": (8, name)} for name in palette_names])
            elif palette_format == "mixed":
                # NBT mixed lists wrap string values in an empty-name compound.
                palette = (
                    10,
                    [
                        (
                            {"": (8, name)}
                            if name.endswith("air")
                            else {
                                "id": (8, name),
                                "properties": (
                                    10,
                                    {"snowy": (8, "false")}
                                    if name.endswith("grass_block")
                                    else {"axis": (8, "y")}
                                    if name.endswith("_log")
                                    else {},
                                ),
                            }
                        )
                        for name in palette_names
                    ],
                )
            else:
                palette = (10, [{"Name": (8, name)} for name in palette_names])
            indices = [0] * 4096
            for (x, y, z), name in entries.items():
                indices[y * 256 + z * 16 + x] = palette_names.index(name)
            states = pack_indices(indices, len(palette), version >= 2529)
            if version >= 2834:
                section_data.append(
                    {
                        "Y": (1, sy),
                        "block_states": (
                            10,
                            {"palette": (9, palette), "data": (12, states)},
                        ),
                    }
                )
            else:
                section_data.append(
                    {"Y": (1, sy), "Palette": (9, palette), "BlockStates": (12, states)}
                )
        chunk = {
            "xPos": (3, cx),
            "zPos": (3, cz),
            "Status": (8, "minecraft:full"),
            "sections" if version >= 2834 else "Sections": (9, (10, section_data)),
        }
        root = (
            dict(chunk, DataVersion=(3, version))
            if version >= 2834
            else {"DataVersion": (3, version), "Level": (10, chunk)}
        )
        raw = nbt(root)
        compressed = (
            gzip.compress(raw)
            if compression == 1
            else zlib.compress(raw)
            if compression == 2
            else raw
        )
        if external:
            (region / ("c.%d.%d.mcc" % (cx, cz))).write_bytes(compressed)
            compressed = b""
        body = (
            struct.pack(
                ">IB", len(compressed) + 1, compression | (128 if external else 0)
            )
            + compressed
        )
        regions.setdefault((cx // 32, cz // 32), []).append((cx, cz, body))
    for (rx, rz), chunks in regions.items():
        header = bytearray(8192)
        bodies = bytearray()
        for cx, cz, body in chunks:
            offset = 2 + len(bodies) // 4096
            count = math.ceil(len(body) / 4096)
            index = 4 * ((cx % 32) + (cz % 32) * 32)
            header[index : index + 4] = offset.to_bytes(3, "big") + bytes([count])
            bodies += body + bytes(count * 4096 - len(body))
        (region / ("r.%d.%d.mca" % (rx, rz))).write_bytes(header + bodies)
    return folder


def png():
    def chunk(kind, raw):
        return (
            struct.pack(">I", len(raw))
            + kind
            + raw
            + struct.pack(">I", zlib.crc32(kind + raw))
        )

    # Four distinguishable opaque pixels; generated locally, not game art.
    raw = b"\0\xff\0\0\xff\0\xff\0\xff\0\0\0\xff\xff\xff\xff\xff\xff"
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def create_resources(path):
    path = Path(path)
    faces = {
        direction: {"texture": "#all", "cullface": direction, "uv": [0, 0, 16, 16]}
        for direction in ("east", "west", "up", "down", "south", "north")
    }
    files = {
        "assets/minecraft/models/block/cube_all.json": {
            "textures": {"all": "minecraft:block/stone"},
            "elements": [{"from": [0, 0, 0], "to": [16, 16, 16], "faces": faces}],
        },
        "assets/minecraft/models/block/stone.json": {
            "parent": "minecraft:block/cube_all"
        },
        "assets/minecraft/blockstates/stone.json": {
            "variants": {"": {"model": "minecraft:block/stone"}}
        },
        "assets/minecraft/models/block/grass_block.json": {
            "parent": "minecraft:block/cube_all",
            "elements": [
                {
                    "from": [0, 0, 0],
                    "to": [16, 16, 16],
                    "faces": {k: dict(v, tintindex=0) for k, v in faces.items()},
                }
            ],
        },
        "assets/minecraft/blockstates/grass_block.json": {
            "variants": {"": {"model": "minecraft:block/grass_block"}}
        },
    }
    with zipfile.ZipFile(path, "w") as archive:
        for name, value in files.items():
            archive.writestr(name, json.dumps(value))
        archive.writestr("assets/minecraft/textures/block/stone.png", png())
    return path


def create_surface_resources(path):
    """Small crossed plants, light-emitting overlays and a fluid asset."""
    path = create_resources(path)
    cross = {
        "from": [0, 0, 8],
        "to": [16, 16, 8],
        "faces": {
            d: {"texture": "#cross", "uv": [0, 0, 16, 16]} for d in ("north", "south")
        },
    }
    glow = dict(
        cross,
        light_emission=15,
        faces={
            d: {"texture": "#glow", "uv": [0, 0, 16, 16]} for d in ("north", "south")
        },
    )
    files = {
        "assets/minecraft/models/block/test_cross.json": {
            "textures": {"cross": "block/seagrass"},
            "elements": [cross],
        },
        "assets/minecraft/models/block/test_glow.json": {
            "textures": {
                "cross": "block/firefly_bush",
                "glow": "block/firefly_bush_emissive",
            },
            "elements": [cross, glow],
        },
    }
    for name in ("seagrass", "tall_seagrass", "kelp", "kelp_plant", "oak_fence"):
        files["assets/minecraft/blockstates/" + name + ".json"] = {
            "variants": {"": {"model": "block/test_cross"}}
        }
    files["assets/minecraft/blockstates/firefly_bush.json"] = {
        "variants": {"": {"model": "block/test_glow"}}
    }
    with zipfile.ZipFile(path, "a") as archive:
        for name, value in files.items():
            archive.writestr(name, json.dumps(value))
        for name in (
            "water_still",
            "seagrass",
            "firefly_bush",
            "firefly_bush_emissive",
        ):
            archive.writestr("assets/minecraft/textures/block/" + name + ".png", png())
    return path
