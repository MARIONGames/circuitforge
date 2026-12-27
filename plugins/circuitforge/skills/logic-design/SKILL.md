---
name: logic-design
description: Use when writing, testing or debugging digital logic, including Verilog, SystemVerilog, VHDL, RTL, testbenches, truth tables, state machines, adders, CPUs, waveforms, Icarus Verilog, GHDL, Yosys, or Digital .dig circuits, or when a simulation shows x values.
---

# Digital logic

A design works when a self-checking testbench says so. `cforge` means `python "${CLAUDE_PLUGIN_ROOT}/scripts/cforge.py"` (see the `hardware-design` skill). In Codex, the program is `../../scripts/cforge.py`, relative to the folder this file is in. If `python` is not found, use `python3` or `py -3`.

## Steps

1. Write down inputs, outputs, clock, reset and what happens at the edges (overflow, empty, simultaneous events).
2. `cforge new logic NAME` writes a working counter and testbench. Edit both, testbench first.
3. `cforge logic lint NAME.v`
4. `cforge logic sim NAME.v NAME_tb.v`
5. Break the design on purpose once and confirm the testbench fails. Undo it.
6. `cforge logic synth NAME.v` turns it into gates and proves they match the source.

| Need | Command |
|---|---|
| Every input combination of a small block | `cforge logic table NAME.v` |
| A waveform picture from a VCD file | `cforge logic wave build/NAME_tb.vcd --signals NAME_tb.dut.count` |
| VHDL | `cforge logic sim NAME.vhd NAME_tb.vhd` |
| Tests stored in a Digital circuit | `cforge logic digital NAME.dig` |
| Several top modules | add `--top NAME` |

## The testbench

- Print `PASS` only after comparing outputs with values worked out separately from the design. Print `FAIL` with time, actual and expected.
- Compare with `!==`, which also catches `x`.
- Include `$dumpfile("NAME_tb.vcd"); $dumpvars;`. Plain `$dumpvars` is needed for the chip step.
- End with `$finish`.
- The words "error" or "fail" in the output count as a failure, unless they read like "0 errors".

`NO VERDICT` means the run finished without checking anything.

## Common faults

| Symptom | Cause |
|---|---|
| Outputs stay `x` | Reset never had an edge. Start it inactive, assert it, then release it |
| Results are one cycle off | Outputs were read at the clock edge. Read them shortly after |
| Simulation and gates differ | Incomplete `if` or `case` in `always @*`, or `=` used in clocked blocks |
| "Cannot tell which module is the top" | Pass `--top` |
| Synthesis fails but simulation runs | Delays, `initial` or file reads inside the design |

`synth` takes Verilog. It proves that the gates equal your source; it does not prove that the source is what the user wanted.

To go on to transistors, use `chip-design`.
