# CircuitForge

A plugin for Claude Code and Codex. It lets the agent design, simulate, test and lay out hardware at three levels:

- **Circuit boards:** routing, rule checks, circuit simulation, and the files a factory needs.
- **Digital logic:** Verilog and VHDL simulation, truth tables, and gates that are proved to match the source.
- **Chips:** transistor circuits in SPICE, and a checked layout drawn from Verilog.

Boards need nothing but Python. Logic and chips need a few free tools, which the plugin finds or installs for you.

## Install

You need Python 3.9 or newer.

**Claude Code**

```
claude plugin marketplace add MARIONGames/circuitforge
claude plugin install circuitforge@circuitforge
```

**Codex**

```
codex plugin marketplace add MARIONGames/circuitforge
codex plugin add circuitforge@circuitforge
```

Then start a new Codex session. If you have only the app or the VS Code extension, `npm install -g @openai/codex` adds the `codex` command, which uses the same `~/.codex` settings folder. Codex may ask you to approve commands, because the plugin keeps its tools in `~/.circuitforge`, outside your project.

Installing was tested with Codex 0.180. Designing in a full Codex session was not.

Next, ask the agent "which hardware tools do I have?". It can install most missing ones into a private folder, `~/.circuitforge`. That downloads up to about 250 MB and takes about 600 MB of disk space. Icarus Verilog, Java and KiCad are normal system programs, so the agent gives you the install command instead.

## Try it

- "Design a board that blinks an LED once a second."
- "Write a 4-bit counter, test it, and turn it into gates."
- "Build a full adder all the way down to transistors and show me the layout."

## Skills

| Skill | For |
|---|---|
| `hardware-design` | Choosing the right level, and what may be claimed from a result |
| `pcb-design` | Boards |
| `logic-design` | Verilog, VHDL, testbenches, gates |
| `chip-design` | Transistors, SPICE, layout |
| `hardware-tools` | Finding, installing and configuring tools |

## Tools

| Job | Built in | Also uses |
|---|---|---|
| Route a board | Yes | FreeRouting (Java 25) |
| Fetch parts with 3D models | | EasyEDA / LCSC library, through easyeda2kicad |
| Check a board | Yes | KiCad, as a second opinion |
| Factory files (Gerber, drill, parts, placement) | Yes | |
| Open the board elsewhere | KiCad project and Eagle-format board | |
| Simulate a board's circuit | | ngspice, or the library inside KiCad |
| Check a LibrePCB project | | LibrePCB |
| Simulate logic | | Icarus Verilog, GHDL, Digital (Java) |
| Verilog to gates | | Yosys |
| Simulate transistors | | ngspice, or the library inside KiCad |
| Chip layout | | KLayout |

The Eagle-format file was tested by importing it into KiCad. Fusion, Altium and EasyEDA have their own Eagle importers, which were not tested.

## Settings

Everything is on by default. To change something in one project, put a `circuitforge.json` in it:

```json
{
  "tools": { "kicad": { "enabled": false }, "icarus": { "path": "D:/iverilog/bin/iverilog.exe" } },
  "pcb": { "router": "builtin", "track_mm": 0.3 },
  "chip": { "vdd": 1.2 }
}
```

`python plugins/circuitforge/scripts/cforge.py config show` lists every setting.

## Limits

- No design has been built in real hardware. Passing every check does not replace testing a prototype.
- Boards have two or four layers. High-speed signals, radio, mains voltage and heat are not checked.
- Chip delays and power come from generic transistor models, so they are estimates.
- The chip layout follows teaching rules. A foundry needs its own design kit and a full tool flow.

## Tests

```
python plugins/circuitforge/tests/run_tests.py
```

About a minute and a half. Tests for missing tools are skipped and counted.

## License

Copyright (c) 2026 Marios Kouretis. All rights reserved.

Anyone may use CircuitForge free of charge, also for commercial work, and what you design with it is yours. You may not change it, share copies of it, sell it, or offer it as a service. To pass it on, share the link to this page. The full terms are in [LICENSE](LICENSE).

Three files that use KLayout are under the GPL instead, which is stated at the top of each. Tools that the plugin downloads keep their own licenses.
