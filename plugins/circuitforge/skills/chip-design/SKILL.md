---
name: chip-design
description: Use when working with transistors, CMOS gates, standard cells, analog circuits, SPICE or ngspice decks, propagation delay, transistor sizing, chip layout, GDS, DRC or LVS, or when turning Verilog into transistors or silicon.
---

# Transistors and chips

`cforge` means `python "${CLAUDE_PLUGIN_ROOT}/scripts/cforge.py"` (see the `hardware-design` skill). In Codex, the program is `../../scripts/cforge.py`, relative to the folder this file is in. If `python` is not found, use `python3` or `py -3`.

| Need | Command |
|---|---|
| Verilog all the way to a checked layout | `cforge chip build NAME.v` |
| The same for a design with a clock or many inputs | `cforge chip build NAME.v --tb NAME_tb.v` |
| One gate: truth table, delay, layout | `cforge chip cell nand2` |
| Any circuit of your own | `cforge new spice NAME`, edit, `cforge chip spice NAME.cir` |

Cells: inv, nand2 to nand4, nor2 to nor4. Clocked designs use flip-flops made from nand3.

## What `chip build` proves

1. The gates equal the Verilog (formal proof).
2. The transistor circuit gives the same outputs as the Verilog, in SPICE, for every tested input.
3. The layout obeys the drawing rules.
4. The drawn transistors and wires equal the circuit that was simulated, port by port.

Without `--tb` it tries every input combination, which only suits blocks without memory. Test the Verilog with `logic-design` first: this command refuses a failing testbench.

Look at `build/NAME_layout.png` and `build/NAME_verify.svg` before reporting.

## Your own SPICE deck

The first line is always a title. Put the pass conditions in the deck:

```
RC low-pass, 1 ms time constant
v1 in 0 pulse(0 1 0 1n 1n 1 2)
r1 in out 1k
c1 out 0 1u
.tran 5u 5m
.meas tran tau when v(out)=0.632
*@expect tau = 1m +- 2%
*@plot v(in) v(out)
.end
```

Conditions: `< 100p`, `>= 1.7`, `1.7..1.9`, `= 1m +- 2%`. Work out the expected value by hand first. A deck without `*@expect` ends in `NO VERDICT`.

In SPICE `m` is milli and `meg` is mega. Every node needs a DC path to ground.

## Sizing

- Holes are slower than electrons, so the PMOS is about twice as wide as the NMOS.
- Transistors in series are widened by the number in series. The cells do this already.
- Change sizes and supply with settings such as `cforge config set chip.nmos_width_um 0.8`.

## Limits to state

- The default transistor models are generic 0.18 um class. Delay and power are estimates, good for comparing designs. For real numbers, set `chip.model_file` and the two model names to a foundry's models.
- The drawing rules are teaching rules. A foundry will not accept the layout as it is; that needs the foundry's design kit and a full flow such as LibreLane.
- Cells sit in one row, so this suits blocks up to a few hundred transistors. For larger designs use `--no-layout` or `--no-spice`, and say which step was skipped.
