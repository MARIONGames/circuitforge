"""Fetch parts from the EasyEDA / LCSC library: symbol, footprint and 3D model, saved as open KiCad-format files.

The download is done by the separate easyeda2kicad program. KiCad itself is not needed.
"""
import glob
import json
import math
import os
import re
import shutil
import tempfile
import time

from . import footprints, sexpr, tools
from .common import ForgeError, read_text, run, write_text

PAUSE = 2.0  # seconds between downloads; the server refuses clients that hurry


def fetch(numbers, folder, settings, say=print):
    """Save each LCSC number into folder/<number>/. Parts already there are not downloaded again."""
    wrong = [n for n in numbers if not re.match(r"^C\d+$", n)]
    if wrong:
        raise ForgeError("Not LCSC part numbers: %s" % ", ".join(wrong), "They look like C15742.")
    found, asked = [], False
    for number in dict.fromkeys(numbers):
        home = os.path.join(folder, number)
        if not os.path.isfile(os.path.join(home, "part.json")):
            if asked:
                time.sleep(PAUSE)
            _download(number, home, settings)
            asked = True
        found.append(json.loads(read_text(os.path.join(home, "part.json"))))
        say(describe(found[-1], folder))
    return found


def _download(number, home, settings):
    tool = tools.find("easyeda", settings=settings)
    with tempfile.TemporaryDirectory(prefix="cforge-part-") as work:
        code, out, err = run(tool.cmd + ["-m", "easyeda2kicad", "--full", "--lcsc_id=" + number,
                                         "--output", os.path.join(work, "p"), "--overwrite"], timeout=120)
        symbols, lands = glob.glob(os.path.join(work, "*.kicad_sym")), glob.glob(os.path.join(work, "p.pretty", "*.kicad_mod"))
        if not symbols or not lands:
            text = (out + err).strip()
            if "403" in text or "429" in text:
                raise ForgeError("EasyEDA refused %s because of too many requests" % number,
                                 "Wait some minutes, then run the same command again. Finished parts are kept.")
            raise ForgeError("EasyEDA has no complete part %s: %s" % (number, text[-300:] or "no answer"))
        name = os.path.splitext(os.path.basename(lands[0]))[0]
        os.makedirs(home, exist_ok=True)
        for model in glob.glob(os.path.join(work, "p.3dshapes", "*")):
            shutil.copyfile(model, os.path.join(home, os.path.basename(model)))
        # The downloaded footprint points into the temporary folder; its model now lies beside it.
        land = re.sub(r'\(model "[^"]*[/\\]([^"/\\]+)"', r'(model "\1"', read_text(lands[0]))
        write_text(os.path.join(home, name + ".kicad_mod"), _settle_model(land, home))
        write_text(os.path.join(home, number + ".kicad_sym"), read_text(symbols[0]))
    symbol = sexpr.child(sexpr.parse(read_text(os.path.join(home, number + ".kicad_sym"))), "symbol")
    fields = {str(p[1]): str(p[2]) for p in sexpr.children(symbol, "property")}
    pins = {str(sexpr.child(p, "number")[1]): str(sexpr.child(p, "name")[1]) for p in sexpr.walk(symbol, "pin")}
    pads = {p["number"] for p in footprints.read_kicad_mod(os.path.join(home, name + ".kicad_mod"))[0] if p["number"]}
    # part.json is written last, so its presence means the part is complete.
    write_text(os.path.join(home, "part.json"), json.dumps({
        "lcsc": number, "name": str(symbol[1]), "mpn": fields.get("MPN", ""), "manufacturer": fields.get("Manufacturer", ""),
        "datasheet": fields.get("Datasheet", ""), "footprint": name + ".kicad_mod", "symbol": number + ".kicad_sym", "pins": pins,
        "pads_without_symbol_pin": sorted(pads - set(pins)), "symbol_pins_without_pad": sorted(set(pins) - pads)},
        indent=1, ensure_ascii=False) + "\n")


def _settle_model(land, home):
    """Repair two faults of converted models: turned ones move away from their pads, and some are invisible."""
    match = re.search(r'\(model "([^"]+)"', land)
    path = os.path.join(home, match.group(1)) if match else ""
    if not path.endswith(".wrl") or not os.path.isfile(path):
        return land
    text = read_text(path)
    if re.search(r"transparency\s+1(\.0*)?\b", text):
        text = write_text(path, re.sub(r"transparency\s+1(\.0*)?\b", "transparency 0", text)) and read_text(path)
    points = [[float(v) * 2.54 for v in p.split()[:2]] for block in re.findall(r"point\s*\[(.*?)\]", text, re.S)
              for p in re.split(r"[,\n]", block) if len(p.split()) == 3]
    turn = re.search(r"\(rotate\s*\(xyz\s+\S+\s+\S+\s+(\S+?)\)", land)
    if not points or not turn or float(turn.group(1)) % 360 == 0:
        return land
    # The model's place on the footprint is already part of its points, so turning it also turns that place. Undo this.
    x, y = [(min(p[k] for p in points) + max(p[k] for p in points)) / 2 for k in (0, 1)]
    angle = math.radians(-float(turn.group(1)))
    dx, dy = x - x * math.cos(angle) + y * math.sin(angle), y - x * math.sin(angle) - y * math.cos(angle)

    def moved(found):
        old = [float(v) for v in found.group(1).split()]
        return "(offset (xyz %.3f %.3f %.3f))" % tuple(round(v, 3) + 0.0 for v in (old[0] + dx, old[1] + dy, old[2]))
    return re.sub(r"\(offset\s*\(xyz\s+([^)]*)\)\s*\)", moved, land, count=1)


def describe(part, folder):
    """Lines to paste into a board file, plus the pin names to wire it by."""
    base = "file:%s/%s/" % (folder.replace("\\", "/"), part["lcsc"])
    keys = {"value": part["name"], "footprint": base + part["footprint"], "symbol": base + part["symbol"],
            "lcsc": part["lcsc"], "mpn": part["mpn"]}

    def order(item):
        return [(0, int(t), "") if t.isdigit() else (1, 0, t) for t in re.findall(r"\d+|\D+", item[0])]
    lines = ["%s  %s  %s" % (part["lcsc"], part["name"], part["manufacturer"]), "  " + json.dumps(keys, ensure_ascii=False),
             "  pins: " + "  ".join("%s=%s" % p for p in sorted(part["pins"].items(), key=order))]
    if part["pads_without_symbol_pin"]:
        lines.append("  extra pads: %s (often a mounting tab or thermal pad; connect or list in no_connect)" % ", ".join(part["pads_without_symbol_pin"]))
    if part["symbol_pins_without_pad"]:
        lines.append("  WARNING: symbol pins without a pad: %s" % ", ".join(part["symbol_pins_without_pad"]))
    return "\n".join(lines)
