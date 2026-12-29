"""Read copper regions, tracks and arcs straight from a saved PcbDoc (no Altium needed).

The PcbDoc is an OLE compound file; the streams hold one record per object. Offsets were checked against boards
written by AD24: [type byte][uint32 length][data], data = layer (1), flags (2), net (2), polygon (2),
component (2), 4 bytes, then the geometry in Altium units.
Mechanical layers above 16 keep the legacy layer byte of Mechanical 16, so the V7 layer id is read as well.
"""
from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field
from pathlib import Path

from .pcbdoc_patch import _Cfb

NONE = 0xFFFF
V7_MECH = 0x01020000                  # V7 layer id of Mechanical N = V7_MECH + N
_TECH = {33: "TO", 34: "BO", 35: "TP", 36: "BP", 37: "TS", 38: "BS", 56: "KO", 74: "MULTI"}


@dataclass
class Prims:
    tracks: list = field(default_factory=list)    # (layer code, x1, y1, x2, y2, width)
    arcs: list = field(default_factory=list)      # (layer code, cx, cy, radius, width)
    regions: list = field(default_factory=list)   # (layer code, designator, has net, is keep-out, [(x, y), ...])


def layer_code(legacy: int, v7: int | None = None) -> str:
    """Convi's layer code (T, B, M1.., TO, MECH17, ...) of a stored layer."""
    if v7 is not None and V7_MECH < v7 <= V7_MECH + 1024:
        return f"MECH{v7 - V7_MECH}"
    if legacy == 1:
        return "T"
    if legacy == 32:
        return "B"
    if 2 <= legacy <= 31:
        return f"M{legacy - 1}"
    if 57 <= legacy <= 72:
        return f"MECH{legacy - 56}"
    return _TECH.get(legacy, f"L{legacy}")


def _objects(data: bytes):
    p = 0
    while p + 5 <= len(data):
        n = struct.unpack_from("<I", data, p + 1)[0]
        if p + 5 + n > len(data):
            raise ValueError("PcbDoc record runs past the stream")
        yield data[p + 5:p + 5 + n]
        p += 5 + n


def _designators(data: bytes) -> list[str]:
    out, p = [], 0
    while p + 4 <= len(data):
        n = struct.unpack_from("<I", data, p)[0]
        txt = data[p + 4:p + 4 + n].decode("latin-1")
        m = re.search(r"\|SOURCEDESIGNATOR=([^|\x00]*)", txt)
        out.append(m.group(1) if m else "")
        p += 4 + n
    return out


def _track(d: bytes):
    v7 = struct.unpack_from("<I", d, 41)[0] if len(d) >= 45 else None
    return (layer_code(d[0], v7), *struct.unpack_from("<5i", d, 13))


def _arc(d: bytes):
    v7 = struct.unpack_from("<I", d, 52)[0] if len(d) >= 56 else None
    cx, cy, r = struct.unpack_from("<3i", d, 13)
    return layer_code(d[0], v7), cx, cy, r, struct.unpack_from("<i", d, 41)[0]


def _region(d: bytes, designators: list[str]):
    net, _, comp = struct.unpack_from("<HHH", d, 3)
    n = struct.unpack_from("<I", d, 18)[0]
    props = d[22:22 + n].rstrip(b"\x00").decode("latin-1")
    p = 22 + n
    count = struct.unpack_from("<I", d, p)[0]
    pts = [struct.unpack_from("<2d", d, p + 4 + 16 * i) for i in range(count)]
    m = re.search(r"V7_LAYER=MECHANICAL(\d+)", props)
    code = f"MECH{m.group(1)}" if m else layer_code(d[0])
    ref = designators[comp] if comp != NONE and comp < len(designators) else None
    return code, ref, net != NONE, "KEEPOUTRESTRICTIONS=" in props, pts


def read_prims(pcb: Path) -> Prims:
    cfb = _Cfb(bytearray(Path(pcb).read_bytes()))
    names = _designators(cfb.read("Components6/Data"))
    res = Prims()
    res.tracks = [_track(d) for d in _objects(cfb.read("Tracks6/Data"))]
    res.arcs = [_arc(d) for d in _objects(cfb.read("Arcs6/Data"))]
    res.regions = [_region(d, names) for d in _objects(cfb.read("Regions6/Data"))]
    return res
