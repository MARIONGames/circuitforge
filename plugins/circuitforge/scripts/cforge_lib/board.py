"""The tool-neutral board: loading, validation, electrical checks and design-rule checks."""
import json
import math
import os
import re

from . import footprints
from .common import ForgeError, read_text, write_text

LAYERS = ("top", "bottom")
INNER = ("in1", "in2")
PIN_TYPES = ("passive", "input", "output", "bidirectional", "power_in", "power_out", "open_collector", "no_connect")
PART_KEYS = {"ref", "value", "footprint", "x", "y", "rot", "side", "pins", "symbol", "spice", "mpn", "lcsc",
             "group", "note"}
TOP_KEYS = {"name", "board", "parts", "nets", "no_connect", "power_nets", "net_widths", "tracks", "vias", "labels", "rules", "sim", "note"}
BOARD_KEYS = {"width_mm", "height_mm", "layers", "outline", "planes", "thickness_mm"}
EPS = 1e-4


class Board:
    def __init__(self, data, rules, base_dir):
        self.name, self.data, self.rules, self.base_dir = data["name"], data, rules, base_dir
        self.width, self.height = float(data["board"]["width_mm"]), float(data["board"]["height_mm"])
        self.parts, self.nets = data["parts"], data["nets"]
        self.power_nets = set(data.get("power_nets", []))
        self.no_connect = set(data.get("no_connect", []))
        self.pin_net = {pin: net for net, pins in self.nets.items() for pin in pins}
        self.pads = []  # absolute pads with net and part
        for part in self.parts:
            self.pads += _place(part, self.pin_net)
        outline = data["board"].get("outline")
        self.shaped = bool(outline)
        self.outline = [(float(x), float(y)) for x, y in outline or
                        ((0, 0), (self.width, 0), (self.width, self.height), (0, self.height))]
        self.layers, self.thickness = data["board"].get("layers", 2), float(data["board"].get("thickness_mm", 1.6))
        # Inner layers are solid copper areas: {"in1": "GND"} or {"in2": [{"net": "3V3", "area": [[x, y], ...]}]}
        self.planes = []
        for layer, areas in sorted(data["board"].get("planes", {}).items()):
            for area in [{"net": areas}] if isinstance(areas, str) else areas:
                self.planes.append({"layer": layer, "net": area["net"], "whole": not area.get("area"),
                                    "area": [(float(x), float(y)) for x, y in area.get("area") or self.outline]})
        self.net_widths = data.get("net_widths", {})
        # Copper the designer placed by hand. Routers must keep it.
        self.fixed_tracks = [{"net": t["net"], "layer": t.get("layer", "top"), "x1": float(a[0]), "y1": float(a[1]),
                              "x2": float(b[0]), "y2": float(b[1]), "w": float(t["w"])}
                             for t in data.get("tracks", []) for a, b in zip(t["points"], t["points"][1:])]
        self.fixed_vias = [{"net": v["net"], "x": float(v["x"]), "y": float(v["y"]), "d": float(v.get("d", rules["via_mm"])),
                            "drill": float(v.get("drill", rules["via_drill_mm"]))} for v in data.get("vias", [])]
        # Text for the silkscreen: {"text": "USB", "x": 5, "y": 5, "size": 1, "side": "top"}
        self.labels = [{"text": str(l["text"]), "x": float(l["x"]), "y": float(l["y"]), "size": float(l.get("size", rules["text_mm"])),
                        "side": l.get("side", "top")} for l in data.get("labels", [])]
        self.silk = None  # worked out once by gerber.silkscreen
        self.tracks, self.vias, self.router = list(self.fixed_tracks), list(self.fixed_vias), None

    def net_width(self, net):
        return self.net_widths.get(net) or self.rules["power_track_mm" if net in self.power_nets else "track_mm"]

    @property
    def hole_gap(self):
        """Least distance from copper to a hole: a drill wanders more than etching does."""
        return max(self.rules["clearance_mm"], min(0.25, self.rules["annular_mm"] + self.rules["clearance_mm"]))

    def bare_hole(self, pad, grow=0.0):
        """An unplated hole as a pad, enlarged so that the normal clearance around it keeps the hole gap."""
        w, h = pad["slot"] or (pad["drill"], pad["drill"])
        grow += self.hole_gap - self.rules["clearance_mm"]
        return dict(pad, shape="oval", w=w + 2 * grow, h=h + 2 * grow)

    def edge_gap(self, shape):
        """Distance from copper to the board edge; negative when it crosses the edge or lies outside."""
        if not self.shaped:
            x0, y0, x1, y1 = _box(shape)
            return min(x0, y0, self.width - x1, self.height - y1)
        if not in_polygon(shape[0][0], self.outline):
            return -1.0
        x0, y0, x1, y1 = _box(shape)
        best = float("inf")
        for a, b in zip(self.outline, self.outline[1:] + self.outline[:1]):
            away = max(min(a[0], b[0]) - x1, x0 - max(a[0], b[0]), min(a[1], b[1]) - y1, y0 - max(a[1], b[1]))
            if away < best:
                best = min(best, distance(shape, ([a, b], 0.0)))
        return best

    def layout_file(self, out_dir):
        return os.path.join(out_dir, self.name + ".layout.json")

    def save_layout(self, out_dir):
        text = json.dumps({"router": self.router, "tracks": self.tracks, "vias": self.vias}, indent=1)
        return write_text(self.layout_file(out_dir), text)

    def load_layout(self, out_dir):
        path = self.layout_file(out_dir)
        if not os.path.isfile(path):
            raise ForgeError("%s has not been routed yet" % self.name, "Run: pcb route")
        stored = json.loads(read_text(path))
        self.router, self.tracks, self.vias = stored["router"], stored["tracks"], stored["vias"]


def _place(part, pin_net):
    """Turn a part's footprint pads into absolute pads."""
    bottom, turn = part["side"] == "bottom", math.radians(part["rot"])
    cos, sin = round(math.cos(turn)), round(math.sin(turn))
    placed = []
    for pad in part["shape"]["pads"]:
        x, y = (-pad["x"] if bottom else pad["x"]), pad["y"]
        w, h = (pad["w"], pad["h"]) if part["rot"] % 180 == 0 else (pad["h"], pad["w"])
        pin = "%s.%s" % (part["ref"], pad["number"])
        placed.append({"ref": part["ref"], "number": pad["number"], "pin": pin, "net": pin_net.get(pin),
                       "x": part["x"] + x * cos + y * sin, "y": part["y"] - x * sin + y * cos, "w": w, "h": h,
                       "shape": pad["shape"], "drill": pad["drill"], "plated": pad["plated"],
                       "slot": (pad["slot"] if part["rot"] % 180 == 0 else pad["slot"][::-1]) if pad.get("slot") else None,
                       "layers": list(LAYERS) if pad["drill"] else [part["side"]]})
    return placed


def body_box(part):
    x0, y0, x1, y1 = part["shape"]["body"]
    turn = math.radians(part["rot"])
    cos, sin = round(math.cos(turn)), round(math.sin(turn))
    corners = [((-x if part["side"] == "bottom" else x), y) for x in (x0, x1) for y in (y0, y1)]
    xs = [part["x"] + x * cos + y * sin for x, y in corners]
    ys = [part["y"] - x * sin + y * cos for x, y in corners]
    return min(xs), min(ys), max(xs), max(ys)


def load(path, settings):
    """Read and validate a board file. Every problem is reported at once."""
    try:
        data = json.loads(read_text(path))
    except ValueError as exc:
        raise ForgeError("%s is not valid JSON: %s" % (path, exc))
    base = os.path.dirname(os.path.abspath(path))
    problems = ["missing or empty %r" % k for k in ("name", "board", "parts", "nets") if not data.get(k)]
    problems += ["unknown key %r" % k for k in data if k not in TOP_KEYS]
    if problems:
        raise ForgeError("%s: %s" % (path, "; ".join(problems)))
    if not re.match(r"^[\w-]+$", data["name"]):
        problems.append("name may use letters, digits, - and _ only")
    if not all(isinstance(data["board"].get(k), (int, float)) and 3 <= data["board"][k] <= 500
               for k in ("width_mm", "height_mm")):
        problems.append("board needs width_mm and height_mm between 3 and 500")
    problems += ["unknown board key %r" % k for k in data["board"] if k not in BOARD_KEYS]
    problems += _shape_problems(data["board"], data["nets"])
    pcb = {k: v for k, v in settings["pcb"].items()}
    for key, value in data.get("rules", {}).items():
        if key not in pcb or not isinstance(value, type(pcb[key])) and not (
                isinstance(value, (int, float)) and isinstance(pcb[key], (int, float))):
            problems.append("unknown or invalid rule %r" % key)
        else:
            pcb[key] = value
    pins = set()
    for part in data["parts"]:
        ref = str(part.get("ref", ""))
        unknown = set(part) - PART_KEYS
        if not re.match(r"^[A-Z]+[0-9]+$", ref):
            problems.append("part reference %r should look like R1" % ref)
        if any(p.startswith(ref + ".") for p in pins):
            problems.append("%s is used twice" % ref)
        if unknown:
            problems.append("%s: unknown keys %s" % (ref, ", ".join(sorted(unknown))))
        if not all(isinstance(part.get(k), (int, float)) for k in ("x", "y")):
            problems.append("%s: needs x and y in mm" % ref)
        part["rot"] = part.get("rot", 0) % 360 if isinstance(part.get("rot", 0), (int, float)) else -1
        part.setdefault("side", "top")
        part.setdefault("value", "")
        if part["rot"] not in (0, 90, 180, 270):
            problems.append("%s: rot must be 0, 90, 180 or 270" % ref)
        if part["side"] not in LAYERS:
            problems.append("%s: side must be top or bottom" % ref)
        try:
            part["shape"] = footprints.get(str(part.get("footprint", "")), base)
        except ForgeError as exc:
            problems.append("%s: %s. %s" % (ref, exc, exc.hint))
            continue
        mine = {p["number"] for p in part["shape"]["pads"] if p["number"]}
        pins |= {"%s.%s" % (ref, n) for n in mine}
        for number, text in part.get("pins", {}).items():
            kind = text.partition(":")[2] or "passive"
            if number not in mine:
                problems.append("%s: pin %s is named but the footprint has no such pad" % (ref, number))
            if kind not in PIN_TYPES:
                problems.append("%s.%s: pin type must be one of %s" % (ref, number, ", ".join(PIN_TYPES)))
    seen = {}
    for net, members in data["nets"].items():
        if not re.match(r"^[A-Za-z0-9_+./~-]+$", net):
            problems.append("net name %r has unsupported characters" % net)
        for pin in members:
            if pin not in pins:
                problems.append("net %s uses %s, which does not exist" % (net, pin))
            if pin in seen:
                problems.append("%s is in both %s and %s" % (pin, seen[pin], net))
            seen[pin] = net
    loose = set(data.get("no_connect", []))
    problems += ["no_connect lists %s, which does not exist" % p for p in sorted(loose - pins)]
    problems += ["%s is in a net and in no_connect" % p for p in sorted(loose & set(seen))]
    problems += ["%s is not in any net (add it to a net or to no_connect)" % p
                 for p in sorted(pins - set(seen) - loose)]
    problems += ["power net %s does not exist" % n for n in data.get("power_nets", []) if n not in data["nets"]]
    problems += ["net_widths: %s needs an existing net and a width in mm" % n for n, w in data.get("net_widths", {}).items()
                 if n not in data["nets"] or not _is_size(w)]
    for index, track in enumerate(data.get("tracks", [])):
        if (track.get("net") not in data["nets"] or track.get("layer", "top") not in LAYERS or not _is_size(track.get("w"))
                or not _is_points(track.get("points"), 2)):
            problems.append("tracks[%d] needs net, layer (top or bottom), w and at least two points" % index)
    for index, via in enumerate(data.get("vias", [])):
        if via.get("net") not in data["nets"] or not all(isinstance(via.get(k), (int, float)) for k in ("x", "y")):
            problems.append("vias[%d] needs net, x and y" % index)
    for index, label in enumerate(data.get("labels", [])):
        if not label.get("text") or label.get("side", "top") not in LAYERS or not _is_size(label.get("size", 1)) or not all(
                isinstance(label.get(k), (int, float)) for k in ("x", "y")):
            problems.append("labels[%d] needs text, x and y, and may have size and side" % index)
    if problems:
        raise ForgeError("%s has %d problem(s):\n  %s" % (path, len(problems), "\n  ".join(problems)))
    return Board(data, pcb, base)


def _is_size(value):
    return isinstance(value, (int, float)) and 0 < value < 50


def _is_points(points, least):
    return (isinstance(points, list) and len(points) >= least
            and all(isinstance(p, list) and len(p) == 2 and all(isinstance(v, (int, float)) for v in p) for p in points))


def _shape_problems(shape, nets):
    """Mistakes in the outline, the layer count and the inner planes."""
    problems, planes = [], shape.get("planes", {})
    outline = shape.get("outline")
    if outline is not None:
        if not _is_points(outline, 3):
            return ["board outline needs at least three [x, y] points"]
        if any(not (-EPS <= x <= shape["width_mm"] + EPS and -EPS <= y <= shape["height_mm"] + EPS) for x, y in outline):
            problems.append("the outline must stay inside width_mm x height_mm")
        if _crosses_itself(outline):
            problems.append("the outline crosses itself")
    if shape.get("layers", 2) not in (2, 4):
        problems.append("boards have 2 or 4 layers")
    if shape.get("layers", 2) == 4 and set(planes) != set(INNER):
        problems.append('a four-layer board needs "planes" for in1 and in2')
    if shape.get("layers", 2) == 2 and planes:
        problems.append('"planes" needs "layers": 4')
    for layer, areas in planes.items():
        areas = [{"net": areas}] if isinstance(areas, str) else areas
        if not isinstance(areas, list) or not all(isinstance(a, dict) for a in areas):
            problems.append("plane %s must be a net name or a list of areas" % layer)
            continue
        problems += ["plane %s uses net %s, which does not exist" % (layer, a.get("net")) for a in areas if a.get("net") not in nets]
        problems += ["plane %s: each of several areas needs at least three points" % layer for a in areas
                     if (len(areas) > 1 or "area" in a) and not _is_points(a.get("area"), 3)]
    return problems


def _crosses_itself(points):
    edges = list(zip(points, points[1:] + points[:1]))
    for i, (a, b) in enumerate(edges):
        for j in range(i + 2, len(edges)):
            c, d = edges[j]
            if (i or j != len(edges) - 1) and _cross(a, b, c) * _cross(a, b, d) < 0 and _cross(c, d, a) * _cross(c, d, b) < 0:
                return True
    return False


def pin_info(part, number):
    """(name, electrical type) of a pin."""
    text = part.get("pins", {}).get(number, "")
    name, _, kind = text.partition(":")
    return name or number, kind or "passive"


def check_circuit(board):
    """Electrical checks that need no layout."""
    issues, parts = [], {p["ref"]: p for p in board.parts}
    for net, pins in board.nets.items():
        kinds = {}
        for pin in pins:
            ref, number = pin.split(".", 1)
            kinds.setdefault(pin_info(parts[ref], number)[1], []).append(pin)
        drivers = kinds.get("output", []) + kinds.get("power_out", [])
        if len(pins) < 2:
            issues.append(_issue("error", "net %s connects only %s" % (net, ", ".join(pins) or "nothing")))
        if len(drivers) > 1:
            issues.append(_issue("error", "outputs fight on net %s: %s" % (net, ", ".join(drivers))))
        if kinds.get("no_connect"):
            issues.append(_issue("error", "%s must stay unconnected but is on %s" % (kinds["no_connect"][0], net)))
        if kinds.get("power_in") and not kinds.get("power_out") and net not in board.power_nets:
            issues.append(_issue("error", "net %s powers %s but nothing supplies it (list it in power_nets if it "
                                          "comes from a connector)" % (net, kinds["power_in"][0])))
        if kinds.get("input") and set(kinds) == {"input"}:
            issues.append(_issue("error", "net %s has only inputs, so nothing drives it" % net))
    for part in board.parts:
        for pad in part["shape"]["pads"]:
            pin = "%s.%s" % (part["ref"], pad["number"])
            if pin in board.no_connect and pin_info(part, pad["number"])[1] in ("input", "power_in"):
                issues.append(_issue("error", "%s is an input or supply pin left unconnected" % pin))
    return issues


def _issue(level, text, x=None, y=None):
    return {"level": level, "text": text, "x": x, "y": y}


# --- geometry -------------------------------------------------------------------------------------

def pad_shape(pad):
    """(points, radius): a convex outline grown by a radius."""
    x, y, w, h = pad["x"], pad["y"], pad["w"], pad["h"]
    if pad["shape"] == "round" or pad["shape"] == "oval":
        if abs(w - h) < 1e-9:
            return [(x, y)], w / 2
        if w > h:
            return [(x - (w - h) / 2, y), (x + (w - h) / 2, y)], h / 2
        return [(x, y - (h - w) / 2), (x, y + (h - w) / 2)], w / 2
    return [(x - w / 2, y - h / 2), (x + w / 2, y - h / 2), (x + w / 2, y + h / 2), (x - w / 2, y + h / 2)], 0.0


def _point_segment(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = dx * dx + dy * dy
    t = 0.0 if length == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / length))
    return math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy)


def _cross(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _inside(p, polygon):
    if len(polygon) < 3:
        return False
    signs = [_cross(a, b, p) for a, b in zip(polygon, polygon[1:] + polygon[:1])]
    return all(s >= 0 for s in signs) or all(s <= 0 for s in signs)


def in_polygon(p, polygon):
    """Even-odd test, for outlines that need not be convex."""
    x, y = p
    inside = False
    for (ax, ay), (bx, by) in zip(polygon, polygon[1:] + polygon[:1]):
        if (ay > y) != (by > y) and x < ax + (bx - ax) * (y - ay) / (by - ay):
            inside = not inside
    return inside


def inset(polygon, amount):
    """The polygon with every edge moved inwards. Meant for amounts much smaller than the board's features."""
    if sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(polygon, polygon[1:] + polygon[:1])) < 0:
        polygon = polygon[::-1]
    moved = []
    for before, here, after in zip(polygon[-1:] + polygon[:-1], polygon, polygon[1:] + polygon[:1]):
        (ax, ay), (bx, by) = [((q[0] - p[0]) / math.dist(p, q), (q[1] - p[1]) / math.dist(p, q))
                              for p, q in ((before, here), (here, after))]
        lean = max(0.25, 1 + ax * bx + ay * by)  # a very sharp corner would otherwise shoot away
        moved.append((here[0] - amount * (ay + by) / lean, here[1] + amount * (ax + bx) / lean))
    return moved


def _edges(points):
    if len(points) == 1:
        return [(points[0], points[0])]
    if len(points) == 2:
        return [(points[0], points[1])]
    return list(zip(points, points[1:] + points[:1]))


def distance(one, two):
    """Gap between two shapes; zero or negative when they touch."""
    (p, r), (q, s) = one, two
    if _inside(p[0], q) or _inside(q[0], p):
        return -(r + s) - 1e-6
    best = float("inf")
    for a, b in _edges(p):
        for c, d in _edges(q):
            if a != b and c != d and _cross(a, b, c) * _cross(a, b, d) < 0 and _cross(c, d, a) * _cross(c, d, b) < 0:
                return -(r + s) - 1e-6
            best = min(best, _point_segment(a, c, d), _point_segment(b, c, d),
                       _point_segment(c, a, b), _point_segment(d, a, b))
    return best - r - s


def point_gap(shape, x, y):
    """Fast distance() from a pad, track or via shape to a point. Rectangles here are always axis-aligned."""
    points, radius = shape
    if len(points) == 4:
        x0, y0 = points[0]
        x1, y1 = points[2]
        dx = x0 - x if x < x0 else x - x1 if x > x1 else 0.0
        dy = y0 - y if y < y0 else y - y1 if y > y1 else 0.0
        return math.sqrt(dx * dx + dy * dy) - radius
    ax, ay = points[0]
    if len(points) == 2:
        dx, dy = points[1][0] - ax, points[1][1] - ay
        length = dx * dx + dy * dy
        if length:
            t = ((x - ax) * dx + (y - ay) * dy) / length
            t = 0.0 if t < 0 else 1.0 if t > 1 else t
            ax, ay = ax + t * dx, ay + t * dy
    return math.sqrt((x - ax) ** 2 + (y - ay) ** 2) - radius


def copper(board):
    """All copper as dictionaries with net, layers, shape and a label."""
    items = [{"net": p["net"] or "(%s)" % p["pin"], "layers": p["layers"], "shape": pad_shape(p), "what": "pad " + p["pin"],
              "pad": p} for p in board.pads if p["plated"]]
    items += [{"net": t["net"], "layers": [t["layer"]], "what": "track",
               "shape": ([(t["x1"], t["y1"]), (t["x2"], t["y2"])], t["w"] / 2)} for t in board.tracks]
    items += [{"net": v["net"], "layers": list(LAYERS), "shape": ([(v["x"], v["y"])], v["d"] / 2), "what": "via"}
              for v in board.vias]
    return items


def _box(shape, grow=0.0):
    points, radius = shape
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    grow += radius
    return min(xs) - grow, min(ys) - grow, max(xs) + grow, max(ys) + grow


def _near_pairs(items, reach):
    """Pairs of items whose boxes come within `reach`, using coarse buckets."""
    buckets, size = {}, 4.0
    for index, item in enumerate(items):
        x0, y0, x1, y1 = _box(item["shape"], reach / 2 + 0.01)
        for i in range(int(x0 // size), int(x1 // size) + 1):
            for j in range(int(y0 // size), int(y1 // size) + 1):
                buckets.setdefault((i, j), []).append(index)
    pairs = set()
    for members in buckets.values():
        for k, a in enumerate(members):
            pairs.update((a, b) for b in members[k + 1:])
    return pairs


class Groups:
    """Which items are joined to each other."""

    def __init__(self, count):
        self.parent = list(range(count))

    def root(self, i):
        while self.parent[i] != i:
            self.parent[i] = self.parent[self.parent[i]]
            i = self.parent[i]
        return i

    def join(self, a, b):
        self.parent[self.root(a)] = self.root(b)


PLANE_STEP, PLANE_MIN = 0.1, 0.2  # raster step, and the narrowest plane copper that counts as a connection


def plane_groups(board, plane, items):
    """Groups of item indexes that one inner plane really joins, after every hole has cut into it."""
    step, half = PLANE_STEP, PLANE_MIN / 2
    columns, rows = int(board.width / step) + 2, int(board.height / step) + 2
    grid = [bytearray(columns) for _ in range(rows)]
    for j, row in enumerate(grid):
        y, cuts = j * step + 1e-6, []
        for (ax, ay), (bx, by) in zip(plane["area"], plane["area"][1:] + plane["area"][:1]):
            if (ay > y) != (by > y):
                cuts.append(ax + (bx - ax) * (y - ay) / (by - ay))
        cuts.sort()
        for x0, x1 in zip(cuts[::2], cuts[1::2]):
            i0, i1 = max(0, math.ceil(x0 / step)), min(columns - 1, int(x1 / step))
            if i1 >= i0:
                row[i0:i1 + 1] = b"\x01" * (i1 - i0 + 1)

    def clear(shape, reach):
        points, radius = shape
        x0, y0, x1, y1 = _box(shape, reach)
        for j in range(max(0, int(y0 / step)), min(rows - 1, int(y1 / step) + 1) + 1):
            for i in range(max(0, int(x0 / step)), min(columns - 1, int(x1 / step) + 1) + 1):
                if grid[j][i] and point_gap((points, radius), i * step, j * step) < reach:
                    grid[j][i] = 0
    for a, b in zip(board.outline, board.outline[1:] + board.outline[:1]):
        clear(([a, b], 0.0), board.rules["edge_clearance_mm"] + half)
    mine = []
    for index, item in enumerate(items):
        if len(item["layers"]) == 2:  # vias and plated holes reach the inner layers
            if item["net"] == plane["net"]:
                mine.append(index)
            else:
                clear(item["shape"], board.rules["clearance_mm"] + half)
    for pad in (p for p in board.pads if not p["plated"]):
        clear(pad_shape(board.bare_hole(pad)), board.rules["clearance_mm"] + half)
    runs, starts = [], []
    for row in grid:
        starts.append(len(runs))
        runs += [(m.start(), m.end()) for m in re.finditer(b"\x01+", bytes(row))]
    starts.append(len(runs))
    joined = Groups(len(runs))
    for j in range(rows - 1):
        a, b = starts[j], starts[j + 1]
        while a < starts[j + 1] and b < starts[j + 2]:
            if runs[a][0] < runs[b][1] and runs[b][0] < runs[a][1]:
                joined.join(a, b)
            if runs[a][1] < runs[b][1]:
                a += 1
            else:
                b += 1
    found = {}
    for index in mine:
        x0, y0, x1, y1 = _box(items[index]["shape"])
        spots = [(x0, y0, x1, y1)]
        if "pad" in items[index]:  # plated holes join through four bridges, so look at the outer end of each
            x, y, far = items[index]["pad"]["x"], items[index]["pad"]["y"], 0.4
            spots = [(x0 - far, y, x0 - far, y), (x1 + far, y, x1 + far, y), (x, y0 - far, x, y0 - far), (x, y1 + far, x, y1 + far)]
        touched = set()
        for x0, y0, x1, y1 in spots:
            for j in range(max(0, int(y0 / step)), min(rows - 1, int(y1 / step) + 1) + 1):
                for k in range(starts[j], starts[j + 1]):
                    if runs[k][0] * step <= x1 + step and (runs[k][1] - 1) * step >= x0 - step:
                        touched.add(joined.root(k))
        for piece in touched:
            found.setdefault(piece, []).append(index)
    return list(found.values())


def connections(board, items):
    """Join all copper of the same net that touches, directly or through an inner plane."""
    groups = Groups(len(items))
    for a, b in _near_pairs(items, 0.0):
        one, two = items[a], items[b]
        if one["net"] == two["net"] and set(one["layers"]) & set(two["layers"]) and distance(one["shape"], two["shape"]) <= EPS:
            groups.join(a, b)
    for plane in board.planes:
        for members in plane_groups(board, plane, items):
            for other in members[1:]:
                groups.join(members[0], other)
    return groups


def open_nets(board, items=None, root=None):
    """Nets whose pads are not all joined yet, each with its separate groups of pads."""
    if items is None:
        items = copper(board)
        root = connections(board, items).root
    found = {net: {} for net in board.nets}
    for index, item in enumerate(items):
        if "pad" in item and item["net"] in found:
            found[item["net"]].setdefault(root(index), []).append(item["pad"]["pin"])
    return {net: list(groups.values()) for net, groups in found.items() if len(groups) > 1}


def check_layout(board):
    """Design-rule check on the real geometry. Trusts nothing the router reported."""
    rules, issues, items = board.rules, [], copper(board)
    root = connections(board, items).root
    for a, b in _near_pairs(items, rules["clearance_mm"]):
        one, two = items[a], items[b]
        if not set(one["layers"]) & set(two["layers"]):
            continue
        if one["net"] == two["net"]:
            continue
        gap = distance(one["shape"], two["shape"])
        if gap < rules["clearance_mm"] - EPS:
            x, y = one["shape"][0][0]
            issues.append(_issue("error", "%s (%s) and %s (%s) are %s apart; the rule is %.2f mm" % (
                one["what"], one["net"], two["what"], two["net"],
                "touching, 0.00 mm" if gap <= 0 else "%.3f mm" % gap, rules["clearance_mm"]), x, y))
    for net, groups in open_nets(board, items, root).items():
        issues.append(_issue("error", "net %s is not fully connected: %s" % (
            net, " | ".join(",".join(sorted(set(g))) for g in groups))))
    edge = rules["edge_clearance_mm"]
    for item in items:
        x0, y0, x1, y1 = _box(item["shape"])
        gap = board.edge_gap(item["shape"])
        if gap < edge - EPS:
            issues.append(_issue("error", "%s (%s) is %.2f mm from the board edge; the rule is %.2f mm" % (
                item["what"], item["net"], gap, edge), (x0 + x1) / 2, (y0 + y1) / 2))
    for track in board.tracks:
        least = max(rules["track_mm"], board.net_widths.get(track["net"], 0))
        if track["w"] < least - EPS:
            issues.append(_issue("error", "track on %s is only %.3f mm wide; the rule is %.2f mm" % (
                track["net"], track["w"], least), track["x1"], track["y1"]))
    for i, one in enumerate(board.planes):
        for two in board.planes[i + 1:]:
            if one["layer"] == two["layer"] and _areas_gap(one["area"], two["area"]) < rules["clearance_mm"] - EPS:
                issues.append(_issue("error", "the %s and %s areas on %s are too close or overlap" % (
                    one["net"], two["net"], one["layer"]), *two["area"][0]))
    issues += _check_holes(board) + _check_bodies(board)
    return issues


def _areas_gap(one, two):
    if in_polygon(one[0], two) or in_polygon(two[0], one):
        return -1.0
    return min(distance(([a, b], 0.0), ([c, d], 0.0)) for a, b in zip(one, one[1:] + one[:1]) for c, d in zip(two, two[1:] + two[:1]))


def _check_holes(board):
    issues, ring = [], board.rules["annular_mm"]
    holes = [(p["x"], p["y"], p["drill"], "pad " + p["pin"], p) for p in board.pads if p["drill"]]
    holes += [(v["x"], v["y"], v["drill"], "via on " + v["net"], None) for v in board.vias]
    for x, y, drill, what, pad in holes:
        slot = pad and pad["slot"] or (drill, drill)
        if pad and pad["plated"] and min(pad["w"] - slot[0], pad["h"] - slot[1]) / 2 < ring - EPS:
            issues.append(_issue("error", "%s leaves too little copper around its hole" % what, x, y))
    for via in board.vias:
        if (via["d"] - via["drill"]) / 2 < ring - EPS:
            issues.append(_issue("error", "via on %s leaves too little copper around its hole" % via["net"], via["x"], via["y"]))
    for i, (x, y, d, what, _) in enumerate(holes):
        for x2, y2, d2, other, _ in holes[i + 1:]:
            if math.hypot(x - x2, y - y2) - (d + d2) / 2 < 0.25 - EPS:
                issues.append(_issue("error", "holes of %s and %s are too close" % (what, other), x, y))
    for pad in (p for p in board.pads if not p["plated"]):
        for item in copper(board):
            if distance(pad_shape(board.bare_hole(pad)), item["shape"]) < board.rules["clearance_mm"] - EPS:
                issues.append(_issue("error", "%s (%s) is closer than %.2f mm to the unplated hole of %s" % (
                    item["what"], item["net"], board.hole_gap, pad["ref"]), pad["x"], pad["y"]))
    return issues


def _check_bodies(board):
    issues, boxes = [], []
    for part in board.parts:
        x0, y0, x1, y1 = body_box(part)
        for pad in (p for p in board.pads if p["ref"] == part["ref"]):
            x0, y0 = min(x0, pad["x"] - pad["w"] / 2), min(y0, pad["y"] - pad["h"] / 2)
            x1, y1 = max(x1, pad["x"] + pad["w"] / 2), max(y1, pad["y"] + pad["h"] / 2)
        boxes.append((part, x0, y0, x1, y1, any(p["drill"] for p in part["shape"]["pads"])))
        if board.edge_gap(([(part["x"], part["y"])], 0.0)) < 0:
            issues.append(_issue("error", "%s is outside the board" % part["ref"], part["x"], part["y"]))
    for i, (a, ax0, ay0, ax1, ay1, _) in enumerate(boxes):
        for b, bx0, by0, bx1, by1, _ in boxes[i + 1:]:
            if a["side"] == b["side"] and min(ax1, bx1) - max(ax0, bx0) > EPS and min(ay1, by1) - max(ay0, by0) > EPS:
                issues.append(_issue("error", "%s and %s overlap" % (a["ref"], b["ref"]), a["x"], a["y"]))
    return issues
