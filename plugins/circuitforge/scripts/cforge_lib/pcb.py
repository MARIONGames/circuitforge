"""Board commands: check, route, simulate, export, and hand over to other editors."""
import os
import re
from xml.sax.saxutils import quoteattr

from . import board as model
from . import gerber, kicad, router, spice, tools
from .board import body_box, inset
from .common import ForgeError, parse_number, run, write_text


def open_board(path, settings, out_dir, routed=False):
    board = model.load(path, settings)
    os.makedirs(out_dir, exist_ok=True)
    if routed:
        board.load_layout(out_dir)
    return board


def route(path, settings, out_dir):
    board = open_board(path, settings, out_dir)
    problems = [i for i in model.check_circuit(board) if i["level"] == "error"]
    if problems:
        raise ForgeError("Fix the circuit before routing:\n  " + "\n  ".join(i["text"] for i in problems))
    clash = [i for i in model.check_layout(board) if "overlap" in i["text"] or "outside" in i["text"]
             or "board edge" in i["text"] or "apart" in i["text"]]
    if clash:
        raise ForgeError("Fix the placement before routing:\n  " + "\n  ".join(i["text"] for i in clash))
    router.route(board, settings, out_dir)
    board.save_layout(out_dir)
    return board


def check(path, settings, out_dir):
    """Built-in checks always run. KiCad adds a second, independent opinion when it is available."""
    board = open_board(path, settings, out_dir, routed=True)
    results = {"circuit": model.check_circuit(board), "layout": model.check_layout(board)}
    choice = board.rules["check_with"]
    if choice == "kicad" or choice == "auto" and tools.find("kicad", required=False, settings=settings):
        results["kicad"] = kicad.check(board, out_dir, settings)
    return board, results


def passed(results):
    return not any(i["level"] == "error" for issues in results.values() for i in issues)


def export(board, results, out_dir, settings):
    """Factory files, a picture, and projects other editors can open. Only for a board that passed check()."""
    if not passed(results):
        raise ForgeError("The board fails its checks, so no factory files were written")
    files = gerber.export(board, out_dir)
    files.append(gerber.picture(board, os.path.join(out_dir, board.name + ".png")))
    files.append(write_eagle(board, out_dir))
    if "kicad" in results:
        return files + kicad.export(board, out_dir, settings)
    # Off means no KiCad files at all. KiCad symbols can only be read where KiCad is installed.
    if settings["tools"]["kicad"]["enabled"] and all(p.get("symbol", "file:").startswith("file:") for p in board.parts):
        files += kicad.write_all(board, out_dir)
    return files


# --- Eagle format, also read by Fusion, Altium, EasyEDA and KiCad importers ------------------------

EAGLE_LAYERS = ((1, "Top", 4), (2, "Route2", 1), (15, "Route15", 4), (16, "Bottom", 1), (17, "Pads", 2), (18, "Vias", 2), (19, "Unrouted", 6), (20, "Dimension", 15),
                (21, "tPlace", 7), (22, "bPlace", 7), (25, "tNames", 7), (26, "bNames", 7), (27, "tValues", 7),
                (28, "bValues", 7), (29, "tStop", 7), (30, "bStop", 7), (31, "tCream", 7), (32, "bCream", 7),
                (39, "tKeepout", 4), (40, "bKeepout", 1), (44, "Drills", 7), (45, "Holes", 7), (51, "tDocu", 7), (52, "bDocu", 7))


def write_eagle(board, out_dir):
    def tag(element_name, **values):
        return "<%s %s/>" % (element_name, " ".join("%s=%s" % (k, quoteattr("%.4f" % v if isinstance(v, float) else str(v)))
                                            for k, v in values.items()))
    out = ['<?xml version="1.0" encoding="utf-8"?>', '<!DOCTYPE eagle SYSTEM "eagle.dtd">', '<eagle version="7.7.0">',
           "<drawing>", "<layers>"]
    out += [tag("layer", number=n, name=name, color=c, fill=1, visible="yes", active="yes") for n, name, c in EAGLE_LAYERS]
    out += ["</layers>", "<board>", "<plain>"]
    h = board.height
    out += [tag("wire", x1=a[0], y1=h - a[1], x2=b[0], y2=h - b[1], width=0.1, layer=20)
            for a, b in zip(board.outline, board.outline[1:] + board.outline[:1])]
    out += ["</plain>", "<libraries>", '<library name="circuitforge">', "<packages>"]
    pad_names = {}
    for part in board.parts:
        # Each package is drawn as placed, so rotation and side cannot be misread by an importer.
        out.append("<package name=%s>" % quoteattr("%s_%s" % (part["ref"], part["shape"]["name"])))
        seen = {}
        for pad in (p for p in board.pads if p["ref"] == part["ref"]):
            x, y = pad["x"] - part["x"], part["y"] - pad["y"]
            seen[pad["number"]] = seen.get(pad["number"], 0) + 1
            name = pad["number"] + ("@%d" % seen[pad["number"]] if seen[pad["number"]] > 1 else "")
            if pad["net"]:
                pad_names.setdefault(pad["net"], []).append((part["ref"], name))
            if not pad["plated"]:
                out.append(tag("hole", x=x, y=y, drill=float(pad["drill"])))
            elif pad["drill"]:
                out.append(tag("pad", name=name, x=x, y=y, drill=float(pad["drill"]), diameter=float(min(pad["w"], pad["h"])),
                               shape="square" if pad["shape"] == "rect" else "round"))
            else:
                out.append(tag("smd", name=name, x=x, y=y, dx=float(pad["w"]), dy=float(pad["h"]),
                               layer=1 if part["side"] == "top" else 16, roundness=0 if pad["shape"] == "rect" else 100))
        x0, y0, x1, y1 = body_box(part)
        x0, x1, y0, y1 = x0 - part["x"], x1 - part["x"], part["y"] - y0, part["y"] - y1
        layer = 21 if part["side"] == "top" else 22
        out += [tag("wire", x1=a, y1=b, x2=c, y2=d, width=0.15, layer=layer + 30)
                for a, b, c, d in ((x0, y0, x1, y0), (x1, y0, x1, y1), (x1, y1, x0, y1), (x0, y1, x0, y0))]
        out.append("</package>")
    out += ["</packages>", "</library>", "</libraries>", "<elements>"]
    out += [tag("element", name=p["ref"], library="circuitforge", package="%s_%s" % (p["ref"], p["shape"]["name"]),
                value=p["value"], x=float(p["x"]), y=float(h - p["y"])) for p in board.parts]
    out += ["</elements>", "<signals>"]
    for net in board.nets:
        out.append("<signal name=%s>" % quoteattr(net))
        out += [tag("contactref", element=ref, pad=name) for ref, name in pad_names.get(net, [])]
        out += [tag("wire", x1=float(t["x1"]), y1=float(h - t["y1"]), x2=float(t["x2"]), y2=float(h - t["y2"]), width=float(t["w"]),
                    layer=1 if t["layer"] == "top" else 16) for t in board.tracks if t["net"] == net]
        out += [tag("via", x=float(v["x"]), y=float(h - v["y"]), extent="1-16", drill=float(v["drill"]), diameter=float(v["d"]))
                for v in board.vias if v["net"] == net]
        areas = [({"in1": 2, "in2": 15}[p["layer"]], p["area"]) for p in board.planes if p["net"] == net]
        areas += [(layer, board.outline) for layer in (1, 16) if net == board.rules["pour_net"]]
        for layer, area in areas:
            area = inset(board.outline, board.rules["edge_clearance_mm"]) if area is board.outline else area
            out.append('<polygon width="0.2" layer="%d" isolate="%.4f">' % (layer, board.rules["clearance_mm"]))
            out += [tag("vertex", x=float(x), y=float(h - y)) for x, y in area] + ["</polygon>"]
        out.append("</signal>")
    out += ["</signals>", "</board>", "</drawing>", "</eagle>", ""]
    return write_text(os.path.join(out_dir, board.name + "-eagle.brd"), "\n".join(out))


# --- LibrePCB -------------------------------------------------------------------------------------

def check_librepcb(project, settings, out_dir):
    """Run LibrePCB's own checks on an existing LibrePCB project (.lpp or .lppz)."""
    if not os.path.isfile(project):
        raise ForgeError("No such LibrePCB project: %s" % project)
    tool = tools.find("librepcb", settings=settings)
    code, out, err = run(tool.cmd + ["open-project", "--erc", "--drc", os.path.abspath(project)],
                         timeout=settings["pcb"]["timeout_s"])
    return {"ok": code == 0, "output": (out + err).strip()}


# --- circuit simulation ---------------------------------------------------------------------------

BUILTIN_MODELS = {"D": ("dforge", ".model dforge d is=2.5n n=1.75 rs=0.6 cjo=4p bv=100 tt=4n"),
                  "LED": ("ledforge", ".model ledforge d is=1e-20 n=1.6 rs=5 cjo=20p")}


def spice_deck(board):
    """Build a SPICE deck from the same nets that go to the board."""
    sim = board.data.get("sim")
    if not sim or not sim.get("lines"):
        raise ForgeError("The board file has no sim section",
                         'Add for example: "sim": {"lines": ["V1 VCC 0 5", ".tran 1u 1m"], "expect": {}}')

    def node(net):
        return "0" if net.upper() in ("GND", "0") else re.sub(r"[^\w]", "_", net)
    lines, used, problems = ["%s board simulation" % board.name], set(), []
    for part in board.parts:
        ref, numbers = part["ref"], list(dict.fromkeys(p["number"] for p in part["shape"]["pads"] if p["number"]))
        nodes = {n: node(board.pin_net.get("%s.%s" % (ref, n)) or "nc_%s_%s" % (ref, n)) for n in numbers}
        custom = part.get("spice")
        kind = re.match(r"[A-Z]+", ref).group(0)
        if custom == "skip" or not numbers:
            continue
        if custom:
            def fill(match, nodes=nodes, ref=ref):
                if match.group(1) not in nodes:
                    raise ForgeError("%s: spice text uses pin %s, which does not exist" % (ref, match.group(1)))
                return nodes[match.group(1)]
            lines += re.sub(r"\{(\w+)\}", fill, custom.replace("{ref}", ref)).split("\n")
        elif kind in ("R", "C", "L") and len(numbers) == 2:
            try:
                value = parse_number(_plain_value(part["value"]))
            except ForgeError:
                problems.append("%s: value %r is not a number" % (ref, part["value"]))
                continue
            lines.append("%s %s %s %.6g" % (ref, nodes[numbers[0]], nodes[numbers[1]], value))
        elif kind in ("D", "LED") and len(numbers) == 2:
            # Pad 1 is the cathode, as in the usual footprints.
            model_kind = "LED" if kind == "LED" or "LED" in part["footprint"].upper() or "LED" in part["value"].upper() else "D"
            lines.append("D%s %s %s %s" % (ref, nodes["2"], nodes["1"], BUILTIN_MODELS[model_kind][0]))
            used.add(model_kind)
        elif kind in ("J", "H", "TP", "SW"):
            continue  # connectors, holes, test points and open switches carry no model
        else:
            problems.append('%s: no SPICE model. Add "spice": "X{ref} {1} {2} model" or "spice": "skip"' % ref)
    if problems:
        raise ForgeError("Cannot simulate the board:\n  " + "\n  ".join(problems))
    lines += [BUILTIN_MODELS[k][1] for k in sorted(used)] + list(sim["lines"])
    lines += ["*@expect %s %s" % (k, v) for k, v in sim.get("expect", {}).items()]
    if sim.get("plot"):
        lines.append("*@plot " + " ".join(sim["plot"]))
    return "\n".join(lines + [".end", ""])


def _plain_value(text):
    """'10k 1%' -> '10k', '4k7' -> '4.7k', '100nF' -> '100n', '1M' -> '1meg' (part values use M for mega)."""
    first = str(text).split()[0] if str(text).split() else ""
    match = re.match(r"^(\d+)([RrkKMmunp\u00b5])(\d+)$", first)
    if match:
        first = "%s.%s%s" % (match.group(1), match.group(3), match.group(2))
    first = re.sub(r"(?:F|H|ohms?|R|\u03a9)$", "", first)
    return re.sub(r"M$", "meg", first)


def simulate(path, settings, out_dir):
    board = open_board(path, settings, out_dir)
    deck = write_text(os.path.join(out_dir, board.name + "-sim.cir"), spice_deck(board))
    result = spice.run_deck(deck, out_dir, settings, settings["pcb"]["timeout_s"])
    result["deck"] = deck
    return result
