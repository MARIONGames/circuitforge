---
name: pcb-design
description: Use when creating, placing, routing, checking, simulating or exporting a circuit board or schematic, or when the user mentions PCB, Gerber, footprint, DRC, ERC, BOM, FreeRouting, KiCad, Eagle, Fusion, Altium, EasyEDA or LibrePCB.
---

# Board design

One neutral JSON file describes the board. Every tool, KiCad included, is fed from it, so change the JSON and never the generated files. `cforge` means the command in the `hardware-design` skill: `python "${CLAUDE_PLUGIN_ROOT}/scripts/cforge.py"`. In Codex, the program is `../../scripts/cforge.py`, relative to the folder this file is in. If `python` is not found, use `python3` or `py -3`.

## Steps

1. Settle supply voltage, currents, connectors, size limits and who will solder it. Ask only about what you cannot assume, and state the rest. If the user does not want KiCad, run `cforge config set tools.kicad.enabled false` in the project first. Only the second check, the 3D view and the STEP file are lost.
2. Look up each chip's pinout in its datasheet. A wrong pin number passes every check, because the checks compare the board with your file.
3. `cforge new pcb NAME` writes a working example. Edit it.
4. `cforge pcb all NAME.json` routes, simulates, checks and exports.
5. Open `build/NAME.png` and look at it. Fix cramped or odd placement in the JSON, then repeat step 4.

Single steps: `route`, `sim`, `check`, `export`. Footprint names: `cforge pcb footprints`.

## The file

```json
{
  "name": "demo",
  "board": {"width_mm": 30, "height_mm": 20},
  "parts": [
    {"ref": "J1", "value": "5V", "footprint": "HEADER-1x02", "x": 4, "y": 10},
    {"ref": "R1", "value": "330", "footprint": "R_0805", "x": 14, "y": 6, "rot": 90},
    {"ref": "D1", "value": "LED", "footprint": "LED_0805", "x": 22, "y": 10, "rot": 90}
  ],
  "nets": {"VCC": ["J1.1", "R1.1"], "LED_A": ["R1.2", "D1.2"], "GND": ["J1.2", "D1.1"]},
  "no_connect": [],
  "power_nets": ["VCC", "GND"],
  "rules": {"track_mm": 0.25},
  "sim": {"lines": ["V1 VCC 0 5", ".tran 1u 1m", ".meas tran va find v(LED_A) at=0.5m"], "expect": {"va": "1.5..2.5"}}
}
```

- `x`, `y` are millimetres from the top-left corner to the part's centre. `rot` is 0, 90, 180 or 270. `side` is `top` or `bottom`.
- Every pad belongs in a net or in `no_connect`.
- Pad 1 of a diode or LED is the cathode.
- Give chips pin names and types, so the electrical check can work: `"pins": {"8": "VCC:power_in", "3": "OUT:output"}`. Types: passive, input, output, bidirectional, power_in, power_out, open_collector, no_connect.
- `power_nets` lists nets supplied from outside; they also get wide tracks.
- `"footprint": "file:part.kicad_mod"` loads any part in that open format. `"symbol": "file:part.kicad_sym"` loads its schematic symbol; `"symbol": "Timer:NE555D"` takes one from KiCad and needs KiCad.
- For simulation, a chip needs `"spice": "X{ref} {1} {2} model"`, or `"spice": "skip"`. `.meas` works with `.tran`, `.dc` and `.ac`, not with `.op`; for a steady voltage, use a short `.tran`.

## Bigger boards

- Real parts with 3D models: `cforge pcb part C15742 C7519` fetches LCSC numbers from the EasyEDA library into `parts/` and prints lines to paste, with pin names. Check those against the datasheet. The server refuses hurried requests: ask once, for all parts together. A part whose only 3D model is a `.wrl` file shows in KiCad's 3D view but is missing from the STEP file.
- Any outline: add `"outline": [[x, y], ...]` to `board`. It must fit inside `width_mm` x `height_mm`.
- Four layers: `"layers": 4, "planes": {"in1": "GND", "in2": "3V3"}`. An inner layer can also be a list of areas: `[{"net": "VBAT", "area": [[x, y], ...]}, ...]`, with a gap of at least `clearance_mm` between them.
- Copper that must not be left to the router, such as motor current or an antenna line: `"tracks": [{"net": "VBAT", "layer": "top", "w": 2, "points": [[x, y], ...]}]` and `"vias": [{"net": "VBAT", "x": 5, "y": 5}]`. For autorouted nets, set `"net_widths": {"MOTOR": 1}`.
- `"group": "Motor 1"` on parts draws a titled box in the KiCad schematic. `"labels": [{"text": "USB", "x": 5, "y": 5, "size": 1}]` prints text on the board.
- Above about 60 parts, write a small script that produces the JSON, and rerun it after each change.

## Placement

- Connectors at the edge. A 100 nF capacitor beside each chip's supply pin.
- Put parts that share a net together. Leave about 2 mm between parts, more around fine-pitch chips.
- The copper pour joins GND on both sides. Set `"pour_net": "none"` in `rules` for boards without one.

## If routing fails

What FreeRouting leaves open, the built-in router finishes, moving signal tracks if it must. If nets are still open, move parts apart first. Then switch router in `rules`: `"router": "freerouting"` or `"router": "builtin"`. For chips with 0.5 mm pin spacing, also lower `track_mm` to 0.2 and `clearance_mm` to 0.15, and tell the user, because some factories charge more for that.

## Before ordering

Tell the user to compare the part numbers and footprints with the real parts, and to look at the Gerbers in the factory's viewer. Not covered: more than four layers, high-speed signals, antennas, mains voltage, heat and safety approval.

Existing LibrePCB projects: `cforge pcb librepcb FILE.lppz`. Board editors that read Eagle files can open `NAME-eagle.brd`.
