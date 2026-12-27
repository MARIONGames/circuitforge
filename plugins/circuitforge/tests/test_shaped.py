"""Boards with a custom outline, four layers, hand-placed copper, slots and imported parts."""
import csv
import json
import os
import unittest
import zipfile

from helpers import Workspace, needs

from cforge_lib import board as model
from cforge_lib import easyeda, footprints, gerber, kicad, pcb, router, tools
from cforge_lib.common import read_text

HERE = os.path.dirname(os.path.abspath(__file__))

SLOTTED = """(footprint "SLOT" (layer "F.Cu")
  (pad "1" thru_hole oval (at 0 0) (size 1.6 2.6) (drill oval 0.8 1.8) (layers "*.Cu" "*.Mask"))
  (pad "2" smd rect (at 3 0) (size 1 1) (layers "F.Cu" "F.Paste" "F.Mask"))
  (pad "" np_thru_hole circle (at 0 3) (size 1 1) (drill 1) (layers "*.Cu" "*.Mask"))
  (fp_line (start -1 -1.5) (end 3.6 3.6) (stroke (width 0.1) (type solid)) (layer "F.Fab"))
  (model "thing.wrl" (offset (xyz 0 0 1)) (scale (xyz 1 1 1)) (rotate (xyz 0 0 90))))"""

SYMBOL = """(kicad_symbol_lib (version 20211014) (generator test)
  (symbol "THING" (in_bom yes) (on_board yes)
    (property "Reference" "U" (id 0) (at 0 5 0) (effects (font (size 1.27 1.27))))
    (symbol "THING_0_1"
      (rectangle (start -5.08 2.54) (end 5.08 -2.54) (stroke (width 0) (type default)) (fill (type background)))
      (pin unspecified line (at -7.62 0 0) (length 2.54) (name "A" (effects (font (size 1.27 1.27)))) (number "1" (effects (font (size 1.27 1.27))))))))"""


def cross_board():
    """A plus-shaped four-layer board with a supply area split across one inner layer."""
    def r(ref, x, y, group="Load"):
        return {"ref": ref, "value": "1k", "footprint": "R_0603", "x": x, "y": y, "group": group, "lcsc": "C21190"}
    return {
        "name": "cross",
        "board": {"width_mm": 40, "height_mm": 40, "layers": 4,
                  "outline": [[13, 0], [27, 0], [27, 13], [40, 13], [40, 27], [27, 27], [27, 40], [13, 40], [13, 27], [0, 27], [0, 13], [13, 13]],
                  "planes": {"in1": "GND", "in2": [{"net": "VBAT", "area": [[0, 13], [19.8, 13], [19.8, 27], [0, 27]]},
                                                   {"net": "3V3", "area": [[20.2, 13], [40, 13], [40, 27], [20.2, 27]]}]}},
        "parts": [{"ref": "J1", "value": "IN", "footprint": "HEADER-1x3", "x": 5, "y": 20, "group": "Supply"},
                  {"ref": "U1", "value": "THING", "footprint": "file:slot.kicad_mod", "symbol": "file:thing.kicad_sym", "x": 20, "y": 6,
                   "pins": {"1": "IN:input", "2": "TAB"}, "mpn": "T-1", "group": "Chip"},
                  r("R1", 17, 34), r("R2", 23, 34), r("R3", 35, 17), r("R4", 35, 23), r("R5", 16, 20), r("R6", 24, 20)],
        "nets": {"GND": ["J1.1", "R1.1", "R3.1", "R5.1"], "VBAT": ["J1.2", "R2.1", "R5.2"], "3V3": ["J1.3", "R4.1", "R6.1"],
                 "SIG": ["U1.1", "R1.2", "R3.2", "R4.2"], "OUT": ["U1.2", "R2.2", "R6.2"]},
        "power_nets": ["GND", "VBAT", "3V3"], "net_widths": {"SIG": 0.35},
        "tracks": [{"net": "VBAT", "layer": "bottom", "w": 1.5, "points": [[5, 20], [9, 20]]}],
        "vias": [{"net": "VBAT", "x": 9, "y": 20}],
        "labels": [{"text": "FRONT", "x": 20, "y": 1.6}],
        "rules": {"pour_net": "", "track_mm": 0.2, "clearance_mm": 0.15, "power_track_mm": 0.4, "via_mm": 0.6, "via_drill_mm": 0.3}}


class Shaped(Workspace):
    def setUp(self):
        super().setUp()
        self.write("slot.kicad_mod", SLOTTED)
        self.write("thing.kicad_sym", SYMBOL)
        self.write("thing.wrl", "#VRML V2.0 utf8\nShape { geometry Box { size 1 1 1 } }\n")

    def load(self, data=None, **changes):
        data = data or cross_board()
        data.update(changes)
        return model.load(self.write("cross.json", data), self.settings)

    def texts(self, board):
        return "\n".join(i["text"] for i in model.check_layout(board) if i["level"] == "error")


class ShapeRules(Shaped):
    def test_mistakes_in_shape_and_planes_are_named(self):
        data = cross_board()
        data["board"]["outline"][0] = [50, 30]
        data["board"]["planes"] = {"in1": "NOPE"}
        data["net_widths"] = {"GONE": 1}
        with self.assertRaises(Exception) as caught:
            self.load(data)
        for text in ("must stay inside", "crosses itself", "needs \"planes\" for in1 and in2", "NOPE", "net_widths: GONE"):
            self.assertIn(text, str(caught.exception))

    def test_parts_and_copper_must_stay_on_the_shape(self):
        data = cross_board()
        data["parts"][2].update(x=5, y=5)          # inside the rectangle, but off the plus
        data["tracks"].append({"net": "SIG", "w": 0.35, "points": [[13.2, 5], [16, 5]]})
        found = self.texts(self.load(data))
        self.assertIn("R1 is outside the board", found)
        self.assertRegex(found, r"track \(SIG\) is 0\.02 mm from the board edge")

    def test_copper_keeps_a_quarter_millimetre_from_bare_holes(self):
        board = self.load()                        # U1 has a 1 mm unplated hole at (20, 9)
        for gap, bad in ((0.20, True), (0.26, False)):
            x = 20 + 0.5 + gap + 0.1
            board.tracks = [{"net": "OUT", "layer": "bottom", "x1": x, "y1": 8, "x2": x, "y2": 10, "w": 0.2}]
            self.assertEqual("unplated hole of U1" in self.texts(board), bad, gap)

    def test_plane_joins_only_what_it_reaches(self):
        board = self.load()
        vbat = self.texts(board)
        self.assertIn("net GND is not fully connected", vbat)       # top pads have no via yet
        for pad in (p for p in board.pads if p["net"] == "GND" and not p["drill"]):
            x = pad["x"]
            board.tracks.append({"net": "GND", "layer": "top", "x1": x, "y1": pad["y"], "x2": x, "y2": pad["y"] + 1.2, "w": 0.4})
            board.vias.append({"net": "GND", "x": x, "y": pad["y"] + 1.2, "d": 0.6, "drill": 0.3})
        self.assertNotIn("net GND", self.texts(board))
        # A 3V3 via on the VBAT side lands on the wrong copper, so it must not count as connected.
        pads = [p for p in board.pads if p["net"] == "3V3" and not p["drill"]]
        for pad, x, y in zip(pads, (18, 36), (25, 25.5)):
            board.vias.append({"net": "3V3", "x": x, "y": y, "d": 0.6, "drill": 0.3})
        self.assertIn("net 3V3 is not fully connected", self.texts(board))

    def test_a_row_of_holes_can_cut_a_plane(self):
        data = cross_board()
        data["board"]["planes"]["in2"] = "3V3"
        board = self.load(data)
        items = model.copper(board)
        ends = [{"net": "GND", "x": x, "y": 20.0, "d": 0.6, "drill": 0.3} for x in (3.0, 37.0)]
        wall = [{"net": "SIG", "x": 30.0, "y": 12.8 + 0.7 * k, "d": 0.6, "drill": 0.3} for k in range(22)]
        for vias, joined in ((ends, True), (ends + wall, False)):
            board.vias = vias
            items = model.copper(board)
            root = model.connections(board, items).root
            two = [i for i, item in enumerate(items) if item["what"] == "via" and item["net"] == "GND"]
            self.assertEqual(root(two[0]) == root(two[1]), joined)


class ShapedRouting(Shaped):
    def test_builtin_router_uses_planes_and_keeps_hand_placed_copper(self):
        self.settings["pcb"]["router"] = "builtin"
        board = self.load()
        router.route(board, self.settings, ".")
        self.assertEqual(self.texts(board), "")
        self.assertIn(board.fixed_tracks[0], board.tracks)
        self.assertTrue(all(t["w"] == 0.35 for t in board.tracks if t["net"] == "SIG"))
        ground = [t for t in board.tracks if t["net"] == "GND"]
        self.assertLess(sum(abs(t["x1"] - t["x2"]) + abs(t["y1"] - t["y2"]) for t in ground), 12)  # short hops to the plane

    def walled(self, **changes):
        """Net WALL runs from edge to edge on both layers, so net A cannot cross."""
        def r(ref, x, y):
            return {"ref": ref, "value": "1k", "footprint": "R_0603", "x": x, "y": y, "rot": 90}
        data = {"name": "cross", "board": {"width_mm": 20, "height_mm": 14},
                "parts": [r("R1", 3, 7), r("R2", 17, 7), r("R3", 10, 3), r("R4", 10, 11)],
                "nets": {"A": ["R1.1", "R2.1"], "WALL": ["R3.1", "R4.2"]}, "no_connect": ["R1.2", "R2.2", "R3.2", "R4.1"],
                "rules": {"pour_net": "none", "track_mm": 0.2, "clearance_mm": 0.2}}
        data.update(changes)
        board = self.load(data)
        one, two = [next(p for p in board.pads if p["pin"] == pin) for pin in ("R3.1", "R4.2")]
        side = 11.5
        path = [(one["x"], one["y"]), (side, one["y"]), (side, two["y"]), (two["x"], two["y"])]
        board.tracks = [{"net": "WALL", "layer": "top", "x1": a[0], "y1": a[1], "x2": b[0], "y2": b[1], "w": 0.2}
                        for a, b in zip(path, path[1:])]
        for layer in ("top", "bottom"):
            board.tracks.append({"net": "WALL", "layer": layer, "x1": side, "y1": 0.6, "x2": side, "y2": 13.4, "w": 0.2})
        board.vias = [{"net": "WALL", "x": side, "y": 0.8, "d": 0.6, "drill": 0.3}]
        return board

    def test_finishing_pushes_a_signal_aside_to_join_an_open_net(self):
        board = self.walled()
        self.assertEqual(list(model.open_nets(board)), ["A"])
        self.assertEqual(router.finish(board), [])
        self.assertEqual(self.texts(board), "")
        self.assertTrue(any(t["net"] == "A" for t in board.tracks))

    def test_finishing_leaves_wide_nets_alone_and_says_what_is_still_open(self):
        board = self.walled(net_widths={"WALL": 0.2})
        before = (list(board.tracks), list(board.vias))
        self.assertEqual(router.finish(board), ["A"])
        self.assertEqual((board.tracks, board.vias), before)

    def test_finishing_adds_only_the_missing_way_to_the_plane(self):
        self.settings["pcb"]["router"] = "builtin"
        board = self.load()
        router.route(board, self.settings, ".")
        pad = next(p for p in board.pads if p["pin"] == "R5.1")
        board.tracks = [t for t in board.tracks if t["net"] != "GND" or abs(t["x1"] - pad["x"]) + abs(t["y1"] - pad["y"]) > 4]
        board.vias = [v for v in board.vias if v["net"] != "GND" or abs(v["x"] - pad["x"]) + abs(v["y"] - pad["y"]) > 4]
        self.assertEqual(list(model.open_nets(board)), ["GND"])
        kept, vias = list(board.tracks), len(board.vias)
        self.assertEqual(router.finish(board), [])
        self.assertEqual(self.texts(board), "")
        self.assertTrue(all(t in board.tracks for t in kept))
        self.assertEqual(len(board.vias), vias + 1)

    def test_a_via_to_the_plane_prefers_a_free_spot_over_evicting_a_signal(self):
        self.settings["pcb"]["router"] = "builtin"
        board = self.load()
        router.route(board, self.settings, ".")
        pad = next(p for p in board.pads if p["pin"] == "R5.1")

        def near(x, y):
            return abs(x - pad["x"]) + abs(y - pad["y"]) < 4
        board.tracks = [t for t in board.tracks if not (near(t["x1"], t["y1"]) or near(t["x2"], t["y2"]))
                        or t["net"] not in ("GND", "OUT")]
        board.vias = [v for v in board.vias if v["net"] != "GND" or not near(v["x"], v["y"])]
        for k in range(5):                     # the signal fills the underside around the pad, but not further out
            y = pad["y"] - 1.0 + 0.5 * k
            board.tracks.append({"net": "OUT", "layer": "bottom", "x1": pad["x"] - 1.2, "y1": y, "x2": pad["x"] + 1.2, "y2": y, "w": 0.2})
        kept = list(board.tracks)
        self.assertEqual(list(model.open_nets(board)), ["GND"])
        self.assertEqual(router.finish(board), [])
        self.assertTrue(all(t in board.tracks for t in kept))

    @needs("freerouting")
    def test_freerouting_uses_planes_and_keeps_hand_placed_copper(self):
        self.settings["pcb"]["router"] = "freerouting"
        board = self.load()
        router.route(board, self.settings, ".")
        self.assertEqual(self.texts(board), "")
        self.assertEqual(board.tracks.count(board.fixed_tracks[0]), 1)
        self.assertTrue(all(abs(t["w"] - 0.35) < 1e-6 for t in board.tracks if t["net"] == "SIG"))


class ShapedFactory(Shaped):
    def test_printed_lines_stop_before_labels_and_names(self):
        plain = gerber.silkscreen(self.load(labels=[]))["top"]["outline"]
        edge = next(line for line in plain if line[0] == line[2] and line[0] > 22 and line[1] < 7 < line[3])  # right side of U1
        board = self.load(labels=[{"text": "MID", "x": edge[0], "y": 7, "size": 1.0}])
        for x0, y0, x1, y1 in gerber.silkscreen(board)["top"]["outline"]:
            self.assertFalse(x0 == x1 == edge[0] and min(y0, y1) < 7.5 and max(y0, y1) > 6.5, (x0, y0, x1, y1))

    def routed(self):
        self.settings["pcb"]["router"] = "builtin"
        self.write("cross.json", cross_board())
        return pcb.route("cross.json", self.settings, "build")

    def test_factory_files_cover_all_layers(self):
        board = self.routed()
        gerber.export(board, "build")
        with zipfile.ZipFile("build/cross-gerbers.zip") as bundle:
            texts = {n.split("-", 1)[1]: bundle.read(n).decode() for n in bundle.namelist()}
        self.assertIn("Copper,L2,Inr", texts["In1_Cu.gbr"])
        self.assertIn("Copper,L3,Inr", texts["In2_Cu.gbr"])
        self.assertIn("Copper,L4,Bot", texts["B_Cu.gbr"])
        self.assertIn("Plated,1,4,PTH", texts["PTH.drl"])
        self.assertRegex(texts["PTH.drl"], r"G00X20\.000Y33\.500\nM15\nG01X20\.000Y34\.500\nM16")  # 0.8 x 1.8 slot at (20, 6)
        self.assertEqual(texts["Edge_Cuts.gbr"].count("D01*"), 12)
        with open("build/cross-parts.csv", encoding="utf-8") as handle:
            rows = list(csv.DictReader(handle))
        self.assertIn("C21190", [r["LCSC part"] for r in rows])

    @needs("klayout")
    def test_inner_layers_match_the_netlist_when_read_back(self):
        """Read the Gerbers with KLayout and check which holes each inner copper piece touches."""
        board = self.routed()
        gerber.export(board, "build")
        holes = [[p["net"], p["x"], 40 - p["y"]] for p in board.pads if p["drill"] and p["plated"]]
        holes += [[v["net"], v["x"], 40 - v["y"]] for v in board.vias]
        self.write("holes.json", holes)
        files = ["build/fab/cross-In1_Cu.gbr", "build/fab/cross-In2_Cu.gbr"]
        code, out, err = pcb.run([tools.private_python(), os.path.join(HERE, "gerber_reader.py"), "holes.json"] + files, timeout=60)
        self.assertEqual(code, 0, err)
        found = {path[16:22]: pieces for path, pieces in json.loads(out).items()}
        for name, pieces in found.items():
            self.assertTrue(all(len(nets) == 1 for nets, *_ in pieces), (name, pieces))
        large = {name: sorted(p[0][0] for p in pieces if p[1] > 50) for name, pieces in found.items()}
        self.assertEqual(large, {"In1_Cu": ["GND"], "In2_Cu": ["3V3", "VBAT"]})
        for pieces in found.values():  # nothing sticks out past the edge clearance
            self.assertGreater(min(p[2] for p in pieces), 0.49)
            self.assertLess(max(p[3] for p in pieces), 39.51)

    @needs("klayout")
    def test_all_connections_can_be_rebuilt_from_the_factory_files(self):
        board = self.routed()

        def rebuilt():
            gerber.export(board, "build")
            pads = [[p["net"] or p["pin"], p["pin"], p["x"], 40 - p["y"], None if p["drill"] else 0 if p["layers"] == ["top"] else 3]
                    for p in board.pads if p["plated"]]
            self.write("pads.json", pads)
            files = ["build/fab/cross-%s" % n for n in ("PTH.drl", "F_Cu.gbr", "In1_Cu.gbr", "In2_Cu.gbr", "B_Cu.gbr")]
            code, out, err = pcb.run([tools.private_python(), os.path.join(HERE, "gerber_reader.py"), "--netlist", "pads.json"] + files, timeout=60)
            self.assertEqual(code, 0, err)
            return json.loads(out)
        good = rebuilt()
        self.assertEqual((good["open"], good["short"], good["pads_without_copper"]), ({}, [], []))
        board.tracks.append({"net": "SIG", "layer": "top", "x1": 16.2, "y1": 34.0, "x2": 23.8, "y2": 34.0, "w": 0.35})  # bridges R1 and R2
        self.assertTrue(rebuilt()["short"])
        board.tracks = [t for t in board.tracks if t["net"] != "SIG"]
        self.assertIn("SIG", rebuilt()["open"])

    def test_eagle_file_has_the_inner_copper(self):
        board = self.routed()
        text = read_text(pcb.write_eagle(board, "build"))
        self.assertEqual(text.count('<polygon width="0.2" layer="2"'), 1)
        self.assertEqual(text.count('<polygon width="0.2" layer="15"'), 2)
        self.assertEqual(text.count('layer="20"/>'), 12)


class ShapedKicad(Shaped):
    @needs("kicad")
    def test_kicad_agrees_and_catches_a_cut_plane(self):
        self.settings["pcb"].update(router="builtin", check_with="kicad")
        self.write("cross.json", cross_board())
        pcb.route("cross.json", self.settings, "build")
        _, results = pcb.check("cross.json", self.settings, "build")
        self.assertEqual([i["text"] for v in results.values() for i in v], [])
        text = read_text("build/kicad/cross.kicad_pcb")
        self.assertIn('"In1.Cu" power', text)
        self.assertIn("(drill oval 0.8 1.8", text)
        self.assertIn("${KIPRJMOD}/models/thing.wrl", text)
        self.assertTrue(os.path.isfile("build/kicad/models/thing.wrl"))
        sheet = read_text("build/kicad/cross.kicad_sch")
        for title in ('(text "Supply"', '(text "Load"', '(text "Chip"', '"C21190"', "(pin input line"):
            self.assertIn(title, sheet)
        stored = json.loads(read_text("build/cross.layout.json"))
        stored["vias"] = [v for v in stored["vias"] if v["net"] != "GND"]
        self.write("build/cross.layout.json", stored)
        _, results = pcb.check("cross.json", self.settings, "build")
        self.assertTrue(any("not fully connected" in i["text"] for i in results["layout"]))
        self.assertTrue(any("unconnected" in i["text"].lower() for i in results["kicad"]))


class ShapedModel(Shaped):
    @needs("kicad")
    def test_a_part_without_a_solid_model_does_not_spoil_the_step_file(self):
        board = self.load()                                # U1 has only thing.wrl, which STEP cannot hold
        kicad.write_all(board, "build")
        for path in kicad.export(board, "build", self.settings):
            self.assertGreater(os.path.getsize(path), 1000)
        self.write("build/kicad/cross.kicad_pcb", "(broken")
        with self.assertRaises(Exception):
            kicad.export(board, "build", self.settings)


class PartImport(Workspace):
    def fake(self, answer=(0, "", ""), files=True):
        def run(cmd, timeout=0, **_):
            self.calls += 1
            work = os.path.dirname(cmd[cmd.index("--output") + 1])
            if files:
                os.makedirs(os.path.join(work, "p.pretty"))
                os.makedirs(os.path.join(work, "p.3dshapes"))
                for name, text in (("p.kicad_sym", SYMBOL), ("p.pretty/SLOT.kicad_mod", SLOTTED.replace("thing.wrl", "C:/x/p.3dshapes/thing.wrl")),
                                   ("p.3dshapes/thing.wrl", "#VRML")):
                    self.write(os.path.join(work, name), text)
            return answer
        self.calls = 0
        old = easyeda.run, easyeda.PAUSE, tools.find
        self.addCleanup(lambda: (setattr(easyeda, "run", old[0]), setattr(easyeda, "PAUSE", old[1]), setattr(tools, "find", old[2])))
        easyeda.run, easyeda.PAUSE = run, 0
        tools.find = lambda name, **_: tools.Tool(name, ["python"], "test")

    def test_import_is_complete_and_happens_once(self):
        self.fake()
        said = []
        for _ in range(2):
            part = easyeda.fetch(["C1"], "parts", self.settings, said.append)[0]
        self.assertEqual(self.calls, 1)
        self.assertEqual((part["pins"], part["pads_without_symbol_pin"]), ({"1": "A"}, ["2"]))
        self.assertIn('"footprint": "file:parts/C1/SLOT.kicad_mod"', said[0])
        shape = footprints.get("file:parts/C1/SLOT.kicad_mod")
        self.assertTrue(os.path.isfile(shape["models"][0]["path"]))
        self.assertEqual([p.get("slot") for p in shape["pads"]], [(0.8, 1.8), None, None])

    def test_turned_and_invisible_models_are_repaired(self):
        # This box sits 1 mm above the origin. Turning it by half a turn puts it 1 mm below, so 2 mm must come back.
        self.write("m.wrl", "#VRML V2.0 utf8\nmaterial { transparency 1.0 }\npoint [ -1 %.5f 0, 1 %.5f 0 ]" % (0 / 2.54, 2 / 2.54))
        land = '(footprint "X" (model "m.wrl"\n (offset (xyz 0.000 0.000 0.500))\n (scale (xyz 1 1 1))\n (rotate (xyz 0 0 %s))\n))'
        self.assertIn("(offset (xyz 0.000 2.000 0.500))", easyeda._settle_model(land % "180", "."))
        self.assertIn("(offset (xyz 0.000 0.000 0.500))", easyeda._settle_model(land % "0", "."))
        self.assertIn("transparency 0 ", read_text("m.wrl"))

    def test_refusal_and_bad_numbers_are_explained(self):
        self.fake((1, "", "HTTP Error 403: Forbidden"), files=False)
        with self.assertRaisesRegex(Exception, "too many requests"):
            easyeda.fetch(["C1"], "parts", self.settings)
        self.assertFalse(os.path.exists("parts/C1/part.json"))
        code, out = self.cforge("pcb", "part", "ESP32")
        self.assertEqual(code, 2)
        self.assertIn("Not LCSC part numbers", out)


if __name__ == "__main__":
    unittest.main()
