# SPDX-License-Identifier: GPL-3.0-or-later
"""Version-specific block defaults, independent of Blender and networking.

Accept Java data-generator reports, MCenv exports and mcmeta summary data.
Unknown defaults are never inferred from the ordering of model variants.
"""

import json
import re
from pathlib import Path

MAX_REGISTRY = 16 * 1024 * 1024


def registry_defaults(data):
    if not isinstance(data, dict) or not data:
        raise ValueError("Block definitions must be a non-empty JSON object")
    source = data.get("blocks", data)
    if not isinstance(source, dict) or not source:
        raise ValueError("Block definitions contain no blocks")
    result = {}
    for name, entry in source.items():
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"(?:[a-z0-9_.-]+:)?[a-z0-9_./-]+", name)
            or any(part in ("", ".", "..") for part in name.split(":")[-1].split("/"))
        ):
            raise ValueError("Invalid block identifier in definitions")
        if isinstance(entry, list) and len(entry) == 2 and isinstance(entry[0], dict):
            # mcmeta summary: [allowed property values, actual default values].
            props = entry[1]
        elif isinstance(entry, dict) and "states" in entry:
            defaults = [
                state for state in entry["states"] if state.get("default") is True
            ]
            if len(defaults) != 1:
                raise ValueError("Expected one default state for " + name)
            props = defaults[0].get("properties", {})
        else:
            props = entry
        if not isinstance(props, dict) or any(
            not isinstance(k, str) or not isinstance(v, str) for k, v in props.items()
        ):
            raise ValueError("Invalid default properties for " + name)
        result[name if ":" in name else "minecraft:" + name] = dict(props)
    return result


def load_registry(path):
    path = Path(path)
    if path.stat().st_size > MAX_REGISTRY:
        raise ValueError("Block definitions exceed the 16 MiB safety limit")
    return registry_defaults(json.loads(path.read_text(encoding="utf-8-sig")))


def registry_filename(version):
    if (
        not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,127}", version)
        or ".." in version
    ):
        raise ValueError("Client has no safe version ID for block definitions")
    return version + ".json"
