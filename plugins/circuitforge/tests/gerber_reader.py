# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Marios Kouretis. This file uses KLayout, so unlike the rest of CircuitForge it is under the GPL.
"""Rebuild the copper of a Gerber file with KLayout, independently of the code that wrote it.

Run with a Python that has the klayout package:
    python gerber_reader.py holes.json file.gbr ...   which nets' holes does each copper piece touch
    python gerber_reader.py --compare one.gbr two.gbr  area that differs by more than a sliver, in mm2
    python gerber_reader.py --netlist pads.json PTH.drl top.gbr [inner ...] bottom.gbr
                                                       rebuild all connections from copper and drill files alone
Both files may use different origins; --compare lines them up by their bounding boxes.
"""
import json
import math
import re
import sys

import klayout.db as db

UNIT = 1e-6  # database unit in mm, the resolution of the files


def read(path):
    text = open(path, encoding="utf-8").read()
    if "%FSLAX46Y46*%" not in text or "%MOMM*%" not in text:
        raise SystemExit("unsupported number format in " + path)
    macros = {}
    for match in re.finditer(r"%AM(\w+)\*(.*?)%", text, re.S):
        macros[match.group(1)] = match.group(2)
    text = re.sub(r"%AM.*?%", "", text, flags=re.S)
    shapes, current, layers, dark, region, points = {}, None, [], True, False, []
    x = y = 0
    mode = "G01"

    def paint(polygons):
        if not layers or layers[-1][0] != dark:
            layers.append((dark, db.Region()))
        for polygon in polygons:
            layers[-1][1].insert(polygon)

    def close():
        if len(points) > 2:
            paint([db.Polygon(points, True)])
    for command in re.findall(r"%[^%]*%|[^*%\n]+\*", text):
        body = command.strip("%*\n")
        if body.startswith("ADD"):
            code, kind, sizes = re.match(r"ADD(\d+)([A-Za-z_]\w*),?(.*)", body).groups()
            shapes[int(code)] = (kind, [float(v) for v in sizes.split("X") if v])
        elif body in ("LPD", "LPC"):
            dark = body == "LPD"
        elif body == "G36":
            region, points = True, []
        elif body == "G37":
            close()
            region, points = False, []
        elif body in ("G01", "G02", "G03"):
            mode = body
        elif re.match(r"^(G54)?D\d\d+$", body) and int(re.sub(r"^G54|D", "", body)) >= 10:
            current = shapes[int(re.sub(r"^G54|D", "", body))]
        else:
            match = re.match(r"^(G0[123])?(?:X(-?\d+))?(?:Y(-?\d+))?(?:I(-?\d+))?(?:J(-?\d+))?D0([123])$", body)
            if not match:
                if command.startswith("%") or body.startswith(("G04", "G7", "G9", "M02")):
                    continue
                raise SystemExit("unknown Gerber command " + body)
            mode = match.group(1) or mode
            nx = int(match.group(2)) if match.group(2) else x
            ny = int(match.group(3)) if match.group(3) else y
            if mode != "G01" and match.group(6) == "1":
                raise SystemExit("arcs are not supported")
            if region:
                if match.group(6) == "2":
                    close()
                    points = []
                points.append(db.Point(nx, ny))
            elif match.group(6) == "3":
                paint([flash(current, macros).moved(nx, ny)])
            elif match.group(6) == "1":
                if current[0] != "C":
                    raise SystemExit("only round tracks are supported")
                width = round(current[1][0] / UNIT)
                if (nx, ny) == (x, y):
                    paint([flash(current, macros).moved(nx, ny)])
                else:
                    paint([db.Path([db.Point(x, y), db.Point(nx, ny)], width, width // 2, width // 2, True).polygon()])
            x, y = nx, ny
    copper = db.Region()
    for positive, shapes_now in layers:
        copper = copper + shapes_now if positive else copper - shapes_now
        copper.merge()
    return copper


def flash(aperture, macros):
    kind, size = aperture
    size = [round(v / UNIT) for v in size]
    if kind == "C":
        return db.Polygon.ellipse(db.Box(-size[0] // 2, -size[0] // 2, size[0] // 2, size[0] // 2), 64)
    if kind == "R":
        return db.Polygon(db.Box(-size[0] // 2, -size[1] // 2, size[0] // 2, size[1] // 2))
    if kind == "O":
        w, h = size[0], size[1]
        reach, width = abs(w - h) // 2, min(w, h)
        ends = [db.Point(-reach, 0), db.Point(reach, 0)] if w > h else [db.Point(0, -reach), db.Point(0, reach)]
        return db.Path(ends, width, width // 2, width // 2, True).polygon()
    raise SystemExit("unsupported aperture " + kind + (": " + macros.get(kind, "")))


def nets_per_piece(path, holes):
    pieces = []
    for polygon in read(path).each():
        nets = sorted({net for net, x, y in holes if polygon.inside(db.Point(round(x / UNIT), round(y / UNIT)))})
        box = polygon.bbox()
        pieces.append([nets, polygon.area() * UNIT ** 2, box.left * UNIT, box.right * UNIT])
    return pieces


def drill_hits(path):
    """Centres of all plated holes, both ends for a slot."""
    hits, x, y = [], 0.0, 0.0
    for line in open(path, encoding="utf-8"):
        match = re.match(r"^(?:G0[01])?X(-?[\d.]+)Y(-?[\d.]+)", line)
        if match:
            hits.append((float(match.group(1)), float(match.group(2))))
    return hits


def netlist(pads, drill, layers):
    """pads: [net, name, x, y, layer index or null for all]. Returns opens and shorts found in the factory files."""
    pieces, trees = [], []
    for index, path in enumerate(layers):
        first = len(pieces)
        shapes = [p for p in read(path).each()]
        pieces += [(index, k) for k in range(len(shapes))]
        trees.append((first, shapes, [p.bbox() for p in shapes]))
    parent = list(range(len(pieces)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def touched(index, x, y):
        first, shapes, boxes = trees[index]
        point = db.Point(round(x / UNIT), round(y / UNIT))
        return next((first + k for k, box in enumerate(boxes) if box.contains(point) and shapes[k].inside(point)), None)
    for x, y in drill_hits(drill):
        joined = [t for t in (touched(i, x, y) for i in range(len(layers))) if t is not None]
        for other in joined[1:]:
            parent[root(joined[0])] = root(other)
    where, owners, bare = {}, {}, []
    for net, name, x, y, layer in pads:
        piece = touched(0 if layer is None else layer, x, y)
        if piece is None:
            bare.append(name)
            continue
        where.setdefault(net, {}).setdefault(root(piece), []).append(name)
        owners.setdefault(root(piece), {}).setdefault(net, name)
    return {"pads": len(pads), "nets": len(where), "copper_pieces": len(pieces), "pads_without_copper": bare,
            "open": {net: list(groups.values()) for net, groups in where.items() if len(groups) > 1},
            "short": [nets for nets in owners.values() if len(nets) > 1]}


def compare(one, two, sliver=0.02):
    a, b = read(one), read(two)
    shift = a.bbox().center() - b.bbox().center()
    b.move(db.Vector(shift.x, shift.y))
    half = round(sliver / 2 / UNIT)
    return {"one": a.area() * UNIT ** 2, "two": b.area() * UNIT ** 2,
            "missing": [[str(p.bbox().center()), p.area() * UNIT ** 2] for p in (b - a).sized(-half).sized(half).each()],
            "extra": [[str(p.bbox().center()), p.area() * UNIT ** 2] for p in (a - b).sized(-half).sized(half).each()]}


if __name__ == "__main__":
    if sys.argv[1] == "--netlist":
        with open(sys.argv[2], encoding="utf-8") as handle:
            print(json.dumps(netlist(json.load(handle), sys.argv[3], sys.argv[4:])))
    elif sys.argv[1] == "--compare":
        print(json.dumps(compare(*sys.argv[2:4])))
    else:
        with open(sys.argv[1], encoding="utf-8") as handle:
            HOLES = json.load(handle)
        print(json.dumps({path: nets_per_piece(path, HOLES) for path in sys.argv[2:]}))
