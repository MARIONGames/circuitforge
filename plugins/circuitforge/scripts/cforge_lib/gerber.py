"""Factory files written directly: Gerber X2 layers, Excellon drills, parts list and placement list."""
import csv
import io
import math
import os
import re
import struct
import zipfile
import zlib

from . import __version__
from .board import INNER, LAYERS, body_box, distance, in_polygon, inset, pad_shape, point_gap
from .common import write_text

MASK_GROW, SILK_WIDTH = 0.05, 0.15
THERMAL_GAP, SPOKE = 0.3, 0.4

# Stroke font on a 4 x 6 grid, y down. Strokes are separated by spaces, points are digit pairs.
FONT = {
    "0": "0040460600 0640", "1": "112026 0646", "2": "0110304142060646", "3": "00402243453616 05 0516", "4": "3036 300444",
    "5": "400003334345361605", "6": "4010010516364533 0313 1333", "7": "004016", "8": "1030414232120110 1203051636454332",
    "9": "0516364541301001021343", "A": "0602204246 0444", "B": "0006364544330300 0030414233", "C": "4130100105163645",
    "D": "0006264442200000", "E": "40000646 0333", "F": "400006 0333", "G": "41301001051636454323", "H": "0006 4046 0343",
    "I": "1030 2026 1636", "J": "4045361605", "K": "0006 4003 0346", "L": "000646", "M": "0600234046", "N": "06004640",
    "O": "103041453616050110", "P": "06003041423303", "Q": "103041453616050110 2446", "R": "06003041423303 2346",
    "S": "413010010213334445361605", "T": "0040 2026", "U": "000516364540", "V": "002640", "W": "0016233640",
    "X": "0046 4006", "Y": "002340 2326", "Z": "00400646", "+": "2125 0343", "-": "0343", "_": "0646", ".": "2526",
}


def text_strokes(text, x, y, size=1.0):
    """Lines for `text` centred on (x, y)."""
    scale = size / 6.0
    advance = 5.6 * scale
    left = x - (len(text) * advance - 1.6 * scale) / 2
    lines = []
    for index, letter in enumerate(text.upper()):
        for stroke in FONT.get(letter, "").split():
            points = [(left + index * advance + int(stroke[i]) * scale, y + (int(stroke[i + 1]) - 3) * scale)
                      for i in range(0, len(stroke), 2)]
            lines += [a + b for a, b in zip(points, points[1:])]
    return lines


CROWDED = 1000


def text_spot(board, part, taken):
    """Pick a free place for the reference text: above, below, right or left of the part. None when all are crowded."""
    x0, y0, x1, y1 = body_box(part)
    for pad in (p for p in board.pads if p["ref"] == part["ref"]):
        x0, y0 = min(x0, pad["x"] - pad["w"] / 2), min(y0, pad["y"] - pad["h"] / 2)
        x1, y1 = max(x1, pad["x"] + pad["w"] / 2), max(y1, pad["y"] + pad["h"] / 2)
    size = board.rules["text_mm"]
    wide, gap = len(part["ref"]) * size * 0.93, 0.35
    middle = (x0 + x1) / 2, (y0 + y1) / 2
    spots = [(middle[0], y0 - gap - size / 2), (middle[0], y1 + gap + size / 2),
             (x1 + gap + wide / 2, middle[1]), (x0 - gap - wide / 2, middle[1]), middle]
    best = None
    for order, (x, y) in enumerate(spots):
        box = (x - wide / 2 - 0.1, y - size / 2 - 0.1, x + wide / 2 + 0.1, y + size / 2 + 0.1)
        # Printing over a part's body only hides the text later; over a pad or other text it is unreadable.
        hits = sum(weight for *other, weight in taken if min(box[2], other[2]) > max(box[0], other[0])
                   and min(box[3], other[3]) > max(box[1], other[1]))
        if board.edge_gap(([(box[0], box[1]), (box[2], box[1]), (box[2], box[3]), (box[0], box[3])], 0.0)) < 0.2:
            hits += CROWDED
        if best is None or hits < best[0]:
            best = (hits, order, (x, y), box)
    if best[0] >= CROWDED:
        return None
    taken.append(best[3] + (CROWDED,))
    return best[2]


def silkscreen(board):
    """Return {side: {'outline': [(x1, y1, x2, y2)], 'texts': [(ref, x, y)], 'labels': [label]}}."""
    if board.silk:
        return board.silk
    result = {side: {"outline": [], "texts": [], "labels": [l for l in board.labels if l["side"] == side]} for side in LAYERS}
    for side in LAYERS:
        taken = [(p["x"] - p["w"] / 2, p["y"] - p["h"] / 2, p["x"] + p["w"] / 2, p["y"] + p["h"] / 2, CROWDED)
                 for p in board.pads if side in p["layers"]]
        for label in result[side]["labels"]:
            wide = len(label["text"]) * label["size"] * 0.93 / 2
            taken.append((label["x"] - wide, label["y"] - label["size"] / 2, label["x"] + wide, label["y"] + label["size"] / 2, CROWDED))
        mine = [p for p in board.parts if p["side"] == side]
        taken += [body_box(p) + (1,) for p in mine]
        for part in mine:
            if any(p["number"] for p in part["shape"]["pads"]):
                spot = text_spot(board, part, taken)
                if spot:
                    result[side]["texts"].append((part["ref"],) + spot)
        words = [(l["text"], l["x"], l["y"], l["size"]) for l in result[side]["labels"]]
        words += [(ref, x, y, board.rules["text_mm"]) for ref, x, y in result[side]["texts"]]
        words = [([(x - half, y), (x + half, y)], size / 2) for x, y, size, half in
                 ((x, y, size, len(text) * size * 0.93 / 2) for text, x, y, size in words)]
        for part in mine:
            x0, y0, x1, y1 = body_box(part)
            for a, b in (((x0, y0), (x1, y0)), ((x1, y0), (x1, y1)), ((x1, y1), (x0, y1)), ((x0, y1), (x0, y0))):
                result[side]["outline"] += _clear_of_pads(board, side, a, b, words)
            first = next((p for p in board.pads if p["ref"] == part["ref"] and p["number"] == "1"), None)
            polar = re.match(r"^(D|LED)\d", part["ref"])
            if first and (polar or len({p["number"] for p in part["shape"]["pads"]}) > 2):
                # A short bar beside pin 1. On diodes and LEDs pin 1 is the cathode, so the bar runs its full width.
                sideways = polar and abs(first["y"] - part["y"]) > abs(first["x"] - part["x"])
                size, across = (first["h"], first["w"]) if sideways else (first["w"], first["h"])
                half = across / 2 if polar else 0.15
                centre, middle = (first["y"], part["y"]) if sideways else (first["x"], part["x"])
                spot = centre + (-1 if centre <= middle else 1) * (size / 2 + 0.45)
                a, b = (((first["x"] - half, spot), (first["x"] + half, spot)) if sideways
                        else ((spot, first["y"] - half), (spot, first["y"] + half)))
                result[side]["outline"] += _clear_of_pads(board, side, a, b, words)
    board.silk = result
    return result


def _clear_of_pads(board, side, a, b, words=()):
    """Drop the pieces of a silkscreen line that would print on pads, through words or off the board."""
    length = max(abs(b[0] - a[0]), abs(b[1] - a[1]))
    steps = max(1, int(length / 0.1))
    margin = SILK_WIDTH / 2 + 0.1
    pads = [pad_shape(p) for p in board.pads if side in p["layers"]
            and min(a[0], b[0]) - margin < p["x"] + p["w"] / 2 and max(a[0], b[0]) + margin > p["x"] - p["w"] / 2
            and min(a[1], b[1]) - margin < p["y"] + p["h"] / 2 and max(a[1], b[1]) + margin > p["y"] - p["h"] / 2]
    pads += [w for w in words if distance(w, ([a, b], 0.0)) <= margin]
    inside = board.edge_gap(([a, b], 0.0)) > margin
    lines, start = [], None

    def at(i):
        return a[0] + (b[0] - a[0]) * i / steps, a[1] + (b[1] - a[1]) * i / steps
    for i in range(steps + 1):
        x, y = at(i)
        clear = ((inside or board.edge_gap(([(x, y)], 0.0)) > margin) and all(point_gap(p, x, y) > margin for p in pads))
        if clear and start is None:
            start = i
        if start is not None and (not clear or i == steps):
            stop = i if clear else i - 1
            if stop > start:
                lines.append(at(start) + at(stop))
            start = None
    return lines


class Gerber:
    def __init__(self, board, function, polarity="Positive"):
        self.height, self.apertures, self.body = board.height, {}, []
        self.function, self.polarity = function, polarity
        self.current = None

    def _xy(self, x, y):
        return "X%dY%d" % (round(x * 1e6), round((self.height - y) * 1e6))

    def use(self, *aperture):
        key = aperture[0] + "," + "X".join("%.4f" % v for v in aperture[1:])
        code = self.apertures.setdefault(key, len(self.apertures) + 10)
        if code != self.current:
            self.body.append("D%d*" % code)
            self.current = code

    def flash(self, pad, grow=0.0):
        w, h = pad["w"] + 2 * grow, pad["h"] + 2 * grow
        if pad["shape"] == "rect":
            self.use("R", w, h)
        elif abs(w - h) < 1e-9:
            self.use("C", w)
        else:
            self.use("O", w, h)
        self.body.append(self._xy(pad["x"], pad["y"]) + "D03*")

    def dot(self, x, y, size):
        self.use("C", size)
        self.body.append(self._xy(x, y) + "D03*")

    def line(self, x1, y1, x2, y2, width):
        self.use("C", width)
        self.body += [self._xy(x1, y1) + "D02*", self._xy(x2, y2) + "D01*"]

    def area(self, points):
        self.body += ["G36*", self._xy(*points[0]) + "D02*"]
        self.body += [self._xy(*p) + "D01*" for p in points[1:] + points[:1]] + ["G37*"]

    def dark(self, on):
        self.body.append("%%LP%s*%%" % ("D" if on else "C"))

    def text(self):
        head = ["%%TF.GenerationSoftware,CircuitForge,cforge,%s*%%" % __version__, "%%TF.FileFunction,%s*%%" % self.function,
                "%%TF.FilePolarity,%s*%%" % self.polarity, "%FSLAX46Y46*%", "%MOMM*%", "%LPD*%", "G01*"]
        table = ["%%ADD%d%s*%%" % (code, key) for key, code in self.apertures.items()]
        return "\n".join(head + table + self.body + ["M02*", ""])


def _trim(out, board):
    """Clear all copper outside the board and in the strip along its edge."""
    out.dark(False)
    w, h, outline = board.width, board.height, board.outline
    if board.shaped:
        # One contour: round the sheet, along a cut to the outline, round it, and back along the same cut.
        start = min(range(len(outline)), key=lambda i: outline[i][0])
        ring = outline[start:] + outline[:start + 1]
        if sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(ring, ring[1:])) > 0:
            ring = ring[::-1]
        cut = (-1.0, ring[0][1])
        out.area([cut, (-1.0, -1.0), (w + 1.0, -1.0), (w + 1.0, h + 1.0), (-1.0, h + 1.0), cut] + ring)
    for a, b in zip(outline, outline[1:] + outline[:1]):
        out.line(*a, *b, 2 * board.rules["edge_clearance_mm"])
    out.dark(True)


def _bridges(out, pad, area=None):
    """Join a pad to the copper around it with four narrow bridges, so it can still be soldered by hand."""
    out.dark(True)
    reach_x, reach_y = pad["w"] / 2 + THERMAL_GAP + SPOKE, pad["h"] / 2 + THERMAL_GAP + SPOKE
    for x, y in ((pad["x"] - reach_x, pad["y"]), (pad["x"] + reach_x, pad["y"]),
                 (pad["x"], pad["y"] - reach_y), (pad["x"], pad["y"] + reach_y)):
        if area is None or in_polygon((x, y), area):  # never bridge across to a neighbouring area
            out.line(pad["x"], pad["y"], x, y, SPOKE)


def _overlap(polygon, box):
    """The part of any polygon inside a convex one, whose corners run clockwise on screen."""
    for a, b in zip(box, box[1:] + box[:1]):
        def side(p, a=a, b=b):
            return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])
        kept = []
        for p, q in zip(polygon, polygon[1:] + polygon[:1]):
            here, there = side(p), side(q)
            if here >= 0:
                kept.append(p)
            if here * there < 0:
                t = here / (here - there)
                kept.append((p[0] + t * (q[0] - p[0]), p[1] + t * (q[1] - p[1])))
        polygon = kept
        if not polygon:
            break
    return polygon


def plane_layer(board, layer):
    """An inner layer: solid copper areas, cleared around every hole that belongs to another net."""
    out, gap = Gerber(board, "Copper,L%d,Inr" % (INNER.index(layer) + 2)), board.rules["clearance_mm"]
    planes = [p for p in board.planes if p["layer"] == layer]
    plated = [p for p in board.pads if p["drill"] and p["plated"]]

    def home(item):
        return next((p for p in planes if item["net"] == p["net"] and in_polygon((item["x"], item["y"]), p["area"])), None)
    for plane in planes:
        out.area(plane["area"])
    for pad in plated:
        if home(pad):
            out.dark(False)
            out.flash(pad, THERMAL_GAP)
            _bridges(out, pad, home(pad)["area"])
    _trim(out, board)
    out.dark(False)
    for item in plated + board.vias:
        # Something joined to one area may still reach into its neighbour, which then has to give way.
        w, h = (item["w"], item["h"]) if "w" in item else (item["d"], item["d"])
        for plane in planes if home(item) else ():
            if plane["net"] != item["net"]:
                corners = [(item["x"] + (w / 2 + gap) * math.cos(k * math.pi / 8) * 1.42, item["y"] + (h / 2 + gap) * math.sin(k * math.pi / 8) * 1.42)
                           for k in range(16)]
                bite = _overlap(plane["area"], corners)
                if len(bite) > 2:
                    out.area(bite)
    for pad in plated:
        if not home(pad):
            out.flash(pad, gap)
    for pad in (p for p in board.pads if not p["plated"]):
        out.flash(board.bare_hole(pad, gap))
    for via in board.vias:
        if not home(via):
            out.dot(via["x"], via["y"], via["d"] + 2 * gap)
    out.dark(True)
    for pad in plated:
        out.flash(pad)
    for via in board.vias:
        out.dot(via["x"], via["y"], via["d"])
    return out.text()


def copper_layer(board, side):
    out = Gerber(board, "Copper," + ("L1,Top" if side == "top" else "L%d,Bot" % board.layers))
    pads = [p for p in board.pads if side in p["layers"]]
    tracks = [t for t in board.tracks if t["layer"] == side]
    pour, gap = board.rules["pour_net"], board.rules["clearance_mm"]
    if pour in board.nets:
        # The pour is painted first, then cleared around everything on another net, then the copper goes on top.
        out.area(board.outline)
        mine = [p for p in pads if p["net"] == pour]
        out.dark(False)
        for pad in mine:
            out.flash(pad, THERMAL_GAP)
        for pad in mine:
            _bridges(out, pad)
        _trim(out, board)
        out.dark(False)
        for pad in (p for p in pads if p["net"] != pour):
            out.flash(pad if pad["plated"] else board.bare_hole(pad), gap)
        for track in (t for t in tracks if t["net"] != pour):
            out.line(track["x1"], track["y1"], track["x2"], track["y2"], track["w"] + 2 * gap)
        for via in (v for v in board.vias if v["net"] != pour):
            out.dot(via["x"], via["y"], via["d"] + 2 * gap)
        out.dark(True)
    for track in tracks:
        out.line(track["x1"], track["y1"], track["x2"], track["y2"], track["w"])
    for pad in (p for p in pads if p["plated"]):
        out.flash(pad)
    for via in board.vias:
        out.dot(via["x"], via["y"], via["d"])
    return out.text()


def mask_layer(board, side):
    out = Gerber(board, "Soldermask," + ("Top" if side == "top" else "Bot"), "Negative")
    for pad in (p for p in board.pads if side in p["layers"]):
        out.flash(pad, MASK_GROW)
    return out.text()


def paste_layer(board, side):
    out = Gerber(board, "Paste," + ("Top" if side == "top" else "Bot"))
    for pad in (p for p in board.pads if side in p["layers"] and not p["drill"]):
        out.flash(pad)
    return out.text()


def silk_layer(board, side):
    out = Gerber(board, "Legend," + ("Top" if side == "top" else "Bot"))
    drawing = silkscreen(board)[side]
    for line in drawing["outline"]:
        out.line(*line, width=SILK_WIDTH)
    for text, x, y, size in _writing(board, drawing):
        for x1, y1, x2, y2 in text_strokes(text, 0, 0, size):
            if side == "bottom":
                x1, x2 = -x1, -x2
            for piece in _clear_of_pads(board, side, (x + x1, y + y1), (x + x2, y + y2)):
                out.line(*piece, width=SILK_WIDTH)
    return out.text()


def _writing(board, drawing):
    """All printed text of one side: part references, then the designer's own labels."""
    return ([(text, x, y, board.rules["text_mm"]) for text, x, y in drawing["texts"]]
            + [(l["text"], l["x"], l["y"], l["size"]) for l in drawing["labels"]])


def outline_layer(board):
    out = Gerber(board, "Profile,NP")
    for a, b in zip(board.outline, board.outline[1:] + board.outline[:1]):
        out.line(*a, *b, width=0.1)
    return out.text()


def drill_file(board, plated):
    holes = {}
    for pad in board.pads:
        if pad["drill"] and pad["plated"] == plated:
            holes.setdefault(round(pad["drill"], 3), []).append((pad["x"], pad["y"], pad["slot"]))
    if plated:
        for via in board.vias:
            holes.setdefault(round(via["drill"], 3), []).append((via["x"], via["y"], None))
    if not holes:
        return None
    sizes = sorted(holes)
    lines = ["M48", "; #@! TF.FileFunction,%s,1,%d,%s" % (("Plated", board.layers, "PTH") if plated else ("NonPlated", board.layers, "NPTH")),
             "METRIC,TZ", "FMAT,2"]
    lines += ["T%dC%.3f" % (i + 1, size) for i, size in enumerate(sizes)] + ["%", "G90", "G05"]
    for i, size in enumerate(sizes):
        lines.append("T%d" % (i + 1))
        for x, y, slot in holes[size]:
            y = board.height - y
            if slot:  # routed from one end to the other
                dx, dy = max(0, slot[0] - slot[1]) / 2, max(0, slot[1] - slot[0]) / 2
                lines += ["G00X%.3fY%.3f" % (x - dx, y - dy), "M15", "G01X%.3fY%.3f" % (x + dx, y + dy), "M16", "G05"]
            else:
                lines.append("X%.3fY%.3f" % (x, y))
    return "\n".join(lines + ["M30", ""])


def _csv(rows):
    out = io.StringIO()
    csv.writer(out, lineterminator="\n").writerows(rows)
    return out.getvalue()


def parts_list(board):
    groups = {}
    for part in board.parts:
        # Motors, holders and the like have no pads but are still bought; bare holes are not.
        if any(p["number"] for p in part["shape"]["pads"]) or part.get("mpn") or part.get("lcsc"):
            groups.setdefault((part["value"], part["shape"]["name"], part.get("mpn", ""), part.get("lcsc", "")), []).append(part["ref"])
    return _csv([["References", "Quantity", "Value", "Footprint", "Manufacturer part", "LCSC part"]]
                + [[" ".join(refs), len(refs)] + list(key) for key, refs in groups.items()])


def placement_list(board):
    return _csv([["Designator", "Value", "Package", "Mid X", "Mid Y", "Rotation", "Layer"]]
                + [[p["ref"], p["value"], p["shape"]["name"], "%.3f" % p["x"], "%.3f" % (board.height - p["y"]),
                    p["rot"], p["side"]] for p in board.parts if any(q["number"] for q in p["shape"]["pads"])])


def export(board, out_dir):
    """Write the factory package. Returns the files, ending with the zip to upload."""
    folder = os.path.join(out_dir, "fab")
    texts = {"F_Cu.gbr": copper_layer(board, "top"), "B_Cu.gbr": copper_layer(board, "bottom"),
             "F_Mask.gbr": mask_layer(board, "top"), "B_Mask.gbr": mask_layer(board, "bottom"),
             "F_Paste.gbr": paste_layer(board, "top"), "B_Paste.gbr": paste_layer(board, "bottom"),
             "F_Silkscreen.gbr": silk_layer(board, "top"), "B_Silkscreen.gbr": silk_layer(board, "bottom"),
             **{"In%d_Cu.gbr" % (i + 1): plane_layer(board, l) for i, l in enumerate(INNER[:board.layers - 2])},
             "Edge_Cuts.gbr": outline_layer(board), "PTH.drl": drill_file(board, True), "NPTH.drl": drill_file(board, False)}
    files = [write_text(os.path.join(folder, "%s-%s" % (board.name, n)), t) for n, t in texts.items() if t]
    package = os.path.join(out_dir, board.name + "-gerbers.zip")
    with zipfile.ZipFile(package, "w", zipfile.ZIP_DEFLATED) as bundle:
        for path in files:
            bundle.write(path, os.path.basename(path))
    lists = [write_text(os.path.join(out_dir, board.name + "-parts.csv"), parts_list(board)),
             write_text(os.path.join(out_dir, board.name + "-placement.csv"), placement_list(board))]
    return files + lists + [package]


# --- pictures -------------------------------------------------------------------------------------

def picture(board, path, pixels_per_mm=None):
    """Draw both sides of the board to a PNG, bottom side mirrored as it looks when turned over."""
    scale = pixels_per_mm or max(6, min(16, int(1400 / (2 * board.width + 3))))
    gap = int(1.5 * scale)
    wide, high = int(board.width * scale), int(board.height * scale)
    canvas = [bytearray(b"\xf3\xf4\xf6" * (2 * wide + 3 * gap)) for _ in range(high + 2 * gap)]
    silk = silkscreen(board)
    for number, side in enumerate(LAYERS):
        left = gap + number * (wide + gap)
        flip = side == "bottom"

        def paint(shape, color, left=left, flip=flip):
            points, radius = shape
            if flip:
                points = [(board.width - x, y) for x, y in points]
            _fill(canvas, points, radius, scale, left, gap, wide, high, color)

        def paint_area(points, color, left=left, flip=flip):
            _fill_polygon(canvas, [(board.width - x, y) for x, y in points] if flip else points, scale, left, gap, wide, high, color)
        paint_area(board.outline, (12, 92, 60))
        pour, clear = board.rules["pour_net"], board.rules["clearance_mm"]
        pads = [p for p in board.pads if side in p["layers"]]
        tracks = [t for t in board.tracks if t["layer"] == side]
        if pour in board.nets:
            paint_area(inset(board.outline, board.rules["edge_clearance_mm"]), (22, 120, 78))
            for pad in (p for p in pads if p["net"] != pour):
                paint((pad_shape(pad)[0], pad_shape(pad)[1] + clear), (12, 92, 60))
            for t in (t for t in tracks if t["net"] != pour):
                paint(([(t["x1"], t["y1"]), (t["x2"], t["y2"])], t["w"] / 2 + clear), (12, 92, 60))
        for t in tracks:
            paint(([(t["x1"], t["y1"]), (t["x2"], t["y2"])], t["w"] / 2), (74, 190, 120))
        for v in board.vias:
            paint(([(v["x"], v["y"])], v["d"] / 2), (190, 170, 90))
            paint(([(v["x"], v["y"])], v["drill"] / 2), (30, 30, 30))
        for pad in pads:
            if pad["plated"]:
                paint(pad_shape(pad), (226, 188, 84))
            if pad["drill"]:
                paint(pad_shape(dict(pad, shape="oval", w=(pad["slot"] or [pad["drill"]])[0], h=(pad["slot"] or [pad["drill"]])[-1])), (30, 30, 30))
        for x1, y1, x2, y2 in silk[side]["outline"]:
            paint(([(x1, y1), (x2, y2)], SILK_WIDTH / 2), (245, 245, 245))
        for text, x, y, size in _writing(board, silk[side]):
            for x1, y1, x2, y2 in text_strokes(text, 0, 0, size):
                mirror = -1 if flip else 1
                paint(([(x + mirror * x1, y + y1), (x + mirror * x2, y + y2)], SILK_WIDTH / 2), (245, 245, 245))
    data = b"".join(b"\0" + bytes(row) for row in canvas)

    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    with open(path, "wb") as handle:
        handle.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", len(canvas[0]) // 3, len(canvas), 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(data, 6)) + chunk(b"IEND", b""))
    return path


def _fill_polygon(canvas, points, scale, left, top, wide, high, color):
    """Fill any outline, one pixel row at a time."""
    paint = bytes(color)
    for row in range(high):
        y = (row + 0.5) / scale + 1e-7
        cuts = sorted(ax + (bx - ax) * (y - ay) / (by - ay) for (ax, ay), (bx, by)
                      in zip(points, points[1:] + points[:1]) if (ay > y) != (by > y))
        for a, b in zip(cuts[::2], cuts[1::2]):
            x0, x1 = max(0, int(a * scale + 0.5)), min(wide, int(b * scale + 0.5))
            if x1 > x0:
                canvas[top + row][(left + x0) * 3:(left + x1) * 3] = paint * (x1 - x0)


def _fill(canvas, points, radius, scale, left, top, wide, high, color):
    """Fill a convex outline grown by a radius, one pixel row at a time."""
    paint = bytes(color)
    low = min(p[1] for p in points) - radius
    high_y = max(p[1] for p in points) + radius
    for row in range(max(0, int(low * scale)), min(high, int(high_y * scale) + 1)):
        y = (row + 0.5) / scale
        spans = []
        for (ax, ay), (bx, by) in zip(points, points[1:] + points[:1]):
            if abs(ay - y) <= radius:
                half = (radius ** 2 - (ay - y) ** 2) ** 0.5
                spans += [ax - half, ax + half]
            if ay != by and min(ay, by) <= y <= max(ay, by) and radius == 0:
                spans.append(ax + (bx - ax) * (y - ay) / (by - ay))
            if radius and (ax, ay) != (bx, by):
                # the straight sides of a capsule: offset the edge by the radius to both sides
                length = ((bx - ax) ** 2 + (by - ay) ** 2) ** 0.5
                nx, ny = -(by - ay) / length * radius, (bx - ax) / length * radius
                for s in (1, -1):
                    y1, y2 = ay + s * ny, by + s * ny
                    if min(y1, y2) <= y <= max(y1, y2):
                        x1, x2 = ax + s * nx, bx + s * nx
                        spans += [x1, x2] if y1 == y2 else [x1 + (x2 - x1) * (y - y1) / (y2 - y1)]
        if spans:
            x0 = max(0, int(min(spans) * scale + 0.5))
            x1 = min(wide, int(max(spans) * scale + 0.5))
            if x1 > x0:
                start = (left + x0) * 3
                canvas[top + row][start:start + (x1 - x0) * 3] = paint * (x1 - x0)
