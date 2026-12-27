# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Marios Kouretis. This file uses KLayout, so unlike the rest of CircuitForge it is under the GPL.
"""Draw a block of CMOS cells, check its design rules, and compare it with the transistor netlist.

Runs under the Python that has the `klayout` package:  python layout_worker.py <job.json>

One row of cells sits below a routing channel. Every net owns a horizontal metal-1 track in the channel
and every pin reaches it on its own vertical metal-2 wire, so wires of different nets never collide.
The rules are generic teaching rules of 0.18 um class. They are not a foundry's rules.
"""
import json
import os
import sys

import klayout.db as db

LAYERS = {"nwell": (1, 0), "active": (2, 0), "poly": (3, 0), "nplus": (4, 0), "pplus": (5, 0),
          "contact": (6, 0), "metal1": (7, 0), "via1": (8, 0), "metal2": (9, 0), "label": (7, 5)}
RULES = {  # micrometres
    "width": {"nwell": 0.86, "active": 0.22, "poly": 0.18, "metal1": 0.23, "metal2": 0.28},
    "space": {"nwell": 0.86, "active": 0.28, "poly": 0.25, "contact": 0.25, "metal1": 0.23,
              "via1": 0.26, "metal2": 0.28},
    "size": {"contact": 0.22, "via1": 0.26},
}
PITCH, DIFF, PAD, TRACK, TRACK_PITCH = 1.2, 0.42, 0.40, 0.38, 0.64
RAIL = 0.8


class Artist:
    def __init__(self, job):
        self.job, self.chip = job, job["chip"]
        self.length = self.chip["length_um"]
        used = {cell for _, cell, _, _ in job["instances"]}
        self.wn = max(job["widths"][c][0] for c in used)
        self.wp = max(job["widths"][c][1] for c in used)
        if min(self.chip["nmos_width_um"], self.chip["pmos_width_um"]) < DIFF:
            raise SystemExit("Transistor widths below %.2f um leave no room for a contact" % DIFF)
        if self.length < RULES["width"]["poly"]:
            raise SystemExit("chip.length_um must be at least %.2f for the layout rules" % RULES["width"]["poly"])
        self.pitch = PITCH + self.length - 0.18
        self.n_top = RAIL + 0.5 + self.wn
        self.strap_y = self.n_top + 0.45
        self.pad_y = self.strap_y + TRACK / 2 + 0.26 + PAD / 2
        self.p_low = self.pad_y + PAD / 2 + 0.30
        self.vdd_y = self.p_low + self.wp + 0.5 + RAIL / 2
        self.layout = db.Layout()
        self.layout.dbu = 0.001
        self.top = self.layout.create_cell(job["top"])
        self.index = {n: self.layout.layer(*code) for n, code in LAYERS.items()}
        self.pins = {}  # net -> [(x, y of the via pad)]
        self.x = 0.0

    def box(self, layer, x0, y0, x1, y1):
        grid = [round(round(v / 0.005) * 5) for v in (x0, y0, x1, y1)]
        self.top.shapes(self.index[layer]).insert(db.Box(*grid))

    def square(self, layer, x, y, size):
        self.box(layer, x - size / 2, y - size / 2, x + size / 2, y + size / 2)

    def column(self, x, low, high):
        """A column of contacts between `low` and `high`, covered with metal 1."""
        usable = high - low - 0.2
        count = max(1, int((usable + 0.25 + 1e-6) / 0.47))
        start = (low + high) / 2 - (count - 1) * 0.47 / 2
        for i in range(count):
            self.square("contact", x, start + i * 0.47, 0.22)
        self.box("metal1", x - 0.17, low + 0.04, x + 0.17, high - 0.04)

    def cell(self, name, inputs, output):
        count, (wn, wp) = self.job["inputs"][name], self.job["widths"][name]
        first, last = self.x + 0.5, self.x + 0.5 + count * self.pitch
        out_x = last + 0.45
        end = out_x + 0.5
        n_low, p_high = self.n_top - wn, self.p_low + wp
        rails = {"n": "vss", "p": "vdd"}
        for kind, series, low, high in (("n", name.startswith("nand"), n_low, self.n_top),
                                        ("p", name.startswith("nor"), self.p_low, p_high)):
            self.box("active", first - 0.21, low, last + 0.21, high)
            self.box(kind + "plus", first - 0.39, low - 0.18, last + 0.39, high + 0.18)
            for region in range(count + 1):
                x = first + region * self.pitch
                if series and 0 < region < count:
                    continue  # shared diffusion inside a series stack needs no contact
                is_output = region == count if series else region % 2 == 1
                self.column(x, low, high)
                if is_output:
                    edge = high - 0.1 if kind == "n" else low + 0.1  # overlap the contact column
                    self.box("metal1", x - 0.17, min(edge, self.strap_y), x + 0.17, max(edge, self.strap_y))
                    self.box("metal1", x - 0.17, self.strap_y - TRACK / 2, out_x + TRACK / 2,
                             self.strap_y + TRACK / 2)
                else:
                    rail_y = RAIL / 2 if rails[kind] == "vss" else self.vdd_y
                    inner = low + 0.1 if kind == "n" else high - 0.1
                    self.box("metal1", x - 0.17, min(rail_y, inner), x + 0.17, max(rail_y, inner))
        for i, net in enumerate(inputs):
            x = first + (i + 0.5) * self.pitch
            self.box("poly", x - self.length / 2, n_low - 0.22, x + self.length / 2, p_high + 0.22)
            self.square("poly", x, self.pad_y, 0.42)
            self.square("contact", x, self.pad_y, 0.22)
            self.square("metal1", x, self.pad_y, PAD)
            self.pins.setdefault(net, []).append((x, self.pad_y))
        self.pins.setdefault(output, []).append((out_x, self.strap_y))
        middle = (self.x + end) / 2
        for y, implant in ((RAIL / 2, "pplus"), (self.vdd_y, "nplus")):  # body connections
            self.square("active", middle, y, 0.42)
            self.square(implant, middle, y, 0.78)
            self.square("contact", middle, y, 0.22)
        self.x = end

    def via(self, x, y):
        self.square("via1", x, y, 0.26)
        self.square("metal2", x, y, TRACK)

    def wire(self):
        """Give every net a track. Nets that do not overlap share one (left-edge algorithm)."""
        base = self.vdd_y + RAIL / 2 + 0.5
        spans = []
        for net, points in self.pins.items():
            if net in ("vss", "vdd"):
                rail = RAIL / 2 if net == "vss" else self.vdd_y
                for x, y in points:
                    self.via(x, y)
                    self.via(x, rail)
                    self.box("metal2", x - 0.14, min(y, rail), x + 0.14, max(y, rail))
            else:
                xs = [x for x, _ in points]
                spans.append((min(xs), max(xs), net))
        for net in self.job["pins"]:
            if net not in self.pins:  # a port nothing uses still gets a landing spot
                self.x += 0.8
                self.pins[net] = []
                spans.append((self.x - 0.4, self.x - 0.4, net))
        tracks = []
        for left, right, net in sorted(spans):
            row = next((i for i, taken in enumerate(tracks) if taken + TRACK + 0.24 <= left), len(tracks))
            if row == len(tracks):
                tracks.append(right)
            tracks[row] = right
            y = base + row * TRACK_PITCH
            self.box("metal1", left - TRACK / 2, y - TRACK / 2, right + TRACK / 2, y + TRACK / 2)
            for x, pin_y in self.pins[net]:
                self.via(x, pin_y)
                self.via(x, y)
                self.box("metal2", x - 0.14, pin_y, x + 0.14, y)
            if net in self.job["pins"]:
                self.text(net, left, y)

    def text(self, net, x, y):
        self.top.shapes(self.index["label"]).insert(db.Text(net, db.Trans(int(x * 1000), int(y * 1000))))

    def draw(self):
        for _, cell, inputs, output in self.job["instances"]:
            self.cell(cell, inputs, output)
        width = self.x
        for net, y in (("vss", RAIL / 2), ("vdd", self.vdd_y)):
            self.box("metal1", 0, y - RAIL / 2, width, y + RAIL / 2)
            self.text(net, 0.2, y)
        self.box("nwell", -0.3, self.p_low - 0.43, width + 0.3, self.vdd_y + 0.21 + 0.43)
        self.wire()
        return self.layout


def _um(value):
    return int(round(value * 1000))


def check_rules(layout, top):
    """Return a list of violations as {'rule', 'x', 'y'}."""
    region = {n: db.Region(top.begin_shapes_rec(layout.layer(*c))).merged()
              for n, c in LAYERS.items() if n != "label"}
    found = []

    def note(rule, shapes):
        for shape in shapes.each():
            centre = shape.bbox().center()
            found.append({"rule": rule, "x": centre.x / 1000.0, "y": centre.y / 1000.0})

    def enclose(outer, inner, name, amount):
        note("%s must surround %s by %.2f" % (name[0], name[1], amount),
             (inner.sized(_um(amount)) - outer).merged())
    for layer, limit in RULES["width"].items():
        note("%s narrower than %.2f" % (layer, limit), region[layer].width_check(_um(limit)))
    for layer, limit in RULES["space"].items():
        note("%s closer than %.2f" % (layer, limit), region[layer].space_check(_um(limit)))
    for layer, size in RULES["size"].items():
        wrong = db.Region([p for p in region[layer].each()
                           if not p.is_box() or p.bbox().width() != _um(size) or p.bbox().height() != _um(size)])
        note("%s must be exactly %.2f square" % (layer, size), wrong)
    active, poly, contact = region["active"], region["poly"], region["contact"]
    gate = active & poly
    n_active, p_active = active & region["nplus"], active & region["pplus"]
    enclose(region["metal1"], contact, ("metal1", "contact"), 0.06)
    enclose(region["metal1"], region["via1"], ("metal1", "via1"), 0.06)
    enclose(region["metal2"], region["via1"], ("metal2", "via1"), 0.06)
    enclose(active + poly, contact, ("active or poly", "contact"), 0.10)
    enclose(region["nplus"] + region["pplus"], active, ("implant", "active"), 0.18)
    note("contact on a gate", contact & gate)
    note("gate closer than 0.16 to a contact", gate.separation_check(contact & active, _um(0.16)))
    note("active with both implants", region["nplus"] & region["pplus"] & active)
    note("gate end must extend 0.22 past active", gate.sized(0, _um(0.22), 2) - poly - active)
    well = region["nwell"]
    enclose(well, p_active & well, ("nwell", "p transistor"), 0.43)
    note("n transistor closer than 0.43 to nwell", (n_active - well).sized(_um(0.43)) & well)
    return found


def compare(layout, top, reference):
    """Extract transistors from the drawing and compare them with the reference netlist."""
    lvs = db.LayoutVsSchematic(db.RecursiveShapeIterator(layout, top, []))
    layer = {n: lvs.make_layer(layout.layer(*c), n) for n, c in LAYERS.items() if n != "label"}
    label = lvs.make_text_layer(layout.layer(*LAYERS["label"]), "label")
    substrate = lvs.make_layer("substrate")
    active, poly, well = layer["active"], layer["poly"], layer["nwell"]
    n_active, p_active = active & layer["nplus"], active & layer["pplus"]
    regions = {"n_gate": (n_active - well) & poly, "p_gate": p_active & well & poly,
               "n_sd": (n_active - well) - poly, "p_sd": (p_active & well) - poly,
               "p_tap": p_active - well, "n_tap": n_active & well}
    for name, shapes in regions.items():
        lvs.register(shapes, name)
    lvs.extract_devices(db.DeviceExtractorMOS4Transistor("NCH"), {
        "SD": regions["n_sd"], "G": regions["n_gate"], "W": substrate,
        "tS": regions["n_sd"], "tD": regions["n_sd"], "tG": poly, "tB": substrate})
    lvs.extract_devices(db.DeviceExtractorMOS4Transistor("PCH"), {
        "SD": regions["p_sd"], "G": regions["p_gate"], "W": well,
        "tS": regions["p_sd"], "tD": regions["p_sd"], "tG": poly, "tB": well})
    contact, metal1, via, metal2 = layer["contact"], layer["metal1"], layer["via1"], layer["metal2"]
    conductors = [regions["n_sd"], regions["p_sd"], regions["p_tap"], regions["n_tap"]]
    for shapes in conductors + [poly, well, contact, metal1, via, metal2]:
        lvs.connect(shapes)
    for shapes in conductors + [poly, metal1]:
        lvs.connect(shapes, contact)
    lvs.connect(well, regions["n_tap"])
    lvs.connect(metal1, via)
    lvs.connect(via, metal2)
    lvs.connect(metal1, label)
    lvs.connect_global(substrate, "vss")
    lvs.connect_global(regions["p_tap"], "vss")
    lvs.extract_netlist()
    drawn = lvs.netlist()
    drawn.make_top_level_pins()
    devices = sum(1 for circuit in drawn.each_circuit() for _ in circuit.each_device())
    wanted = db.Netlist()
    wanted.read(reference, db.NetlistSpiceReader())
    lvs.reference = wanted
    logger = Messages()
    comparer = db.NetlistComparer(logger)
    # Shape alone is not enough: each named port must be the same net in both, or a pin wired to
    # nothing would go unnoticed.
    missing, circuit = [], drawn.circuit_by_name(top.name.upper()) or drawn.circuit_by_name(top.name)
    for net in (n for c in wanted.each_circuit() for n in c.each_net() if n.pin_count() > 0):
        twin = next((n for n in circuit.each_net() if n.name.lower() == net.name.lower()), None)
        if twin is None:
            missing.append("port %s is not in the drawing" % net.name)
        elif twin.terminal_count() != net.terminal_count():
            missing.append("port %s reaches %d transistor terminals; the netlist has %d" % (
                net.name, twin.terminal_count(), net.terminal_count()))
        else:
            comparer.same_nets(twin, net, True)
    matched = lvs.compare(comparer) and not missing
    names = [net.expanded_name() for circuit in drawn.each_circuit() for net in circuit.each_net()]
    shorts = [n for n in names if "," in n]
    messages = ["different nets are joined: %s" % n for n in shorts] + missing + logger.lines
    return matched and not shorts, devices, messages


class Messages(db.GenericNetlistCompareLogger):
    """Collect readable differences."""

    def __init__(self):
        super().__init__()
        self.lines = []

    def net_mismatch(self, a, b, message=""):
        self.lines.append("net differs: drawn %s, netlist %s" % (
            a.expanded_name() if a else "nothing", b.expanded_name() if b else "nothing"))

    def device_mismatch(self, a, b, message=""):
        self.lines.append("transistor differs: drawn %s, netlist %s" % (
            a.expanded_name() if a else "nothing", b.expanded_name() if b else "nothing"))

    def match_devices_with_different_parameters(self, a, b):
        self.lines.append("transistor size differs: drawn %s, netlist %s" % (a.expanded_name(), b.expanded_name()))

    def pin_mismatch(self, a, b, message=""):
        self.lines.append("pin differs: drawn %s, netlist %s" % (
            a.expanded_name() if a else "nothing", b.expanded_name() if b else "nothing"))


COLORS = {"nwell": ("#fef3c7", 0.9), "nplus": ("#bbf7d0", 0.5), "pplus": ("#fbcfe8", 0.5),
          "active": ("#16a34a", 0.75), "poly": ("#dc2626", 0.8), "metal1": ("#3b82f6", 0.55),
          "contact": ("#111827", 1), "metal2": ("#a855f7", 0.5), "via1": ("#ffffff", 1)}


def picture(layout, top, path):
    box = top.bbox()
    pad = 1000
    width, height = box.width() + 2 * pad, box.height() + 2 * pad
    parts = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="%d %d %d %d">' % (
        box.left - pad, -box.top - pad, width, height),
        '<rect x="%d" y="%d" width="%d" height="%d" fill="#ffffff"/>' % (box.left - pad, -box.top - pad, width, height)]
    for name, (color, opacity) in COLORS.items():
        parts.append('<g fill="%s" fill-opacity="%s">' % (color, opacity))
        for polygon in db.Region(top.begin_shapes_rec(layout.layer(*LAYERS[name]))).merged().each():
            points = " ".join("%d,%d" % (p.x, -p.y) for p in polygon.to_simple_polygon().each_point())
            parts.append('<polygon points="%s"/>' % points)
        parts.append("</g>")
    for shape in top.shapes(layout.layer(*LAYERS["label"])).each():
        parts.append('<text x="%d" y="%d" font-size="420" font-family="sans-serif">%s</text>'
                     % (shape.text.x, -shape.text.y + 140, shape.text.string))
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(parts + ["</svg>"]))


def png(path, target):
    """A bitmap for viewers that cannot open GDS or SVG."""
    import klayout.lay as lay
    view = lay.LayoutView()
    view.load_layout(path, True)
    view.max_hier()
    view.zoom_fit()
    view.save_image(target, 1600, 1000)


def main(spec):
    with open(spec, encoding="utf-8") as handle:
        job = json.load(handle)
    prefix = os.path.join(job["out"], job["top"])
    artist = Artist(job)
    layout, top = artist.draw(), artist.top
    layout.write(prefix + ".gds")
    picture(layout, top, prefix + "_layout.svg")
    png(prefix + ".gds", prefix + "_layout.png")
    violations = check_rules(layout, top)
    matched, devices, messages = compare(layout, top, prefix + "_lvs.sp")
    box = top.dbbox()
    result = {"ok": not violations and matched, "drc": violations, "lvs": matched, "lvs_messages": messages,
              "devices": devices, "width_um": box.width(), "height_um": box.height(),
              "files": [prefix + ".gds", prefix + "_layout.svg", prefix + "_layout.png"]}
    with open(prefix + "_layout.json", "w", encoding="utf-8") as handle:
        json.dump(result, handle, indent=1)


if __name__ == "__main__":
    main(sys.argv[1])
