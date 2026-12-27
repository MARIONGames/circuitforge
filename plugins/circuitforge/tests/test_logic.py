import os
import unittest

from helpers import Workspace, needs
from cforge_lib import logic, waves
from cforge_lib.common import ForgeError, read_text

ADDER = "module add(input [1:0] a, b, output [2:0] y); assign y = a + b; endmodule\n"


@needs("icarus")
class Simulation(Workspace):
    def test_starter_passes_and_draws_waves(self):
        self.cforge("new", "logic", "counter")
        code, text = self.cforge("logic", "sim", "counter.v", "counter_tb.v")
        self.assertEqual(code, 0, text)
        self.assertIn("RESULT: PASS", text)
        self.assertIn("<svg", read_text(os.path.join("build", "counter_tb.svg")))

    def test_a_broken_design_fails(self):
        self.cforge("new", "logic", "counter")
        self.write("counter.v", read_text("counter.v").replace("count + 4'd1", "count + 4'd2"))
        self.assertEqual(self.cforge("logic", "sim", "counter.v", "counter_tb.v")[0], 1)

    def test_a_silent_testbench_proves_nothing(self):
        self.write("quiet.v", "module quiet; initial begin #5 $finish; end endmodule\n")
        code, text = self.cforge("logic", "sim", "quiet.v")
        self.assertEqual(code, 3)
        self.assertIn("NO VERDICT", text)

    def test_syntax_errors_are_reported(self):
        self.write("bad.v", "module bad; assign = 1; endmodule\n")
        code, text = self.cforge("logic", "sim", "bad.v")
        self.assertEqual(code, 2)
        self.assertIn("did not compile", text)

    def test_endless_simulation_is_stopped(self):
        self.settings["logic"]["timeout_s"] = 2
        self.write("loop.v", "module loop; reg c = 0; always #1 c = !c; endmodule\n")
        with self.assertRaises(ForgeError):
            logic.simulate(["loop.v"], self.settings)

    def test_vcd_reader(self):
        self.cforge("new", "logic", "counter")
        self.cforge("logic", "sim", "counter.v", "counter_tb.v")
        vcd = waves.read_vcd(os.path.join("build", "counter_tb.vcd"))
        count = vcd["signals"]["counter_tb.dut.count"]
        self.assertEqual(count["width"], 4)
        self.assertEqual(waves.value_at(count["changes"], 10 ** 9), "0000")  # 16 enabled cycles wrap to zero


@needs("yosys", "icarus")
class Synthesis(Workspace):
    def test_truth_table(self):
        self.write("add.v", ADDER)
        table = logic.truth_table(["add.v"], self.settings)
        self.assertEqual(len(table["rows"]), 16)
        for a, b, y in table["rows"]:
            self.assertEqual(int(a, 2) + int(b, 2), int(y, 2))

    def test_gates_are_proved_and_tampering_is_caught(self):
        self.write("add.v", ADDER)
        result = logic.synthesize(["add.v"], self.settings)
        self.assertTrue(result["equivalent"])
        self.assertTrue(set(result["gates"]) <= {"NAND", "NOR", "NOT"})
        path = os.path.join("build", "add_gates.v")
        text = read_text(path)
        self.assertIn("&", text)
        self.write(path, text.replace("&", "|", 1))
        self.assertFalse(logic.prove_equal("src0_add.v", "add", self.settings, os.path.abspath("build"))[0])

    def test_sequential_design_is_proved(self):
        self.cforge("new", "logic", "counter")
        result = logic.synthesize(["counter.v"], self.settings)
        self.assertTrue(result["equivalent"], result["detail"])
        self.assertEqual(result["gates"]["DFF_PN0"], 4)

    def test_state_machines_and_memories_are_proved(self):
        """Yosys may renumber states, and has no proof model for memories. Neither may fail a correct design."""
        self.write("fsm.v", """module fsm(input clk, input rst_n, input go, output a, output b);
  reg [1:0] s; reg [2:0] t; assign a = s == 1; assign b = s == 2;
  always @(posedge clk or negedge rst_n)
    if (!rst_n) begin s <= 0; t <= 0; end
    else if (t == 5) begin t <= 0; s <= s == 0 ? 1 : s == 1 ? 2 : 0; end
    else if (go) t <= t + 1;
endmodule
""")
        self.write("ram.v", """module ram(input clk, input we, input [1:0] at, input [1:0] d, output [1:0] q);
  reg [1:0] m [0:3]; assign q = m[at];
  always @(posedge clk) if (we) m[at] <= d;
endmodule
""")
        for name in ("fsm", "ram"):
            result = logic.synthesize([name + ".v"], self.settings, out_dir=name)
            self.assertTrue(result["equivalent"], name + result["detail"][-300:])
            path = os.path.join(name, name + "_gates.v")
            text = read_text(path)
            self.write(path, text.replace(" & ", " | ", 1) if " & " in text else text.replace(" | ", " & ", 1))
            self.assertNotEqual(text, read_text(path))
            self.assertFalse(logic.prove_equal("src0_%s.v" % name, name, self.settings, os.path.abspath(name))[0], name)

    def test_top_must_be_clear(self):
        self.write("two.v", "module a(input x, output y); assign y=x; endmodule\n"
                            "module b(input x, output y); assign y=x; endmodule\n")
        with self.assertRaises(ForgeError):
            logic.synthesize(["two.v"], self.settings)


@needs("ghdl")
class Vhdl(Workspace):
    def test_pass_and_fail(self):
        self.write("inv.vhd", "library ieee; use ieee.std_logic_1164.all;\nentity inv is port(a : in std_logic; y : out "
                              "std_logic); end entity;\narchitecture r of inv is begin y <= not a; end architecture;\n")
        bench = ("library ieee; use ieee.std_logic_1164.all;\nentity inv_tb is end entity;\narchitecture t of inv_tb is "
                 "signal a, y : std_logic := '0'; begin\n dut: entity work.inv port map(a, y);\n process begin\n  a <= '0'; "
                 "wait for 1 ns; assert y = '%s' report \"FAIL\" severity error;\n  report \"PASS\"; wait;\n end process;\n"
                 "end architecture;\n")
        self.write("good_tb.vhd", bench % "1")
        self.write("bad_tb.vhd", bench % "0")
        self.assertEqual(self.cforge("logic", "sim", "inv.vhd", "good_tb.vhd")[0], 0)
        self.assertEqual(self.cforge("logic", "sim", "inv.vhd", "bad_tb.vhd", "--out", "b2")[0], 1)


if __name__ == "__main__":
    unittest.main()
