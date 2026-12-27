import copy
import json
import os
import unittest
import zipfile

from helpers import ROOT, Workspace, needs
from cforge_lib import board as model
from cforge_lib import footprints, gerber, kicad, pcb, router, tools
from cforge_lib.common import ForgeError, read_text, run

with open(os.path.join(ROOT, "templates", "pcb", "NAME.json"), encoding="utf-8") as handle:
    BLINKER = json.load(handle)
BLINKER["name"] = "blinker"
SMALL = {"name": "small", "board": {"width_mm": 20, "height_mm": 12},
         "parts": [{"ref": "R1", "value": "1k", "footprint": "R_0805", "x": 5, "y": 6},
                   {"ref": "R2", "value": "2k", "footprint": "R_0805", "x": 14, "y": 6}],
         "nets": {"A": ["R1.1", "R2.2"], "B": ["R1.2", "R2.1"]}}


class Boards(Workspace):
    def load(self, data, **rules):
        self.settings["pcb"].update({"check_with": "builtin", "router": "builtin"}, **rules)
        return model.load(self.write("b.json", data), self.settings)

    def routed(self, data=SMALL, **rules):
        board = self.load(copy.deepcopy(data), **rules)
        router.route(board, self.settings, self.folder)
        return board

    def errors(self, board):
        return [i["text"] for i in model.check_layout(board) if i["level"] == "error"]


class Validation(Boards):
    def test_every_mistake_is_listed_at_once(self):
        bad = copy.deepcopy(SMALL)
        bad["nets"] = {"A": ["R1.1", "R9.1"], "B": ["R1.1"]}
        bad["parts"][1]["footprint"] = "R_9999"
        with self.assertRaises(ForgeError) as caught:
            self.load(bad)
        text = str(caught.exception)
        for expected in ("R9.1, which does not exist", "is in both A and B", "R1.2 is not in any net", "Unknown footprint"):
            self.assertIn(expected, text)

    def test_circuit_rules(self):
        data = copy.deepcopy(BLINKER)
        data["power_nets"] = []
        texts = " ".join(i["text"] for i in model.check_circuit(self.load(data)))
        self.assertIn("nothing supplies it", texts)
        data = copy.deepcopy(BLINKER)
        data["parts"][1]["pins"]["7"] = "DISCH:output"
        data["nets"]["OUT"].append("U1.7")
        data["nets"]["DISCH"].remove("U1.7")
        self.assertIn("outputs fight", " ".join(i["text"] for i in model.check_circuit(self.load(data))))

    def test_overlapping_parts_stop_routing(self):
        data = copy.deepcopy(SMALL)
        data["parts"][1]["x"] = 6
        self.write("o.json", data)
        code, text = self.cforge("pcb", "route", "o.json")
        self.assertEqual(code, 2)
        self.assertIn("R1 and R2 overlap", text)


class Footprints(unittest.TestCase):
    def test_pin_counts_and_spacing(self):
        for name, count in (("SOIC-14", 14), ("TSSOP-20", 20), ("QFP-32_7x7_P0.8", 32), ("DIP-28W", 28), ("HEADER-2x5", 10),
                            ("SOT-23", 3), ("SOT-23-5", 5), ("TO-92", 3), ("TERMINAL-3", 3), ("AXIAL-10.16", 2)):
            pads = footprints.get(name)["pads"]
            self.assertEqual({p["number"] for p in pads}, {str(i + 1) for i in range(count)}, name)
            for i, a in enumerate(pads):
                for b in pads[i + 1:]:
                    self.assertGreater(model.distance(model.pad_shape(a), model.pad_shape(b)), 0.15, name)

    @needs("kicad")
    def test_agree_with_kicad_libraries(self):
        for mine, theirs in (("SOIC-8", "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm"), ("R_0805", "Resistor_SMD:R_0805_2012Metric"),
                             ("SOT-23", "Package_TO_SOT_SMD:SOT-23"), ("DIP-14", "Package_DIP:DIP-14_W7.62mm"),
                             ("TSSOP-16", "Package_SO:TSSOP-16_4.4x5mm_P0.65mm"),
                             ("QFP-32_7x7_P0.8", "Package_QFP:TQFP-32_7x7mm_P0.8mm")):
            a = sorted(footprints.get(mine)["pads"], key=lambda p: int(p["number"]))
            b = sorted(footprints.get("kicad:" + theirs)["pads"], key=lambda p: int(p["number"]))
            self.assertEqual(len(a), len(b), mine)
            dx, dy = a[0]["x"] - b[0]["x"], a[0]["y"] - b[0]["y"]
            for p, q in zip(a, b):
                self.assertAlmostEqual(p["x"] - q["x"], dx, delta=0.13, msg=mine)
                self.assertAlmostEqual(p["y"] - q["y"], dy, delta=0.13, msg=mine)


class LayoutChecks(Boards):
    def test_clean_board_then_five_kinds_of_damage(self):
        board = self.routed()
        self.assertEqual(self.errors(board), [])
        tracks = board.tracks
        board.tracks = [t for t in tracks if t["net"] != "A"]
        self.assertIn("net A is not fully connected", " ".join(self.errors(board)))
        extra = {"net": "A", "layer": "top", "x1": 5, "y1": 3, "x2": 5, "y2": 9, "w": 0.25}
        board.tracks = tracks + [dict(extra, x1=5.9125, x2=5.9125)]
        self.assertIn("touching", " ".join(self.errors(board)))
        board.tracks = tracks + [dict(extra, x1=2, x2=10, y1=0.2, y2=0.2)]
        self.assertIn("board edge", " ".join(self.errors(board)))
        board.tracks = tracks + [dict(extra, w=0.1, x1=10, x2=10, y1=2, y2=2.2)]
        self.assertIn("wide", " ".join(self.errors(board)))
        board.tracks = tracks
        board.vias = board.vias + [{"net": "A", "x": 10, "y": 1.5, "d": 0.5, "drill": 0.4}]
        self.assertIn("too little copper", " ".join(self.errors(board)))

    def test_nearly_too_close_is_exact(self):
        a, b = ([(0, 0), (10, 0)], 0.125), ([(0, 0.45), (10, 0.45)], 0.125)
        self.assertAlmostEqual(model.distance(a, b), 0.2)
        self.assertLess(model.distance(([(0, 0), (4, 4)], 0.1), ([(0, 4), (4, 0)], 0.1)), 0)

    def test_fast_and_general_distance_agree(self):
        shapes = [([(1, 1), (4, 1), (4, 2), (1, 2)], 0.0), ([(1, 1), (5, 3)], 0.3), ([(2, 2)], 0.7)]
        for shape in shapes:
            for x in range(0, 13):
                for y in range(0, 9):
                    point = (x / 2, y / 2)
                    slow = model.distance(shape, ([point], 0.0))
                    fast = model.point_gap(shape, *point)
                    if slow > 0 or fast > 0:
                        self.assertAlmostEqual(slow, fast, places=9)


class Routing(Boards):
    def test_bottom_side_rotation_and_crossing_nets(self):
        data = {"name": "mix", "board": {"width_mm": 30, "height_mm": 24}, "parts": [
            {"ref": "U1", "value": "x", "footprint": "SOIC-8", "x": 9, "y": 12, "rot": 90},
            {"ref": "U2", "value": "y", "footprint": "SOIC-8", "x": 21, "y": 12, "side": "bottom", "rot": 270}],
            "nets": {"N%d" % i: ["U1.%d" % i, "U2.%d" % (9 - i)] for i in range(1, 9)}}
        board = self.routed(data)
        self.assertEqual(self.errors(board), [])
        self.assertTrue(board.vias)

    def test_impossible_board_is_reported(self):
        data = copy.deepcopy(SMALL)
        with self.assertRaises(ForgeError) as caught:
            self.routed(data, edge_clearance_mm=5.9)
        self.assertIn("could not finish", str(caught.exception))

    @needs("freerouting")
    def test_freerouting_result_passes_our_own_checks(self):
        board = self.load(copy.deepcopy(BLINKER))
        board.rules["router"] = "freerouting"
        router.route(board, self.settings, self.folder)
        self.assertEqual(board.router, "freerouting")
        self.assertEqual(self.errors(board), [])


class Factory(Boards):
    def test_package_is_complete(self):
        board = self.routed()
        files = gerber.export(board, self.folder)
        with zipfile.ZipFile(files[-1]) as bundle:
            names = bundle.namelist()
            for part in ("F_Cu", "B_Cu", "F_Mask", "B_Mask", "F_Silkscreen", "Edge_Cuts"):
                text = bundle.read("small-%s.gbr" % part).decode()
                self.assertTrue(text.rstrip().endswith("M02*"))
                self.assertIn("%MOMM*%", text)
        self.assertEqual(any("PTH" in n for n in names), bool(board.vias))
        self.assertIn("R1", read_text(os.path.join(self.folder, "small-parts.csv")))

    def test_kicad_files_follow_the_switch(self):
        """Missing KiCad: still write the open project files. Switched off by the user: write none."""
        board = self.routed()
        checks = {"circuit": [], "layout": []}
        for enabled in (True, False):
            self.settings["tools"]["kicad"]["enabled"] = enabled
            folder = os.path.join(self.folder, "on" if enabled else "off")
            files = pcb.export(board, checks, folder, self.settings)
            self.assertTrue(any(f.endswith("-gerbers.zip") for f in files))
            self.assertEqual(any("kicad" in f for f in files), enabled)
            self.assertEqual(os.path.isdir(os.path.join(folder, "kicad")), enabled)

    def test_a_failing_board_gets_no_factory_files(self):
        board = self.routed()
        board.tracks = []
        board.save_layout(os.path.join(self.folder))
        code, text = self.cforge("pcb", "export", "b.json", "--out", self.folder)
        self.assertEqual(code, 1, text)
        self.assertIn("no factory files were written", text)
        self.assertFalse(os.path.exists("small-gerbers.zip"))


@needs("kicad")
class SecondOpinion(Boards):
    def test_kicad_agrees_and_catches_damage(self):
        board = self.routed(BLINKER)
        self.assertEqual(kicad.check(board, self.folder, self.settings), [])
        kept = board.tracks
        board.tracks = [t for t in kept if t["net"] != "TIMING"]
        self.assertTrue(any("unconnected" in i["text"] for i in kicad.check(board, self.folder, self.settings)))
        # Both must see a track that joins two nets, and one that only comes too close to a pad.
        for damage in ({"layer": "top", "x1": 10.5, "y1": 7.09, "x2": 17.09, "y2": 6},
                       {"layer": "bottom", "x1": 2, "y1": 10.65, "x2": 6, "y2": 10.65}):
            board.tracks = kept + [dict(damage, net="OUT", w=0.3)]
            self.assertTrue(self.errors(board))
            self.assertTrue(any(i["level"] == "error" for i in kicad.check(board, self.folder, self.settings)))


@needs("kicad")
class KicadSymbols(Boards):
    def test_real_symbols_unconnected_pins_and_board_match(self):
        data = copy.deepcopy(BLINKER)
        data["parts"][1]["symbol"] = "Timer:NE555D"
        data["nets"]["CV"].remove("U1.5")
        data["nets"]["CV"] = ["C2.1", "R3.1"]
        data["nets"]["OUT"] = ["U1.3", "D1.2"]
        data["nets"]["LED_A"] = ["R3.2", "C2.2"]
        data["nets"]["GND"].remove("C2.2")
        data["no_connect"] = ["U1.5"]
        board = self.routed(data)
        issues = kicad.check(board, self.folder, self.settings)
        self.assertEqual([i["text"] for i in issues if "board vs schematic" in i["text"]], [])


@needs("kicad")
class EagleFormat(Boards):
    def test_eagle_file_reads_back(self):
        board = self.routed(BLINKER)
        source = pcb.write_eagle(board, self.folder)
        tool = tools.find("kicad", settings=self.settings)
        env = kicad._private_settings(tool)
        code, out, err = run(tool.cmd + ["pcb", "import", "--format", "eagle", "--report-format", "text", "-o", "back.kicad_pcb",
                                         source], env=env)
        self.assertEqual(code, 0, err)
        self.assertIn("Footprints: %d" % len(board.parts), out)
        self.assertIn("Tracks: %d" % len(board.tracks), out)
        code, out, err = run(tool.cmd + ["pcb", "drc", "-o", "back.rpt", "back.kicad_pcb"], env=env)
        self.assertIn("Found 0 unconnected", out)


@needs("ngspice")
class CircuitSimulation(Boards):
    def test_blinker_period(self):
        self.load(copy.deepcopy(BLINKER))
        result = pcb.simulate("b.json", self.settings, self.folder)
        self.assertTrue(result["ok"], result)
        self.assertAlmostEqual(result["measures"]["period"], 0.693 * (10e3 + 2 * 68e3) * 10e-6, delta=0.02)

    def test_wrong_part_value_fails(self):
        data = copy.deepcopy(BLINKER)
        next(p for p in data["parts"] if p["ref"] == "R2")["value"] = "6k8"
        self.load(data)
        self.assertFalse(pcb.simulate("b.json", self.settings, self.folder)["ok"])

    def test_missing_model_is_an_error(self):
        data = copy.deepcopy(BLINKER)
        del data["parts"][1]["spice"]
        with self.assertRaises(ForgeError):
            pcb.spice_deck(self.load(data))

    def test_part_values(self):
        for text, plain in (("4k7", "4.7k"), ("100nF", "100n"), ("1M", "1meg"), ("330R", "330"), ("10k 1%", "10k"), ("2R2", "2.2")):
            self.assertEqual(pcb._plain_value(text), plain)


class SkillExample(Boards):
    @needs("ngspice")
    def test_the_board_printed_in_the_skill_works(self):
        text = read_text(os.path.join(ROOT, "skills", "pcb-design", "SKILL.md"))
        self.write("demo.json", text.split("```json\n", 1)[1].split("```", 1)[0])
        self.cforge("config", "set", "pcb.router", "builtin")
        code, out = self.cforge("pcb", "all", "demo.json")
        self.assertEqual(code, 0, out)


if __name__ == "__main__":
    unittest.main()
