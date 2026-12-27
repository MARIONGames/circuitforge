"""KiCad adapter: writes a project from the neutral board, and uses KiCad for a second set of checks."""
import glob
import json
import math
import os
import re
import shutil
import uuid
from concurrent.futures import ThreadPoolExecutor

from . import config, gerber, sexpr, tools
from .board import INNER, inset, pin_info
from .common import ForgeError, read_text, run, write_text
from .sexpr import Quoted as Q

ORIGIN = 50.0  # where the board's corner sits on the KiCad sheet
FONT = ["effects", ["font", ["size", 1.27, 1.27]]]
HIDDEN = ["effects", ["font", ["size", 1.27, 1.27]], ["hide", "yes"]]


def _id(board, *key):
    """Stable identifiers, so rebuilding an unchanged board gives an unchanged file."""
    return Q(str(uuid.uuid5(uuid.NAMESPACE_URL, "circuitforge/" + "/".join([board.name] + [str(k) for k in key]))))


# --- symbols --------------------------------------------------------------------------------------

def _generic_symbol(part):
    """A labelled box with one pin per pad number."""
    numbers = list(dict.fromkeys(p["number"] for p in part["shape"]["pads"] if p["number"]))
    left = numbers[:(len(numbers) + 1) // 2]
    right = numbers[len(left):]
    rows = max(len(left), len(right))
    top = 2.54 * ((rows - 1) // 2)
    name = part["ref"]
    pins = []
    for column, x, angle in ((left, -12.7, 0), (right, 12.7, 180)):
        for row, number in enumerate(column):
            label, kind = pin_info(part, number)
            pins.append(["pin", kind, "line", ["at", x, top - 2.54 * row, angle], ["length", 2.54],
                         ["name", Q(label), FONT], ["number", Q(number), FONT]])
    box = ["rectangle", ["start", -10.16, top + 2.54], ["end", 10.16, top - 2.54 * rows],
           ["stroke", ["width", 0.254], ["type", "default"]], ["fill", ["type", "background"]]]
    return ["symbol", Q("circuitforge:" + name), ["pin_names", ["offset", 1.016]], ["exclude_from_sim", "no"],
            ["in_bom", "yes"], ["on_board", "yes"],
            ["property", Q("Reference"), Q(re.sub(r"\d+$", "", name)), ["at", 0, top + 5.08, 0], FONT],
            ["property", Q("Value"), Q(part["value"]), ["at", 0, top - 2.54 * rows - 2.54, 0], FONT],
            ["symbol", Q(name + "_0_1"), box], ["symbol", Q(name + "_1_1")] + pins]


def _library_symbol(reference):
    """Load Library:Name from KiCad's own symbol libraries, resolving derived symbols."""
    library, _, name = reference.partition(":")
    tool = tools.find("kicad")
    base = os.path.dirname(os.path.dirname(os.path.realpath(tool.path)))
    roots = [os.environ[k] for k in sorted(os.environ, reverse=True) if re.match(r"KICAD\d*_SYMBOL_DIR$", k)]
    roots += [os.path.join(base, "share", "kicad", "symbols"), os.path.join(base, "SharedSupport", "symbols"),
              "/usr/share/kicad/symbols"]
    path = next((p for r in roots for p in glob.glob(os.path.join(r, library + ".kicad_sym")) if os.path.isfile(p)), None)
    if not path:
        raise ForgeError("KiCad symbol library %s was not found" % library)
    symbols = {str(s[1]): s for s in sexpr.children(sexpr.parse(read_text(path)), "symbol")}
    if name not in symbols:
        close = [n for n in symbols if name.lower()[:4] in n.lower()][:8]
        raise ForgeError("%s has no symbol %s" % (library, name), "Similar: %s" % ", ".join(close or ["none"]))
    symbol = symbols[name]
    extends = sexpr.child(symbol, "extends")
    if extends:
        parent = symbols[str(extends[1])]
        own = {str(p[1]): p for p in sexpr.children(symbol, "property")}
        merged = []
        for item in parent[2:]:
            if isinstance(item, list) and item[0] == "property" and str(item[1]) in own:
                item = own.pop(str(item[1]))
            elif isinstance(item, list) and item[0] == "symbol":
                item = ["symbol", Q(name + str(item[1])[len(str(parent[1])):])] + item[2:]
            merged.append(item)
        symbol = ["symbol", Q(name)] + merged + list(own.values())
    return ["symbol", Q(reference)] + symbol[2:]


def _units(symbol):
    """{unit: [(number, x, y, angle)]} for the normal body style."""
    units, shared = {}, []
    for body in sexpr.children(symbol, "symbol"):
        unit, style = [int(n) for n in str(body[1]).rsplit("_", 2)[1:]]
        if style > 1:
            continue
        found = []
        for pin in sexpr.children(body, "pin"):
            x, y, angle = (sexpr.numbers(sexpr.child(pin, "at")) + [0])[:3]
            found.append((str(sexpr.child(pin, "number")[1]), x, y, int(angle)))
        if unit == 0:
            shared += found
        else:
            units.setdefault(unit, []).extend(found)
    if not units:
        units[1] = []
    units[min(units)] += shared
    return units


def _flag_symbol():
    return ["symbol", Q("circuitforge:PWR_FLAG"), ["power"], ["pin_numbers", ["hide", "yes"]],
            ["pin_names", ["offset", 0], ["hide", "yes"]], ["exclude_from_sim", "no"], ["in_bom", "no"], ["on_board", "yes"],
            ["property", Q("Reference"), Q("#FLG"), ["at", 0, 1.9, 0], HIDDEN],
            ["property", Q("Value"), Q("PWR_FLAG"), ["at", 0, 3.8, 0], FONT],
            ["symbol", Q("PWR_FLAG_0_0"), ["pin", "power_out", "line", ["at", 0, 0, 90], ["length", 0],
                                           ["name", Q("pwr"), FONT], ["number", Q("1"), FONT]]],
            ["symbol", Q("PWR_FLAG_0_1"), ["polyline", ["pts", ["xy", 0, 0], ["xy", 0, 1.27], ["xy", -1.016, 1.905],
                                                        ["xy", 0, 2.54], ["xy", 1.016, 1.905], ["xy", 0, 1.27]],
                                           ["stroke", ["width", 0], ["type", "default"]], ["fill", ["type", "none"]]]]]


def _symbol(board, part):
    """The part's symbol, named for this project."""
    if "symbol_node" not in part:
        name = part.get("symbol") or ""
        part["symbol_node"] = (_file_symbol(board, part) if name.startswith("file:") else
                               _library_symbol(name) if name else _generic_symbol(part))
    return part["symbol_node"]


def _file_symbol(board, part):
    """Read a symbol from a .kicad_sym file. Pin names and types in the board file win over the file's."""
    match = re.match(r"^file:(.+\.kicad_sym)(?::(.+))?$", part["symbol"])
    path = os.path.join(board.base_dir, match.group(1)) if match else ""
    if not os.path.isfile(path):
        raise ForgeError("%s: symbol file %s was not found" % (part["ref"], part["symbol"][5:]))
    symbols = {str(s[1]): s for s in sexpr.children(sexpr.parse(read_text(path)), "symbol")}
    name = match.group(2) or next(iter(symbols), "")
    if name not in symbols:
        raise ForgeError("%s: %s has no symbol %s" % (part["ref"], path, name))
    bodies, numbers, low, left = [], set(), 0.0, 0.0
    for body in sexpr.children(symbols[name], "symbol"):
        for pin in sexpr.children(body, "pin"):
            number = str(sexpr.child(pin, "number")[1])
            label, kind = pin_info(part, number)
            pin[1] = kind
            if number in part.get("pins", {}):
                sexpr.child(pin, "name")[1] = Q(label)
            x, y = sexpr.numbers(sexpr.child(pin, "at"))[:2]
            numbers.add(number)
            low, left = min(low, y), min(left, x)
        bodies.append(["symbol", Q(str(body[1]))] + body[2:])
    # Extra footprint pads, such as mounting tabs, get a pin of their own under the symbol.
    extra = [n for n in dict.fromkeys(p["number"] for p in part["shape"]["pads"] if p["number"]) if n not in numbers]
    for index, number in enumerate(extra):
        label, kind = pin_info(part, number)
        bodies[-1].append(["pin", kind, "line", ["at", left, low - 2.54 * (index + 1), 0], ["length", 2.54],
                           ["name", Q(label), FONT], ["number", Q(number), FONT]])
    prefix = re.sub(r"\d+$", "", part["ref"])
    return ["symbol", Q("circuitforge:" + name), ["pin_names", ["offset", 1.016]], ["exclude_from_sim", "no"],
            ["in_bom", "yes"], ["on_board", "yes"], ["property", Q("Reference"), Q(prefix), ["at", 0, 0, 0], FONT],
            ["property", Q("Value"), Q(name), ["at", 0, 0, 0], FONT]] + bodies


def _drawn_box(symbol):
    """The size of a symbol's drawing without its pins: (x0, y0, x1, y1), y up."""
    xs, ys = [], []
    for body in sexpr.children(symbol, "symbol"):
        for shape in body[2:]:
            if isinstance(shape, list) and shape[0] != "pin":
                grow = (sexpr.numbers(sexpr.child(shape, "radius")) or [0])[0]
                for tag in ("start", "mid", "end", "center", "xy"):
                    for point in sexpr.walk(shape, tag):
                        x, y = sexpr.numbers(point)[:2]
                        xs += [x - grow, x + grow]
                        ys += [y - grow, y + grow]
    return (min(xs), min(ys), max(xs), max(ys)) if xs else (0, 0, 0, 0)


def _pack(sizes, wide):
    """Place boxes in rows, stacking small ones beside tall ones. Returns (corners, width, height)."""
    spots, x, y, tall, column, used, right = {}, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0
    for index in sorted(range(len(sizes)), key=lambda i: -sizes[i][1]):
        w, h = sizes[index]
        if tall and used + h <= tall + 1e-6 and x + max(column, w) <= wide:
            column = max(column, w)
        else:
            x, used = x + column, 0.0
            if tall and x + w > wide:
                x, y, tall = 0.0, y + tall, 0.0
            column, tall = w, tall or h
        spots[index] = (x, y + used)
        used += h
        right = max(right, x + column)
    return [spots[i] for i in range(len(sizes))], right, y + tall


SHEETS = (("A3", 420, 297), ("A2", 594, 420), ("A1", 841, 594), ("A0", 1189, 841))


def _details(part):
    """Extra fields shown on both the symbol and the footprint."""
    return [(title, str(part[key])) for title, key in (("LCSC", "lcsc"), ("Manufacturer part", "mpn")) if part.get(key)]


def write_schematic(board, folder):
    root = _id(board, "sheet")
    library, blocks = {}, []

    def add(group, lib_id, symbol, ref, value, footprint, unit, pins, key, net_of, details=()):
        """Measure one symbol with its labels and texts."""
        x0, y0, x1, y1 = _drawn_box(symbol)
        sides = {angle for _, _, _, angle in pins}
        box = [x0, y0, x1, y1]
        for number, px, py, angle in pins:
            net = net_of(number)
            reach = 1.3 if net is None else 5.0 + 1.25 * len(net)
            box[0] = min(box[0], px - (reach if angle == 0 else 1.3))
            box[2] = max(box[2], px + (reach if angle == 180 else 1.3))
            box[1] = min(box[1], py - (reach if angle == 90 else 1.3))
            box[3] = max(box[3], py + (reach if angle == 270 else 1.3))
        wide = 1.25 * max(len(ref), len(value))
        if 270 in sides and 180 not in sides:  # pins on top: write beside the part
            texts, justify = (x1 + 1.27, (y0 + y1) / 2 + 1.27, (y0 + y1) / 2 - 1.27), [["justify", "left"]]
            box[2] = max(box[2], x1 + 2 + wide)
        else:
            top = (box[3] if 270 in sides else y1) + 1.6
            texts, justify = ((x0 + x1) / 2, top + 2.3, top), []
            box = [min(box[0], (x0 + x1 - wide) / 2), box[1], max(box[2], (x0 + x1 + wide) / 2), max(box[3], top + 3.6)]
        # Whole grid steps keep every pin on KiCad's 1.27 mm grid.
        size = [math.ceil((box[2] - box[0] + 3.8) / 2.54) * 2.54, math.ceil((box[3] - box[1] + 3.8) / 2.54) * 2.54]
        blocks.append({"group": group, "lib_id": lib_id, "ref": ref, "value": value, "footprint": footprint, "unit": unit,
                       "pins": pins, "key": key, "net_of": net_of, "size": size, "texts": texts, "justify": justify, "details": details,
                       "origin": (math.ceil((1.9 - box[0]) / 1.27) * 1.27, math.ceil((1.9 + box[3]) / 1.27) * 1.27)})
    supplied, needed = set(), set()
    for part in board.parts:
        if not any(p["number"] for p in part["shape"]["pads"]):
            continue  # mounting holes and motors exist on the board only
        symbol = _symbol(board, part)
        if library.get(str(symbol[1]), symbol) != symbol:  # same drawing with other pin names or types
            old, new = str(symbol[1]).split(":", 1)[1], str(symbol[1]).split(":", 1)[1] + "_" + part["ref"]
            symbol = ["symbol", Q("circuitforge:" + new)] + [
                ["symbol", Q(new + str(n[1])[len(old):])] + n[2:] if isinstance(n, list) and n[0] == "symbol" else n for n in symbol[2:]]
            part["symbol_node"] = symbol
        lib_id = str(symbol[1])
        library[lib_id] = symbol
        units = _units(symbol)
        numbers = {n for pins in units.values() for n, _, _, _ in pins}
        pads = {p["number"] for p in part["shape"]["pads"] if p["number"]}
        if numbers != pads:
            raise ForgeError("%s: symbol pins and footprint pads differ (only in symbol: %s; only in footprint: %s)" % (
                part["ref"], ", ".join(sorted(numbers - pads)) or "none", ", ".join(sorted(pads - numbers)) or "none"),
                "Choose a matching symbol, or remove 'symbol' to use a generic one.")
        for body in sexpr.children(symbol, "symbol"):
            for pin in sexpr.children(body, "pin"):
                net = board.pin_net.get("%s.%s" % (part["ref"], sexpr.child(pin, "number")[1]))
                (supplied if pin[1] == "power_out" else needed if pin[1] == "power_in" else set()).add(net)
        for unit, pins in sorted(units.items()):
            key = _id(board, part["ref"], "symbol", unit)
            add(part.get("group"), lib_id, symbol, part["ref"], part["value"], "circuitforge:" + part["shape"]["name"], unit, pins, key,
                lambda n, part=part: board.pin_net.get("%s.%s" % (part["ref"], n)), _details(part))
            if unit == min(units):
                part["symbol_id"] = str(key)
    # Only nets the designer declared as supplied from outside get a power flag.
    grouped = any(b["group"] for b in blocks)
    for index, net in enumerate(sorted((needed - supplied) & board.power_nets), 1):
        library["circuitforge:PWR_FLAG"] = _flag_symbol()
        add("Supply marks" if grouped else None, "circuitforge:PWR_FLAG", _flag_symbol(), "#FLG%02d" % index, "PWR_FLAG", "", 1,
            [("1", 0, 0, 90)], _id(board, "flag", net), lambda _n, net=net: net)
    groups = {}
    for block in blocks:
        groups.setdefault(block["group"], []).append(block)
    head = 10.16 if grouped else 0.0
    packed = []
    for title, members in groups.items():
        sizes = [b["size"] for b in members]
        room = sum(w * h for w, h in sizes)
        wide = max([w for w, _ in sizes] + [math.sqrt(room * 1.7)]) if grouped else 520
        spots, width, height = _pack(sizes, wide)
        packed.append((title, members, spots, [width + 7.62, height + head + 7.62]))
    for paper, wide, high in SHEETS:
        places, _, height = _pack([p[3] for p in packed], wide - 35)
        if height <= high - 60:
            break
    extras, placed = [], []
    for (title, members, spots, (width, height)), (gx, gy) in zip(packed, places):
        gx, gy = 17.78 + round(gx / 1.27) * 1.27, 17.78 + round(gy / 1.27) * 1.27
        if grouped:
            extras += [["rectangle", ["start", gx, gy], ["end", round(gx + width - 5.08, 4), round(gy + height - 5.08, 4)],
                        ["stroke", ["width", 0.3], ["type", "default"]], ["fill", ["type", "none"]], ["uuid", _id(board, "box", title)]],
                       ["text", Q(title or "Other parts"), ["exclude_from_sim", "no"], ["at", round(gx + 2.54, 4), round(gy + 6.35, 4), 0],
                        ["effects", ["font", ["size", 3, 3], ["thickness", 0.5], ["bold", "yes"]], ["justify", "left", "bottom"]],
                        ["uuid", _id(board, "title", title)]]]
        for block, (bx, by) in zip(members, spots):
            _place_symbol(board, root, block, gx + bx + block["origin"][0], gy + head + by + block["origin"][1], extras, placed)
    sheet = ["kicad_sch", ["version", 20231120], ["generator", Q("circuitforge")], ["uuid", root], ["paper", Q(paper)],
             ["title_block", ["title", Q(board.name)]], ["lib_symbols"] + list(library.values())] + extras + placed \
        + [["sheet_instances", ["path", Q("/"), ["page", Q("1")]]]]
    return write_text(os.path.join(folder, board.name + ".kicad_sch"), sexpr.dump(sheet) + "\n")


def _place_symbol(board, root, block, x, y, extras, placed):
    """Add one measured symbol with a net label on every connected pin."""
    x, y = round(x, 4), round(y, 4)
    ref, unit, (tx, up, down) = block["ref"], block["unit"], block["texts"]

    def text(name, value, height, hidden=False):
        style = (HIDDEN if hidden else FONT) + block["justify"]
        return ["property", Q(name), Q(value), ["at", round(x + tx, 4), round(y - height, 4), 0], style]
    placed.append(["symbol", ["lib_id", Q(block["lib_id"])], ["at", x, y, 0], ["unit", unit], ["exclude_from_sim", "no"],
                   ["in_bom", "no" if ref.startswith("#") else "yes"], ["on_board", "yes"], ["dnp", "no"], ["uuid", block["key"]],
                   text("Reference", ref, up, ref.startswith("#")), text("Value", block["value"], down),
                   ["property", Q("Footprint"), Q(block["footprint"]), ["at", x, y, 0], HIDDEN]]
                  + [["property", Q(name), Q(value), ["at", x, y, 0], HIDDEN] for name, value in block["details"]]
                  + [["pin", Q(n), ["uuid", _id(board, ref, unit, "pin", n)]] for n, _, _, _ in block["pins"]]
                  + [["instances", ["project", Q(board.name), ["path", Q("/" + root), ["reference", Q(ref)], ["unit", unit]]]]])
    done = set()
    for number, px, py, angle in block["pins"]:
        spot = (round(x + px, 4), round(y - py, 4))
        net = block["net_of"](number)
        if (spot, net) in done:
            continue
        done.add((spot, net))
        if net is None:
            extras.append(["no_connect", ["at", spot[0], spot[1]], ["uuid", _id(board, "nc", ref, number)]])
            continue
        turn = {0: 180, 180: 0, 90: 270, 270: 90}[angle]
        extras.append(["global_label", Q(net), ["shape", "passive"], ["at", spot[0], spot[1], turn], ["fields_autoplaced", "yes"],
                       ["effects", ["font", ["size", 1.27, 1.27]], ["justify", "right" if turn in (180, 270) else "left"]],
                       ["uuid", _id(board, "label", net, ref, number)]])


# --- board ----------------------------------------------------------------------------------------

def write_board(board, folder):
    def at(x, y):
        return round(x + ORIGIN, 4), round(y + ORIGIN, 4)
    parts = {p["ref"]: p for p in board.parts}
    loose = {}
    for pin in sorted(board.no_connect):
        ref, number = pin.split(".", 1)
        name = _pin_name(parts[ref], number)
        middle = "" if name in ("", "~", number) and parts[ref].get("symbol") else name
        loose[pin] = "unconnected-(%s-%sPad%s)" % (ref, middle.replace("/", "{slash}") + "-" if middle else "", number)
    nets = {name: i + 1 for i, name in enumerate(list(board.nets) + list(loose.values()))}
    copper = {"top": "F.Cu", "in1": "In1.Cu", "in2": "In2.Cu", "bottom": "B.Cu"}
    out = ["kicad_pcb", ["version", 20240108], ["generator", Q("circuitforge")],
           ["general", ["thickness", board.thickness]], ["paper", Q("A3")],
           ["layers", [0, Q("F.Cu"), "signal"]] + [[i + 1, Q(copper[l]), "power"] for i, l in enumerate(INNER[:board.layers - 2])]
           + [[31, Q("B.Cu"), "signal"], [34, Q("B.Paste"), "user"],
            [35, Q("F.Paste"), "user"], [36, Q("B.SilkS"), "user"], [37, Q("F.SilkS"), "user"], [38, Q("B.Mask"), "user"],
            [39, Q("F.Mask"), "user"], [44, Q("Edge.Cuts"), "user"], [46, Q("B.CrtYd"), "user"], [47, Q("F.CrtYd"), "user"],
            [48, Q("B.Fab"), "user"], [49, Q("F.Fab"), "user"]],
           ["setup", ["pad_to_mask_clearance", gerber.MASK_GROW]], ["net", 0, Q("")]]
    out += [["net", number, Q(name)] for name, number in nets.items()]

    def zone(net, layer, area, *key):
        # Plated holes in a plane keep thermal bridges so they can be soldered; vias and small pads join solidly.
        return ["zone", ["net", nets[net]], ["net_name", Q(net)], layer, ["uuid", _id(board, *key)], ["hatch", "edge", 0.5],
                ["connect_pads", ["clearance", board.rules["clearance_mm"]]], ["min_thickness", 0.2],
                ["fill", "yes", ["thermal_gap", gerber.THERMAL_GAP], ["thermal_bridge_width", gerber.SPOKE]],
                ["polygon", ["pts"] + [["xy", *at(x, y)] for x, y in area or inset(board.outline, board.rules["edge_clearance_mm"])]]]
    silk = gerber.silkscreen(board)
    texts = {ref: (x, y) for side in silk.values() for ref, x, y in side["texts"]}
    for part in board.parts:
        out.append(_footprint(board, part, nets, loose, texts.get(part["ref"]), at, folder))
    for side, prefix in (("top", "F"), ("bottom", "B")):
        for index, (x1, y1, x2, y2) in enumerate(silk[side]["outline"]):
            out.append(["gr_line", ["start", *at(x1, y1)], ["end", *at(x2, y2)],
                        ["stroke", ["width", gerber.SILK_WIDTH], ["type", "solid"]], ["layer", Q(prefix + ".SilkS")],
                        ["uuid", _id(board, "silk", side, index)]])
        for index, label in enumerate(silk[side]["labels"]):
            out.append(["gr_text", Q(label["text"].upper()), ["at", *at(label["x"], label["y"]), 0], ["layer", Q(prefix + ".SilkS")],
                        ["uuid", _id(board, "text", side, index)],
                        ["effects", ["font", ["size", label["size"], label["size"]], ["thickness", gerber.SILK_WIDTH]]]
                        + ([["justify", "mirror"]] if side == "bottom" else [])])
    for index, (a, b) in enumerate(zip(board.outline, board.outline[1:] + board.outline[:1])):
        out.append(["gr_line", ["start", *at(*a)], ["end", *at(*b)], ["stroke", ["width", 0.1], ["type", "solid"]],
                    ["layer", Q("Edge.Cuts")], ["uuid", _id(board, "edge", index)]])
    for index, t in enumerate(board.tracks):
        out.append(["segment", ["start", *at(t["x1"], t["y1"])], ["end", *at(t["x2"], t["y2"])], ["width", t["w"]],
                    ["layer", Q(copper[t["layer"]])], ["net", nets[t["net"]]], ["uuid", _id(board, "track", index)]])
    for index, v in enumerate(board.vias):
        out.append(["via", ["at", *at(v["x"], v["y"])], ["size", v["d"]], ["drill", v["drill"]],
                    ["layers", Q("F.Cu"), Q("B.Cu")], ["net", nets[v["net"]]], ["uuid", _id(board, "via", index)]])
    pour = board.rules["pour_net"]
    if pour in board.nets:
        out.append(zone(pour, ["layers", Q("F.Cu"), Q("B.Cu")], None, "pour"))
    for index, plane in enumerate(board.planes):
        out.append(zone(plane["net"], ["layer", Q(copper[plane["layer"]])], None if plane["whole"] else plane["area"], "plane", index))
    return write_text(os.path.join(folder, board.name + ".kicad_pcb"), sexpr.dump(out) + "\n")


def _pin_name(part, number):
    if not part.get("symbol"):
        return pin_info(part, number)[0]
    for body in sexpr.children(part.get("symbol_node") or _library_symbol(part["symbol"]), "symbol"):
        for pin in sexpr.children(body, "pin"):
            if str(sexpr.child(pin, "number")[1]) == number:
                return str(sexpr.child(pin, "name")[1])
    return ""


def _footprint(board, part, nets, loose, text, at, folder):
    bottom = part["side"] == "bottom"
    side, turn = ("B" if bottom else "F"), math.radians(part["rot"])
    cos, sin = math.cos(turn), math.sin(turn)
    thru = any(p["drill"] for p in part["shape"]["pads"])
    smd = any(not p["drill"] for p in part["shape"]["pads"])
    real = any(p["number"] for p in part["shape"]["pads"])
    x0, y0, x1, y1 = part["shape"]["body"]
    if bottom:
        x0, x1 = -x1, -x0
    if text:
        dx, dy = text[0] - part["x"], text[1] - part["y"]
        spot = (round(dx * cos - dy * sin, 4), round(dx * sin + dy * cos, 4))
    else:
        spot = (0, 0)
    mirror = [["justify", "mirror"]] if bottom else []
    node = ["footprint", Q("circuitforge:" + part["shape"]["name"]), ["layer", Q(side + ".Cu")],
            ["uuid", _id(board, part["ref"], "footprint")], ["at", *at(part["x"], part["y"]), part["rot"]],
            ["property", Q("Reference"), Q(part["ref"]), ["at", *spot, 0], ["layer", Q(side + ".SilkS")]]
            + ([] if text else [["hide", "yes"]]) + [["uuid", _id(board, part["ref"], "ref")],
            ["effects", ["font", ["size", board.rules["text_mm"], board.rules["text_mm"]], ["thickness", gerber.SILK_WIDTH]]] + mirror],
            ["property", Q("Value"), Q(part["value"]), ["at", 0, 0, 0], ["layer", Q(side + ".Fab")],
             ["uuid", _id(board, part["ref"], "val")], ["effects", ["font", ["size", 1, 1], ["thickness", 0.15]]] + mirror]]
    for name, value in _details(part) if real else ():
        node.append(["property", Q(name), Q(value), ["at", 0, 0, 0], ["layer", Q(side + ".Fab")], ["hide", "yes"],
                     ["uuid", _id(board, part["ref"], name)], ["effects", ["font", ["size", 1, 1], ["thickness", 0.15]]] + mirror])
    if part.get("symbol_id"):
        node.append(["path", Q("/" + part["symbol_id"])])
    flags = ["through_hole" if thru else "smd"] if real else ["exclude_from_pos_files", "exclude_from_bom", "board_only"]
    node.append(["attr"] + flags)
    node.append(["fp_rect", ["start", x0, y0], ["end", x1, y1], ["stroke", ["width", 0.1], ["type", "solid"]],
                 ["fill", "none"], ["layer", Q(side + ".Fab")], ["uuid", _id(board, part["ref"], "fab")]])
    assert thru or smd
    for index, pad in enumerate(part["shape"]["pads"]):
        pin = "%s.%s" % (part["ref"], pad["number"])
        net = board.pin_net.get(pin) or loose.get(pin)
        kind = "thru_hole" if pad["drill"] and pad["plated"] else "np_thru_hole" if pad["drill"] else "smd"
        shape = {"rect": "rect", "oval": "oval"}.get(pad["shape"], "circle" if abs(pad["w"] - pad["h"]) < 1e-9 else "oval")
        layers = [Q("*.Cu"), Q("*.Mask")] if pad["drill"] else [Q(side + ".Cu"), Q(side + ".Paste"), Q(side + ".Mask")]
        entry = ["pad", Q(pad["number"]), kind, shape, ["at", -pad["x"] if bottom else pad["x"], pad["y"], part["rot"]],
                 ["size", pad["w"], pad["h"]]]
        if pad["drill"]:
            entry.append(["drill", "oval", *pad["slot"]] if pad.get("slot") else ["drill", pad["drill"]])
        entry.append(["layers"] + layers)
        entry += [["net", nets[net], Q(net)]] if net else []
        node.append(entry + [["uuid", _id(board, part["ref"], "pad", index)]])
    for model in part["shape"]["models"]:
        node.append(["model", Q(_keep_model(model["path"], folder)), ["offset", ["xyz"] + model["offset"]],
                     ["scale", ["xyz"] + model["scale"]], ["rotate", ["xyz"] + model["rotate"]]])
    return node


def _keep_model(path, folder):
    """Copy a 3D model into the project, so the folder can be moved or sent as it is."""
    if path.startswith("$"):
        return path  # one of KiCad's own
    os.makedirs(os.path.join(folder, "models"), exist_ok=True)
    stem = os.path.splitext(path)[0]
    for source in {path, stem + ".step", stem + ".wrl"}:
        target = os.path.join(folder, "models", os.path.basename(source))
        if os.path.isfile(source) and not (os.path.isfile(target) and os.path.getsize(target) == os.path.getsize(source)
                                           and os.path.getmtime(target) >= os.path.getmtime(source)):
            shutil.copyfile(source, target)
    return "${KIPRJMOD}/models/" + os.path.basename(path)


def write_project(board, folder):
    r = board.rules

    def net_class(name, width):
        return {"name": name, "clearance": r["clearance_mm"], "track_width": width, "via_diameter": r["via_mm"],
                "via_drill": r["via_drill_mm"], "microvia_diameter": 0.3, "microvia_drill": 0.1, "diff_pair_width": 0.2,
                "diff_pair_gap": 0.25, "diff_pair_via_gap": 0.25, "wire_width": 6, "bus_width": 12, "line_style": 0}
    # Footprints and symbols are generated into the files, so "not found in a library" is not a finding.
    # Every pad of the pour's net is also joined by a track, so a weak thermal link cannot disconnect it;
    # KiCad's separate unconnected-items check would report it if it did.
    names = {r["track_mm"]: "Default"}
    names.setdefault(r["power_track_mm"], "Power")
    for net in board.nets:
        names.setdefault(board.net_width(net), "Width %g mm" % board.net_width(net))
    drills = [v["drill"] for v in board.vias] + [r["via_drill_mm"], 0.3]
    data = {"board": {"design_settings": {
                "rules": {"min_clearance": r["clearance_mm"], "min_track_width": r["track_mm"],
                          "min_copper_edge_clearance": r["edge_clearance_mm"],
                          "min_via_diameter": min([r["via_mm"]] + [v["d"] for v in board.vias]),
                          "min_via_annular_width": r["annular_mm"], "min_through_hole_diameter": min(drills),
                          "min_hole_clearance": min(0.25, r["annular_mm"] + r["clearance_mm"]), "min_hole_to_hole": 0.25,
                          "min_text_height": min([0.8, r["text_mm"]] + [l["size"] for l in board.labels])},
                "rule_severities": {"lib_footprint_issues": "ignore", "lib_footprint_mismatch": "ignore",
                                    "starved_thermal": "warning"}}},
            "erc": {"rule_severities": {"lib_symbol_issues": "ignore", "lib_symbol_mismatch": "ignore",
                                        "footprint_link_issues": "ignore"}},
            "meta": {"filename": board.name + ".kicad_pro", "version": 1},
            "net_settings": {"classes": [net_class(name, width) for width, name in names.items()], "meta": {"version": 3},
                             "netclass_patterns": [{"netclass": names[board.net_width(n)], "pattern": n} for n in sorted(board.nets)
                                                   if board.net_width(n) != r["track_mm"]]}}
    return write_text(os.path.join(folder, board.name + ".kicad_pro"), json.dumps(data, indent=2) + "\n")


def write_all(board, out_dir):
    """Write the project. Works without KiCad unless a part names a KiCad library symbol."""
    folder = os.path.join(out_dir, "kicad")
    os.makedirs(folder, exist_ok=True)
    return [write_project(board, folder), write_schematic(board, folder), write_board(board, folder)]


def _private_settings(tool):
    """Point KiCad at its own settings folder with empty library lists.

    KiCad loads every library in its lists before any check, which takes minutes and over a gigabyte.
    These projects carry their own symbols and footprints, so they need none of them. It also means
    the user's own KiCad settings are never touched.
    """
    code, out, _ = run(tool.cmd + ["version"], timeout=60)
    match = re.search(r"(\d+)\.(\d+)", out)
    if code != 0 or not match:
        raise ForgeError("KiCad does not start: %s" % tool.path)
    home = os.path.join(config.home_dir(), "kicad-settings")
    folder = os.path.join(home, "%s.%s" % match.groups())
    for name, head in (("sym-lib-table", "sym_lib_table"), ("fp-lib-table", "fp_lib_table"),
                       ("design-block-lib-table", "design_block_lib_table")):
        path = os.path.join(folder, name)
        if not os.path.isfile(path):
            write_text(path, "(%s\n  (version 7)\n)\n" % head)
    return {"KICAD_CONFIG_HOME": home}


def check(board, out_dir, settings):
    """Run KiCad's electrical and design-rule checks, including board-against-schematic."""
    tool = tools.find("kicad", settings=settings)
    _, schematic, layout = write_all(board, out_dir)
    issues, limit, env = [], board.rules["timeout_s"], _private_settings(tool)
    for stale in ("erc.json", "drc.json"):
        if os.path.exists(os.path.join(out_dir, "kicad", stale)):
            os.remove(os.path.join(out_dir, "kicad", stale))
    report = os.path.join(out_dir, "kicad", "erc.json")
    code, out, err = run(tool.cmd + ["sch", "erc", "--format", "json", "--severity-all", "-o", report, schematic],
                         timeout=limit, env=env)
    if not os.path.isfile(report) or code != 0:
        raise ForgeError("KiCad could not check the schematic: %s" % (out + err).strip()[-500:])
    for sheet in json.loads(read_text(report))["sheets"]:
        issues += [_finding("schematic", v) for v in sheet["violations"]]
    report = os.path.join(out_dir, "kicad", "drc.json")
    code, out, err = run(tool.cmd + ["pcb", "drc", "--format", "json", "--severity-all", "--schematic-parity",
                                     "--refill-zones", "--save-board", "-o", report, layout],
                         timeout=limit, env=env)
    if not os.path.isfile(report) or code != 0:
        raise ForgeError("KiCad could not check the board: %s" % (out + err).strip()[-500:])
    data = json.loads(read_text(report))
    for group, name in (("violations", "board"), ("unconnected_items", "unconnected"), ("schematic_parity", "board vs schematic")):
        issues += [_finding(name, v) for v in data.get(group, [])]
    return issues


def _finding(where, violation):
    items = "; ".join(i.get("description", "") for i in violation.get("items", []))
    pos = (violation.get("items") or [{}])[0].get("pos", {})
    x, y = pos.get("x"), pos.get("y")
    if where != "schematic" and x is not None:
        x, y = x - ORIGIN, y - ORIGIN
    return {"level": "error" if violation["severity"] == "error" else "warning", "x": x, "y": y,
            "text": "KiCad %s: %s [%s] %s" % (where, violation["description"], violation["type"], items)}


def export(board, out_dir, settings):
    """3D picture and STEP model, which only KiCad can produce here."""
    tool = tools.find("kicad", settings=settings)
    layout = os.path.join(out_dir, "kicad", board.name + ".kicad_pcb")
    image, step = os.path.join(out_dir, board.name + "-3d.png"), os.path.join(out_dir, board.name + ".step")
    env = _private_settings(tool)
    jobs = (["pcb", "render", "-o", image, "--side", "top", layout],
            ["pcb", "export", "step", "--force", "--subst-models", "-o", step, layout])
    for old in (image, step):
        if os.path.exists(old):
            os.remove(old)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda args: run(tool.cmd + args, timeout=board.rules["timeout_s"], env=env), jobs))
    for made, (code, out, err) in zip((image, step), results):
        # KiCad also reports failure when it merely left out parts that have no solid model.
        if code != 0 and not (os.path.exists(made) and "Cannot use VRML models" in out + err):
            raise ForgeError("KiCad export failed: %s" % (out + err).strip()[-400:])
    return [image, step]
