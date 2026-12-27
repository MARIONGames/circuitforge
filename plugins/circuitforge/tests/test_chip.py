import os
import unittest

from helpers import ROOT, Workspace, needs
from cforge_lib import chip, logic, spice, tools
from cforge_lib.common import read_text, run


@needs("ngspice")
class Spice(Workspace):
    def test_starter_deck(self):
        self.cforge("new", "spice", "inv")
        code, text = self.cforge("chip", "spice", "inv.cir")
        self.assertEqual(code, 0, text)
        self.assertIn("<svg", read_text(os.path.join("build", "inv.svg")))

    def test_a_missed_expectation_fails(self):
        self.cforge("new", "spice", "inv")
        self.write("inv.cir", read_text("inv.cir").replace("tphl < 100p", "tphl < 1p"))
        self.assertEqual(self.cforge("chip", "spice", "inv.cir")[0], 1)

    def test_rc_matches_theory(self):
        self.write("rc.cir", "rc\nv1 in 0 pulse(0 1 0 1n 1n 1 2)\nr1 in out 1k\nc1 out 0 1u\n.tran 5u 5m\n"
                             ".meas tran tau when v(out)=0.632121\n*@expect tau = 1m +- 1%\n.end\n")
        self.assertEqual(self.cforge("chip", "spice", "rc.cir")[0], 0)

    def test_the_deck_printed_in_the_skill_works(self):
        text = read_text(os.path.join(ROOT, "skills", "chip-design", "SKILL.md"))
        self.write("skill.cir", next(b for b in text.split("```\n") if b.startswith("RC low-pass")))
        self.assertEqual(self.cforge("chip", "spice", "skill.cir")[0], 0)

    def test_two_analyses_are_both_kept(self):
        self.write("two.cir", "two\nv1 in 0 dc 1 ac 1\nr1 in out 1k\nc1 out 0 1u\n.dc v1 0 1 0.1\n.ac dec 10 1 100k\n"
                              "*@plot v(out)\n.end\n")
        result = spice.run_deck("two.cir", settings=self.settings)
        self.assertEqual(len([f for f in result["files"] if f.endswith(".svg")]), 2, result)

    def test_errors_are_not_hidden(self):
        self.write("bad.cir", "bad\nm1 a b 0 0 nosuchmodel\nv1 a 0 1\nr1 b 0 1k\n.op\n.end\n")
        result = spice.run_deck("bad.cir", settings=self.settings)
        self.assertFalse(result["ok"])
        self.assertTrue(result["problems"])

    def test_no_expectation_means_no_verdict(self):
        self.write("rc.cir", "rc\nv1 in 0 1\nr1 in out 1k\nr2 out 0 1k\n.op\n.end\n")
        self.assertEqual(self.cforge("chip", "spice", "rc.cir")[0], 3)


@needs("ngspice")
class Cells(Workspace):
    def test_wide_cells_switch_correctly(self):
        for name in ("nand4", "nor3"):
            result = chip.characterize(name, self.settings)
            self.assertTrue(result["ok"], (name, result["checks"], result["problems"]))
            self.assertEqual(len(result["truth"]), 2 ** chip.CELLS[name])


@needs("ngspice", "yosys", "icarus")
class Transistors(Workspace):
    def test_latch_and_both_resets_match_the_rtl(self):
        self.write("mem.v", "module mem(input clk, r, d, output reg z, o, output reg l);\n"
                            "always @(posedge clk or negedge r) if (!r) z <= 0; else z <= d;\n"
                            "always @(posedge clk or negedge r) if (!r) o <= 1; else o <= d;\n"
                            "always @* if (clk) l = d;\nendmodule\n")
        self.write("mem_tb.v", "`timescale 1ns/1ps\nmodule mem_tb; reg clk=0, r=1, d=0; wire z,o,l; integer i;\n"
                               "mem dut(clk,r,d,z,o,l);\ninitial begin $dumpfile(\"m.vcd\"); $dumpvars; #1 r=0; #3 r=1;\n"
                               "for(i=0;i<8;i=i+1) begin #2 d=i[1]^i[0]; #2 clk=1; #2 if(z!==d||o!==d||l!==d) $display(\"FAIL\");"
                               " #2 clk=0; end\n#2 r=0; #2 if(z!==0||o!==1) $display(\"FAIL\"); $display(\"PASS\"); $finish; end\n"
                               "endmodule\n")
        result = chip.build(["mem.v"], self.settings, bench=["mem_tb.v"], do_layout=False)
        self.assertTrue(result["ok"], result["spice"])
        self.assertGreater(result["spice"]["compared"], 50)

    def test_a_wrong_transistor_circuit_is_caught(self):
        self.cforge("new", "chip", "adder")
        synth = logic.synthesize(["adder.v"], self.settings)
        instances, port_map = chip.flatten_gates(logic.load_netlist(synth["netlist"], "adder"))
        index = next(i for i, inst in enumerate(instances) if inst[1] == "nand2")
        instances[index] = (instances[index][0], "nor2") + instances[index][2:]
        result = chip._verify(["adder.v"], self.settings, "adder", instances, port_map, None, None, os.path.abspath("build"))
        self.assertFalse(result["ok"])
        self.assertTrue(result["mismatches"])


@needs("klayout")
class Layout(Workspace):
    def test_cells_are_clean(self):
        for name in ("inv", "nand2", "nor4"):
            drawn = chip.layout_cell(name, self.settings)
            self.assertTrue(drawn["ok"], (name, drawn["drc"][:3], drawn["lvs_messages"][:5]))
            self.assertEqual(drawn["devices"], 2 * chip.CELLS[name])
            self.assertTrue(all(os.path.getsize(f) > 100 for f in drawn["files"]))

    def test_damage_is_caught(self):
        """Damage a clean drawing in three ways; the matching check must notice each one."""
        chip.layout_cell("nand2", self.settings)
        tool = tools.find("klayout", settings=self.settings)
        code, out, err = run(tool.cmd + [os.path.join(os.path.dirname(os.path.abspath(__file__)), "layout_damage.py"), os.path.join(ROOT, "scripts", "cforge_lib")])
        self.assertEqual(code, 0, err)
        found = dict(line.split() for line in out.splitlines())
        self.assertGreater(int(found["thin"]), 0)
        self.assertEqual([found[k] for k in ("short", "open", "swapped", "size")], ["False"] * 4)


@needs("ngspice", "yosys", "icarus", "klayout")
class WholeChip(Workspace):
    def test_verilog_to_layout(self):
        self.cforge("new", "chip", "adder")
        code, text = self.cforge("chip", "build", "adder.v")
        self.assertEqual(code, 0, text)
        self.assertEqual(text.count("PASS"), 5, text)
        self.assertTrue(os.path.getsize(os.path.join("build", "adder.gds")) > 1000)


if __name__ == "__main__":
    unittest.main()
