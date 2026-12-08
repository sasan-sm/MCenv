# SPDX-License-Identifier: GPL-3.0-or-later
"""Blender-independent, read-only Java Anvil/NBT reader. No third-party modules.

Bounds are inclusive Minecraft XYZ. Sections are decoded on demand and kept in
an LRU cache; a huge save does not imply a huge allocation.
"""

from collections import OrderedDict
from pathlib import Path
import os
import json
import re
import zipfile
import struct
import sys
import zlib


class WorldError(ValueError):
    pass


MAX_NBT = 32 * 1024 * 1024


class NBT:
    def __init__(self, data):
        if len(data) > MAX_NBT:
            raise WorldError("NBT exceeds the 32 MiB safety limit")
        self.data = memoryview(data)
        self.pos = 0

    def take(self, count):
        if count < 0 or self.pos + count > len(self.data):
            raise WorldError("Truncated NBT data")
        value = self.data[self.pos : self.pos + count]
        self.pos += count
        return value

    def number(self, fmt):
        return struct.unpack(">" + fmt, self.take(struct.calcsize(">" + fmt)))[0]

    def text(self):
        return bytes(self.take(self.number("H"))).decode("utf-8", errors="replace")

    def payload(self, tag, depth=0):
        if depth > 64:
            raise WorldError("NBT nesting limit exceeded")
        if tag in (1, 2, 3, 4, 5, 6):
            return self.number({1: "b", 2: "h", 3: "i", 4: "q", 5: "f", 6: "d"}[tag])
        if tag == 8:
            return self.text()
        if tag in (7, 11, 12):
            count = self.number("i")
            width = {7: 1, 11: 4, 12: 8}[tag]
            raw = self.take(count * width)
            if tag == 7:
                return bytes(raw)
            return [v[0] for v in struct.iter_unpack(">i" if tag == 11 else ">q", raw)]
        if tag == 9:
            kind, count = self.number("B"), self.number("i")
            if not 0 <= count <= min(MAX_NBT, len(self.data)) or (kind == 0 and count):
                raise WorldError("Invalid NBT list length/type")
            return [self.payload(kind, depth + 1) for _ in range(count)]
        if tag == 10:
            result = {}
            while True:
                kind = self.number("B")
                if kind == 0:
                    return result
                name = self.text()
                result[name] = self.payload(kind, depth + 1)
        raise WorldError("Unsupported NBT tag: %s" % tag)

    def root(self):
        if self.number("B") != 10:
            raise WorldError("NBT root must be a compound")
        self.text()
        return self.payload(10)


def decompress(data, kind):
    if kind == 3:
        if len(data) > MAX_NBT:
            raise WorldError("Uncompressed chunk exceeds safety limit")
        return data
    if kind not in (1, 2):
        raise WorldError(
            "Unsupported chunk compression %s (LZ4 is not yet supported)" % kind
        )
    dec = zlib.decompressobj(31 if kind == 1 else 15)
    result = dec.decompress(data, MAX_NBT + 1)
    if len(result) > MAX_NBT or dec.unconsumed_tail:
        raise WorldError("Decompressed chunk exceeds 32 MiB safety limit")
    if not dec.eof:
        raise WorldError("Incomplete compressed chunk")
    return result


def read_level(path):
    data = Path(path).read_bytes()
    root = NBT(decompress(data, 1) if data[:2] == b"\x1f\x8b" else data).root()
    return root.get("Data", root)


def read_world_info(folder):
    """Single-player level.dat first, then newest saved player (server saves).

    Match Mine-imator's fallback; annotate the source rather than imply that
    multiplayer has a uniquely identifiable 'current' character.
    """
    folder = Path(folder)
    info = read_level(folder / "level.dat")
    if isinstance(info.get("Player"), dict) and info["Player"].get("Pos"):
        info["_mcenv_player_source"] = "level.dat / Player"
        return info
    for directory in (folder / "playerdata", folder / "players" / "data"):
        if not directory.is_dir():
            continue
        files = sorted(
            (p for p in directory.glob("*.dat") if p.is_file() and not p.is_symlink()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for path in files:
            try:
                player = read_level(path)
                if (
                    isinstance(player.get("Pos"), (list, tuple))
                    and len(player["Pos"]) == 3
                ):
                    info["Player"] = player
                    info["_mcenv_player_source"] = "Newest saved player: " + path.stem
                    return info
            except (OSError, ValueError, zlib.error):
                continue
    return info


def minecraft_home():
    if sys.platform == "win32":
        return (
            Path(os.environ.get("APPDATA", str(Path.home() / "AppData/Roaming")))
            / ".minecraft"
        )
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/minecraft"
    return Path.home() / ".minecraft"


def world_candidates(folder):
    """Known launcher layouts only; never recurse through mods, logs or backups."""
    folder = Path(folder).expanduser()
    if not folder.is_dir():
        return
    if (folder / "level.dat").is_file():
        yield folder, ""
        return
    # A save container, a game directory, or a single Prism/MultiMC instance.
    containers = [(folder, ""), (folder / "saves", "")]
    for game in ("minecraft", ".minecraft"):
        containers.append((folder / game / "saves", folder.name))
    # Accept either instances/ itself or the launcher root containing it.
    instances = folder / "instances" if (folder / "instances").is_dir() else folder
    for instance in sorted(instances.iterdir(), key=lambda p: p.name.casefold()):
        if not instance.is_dir():
            continue
        for game in ("minecraft", ".minecraft"):
            containers.append((instance / game / "saves", instance.name))
    seen = set()
    for container, instance in containers:
        if not container.is_dir():
            continue
        try:
            children = sorted(container.iterdir(), key=lambda p: p.name.casefold())
        except OSError:
            continue  # An unreadable instance must not hide the other saves.
        for path in children:
            if not path.is_dir() or not (path / "level.dat").is_file():
                continue
            identity = path.resolve()
            if identity not in seen:
                seen.add(identity)
                yield path, instance


def list_worlds(saves):
    worlds = []
    for path, instance in world_candidates(saves):
        try:
            info = read_level(path / "level.dat")
            label = str(info.get("LevelName") or path.name)
            error = ""
        except (OSError, ValueError, zlib.error) as exc:
            label, error = path.name, str(exc)
        if instance:
            label += " · " + instance
        worlds.append((str(path), label, error))
    return sorted(worlds, key=lambda entry: (entry[1].casefold(), entry[0]))


def version_key(version):
    """Compare level.dat's display name with the client's machine-readable ID."""
    return re.sub(r"[^a-z0-9]+", "-", version.lower()).strip("-")


def client_version(path):
    """Read a bounded version identity; do not trust a JAR's filename alone."""
    path = Path(path)
    if path.is_dir():
        file = path / "version.json"
        raw = (
            file.read_bytes()
            if file.is_file() and file.stat().st_size <= 65536
            else None
        )
    else:
        with zipfile.ZipFile(path) as archive:
            info = archive.NameToInfo.get("version.json")
            raw = archive.read(info) if info and info.file_size <= 65536 else None
    data = json.loads(raw) if raw else {}
    return str(data.get("id", "")), str(data.get("name", ""))


def find_client_jar(world, info, search_root="", home=None):
    """Find the save's exact vanilla client in vanilla or Prism shared libraries.

    Search predictable, version-scoped paths only. Prism's mmc-pack.json supplies
    an ID alias, NOT permission to substitute a newer instance version for a save.
    """
    version = str(info.get("Version", {}).get("Name", ""))
    if (
        not version
        or any(c in version for c in ("/", "\\", ":"))
        or version in (".", "..")
    ):
        raise WorldError(
            "World has no usable version name; choose its client JAR manually"
        )
    world = Path(world).expanduser()
    roots = list(world.parents)[:8]
    if search_root:
        root = Path(search_root).expanduser()
        roots.extend([root, root.parent])
    roots.append(Path(home) if home is not None else minecraft_home())
    ids = [version]
    for root in roots:
        pack = root / "mmc-pack.json"
        if not pack.is_file() or pack.stat().st_size > 1024 * 1024:
            continue
        try:
            data = json.loads(pack.read_text(encoding="utf-8-sig"))
            for component in data.get("components", []):
                value = component.get("version", "")
                if (
                    component.get("uid") == "net.minecraft"
                    and isinstance(value, str)
                    and version_key(value) == version_key(version)
                ):
                    ids.append(value)
        except (OSError, ValueError, AttributeError, TypeError):
            continue
    seen = set()
    for root in dict.fromkeys(roots):
        for identity in dict.fromkeys(ids):
            for path in (
                root / "versions" / identity / (identity + ".jar"),
                root
                / "libraries/com/mojang/minecraft"
                / identity
                / ("minecraft-" + identity + "-client.jar"),
                root
                / "libraries/net/minecraft/client"
                / identity
                / ("client-" + identity + ".jar"),
            ):
                if path in seen or not path.is_file():
                    continue
                seen.add(path)
                try:
                    actual = client_version(path)
                    if any(version_key(v) == version_key(version) for v in actual if v):
                        return path
                except (OSError, ValueError, zipfile.BadZipFile):
                    continue
    return None


def state_key(entry):
    """Normalize pre-26.3 and 26.3+ palettes without changing index order.

    New saves can store a list of strings, or compounds using id/properties.
    In a mixed NBT list a plain string is wrapped as {"": "minecraft:air"}.
    Both the browser and the final importer consume this canonical state key.
    """
    if isinstance(entry, str):
        name, properties = entry, {}
    elif isinstance(entry, dict):
        name = entry.get("Name", entry.get("id", entry.get("")))
        properties = entry.get("Properties", entry.get("properties", {}))
    else:
        raise WorldError("Invalid block palette entry: expected a string or compound")
    if not isinstance(name, str) or not name:
        raise WorldError("Block palette entry has no valid Name/id/string value")
    if not isinstance(properties, dict) or any(
        not isinstance(k, str) or not isinstance(v, str) for k, v in properties.items()
    ):
        raise WorldError("Invalid block properties: expected a compound of strings")
    if ":" not in name:
        name = "minecraft:" + name
    return name, tuple(sorted(properties.items()))


AIR = ("minecraft:air", ())
AIR_NAMES = {
    "minecraft:air",
    "minecraft:cave_air",
    "minecraft:void_air",
    "minecraft:structure_void",
}


def unpack_indices(data, size, count=4096, padded=True):
    if size < 1:
        raise WorldError("Empty block palette")
    if size == 1:
        return [0] * count
    bits = max(4, (size - 1).bit_length())
    mask, per = (1 << bits) - 1, 64 // bits
    needed = (count + per - 1) // per if padded else (count * bits + 63) // 64
    if len(data) != needed:
        raise WorldError(
            "Invalid block-state array length: %s; expected %s" % (len(data), needed)
        )
    longs = [value & ((1 << 64) - 1) for value in data]
    result = []
    for i in range(count):
        if padded:
            value = (longs[i // per] >> ((i % per) * bits)) & mask
        else:
            word, shift = divmod(i * bits, 64)
            value = longs[word] >> shift
            if shift + bits > 64:
                value |= longs[word + 1] << (64 - shift)
            value &= mask
        if value >= size:
            raise WorldError("Block palette index outside palette")
        result.append(value)
    return result


class WorldReader:
    DIMENSIONS = {"OVERWORLD": "region", "NETHER": "DIM-1/region", "END": "DIM1/region"}

    def __init__(self, folder, dimension="OVERWORLD", cache_size=48):
        self.folder = Path(folder)
        if (self.folder / "db").is_dir():
            raise WorldError(
                "Bedrock/LevelDB is not supported. Select a Java Edition save."
            )
        if not (self.folder / "level.dat").is_file():
            raise WorldError("Select a Java world folder containing level.dat")
        self.info = read_world_info(self.folder)
        self.region = self.folder / self.DIMENSIONS[dimension]
        modern = {"OVERWORLD": "overworld", "NETHER": "the_nether", "END": "the_end"}
        alternate = (
            self.folder / "dimensions" / "minecraft" / modern[dimension] / "region"
        )
        if alternate.is_dir():
            self.region = alternate
        if not self.region.is_dir():
            raise WorldError("Selected dimension has no region folder")
        self.cache_size = cache_size
        self.cache = OrderedDict()
        self.chunks_read = 0

    def chunk(self, cx, cz):
        key = (cx, cz)
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key]
        path = self.region / ("r.%d.%d.mca" % (cx // 32, cz // 32))
        sections = {}
        if path.is_file():
            with path.open("rb") as handle:
                handle.seek(4 * ((cx % 32) + (cz % 32) * 32))
                entry = handle.read(4)
                if len(entry) != 4:
                    raise WorldError("Truncated region header: " + path.name)
                offset, sectors = int.from_bytes(entry[:3], "big"), entry[3]
                if offset:
                    if offset < 2 or not sectors:
                        raise WorldError("Invalid region sector location")
                    handle.seek(offset * 4096)
                    header = handle.read(5)
                    if len(header) != 5:
                        raise WorldError("Truncated chunk header")
                    length, kind = struct.unpack(">IB", header)
                    if not 1 <= length <= sectors * 4096 - 4:
                        raise WorldError("Invalid chunk payload length")
                    if kind & 128:
                        external = self.region / ("c.%d.%d.mcc" % (cx, cz))
                        if external.stat().st_size > MAX_NBT:
                            raise WorldError("External chunk exceeds safety limit")
                        raw = external.read_bytes()
                        kind &= 127
                    else:
                        raw = handle.read(length - 1)
                        if len(raw) != length - 1:
                            raise WorldError("Truncated chunk payload")
                    root = NBT(decompress(raw, kind)).root()
                    version = root.get("DataVersion", 0)
                    chunk = root.get("Level", root)
                    if version < 1451:
                        raise WorldError(
                            "Pre-1.13 numeric block IDs are not supported yet"
                        )
                    status = chunk.get("Status", "full").split(":")[-1]
                    if status not in ("full", "fullchunk", "postprocessed"):
                        chunk = {}
                    for section in chunk.get("sections", chunk.get("Sections", [])):
                        source = section.get("block_states", section)
                        palette = source.get("palette", source.get("Palette"))
                        if not palette:
                            continue
                        states = tuple(state_key(item) for item in palette)
                        indices = unpack_indices(
                            source.get("data", source.get("BlockStates", [])),
                            len(states),
                            padded=version >= 2529,
                        )
                        sections[section["Y"]] = (states, indices)
                    self.chunks_read += 1
        self.cache[key] = sections
        if len(self.cache) > self.cache_size:
            self.cache.popitem(last=False)
        return sections

    def block(self, x, y, z):
        section = self.chunk(x // 16, z // 16).get(y // 16)
        if section is None:
            return AIR
        states, indices = section
        return states[indices[(y % 16) * 256 + (z % 16) * 16 + x % 16]]

    def blocks(self, cx, cz, bounds):
        x0, y0, z0, x1, y1, z1 = bounds
        for sy, (states, indices) in self.chunk(cx, cz).items():
            if sy * 16 > y1 or sy * 16 + 15 < y0:
                continue
            if all(s[0] in AIR_NAMES for s in states):
                continue
            for y in range(max(y0, sy * 16), min(y1, sy * 16 + 15) + 1):
                for z in range(max(z0, cz * 16), min(z1, cz * 16 + 15) + 1):
                    base = (y % 16) * 256 + (z % 16) * 16
                    for x in range(max(x0, cx * 16), min(x1, cx * 16 + 15) + 1):
                        state = states[indices[base + x % 16]]
                        if state[0] not in AIR_NAMES:
                            yield (x, y, z), state
