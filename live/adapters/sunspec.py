"""SunSpec register layouts, computed from the official model definitions shipped inside pysunspec2 (not typed from memory).

Also the one register block that is NOT SunSpec: island mode and the transfer switch are vendor specific."""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

import sunspec2

BASE = 40000                       # where the 'SunS' marker sits
END_MODEL = 0xFFFF
MARKER = (0x5375, 0x6E53)          # "SunS"

# Vendor-specific block (NOT standard SunSpec). A real device will use its own addresses.
VENDOR_BASE = 50000
VENDOR_ISLAND_CMD = VENDOR_BASE            # RW uint16: 0 follow the grid, 1 form an island
VENDOR_GRID_DISCONNECTED = VENDOR_BASE + 1  # R uint16: 1 when the transfer switch reports the grid disconnected
VENDOR_LEN = 2

SIGNED = {"int16", "int32", "int64", "sunssf"}


@lru_cache(maxsize=None)
def model(number):
    """(points, length): points is name -> (offset from the model's first register, size, type, scale-factor name)."""
    spec = json.loads((Path(sunspec2.__file__).parent / "models" / "json" / f"model_{number}.json").read_text())["group"]
    points, offset = {}, 0

    def walk(group, top):
        nonlocal offset
        for p in group["points"]:
            if top:
                points[p["name"]] = (offset, p["size"], p["type"], p.get("sf"))
            offset += p["size"]
        for sub in group.get("groups", []):
            count = sub.get("count")
            for _ in range(count if isinstance(count, int) else 0 if count else 1):   # repeating string groups: none
                walk(sub, False)

    walk(spec, True)
    return points, offset


def symbols(number, point):
    spec = json.loads((Path(sunspec2.__file__).parent / "models" / "json" / f"model_{number}.json").read_text())["group"]
    return {s["name"]: s["value"] for p in spec["points"] if p["name"] == point for s in p.get("symbols", [])}


def encode(value, size, kind):
    """An integer as big-endian 16-bit registers."""
    v = int(value) & ((1 << (16 * size)) - 1)
    return [(v >> (16 * (size - 1 - i))) & 0xFFFF for i in range(size)]


def decode(registers, kind):
    v = 0
    for r in registers:
        v = (v << 16) | r
    bits = 16 * len(registers)
    return v - (1 << bits) if kind in SIGNED and v >> (bits - 1) else v
