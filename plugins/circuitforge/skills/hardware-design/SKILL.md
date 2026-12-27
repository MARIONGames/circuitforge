---
name: hardware-design
description: Use when a request involves electronics or hardware and the level is unclear or it spans several levels, such as "design a circuit", "make a chip", "build a CPU", "make me a gadget", or choosing between a board, logic gates and transistors.
---

# Hardware design

Pick the level, use that skill, and report only what a check has shown.

## Pick the level

| The user wants | Use | Result |
|---|---|---|
| A physical board with parts on it | `pcb-design` | Factory files, parts list |
| Digital behaviour: counters, CPUs, state machines | `logic-design` | Verilog or VHDL, proved gates |
| Transistors, analog circuits, SPICE, chip layout | `chip-design` | Simulated circuit, GDS layout |
| To know what is installed, or a tool fails | `hardware-tools` | Working setup |

A request can cross levels. Finish and check one level before starting the next. A CPU, for example, is logic first; take only a small block of it down to transistors.

## The command

Every skill uses one program:

```
python "${CLAUDE_PLUGIN_ROOT}/scripts/cforge.py" doctor
```

If `${CLAUDE_PLUGIN_ROOT}` has not been filled in, the program is `scripts/cforge.py`, two folders above this file. If `python` is not found, use `python3` or `py -3`. The other skills write `cforge` for this command.

No single tool is required. The program finds what is installed and falls back to its own engine for boards. Do not steer the user to one vendor's tool because it happens to be installed.

## What the results mean

| Exit code | Meaning | What you may say |
|---|---|---|
| 0 | Every check passed | "It passed" and name the checks |
| 1 | A check failed | It does not work yet; fix it and run again |
| 2 | It could not run | Nothing is known; solve the cause |
| 3 | Nothing was checked | Nothing is known; add checks |

Change the design to satisfy a check. If the check itself is wrong, say so and explain before changing it.

## Report

1. What was made, and where the files are.
2. Which checks ran, with the measured numbers.
3. What was not checked. Always include: no real hardware has been tested.
