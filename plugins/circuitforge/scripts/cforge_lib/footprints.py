"""Built-in land patterns, plus a reader for .kicad_mod files (an open text format; KiCad not required).

A footprint is {'name', 'pads': [...], 'body': (x0, y0, x1, y1)} in millimetres, y pointing down.
A pad is {'number', 'x', 'y', 'w', 'h', 'shape': rect|round|oval, 'drill', 'plated'}, plus 'slot': (w, h)
when its hole is longer than it is wide ('drill' is then the narrow side).
"""
import os
import re

from . import sexpr
from .common import ForgeError, read_text

CHIP = {  # size: (pad centre offset, pad width, pad height, body length, body width)
    "0402": (0.51, 0.54, 0.64, 1.0, 0.5), "0603": (0.825, 0.8, 0.95, 1.6, 0.8),
    "0805": (0.9125, 1.025, 1.4, 2.0, 1.25), "1206": (1.4625, 1.125, 1.75, 3.2, 1.6),
    "1210": (1.4625, 1.125, 2.65, 3.2, 2.5), "2512": (2.9625, 1.225, 3.35, 6.3, 3.2),
}
HELP = ("R_/C_/L_/D_/LED_ + 0402 0603 0805 1206 1210 2512; SOT-23, SOT-23-5, SOT-23-6, SOT-223; SOIC-8/14/16, "
        "SOIC-16W/20W/24W/28W; TSSOP-8/14/16/20/24/28; QFP-<pins>_<body>x<body>_P<pitch>; DIP-<pins>, DIP-<pins>W; "
        "HEADER-1x<n>, HEADER-2x<n>; TERMINAL-<n>; TO-92, TO-220; AXIAL-<span>, RADIAL-<span>, LED_5mm; "
        "CRYSTAL_HC49; BUTTON_6mm; HOLE-<diameter>; or file:<path to .kicad_mod>; or kicad:<library>:<name>")


def _pad(number, x, y, w, h, shape="rect", drill=0.0, plated=True):
    return {"number": str(number), "x": x, "y": y, "w": w, "h": h, "shape": shape, "drill": drill, "plated": plated}


def _dual(count, pitch, offset, w, h):
    """Two columns of SMD pads, counted down the left side and up the right."""
    half, first = count // 2, -(count // 2 - 1) * pitch / 2
    pads = [_pad(i + 1, -offset, first + i * pitch, w, h) for i in range(half)]
    return pads + [_pad(half + i + 1, offset, first + (half - 1 - i) * pitch, w, h) for i in range(half)]


def _row(count, pitch, size, drill, shape="round"):
    first = -(count - 1) * pitch / 2
    return [_pad(i + 1, first + i * pitch, 0, size, size, "rect" if i == 0 else shape, drill) for i in range(count)]


def builtin(name):
    match = re.match(r"^(?:R|C|L|D|LED)_(\d{4})$", name)
    if match and match.group(1) in CHIP:
        offset, w, h, length, width = CHIP[match.group(1)]
        return [_pad(1, -offset, 0, w, h), _pad(2, offset, 0, w, h)], (-length / 2, -width / 2, length / 2, width / 2)
    if name == "SOT-23":
        return ([_pad(1, -0.9375, -0.95, 1.475, 0.6), _pad(2, -0.9375, 0.95, 1.475, 0.6),
                 _pad(3, 0.9375, 0, 1.475, 0.6)], (-0.65, -1.45, 0.65, 1.45))
    if name in ("SOT-23-5", "SOT-23-6"):
        right = [(4, 0.95), (5, -0.95)] if name.endswith("5") else [(4, 0.95), (5, 0), (6, -0.95)]
        return ([_pad(i + 1, -1.1375, (i - 1) * 0.95, 1.325, 0.6) for i in range(3)]
                + [_pad(n, 1.1375, y, 1.325, 0.6) for n, y in right], (-0.8, -1.45, 0.8, 1.45))
    if name == "SOT-223":
        return ([_pad(i + 1, -3.15, (i - 1) * 2.3, 2.0, 1.5) for i in range(3)] + [_pad(2, 3.15, 0, 2.0, 3.8)],
                (-1.75, -3.25, 1.75, 3.25))
    match = re.match(r"^SOIC-(\d+)(W?)$", name)
    if match and int(match.group(1)) in ((16, 18, 20, 24, 28) if match.group(2) else (8, 14, 16)):
        count, wide = int(match.group(1)), bool(match.group(2))
        half_body, reach = (3.75, 4.65) if wide else (1.95, 2.475)
        tall = count / 2 * 1.27 / 2
        return (_dual(count, 1.27, reach, 2.05 if wide else 1.95, 0.6), (-half_body, -tall, half_body, tall))
    match = re.match(r"^TSSOP-(8|14|16|20|24|28)$", name)
    if match:
        count = int(match.group(1))
        tall = count / 2 * 0.65 / 2 + 0.2
        return _dual(count, 0.65, 2.8625, 1.475, 0.4), (-2.2, -tall, 2.2, tall)
    match = re.match(r"^[LT]?QFP-(\d+)_([\d.]+)x\2_P([\d.]+)$", name)
    if match and int(match.group(1)) % 4 == 0:
        side, body, pitch = int(match.group(1)) // 4, float(match.group(2)), float(match.group(3))
        reach, first, width = body / 2 + 0.6625, -(side - 1) * pitch / 2, round(pitch * 0.58, 3)
        pads = [_pad(i + 1, -reach, first + i * pitch, 1.475, width) for i in range(side)]
        pads += [_pad(side + i + 1, first + i * pitch, reach, width, 1.475) for i in range(side)]
        pads += [_pad(2 * side + i + 1, reach, -first - i * pitch, 1.475, width) for i in range(side)]
        pads += [_pad(3 * side + i + 1, -first - i * pitch, -reach, width, 1.475) for i in range(side)]
        return pads, (-body / 2, -body / 2, body / 2, body / 2)
    match = re.match(r"^DIP-(\d+)(W?)$", name)
    if match and int(match.group(1)) % 2 == 0 and 4 <= int(match.group(1)) <= 64:
        count, offset = int(match.group(1)), 7.62 if match.group(2) else 3.81
        pads = _dual(count, 2.54, offset, 1.6, 1.6)
        for pad in pads:
            pad.update(drill=0.8, shape="rect" if pad["number"] == "1" else "round")
        tall = count / 2 * 2.54 / 2
        return pads, (-offset + 0.6, -tall, offset - 0.6, tall)
    match = re.match(r"^HEADER-([12])x(\d+)$", name)
    if match and 1 <= int(match.group(2)) <= 50:
        columns, rows = int(match.group(1)), int(match.group(2))
        pads = [_pad(r * columns + c + 1, (c - (columns - 1) / 2) * 2.54, (r - (rows - 1) / 2) * 2.54, 1.7, 1.7,
                     "rect" if r == c == 0 else "round", 1.0) for r in range(rows) for c in range(columns)]
        return pads, (-1.27 * columns, -1.27 * rows, 1.27 * columns, 1.27 * rows)
    match = re.match(r"^TERMINAL-(\d+)$", name)
    if match and 1 <= int(match.group(1)) <= 24:
        count = int(match.group(1))
        return _row(count, 5.08, 2.6, 1.3), (-2.54 * count, -5.3, 2.54 * count, 5.3)
    if name == "TO-92":
        return ([_pad(i + 1, (i - 1) * 1.27, 0, 1.05, 1.5, "rect" if i == 0 else "oval", 0.75) for i in range(3)],
                (-2.4, -1.8, 2.4, 2.3))
    if name == "TO-220":
        return ([_pad(i + 1, (i - 1) * 2.54, 0, 1.905, 2.0, "rect" if i == 0 else "oval", 1.1) for i in range(3)],
                (-5.1, -3.2, 5.1, 1.5))
    match = re.match(r"^(AXIAL|RADIAL)-([\d.]+)$", name)
    if match and 1.5 <= float(match.group(2)) <= 60:
        span = float(match.group(2))
        body = (-span / 2 + 1.2, -1.25, span / 2 - 1.2, 1.25) if match.group(1) == "AXIAL" and span > 5 \
            else (-span / 2 - 1.2, -span / 2 - 1.2, span / 2 + 1.2, span / 2 + 1.2)
        return _row(2, span, 1.6, 0.8), body
    if name == "LED_5mm":
        return _row(2, 2.54, 1.8, 0.9), (-2.9, -2.9, 2.9, 2.9)
    if name == "CRYSTAL_HC49":
        return _row(2, 4.88, 1.5, 0.8), (-5.6, -2.35, 5.6, 2.35)
    if name == "BUTTON_6mm":
        return ([_pad(n, x, y, 2.0, 2.0, "round", 1.1) for n, x, y in
                 ((1, -3.25, -2.25), (1, 3.25, -2.25), (2, -3.25, 2.25), (2, 3.25, 2.25))], (-3.0, -3.0, 3.0, 3.0))
    match = re.match(r"^HOLE-([\d.]+)$", name)
    if match and 0.5 <= float(match.group(1)) <= 10:
        size = float(match.group(1))
        return [_pad("", 0, 0, size, size, "round", size, plated=False)], (-size, -size, size, size)
    return None


def _kicad_library_file(reference):
    from . import tools
    library, _, name = reference.partition(":")
    roots = [os.environ[k] for k in sorted(os.environ, reverse=True) if re.match(r"KICAD\d*_FOOTPRINT_DIR$", k)]
    tool = tools.find("kicad", required=False)
    if tool:
        base = os.path.dirname(os.path.dirname(os.path.realpath(tool.path)))
        roots += [os.path.join(base, "share", "kicad", "footprints"), os.path.join(base, "SharedSupport", "footprints"),
                  "/usr/share/kicad/footprints"]
    for root in roots:
        path = os.path.join(root, library + ".pretty", name + ".kicad_mod")
        if os.path.isfile(path):
            return path
    raise ForgeError("KiCad footprint %s was not found" % reference,
                     "Check the name, or use a built-in footprint: " + HELP)


def read_kicad_mod(path):
    tree = sexpr.parse(read_text(path))
    pads, xs, ys = [], [], []
    for node in sexpr.children(tree, "pad"):
        number, kind, shape = str(node[1]), str(node[2]), str(node[3])
        at, size = sexpr.numbers(sexpr.child(node, "at")), sexpr.numbers(sexpr.child(node, "size"))
        x, y, angle = at[0], at[1], at[2] if len(at) > 2 else 0
        layers = [str(l) for l in (sexpr.child(node, "layers") or [None])[1:]]
        if kind == "smd" and not any(l in ("F.Cu", "*.Cu") for l in layers):
            continue  # paste-only apertures and bottom copper of odd parts
        w, h = size
        if shape == "custom":
            points = [sexpr.numbers(p) for p in sexpr.walk(node, "xy")]
            w = max([w] + [2 * abs(p[0]) for p in points])
            h = max([h] + [2 * abs(p[1]) for p in points])
        if angle % 180 == 90:
            w, h = h, w
        elif angle % 90:
            w = h = (w * w + h * h) ** 0.5  # odd angles become a safe, larger square
        hole = [n for n in sexpr.numbers(sexpr.child(node, "drill")) if n > 0][:2]
        # Some converters write a bare locating hole as a plated pad with no name and no copper around it.
        plated = kind != "np_thru_hole" and not (hole and not number and min(w, h) <= max(hole) + 1e-6)
        pad = _pad(number, x, y, w, h, {"circle": "round", "oval": "oval"}.get(shape, "rect"), min(hole or [0.0]), plated)
        if len(hole) == 2 and hole[0] != hole[1]:
            pad["slot"] = tuple(hole[::-1] if angle % 180 == 90 else hole)
        pads.append(pad)
    for layer in ("F.Fab", "F.CrtYd"):  # the body outline; the courtyard stands in when there is none
        for kind in ("fp_line", "fp_rect", "fp_circle", "fp_poly"):
            for node in sexpr.children(tree, kind):
                if not str((sexpr.child(node, "layer") or [0, ""])[1]) == layer:
                    continue
                for tag in ("start", "end", "center"):
                    if sexpr.child(node, tag):
                        point = sexpr.numbers(sexpr.child(node, tag))
                        xs.append(point[0])
                        ys.append(point[1])
        if xs:
            break
    if not pads:
        raise ForgeError("%s has no usable pads" % path)
    xs = xs or [p["x"] for p in pads]
    ys = ys or [p["y"] for p in pads]
    return pads, (min(xs), min(ys), max(xs), max(ys)), _models(tree, os.path.dirname(os.path.abspath(path)))


def _models(tree, folder):
    """3D models: [{'path', 'offset', 'scale', 'rotate'}]."""
    found = []
    for node in sexpr.children(tree, "model"):
        path = str(node[1])
        if not path.startswith("$") and not os.path.isabs(path):
            path = os.path.join(folder, path)
        vector = {tag: sexpr.numbers(sexpr.child(sexpr.child(node, tag) or [], "xyz")) or default
                  for tag, default in (("offset", [0, 0, 0]), ("scale", [1, 1, 1]), ("rotate", [0, 0, 0]))}
        found.append(dict(vector, path=path))
    return found


def get(name, base_dir="."):
    """Look a footprint up by name."""
    if name.startswith("file:"):
        found = read_kicad_mod(os.path.join(base_dir, name[5:]))
    elif name.startswith("kicad:"):
        found = read_kicad_mod(_kicad_library_file(name[6:]))
    else:
        found = builtin(name)
    if not found:
        raise ForgeError("Unknown footprint %s" % name, "Available: " + HELP)
    return {"name": re.sub(r"^(file|kicad):", "", name).replace("\\", "/").rsplit("/", 1)[-1]
            .rsplit(":", 1)[-1].replace(".kicad_mod", ""), "pads": found[0], "body": found[1],
            "models": found[2] if len(found) > 2 else []}
