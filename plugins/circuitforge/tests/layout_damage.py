# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Marios Kouretis. This file uses KLayout, so unlike the rest of CircuitForge it is under the GPL.
"""Damage a clean cell drawing in several ways and report what the checks say. Used by test_chip.py."""
import json, sys
sys.path.insert(0, sys.argv[1]); sys.dont_write_bytecode = True
import klayout.db as db, layout_worker as lw
job = json.load(open("build/nand2_layout_job.json"))
def fresh():
    artist = lw.Artist(job); return artist, artist.draw()
def lvs(layout, top): return lw.compare(layout, top, "build/nand2_lvs.sp")[0]
a, l = fresh(); assert not lw.check_rules(l, a.top) and lvs(l, a.top)
a, l = fresh(); a.box("metal1", 0, -2, 1, -1.9); print("thin", len(lw.check_rules(l, a.top)))
a, l = fresh(); xs = [a.pins[n][0][0] for n in "ab"]; y = a.vdd_y + 0.9
a.box("metal1", xs[0], y - 0.19, xs[1], y + 0.19); print("short", lvs(l, a.top))
a, l = fresh(); a.top.shapes(a.index["via1"]).clear(); print("open", lvs(l, a.top))
a, l = fresh(); names = a.top.shapes(a.index["label"]); names.clear()
for net, spot in (("a", "b"), ("b", "a"), ("y", "y")): a.text(net, a.pins[spot][0][0], y)
a.text("vss", 0.2, 0.4); a.text("vdd", 0.2, a.vdd_y); print("swapped", lvs(l, a.top))
job["widths"]["nand2"][0] *= 1.5
a, l = fresh(); print("size", lvs(l, a.top))
