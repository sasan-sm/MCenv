# SPDX-License-Identifier: GPL-3.0-or-later
"""Validated Java .mcmeta timelines; no Blender or file I/O dependencies.

Specification: https://minecraft.wiki/w/Resource_pack#Texture_animation
Unlike MCprep sequences.py, keeps the atlas and all timing metadata intact.
"""

from bisect import bisect_right
from functools import lru_cache
import json


def positive(value, label):
    if type(value) is not int or value < 1:
        raise ValueError(label + " must be a positive integer")
    return value


def parse_animation(metadata, width, height):
    if not isinstance(metadata, dict) or "animation" not in metadata:
        return None
    data = metadata["animation"]
    if not isinstance(data, dict):
        raise ValueError("animation must be an object")
    fw = positive(
        data.get("width", width if "height" in data else min(width, height)), "width"
    )
    fh = positive(
        data.get("height", height if "width" in data else min(width, height)), "height"
    )
    if width % fw or height % fh or fw > width or fh > height:
        raise ValueError("Animation frame size must divide the image dimensions")
    cols, rows = width // fw, height // fh
    total = cols * rows
    duration = positive(data.get("frametime", 1), "frametime")
    source = data.get("frames", list(range(total)))
    if not isinstance(source, list) or not source or len(source) > 65536:
        raise ValueError("frames must contain 1..65536 entries")
    frames, times = [], []
    for entry in source:
        index = entry.get("index") if isinstance(entry, dict) else entry
        time = positive(
            entry.get("time", duration) if isinstance(entry, dict) else duration,
            "frame time",
        )
        if type(index) is not int or not 0 <= index < total:
            raise ValueError("Frame index outside the texture grid")
        frames.append(index)
        times.append(time)
    interpolate = data.get("interpolate", False)
    if type(interpolate) is not bool:
        raise ValueError("interpolate must be boolean")
    return {
        "cols": cols,
        "rows": rows,
        "frames": frames,
        "times": times,
        "interpolate": interpolate,
    }


@lru_cache(maxsize=512)
def timeline(serialized):
    data = json.loads(serialized)
    ends, elapsed = [], 0
    for duration in data["times"]:
        elapsed += duration
        ends.append(elapsed)
    return data, tuple(ends), elapsed


def sample(serialized, ticks):
    data, ends, total = timeline(serialized)
    position = max(0.0, ticks) % total
    step = bisect_right(ends, position)
    start = ends[step - 1] if step else 0
    factor = (position - start) / data["times"][step] if data["interpolate"] else 0.0
    return data["frames"][step], data["frames"][(step + 1) % len(ends)], factor


def offset(index, cols, rows):
    return (index % cols / cols, 1 - (index // cols + 1) / rows, 0.0)
