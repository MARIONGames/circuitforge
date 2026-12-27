---
name: hardware-tools
description: Use when setting up, configuring, choosing or troubleshooting hardware design tools such as KiCad, LibrePCB, Icarus Verilog, GHDL, Yosys, ngspice, KLayout, FreeRouting, Digital or Java, or when a CircuitForge command says a tool was not found or is turned off.
---

# Hardware tools

`cforge` means `python "${CLAUDE_PLUGIN_ROOT}/scripts/cforge.py"` (see the `hardware-design` skill). In Codex, the program is `../../scripts/cforge.py`, relative to the folder this file is in. If `python` is not found, use `python3` or `py -3`.

1. `cforge doctor` lists every tool, where it was found, and which jobs work now.
2. `cforge setup` installs what is missing into `~/.circuitforge/tools`. Nothing goes system-wide. Tell the user first that it downloads up to about 250 MB and takes about 600 MB of disk space. `cforge setup yosys klayout` installs only those two.
3. Icarus Verilog, Java and KiCad are system programs. `doctor` prints the install command. Ask the user before running it.

`cforge setup --remove` deletes the private folder.

## What each tool adds

| Job | Tools |
|---|---|
| Boards | None needed. FreeRouting (with Java 25) routes dense boards. KiCad adds a second check, a 3D view and STEP |
| Parts from the EasyEDA / LCSC library | easyeda (the easyeda2kicad program) |
| Existing LibrePCB projects | LibrePCB |
| Verilog, VHDL | Icarus Verilog, GHDL |
| Digital `.dig` circuits | Digital, Java |
| Gates | Yosys |
| Transistors | ngspice, either the program or the library that comes with KiCad |
| Chip layout | KLayout |

## Settings

Everything is on by default. `cforge config show` prints every setting. A project's `circuitforge.json` overrides the user's `~/.circuitforge/config.json`, which overrides the defaults.

| Wish | Command |
|---|---|
| Never use KiCad, nor write its files | `cforge config set tools.kicad.enabled false` |
| Point to a tool | `cforge config set tools.icarus.path "D:/iverilog/bin/iverilog.exe"` |
| Choose the router | `cforge config set pcb.router builtin` (or `freerouting`, `auto`) |
| Choose the board checks | `cforge config set pcb.check_with builtin` (or `kicad`, `auto`) |
| For all projects | add `--user` |

## Problems

| Message | Fix |
|---|---|
| `was not found` | Run the command it prints, or set the tool's path |
| `turned off in the settings` | The user chose this. Ask before turning it on |
| `UnsupportedClassVersionError` | FreeRouting needs Java 25. Install it; the newest Java found is used |
| `refused ... too many requests` | EasyEDA limits downloads. Wait some minutes and run the same command; finished parts are kept |
| Yosys takes a minute the first time | Normal for the private copy; later runs take seconds |
| `Not allowed to write` | The sandbox blocks the private folder `~/.circuitforge`. Ask the user to approve the command, or set `CIRCUITFORGE_HOME` to a folder inside the project; tools must then be installed there again |
| `did not finish within` | Raise `logic.timeout_s`, `chip.timeout_s` or `pcb.timeout_s`, unless the design never stops |
