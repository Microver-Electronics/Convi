"""Read back the converted PcbDoc from Altium and compare its copper geometry with KiCad.

Checks every pad (position, net), track, arc and via, the copper of custom-shape pads and the drawings (shape and
layer), and summarises Altium DRC violations.
"""
from __future__ import annotations

import json
import re
import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from .altium.ir import mm
from .altium.runner import run_script
from .geom import arc_points, bbox, bezier_points, dist, polygon_area, rot

HERE = Path(__file__).resolve().parent / "altium"
TOL = mm(0.005)          # 5 um



NO_NET = "(no net)"   # un-routed DRC entries for dead copper that has no net

@dataclass
class PcbCheck:
    pads_total: int = 0
    pads_ok: int = 0
    pad_errors: list = field(default_factory=list)
    pad_net_errors: list = field(default_factory=list)
    tracks_kicad: int = 0
    tracks_altium: int = 0
    tracks_missing: list = field(default_factory=list)
    arcs_kicad: int = 0
    arcs_altium: int = 0
    arcs_missing: list = field(default_factory=list)
    vias_kicad: int = 0
    vias_altium: int = 0
    vias_missing: list = field(default_factory=list)
    polygons: list = field(default_factory=list)
    poly_copper: dict = field(default_factory=dict)   # polygon name -> poured copper mm2 (solid pours)
    violations: Counter = field(default_factory=Counter)
    drc_details: list = field(default_factory=list)   # "Rule: description" lines from the DRC report
    unrouted_nets: set = field(default_factory=set)   # nets named in Altium's un-routed net violations
    unrouted_count: Counter = field(default_factory=Counter)   # Altium net -> un-routed connections
    shapes_total: int = 0       # copper polygons of custom / chamfered / trapezoid pads
    shapes_missing: list = field(default_factory=list)     # (designator, KiCad layer, position mm)
    drawings_total: int = 0     # footprint and board graphics
    drawings_missing: list = field(default_factory=list)   # (designator, KiCad layer, kind, layer found on or "")
    own_shorts: list = field(default_factory=list)         # shorts of a part's own net-less copper with its own pads
    shape_check: bool = False   # the PcbDoc's shapes were read and compared
    shape_check_error: str = ""
    log: str = ""

    def summary(self) -> str:
        v = ", ".join(f"{k}: {n}" for k, n in self.violations.most_common()) or "none"
        return (f"pads {self.pads_ok}/{self.pads_total} at exact position (net errors {len(self.pad_net_errors)}), "
                f"tracks {self.tracks_kicad - len(self.tracks_missing)}/{self.tracks_kicad}, "
                f"arcs {self.arcs_kicad - len(self.arcs_missing)}/{self.arcs_kicad}, "
                f"vias {self.vias_kicad - len(self.vias_missing)}/{self.vias_kicad}, " +
                (f"pad copper shapes {self.shapes_total - len(self.shapes_missing)}/{self.shapes_total}, "
                 f"drawings {self.drawings_total - len(self.drawings_missing)}/{self.drawings_total}, "
                 if self.shape_check else "") + f"DRC: {v}")


def _run_pas(template: str, work: Path, stem: str, x2=None, timeout=3600, **repl) -> dict:
    """Run altium/<template> with %PLACEHOLDERS% filled; returns the paths used."""
    work.mkdir(parents=True, exist_ok=True)
    paths = {k: work / f"{stem}.{ext}" for k, ext in
             (("OUT", "txt"), ("LOG", "log"), ("DONE", "done"), ("STARTED", "started"))}
    for f in paths.values():
        f.unlink(missing_ok=True)
    src = (HERE / template).read_text(encoding="utf-8")
    for k, v in {**paths, **repl}.items():
        src = src.replace(f"%{k}%", str(v))
    script = work / f"{stem}_run.pas"
    script.write_text(src, encoding="utf-8")
    run_script(script, "Main", paths["DONE"], timeout=timeout, x2=x2, started=paths["STARTED"])
    return paths


def repour(pcb: Path, work: Path, x2=None, skip=(), noneck=(), neckon=(), necklow=(), neckhalf=()) -> str:
    """Pour all polygons of a built PcbDoc (priority order) in a separate pass and save it.
    noneck: polygons poured without neck removal; neckon: neck removal restored at the minimum width;
    necklow: neck removal at 0.9 x the minimum width; neckhalf: at 0.5 x the minimum width."""
    lst = lambda xs: "|" + "|".join(xs) + "|"
    paths = _run_pas("repour.pas", work, "repour", x2=x2, PCB=Path(pcb).resolve(),
                     SKIP=lst(skip), NONECK=lst(noneck), NECKON=lst(neckon), NECKLOW=lst(necklow),
                     NECKHALF=lst(neckhalf))
    return paths["LOG"].read_text(encoding="utf-8", errors="replace") if paths["LOG"].exists() else ""


def poured_areas(log: str) -> dict:
    """Polygon name -> poured copper mm2 from a repour() log (AREA lines; -1 = unreadable is left out)."""
    out = {}
    for ln in (log or "").splitlines():
        f = ln.split("\t")
        if len(f) == 3 and f[0] == "AREA" and f[2].strip().lstrip("-").isdigit() and int(f[2]) >= 0:
            out[f[1]] = int(f[2]) / 1000.0
    return out


def remove_unused_pads(pcb: Path, work: Path, x2=None, preserve=True) -> str:
    """Altium's Remove Unused Pad Shapes on every via (KiCad 'remove unused layers'); the dialog is answered by
    runner.UNUSED_PADS (set here).  Returns the script log; 'answered' in the result says the dialog was
    driven as asked."""
    from .altium import runner
    runner.UNUSED_PADS.clear()
    runner.UNUSED_PADS.update(preserve=bool(preserve), result="")
    paths = _run_pas("unusedpads.pas", work, "unusedpads", x2=x2, PCB=Path(pcb).resolve(),
                     PRESERVE="1" if preserve else "0")
    log = paths["LOG"].read_text(encoding="utf-8", errors="replace") if paths["LOG"].exists() else ""
    return log + "\n" + (runner.UNUSED_PADS.get("result") or "dialog not seen")


def dump_pcb(pcb: Path, work: Path, drc=True, x2=None, timeout=3600, unrouted=True) -> list[list[str]]:
    paths = _run_pas("pcbcheck.pas", work, "pcbcheck", x2=x2, timeout=timeout, PCB=Path(pcb).resolve(),
                     DRC="1" if drc else "0", DRCREPORT=work / "drc_report.txt",
                     NOUNROUTED="0" if unrouted else "1")
    out = paths["OUT"]
    if not out.exists():
        return []
    return [ln.split("	") for ln in out.read_text(encoding="utf-8", errors="replace").splitlines()]


def _layer_int(code: str) -> int:
    if code == "T":
        return 1
    if code == "B":
        return 32
    if code.startswith("M") and not code.startswith("MECH"):
        return 1 + int(code[1:])
    return -1


def check(conv, rows, ref_of=None) -> PcbCheck:
    """conv: a PcbConverter built for the same board (same offset); rows: dump_pcb output."""
    res = PcbCheck()
    ref_of = ref_of or {}
    # ---------------- Altium side
    apads = defaultdict(list)
    atracks = Counter()
    aarcs = []
    avias = Counter()
    for r in rows:
        k = r[0]
        if k == "P" and len(r) >= 9:
            apads[(r[1], r[2])].append((int(r[3]), int(r[4]), r[7]))
        elif k == "T" and len(r) >= 8:
            a = (round(int(r[1]) / 100), round(int(r[2]) / 100))
            b = (round(int(r[3]) / 100), round(int(r[4]) / 100))
            atracks[(min(a, b), max(a, b), round(int(r[5]) / 100), int(r[6]))] += 1
            res.tracks_altium += 1
        elif k == "A" and len(r) >= 9:
            aarcs.append((int(r[1]), int(r[2]), int(r[3]), int(r[7])))
            res.arcs_altium += 1
        elif k == "V" and len(r) >= 8:
            avias[(round(int(r[1]) / 100), round(int(r[2]) / 100), round(int(r[3]) / 100))] += 1
            res.vias_altium += 1
        elif k == "G" and len(r) >= 5:
            res.polygons.append((r[1], r[3], r[4]))
            if len(r) >= 6 and r[5].strip().lstrip("-").isdigit() and int(r[5]) >= 0:
                res.poly_copper[r[1]] = int(r[5]) / 1000.0
        elif k == "X":
            res.violations[r[1] if len(r) > 1 else "?"] += 1
            if len(r) > 3 and (r[2] == "16" or "UnRouted" in r[1]):
                m = re.search(r"Net\s+(\S+)\s+Between", r[3]) or re.search(r":\s*Net\s+(\S+)", r[3])
                res.unrouted_nets.add(m.group(1) if m else "?")
                res.unrouted_count[m.group(1) if m else "?"] += 1
    # ---------------- pads
    for fp in conv.b.footprints:
        des = conv.designator(fp)
        for pd in fp.pads:
            cu = [l for l in pd.layers if l.endswith(".Cu")]
            if not cu and pd.type != "np_thru_hole":
                continue
            if pd.shape == "custom" and pd.primitives and max(pd.size) < 0.001:
                continue        # a point anchor, which Altium does not list: check_shapes compares its copper
            res.pads_total += 1
            ex, ey = conv.X(pd.pos[0]), conv.Y(pd.pos[1])
            cands = apads.get((des, pd.number), [])
            if not cands:
                res.pad_errors.append((des, pd.number, "missing"))
                continue
            best = min(cands, key=lambda c: abs(c[0] - ex) + abs(c[1] - ey))
            d = math.hypot(best[0] - ex, best[1] - ey)
            if d <= TOL:
                res.pads_ok += 1
            else:
                res.pad_errors.append((des, pd.number, f"off by {d / mm(1):.3f} mm"))
            want = conv.altium_net_name(pd.net) or ""
            if pd.net and want != best[2]:
                res.pad_net_errors.append((des, pd.number, pd.net, best[2]))
    # ---------------- tracks
    for t in conv.b.tracks:
        code = conv.lm.get(t.layer)
        if not code or math.dist(t.start, t.end) < 0.001:     # Altium drops sub-micron stubs
            continue
        res.tracks_kicad += 1
        a = (round(conv.X(t.start[0]) / 100), round(conv.Y(t.start[1]) / 100))
        b = (round(conv.X(t.end[0]) / 100), round(conv.Y(t.end[1]) / 100))
        key = (min(a, b), max(a, b), round(mm(t.width) / 100), _layer_int(code))
        if atracks.get(key, 0) > 0:
            atracks[key] -= 1
        else:
            res.tracks_missing.append((t.layer, t.start, t.end, t.net))
    # ---------------- arcs (center + radius + layer)
    for t in conv.b.arcs:
        code = conv.lm.get(t.layer)
        if not code:
            continue
        res.arcs_kicad += 1
        ar = conv._arc_alt(t.start, t.mid, t.end)
        if ar is None:
            continue
        (cx, cy), r, _, _ = ar
        hit = next((i for i, a in enumerate(aarcs) if abs(a[0] - cx) <= 2 * TOL and abs(a[1] - cy) <= 2 * TOL
                    and abs(a[2] - r) <= 2 * TOL and a[3] == _layer_int(code)), None)
        if hit is None:
            res.arcs_missing.append((t.layer, t.start, t.end, t.net))
        else:
            aarcs.pop(hit)
    # ---------------- vias
    for v in conv.b.vias:
        res.vias_kicad += 1
        key = (round(conv.X(v.pos[0]) / 100), round(conv.Y(v.pos[1]) / 100), round(mm(v.size) / 100))
        if avias.get(key, 0) > 0:
            avias[key] -= 1
        else:
            res.vias_missing.append((v.pos, v.size, v.net))
    return res


# ------------------------------------------------------------------ copper shapes and drawings
SHAPE_TOL = mm(0.01)


class _Index:
    """Altium's tracks, arcs and regions, found by layer and place."""

    def __init__(self, prims):
        self.lines, self.arcs, self.regions = defaultdict(list), defaultdict(list), defaultdict(list)
        self.cells = None
        self.tracks = prims.tracks
        for code, x1, y1, x2, y2, w in prims.tracks:
            self.lines[self._q(min((x1, y1), (x2, y2)))].append((code, x1, y1, x2, y2))
        for code, cx, cy, r, w in prims.arcs:
            self.arcs[self._q((cx, cy))].append((code, cx, cy, r))
        for code, ref, net, ko, pts in prims.regions:
            if len(pts) >= 3 and not ko:
                b = bbox(pts)
                self.regions[self._q(b[:2])].append((code, b, abs(polygon_area(pts))))

    @staticmethod
    def _q(p):
        return int(p[0] // (4 * SHAPE_TOL)), int(p[1] // (4 * SHAPE_TOL))

    def _near(self, table, p):
        kx, ky = self._q(p)
        for i in (kx, kx - 1, kx + 1):
            for j in (ky, ky - 1, ky + 1):
                yield from table.get((i, j), ())

    def line(self, a, b) -> set:
        """Layer codes that hold this line."""
        out = set()
        for start in {a, b}:        # equal x within the tolerance: either end can be the smaller one
            for code, x1, y1, x2, y2 in self._near(self.lines, start):
                if min(max(dist(a, (x1, y1)), dist(b, (x2, y2))), max(dist(a, (x2, y2)), dist(b, (x1, y1)))) <= SHAPE_TOL:
                    out.add(code)
        return out

    def covered(self, a, b, code) -> bool:
        """The line runs along other tracks of the layer (Convi joins short lines, merge_fp_lines)."""
        size = mm(5)
        if self.cells is None:
            self.cells = defaultdict(list)
            for t in self.tracks:
                for i in range(int(min(t[1], t[3]) // size), int(max(t[1], t[3]) // size) + 1):
                    for j in range(int(min(t[2], t[4]) // size), int(max(t[2], t[4]) // size) + 1):
                        self.cells[(t[0], i, j)].append(t[1:5])
        n = min(200, int(dist(a, b) / mm(0.05)) + 1)
        for k in range(n + 1):
            p = (a[0] + (b[0] - a[0]) * k / n, a[1] + (b[1] - a[1]) * k / n)
            if not any(_seg_dist(p, t) <= SHAPE_TOL
                       for i in {int((p[0] + s) // size) for s in (-SHAPE_TOL, SHAPE_TOL)}
                       for j in {int((p[1] + s) // size) for s in (-SHAPE_TOL, SHAPE_TOL)}
                       for t in self.cells.get((code, i, j), ())):
                return False
        return True

    def arc(self, c, r) -> set:
        return {code for code, cx, cy, ar in self._near(self.arcs, c)
                if dist(c, (cx, cy)) <= SHAPE_TOL and abs(ar - r) <= SHAPE_TOL}

    def region(self, pts) -> set:
        b, area = bbox(pts), abs(polygon_area(pts))
        return {code for code, rb, ra in self._near(self.regions, b[:2])
                if max(abs(u - v) for u, v in zip(b, rb)) <= 2 * SHAPE_TOL
                and abs(ra - area) <= 0.01 * area + mm(0.01) ** 2}


def _seg_dist(p, t) -> float:
    x1, y1, x2, y2 = t
    dx, dy = x2 - x1, y2 - y1
    n = dx * dx + dy * dy
    k = max(0.0, min(1.0, ((p[0] - x1) * dx + (p[1] - y1) * dy) / n)) if n else 0.0
    return math.hypot(p[0] - x1 - k * dx, p[1] - y1 - k * dy)


def _pad_copper(conv, pd) -> list:
    """Closed copper polygons of a custom, chamfered or trapezoid pad in absolute KiCad coordinates (mm), from the
    board file's own numbers: nothing here depends on how Convi builds or flips a footprint."""
    if pd.shape == "custom":
        polys = []
        for pr in pd.primitives:
            if pr.kind == "poly" and len(pr.pts) >= 3:
                polys.append(list(pr.pts))
            elif pr.kind == "rect":
                (x1, y1), (x2, y2) = pr.pts
                polys.append([(x1, y1), (x2, y1), (x2, y2), (x1, y2)])
    else:
        poly = conv._pad_geom(pd.shape, pd.size, pd.rr_ratio, pd.chamfer, pd.chamfer_ratio, pd.delta)[4]
        polys = [[(x, -y) for x, y in poly]] if poly else []        # Y-up pad frame -> KiCad
    out = []
    for poly in polys:
        pts = [rot(x, y, pd.angle) for x, y in poly]
        out.append([(pd.pos[0] + x, pd.pos[1] + y) for x, y in pts])
    return out


def _shape_parts(conv, sh, copper: bool) -> list:
    """What Altium should hold for a KiCad graphic: ("line", a, b), ("arc", centre, r), ("region", points)."""
    P = conv.P
    pts = [P(p) for p in sh.pts]
    if sh.kind == "line":
        return [("line", pts[0], pts[1])] if dist(*pts) > mm(0.001) else []
    if sh.kind == "arc":
        ar = conv._arc_alt(*sh.pts)
        return [("arc", ar[0], ar[1])] if ar else []
    if sh.kind == "circle":
        r = dist(pts[0], pts[1])
        return [("arc", pts[0], (r + mm(sh.width or 0) / 2) / 2 if sh.fill else r)]
    if sh.kind == "bezier" and len(sh.pts) == 4:
        ring, closed = [P(p) for p in bezier_points(*sh.pts)], False
    elif sh.kind == "rect":
        (x1, y1), (x2, y2) = pts
        ring, closed = [(x1, y1), (x2, y1), (x2, y2), (x1, y2)], True
    elif sh.kind == "poly" and sh.arcs:
        ring, closed = [], True
        for it in sh.arcs:
            if it[0] == "xy":
                ring.append(P((it[1], it[2])))
                continue
            ar = conv._arc_alt(it[1], it[2], it[3])
            seg = arc_points(ar[0], ar[1], ar[2], ar[3], mm(0.005)) if ar else [P(it[1])]
            ring += seg if dist(seg[0], P(it[1])) <= dist(seg[-1], P(it[1])) else seg[::-1]
    elif sh.kind == "poly":
        ring, closed = pts, True
    else:
        return []
    out = []
    if sh.fill and closed and len(ring) >= 3:
        out.append(("region", ring))
        if copper:                      # a hairline outline of filled copper is left out on purpose
            return out
    if not sh.fill or (sh.width or 0) > 0:
        ends = zip(ring, ring[1:] + ring[:1]) if closed else zip(ring, ring[1:])
        out += [("line", a, b) for a, b in ends if dist(a, b) > mm(0.001)]
    return out


def check_shapes(conv, prims, res: PcbCheck) -> PcbCheck:
    """Compare custom pad copper and drawings with the saved PcbDoc (altium/pcbdoc_read.py), layer included."""
    ix = _Index(prims)
    code_of = conv.lm.code.get          # not lm.get: a check must not mark layers as used
    for fp in conv.b.footprints:
        for pd in fp.pads:
            layers = [l for l in pd.layers if l.endswith(".Cu") and code_of(l)]
            if not layers or pd.offset != (0.0, 0.0):
                continue
            for poly in _pad_copper(conv, pd):
                found = ix.region([conv.P(p) for p in poly])
                for l in layers:
                    res.shapes_total += 1
                    if code_of(l) not in found:
                        res.shapes_missing.append((conv.designator(fp), l, tuple(round(v, 3) for v in poly[0])))
    owners = [("", conv.b.shapes)] + [(conv.designator(fp), fp.shapes) for fp in conv.b.footprints]
    for ref, shapes in owners:
        for sh in shapes:
            code = code_of(sh.layer)
            if not code or sh.layer == "Edge.Cuts":
                continue
            parts = _shape_parts(conv, sh, conv.lm.is_copper_code(code))
            if not parts:
                continue
            res.drawings_total += 1
            for kind, *arg in parts:
                found = getattr(ix, kind)(*arg)
                if code not in found and not (kind == "line" and ix.covered(*arg, code)):
                    res.drawings_missing.append((ref, sh.layer, sh.kind, ", ".join(sorted(found))))
                    break
    res.shape_check = True
    return res


def own_copper_shorts(details: list, prims) -> list:
    """Short-circuit lines between a pad and net-less copper of the same part.  KiCad footprints draw such copper
    over their own pads (custom pads without a number); Altium gives it no net and calls the overlap a short.
    A line counts only if the reported place lies on that part's copper and on no other part's."""
    free = [(ref, bbox(pts)) for code, ref, net, ko, pts in prims.regions
            if ref and not net and not ko and len(pts) >= 3 and (code in ("T", "B") or re.fullmatch(r"M\d+", code))]
    tol, out = mm(0.01), []
    for d in details:
        pads = re.findall(r"\bPad ([^\s(]+)-[^\s(]*\(", d)
        m = re.search(r"\[X = (-?[\d.,]+)mil\]\s*\[Y = (-?[\d.,]+)mil\]", d)
        if not d.startswith("Short-Circuit") or len(pads) != 1 or " Region " not in d or not m:
            continue
        x, y = (float(v.replace(",", ".")) * 10000 for v in m.groups())
        here = {ref for ref, (x1, y1, x2, y2) in free if x1 - tol <= x <= x2 + tol and y1 - tol <= y <= y2 + tol}
        if here == {pads[0]}:
            out.append(d)
    return out


def check_converted(board, conv, pcb: Path, work: Path, x2=None, drc=True) -> PcbCheck:
    # a board without routing: skip Altium's un-routed check (it would hide everything else)
    rows = dump_pcb(pcb, work, drc=drc, x2=x2, unrouted=bool(board.tracks or board.arcs or board.vias))
    res = check(conv, rows)
    rep = work / "drc_report.txt"
    if rep.exists():
        for ln in rep.read_text(encoding="utf-8", errors="replace").splitlines():
            if "|||" in ln:
                res.drc_details.append(ln.split("|||", 1)[1].strip())
    # the dump's violation rows carry no description in AD24: name the un-routed nets from the report
    if drc and res.unrouted_count.get("?"):
        named = Counter()
        for d in res.drc_details:
            m = re.match(r"Un-Routed Net Constraint:\s*Net\s+(\S+)\s+Between", d)
            if m:
                named[m.group(1)] += 1
            elif d.startswith("Un-Routed Net Constraint:") and "Net Not Assigned" in d:
                # copper without a net (a KiCad zone / track on an unconnected pin's own net, e.g. an
                # exposed GL pin): not a connection the pour misses, so no reason to re-pour anything
                named[NO_NET] += 1
        if sum(named.values()) == sum(res.unrouted_count.values()):
            res.unrouted_count = named
            res.unrouted_nets = set(named)
    try:
        from .altium.pcbdoc_read import read_prims
        prims = read_prims(pcb)
        check_shapes(conv, prims, res)
        res.own_shorts = own_copper_shorts(res.drc_details, prims)
    except Exception as e:
        res.shape_check, res.shape_check_error = False, f"{type(e).__name__}: {e}"
    log = work / "pcbcheck.log"
    res.log = log.read_text(encoding="utf-8", errors="replace") if log.exists() else ""
    (work / "pcbcheck.json").write_text(json.dumps({
        "summary": res.summary(), "pad_errors": res.pad_errors[:200], "pad_net_errors": res.pad_net_errors[:200],
        "tracks_missing": [str(x) for x in res.tracks_missing[:200]], "arcs_missing": [str(x) for x in res.arcs_missing[:200]],
        "vias_missing": [str(x) for x in res.vias_missing[:200]], "polygons": res.polygons,
        "pad_shapes_missing": [str(x) for x in res.shapes_missing[:200]],
        "drawings_missing": [str(x) for x in res.drawings_missing[:200]], "own_copper_shorts": len(res.own_shorts),
        "violations": dict(res.violations), "drc": res.drc_details}, indent=1), encoding="utf-8")
    return res
