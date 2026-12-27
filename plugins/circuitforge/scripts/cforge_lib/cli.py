"""Command line for CircuitForge. Exit codes: 0 pass, 1 a check failed, 2 cannot run, 3 nothing was checked."""
import argparse
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor

from . import board as board_model
from . import chip, config, easyeda, footprints, logic, pcb, setup_tools, spice, tools, waves
from .common import EXIT_CHECK_FAILED, EXIT_ERROR, EXIT_NO_VERDICT, EXIT_OK, ForgeError, read_text, write_text

TEMPLATES = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "templates")


def show_files(paths):
    for path in paths:
        print("  wrote %s" % os.path.relpath(path) if os.path.splitdrive(os.path.abspath(path))[0]
              == os.path.splitdrive(os.getcwd())[0] else "  wrote %s" % path)


# --- setup ----------------------------------------------------------------------------------------

def doctor(args, settings):
    def inspect(name):
        if not settings["tools"][name]["enabled"]:
            return {"tool": name, "status": "off", "detail": "turned off in the settings"}
        try:
            tool = tools.find(name, required=False, settings=settings)
            if tool is None:
                return {"tool": name, "status": "missing", "detail": tools.how_to_get(name)}
            return {"tool": name, "status": "ok", "detail": tools.version(tool), "source": tool.source, "path": tool.path}
        except ForgeError as exc:
            return {"tool": name, "status": "broken", "detail": "%s %s" % (exc, exc.hint)}
    with ThreadPoolExecutor(max_workers=4) as pool:
        rows = list(pool.map(inspect, config.TOOLS))
    have = {r["tool"] for r in rows if r["status"] == "ok"}
    jobs = {
        "Design, route, check and export boards": True,
        "Second board check, 3D view and STEP (KiCad)": "kicad" in have,
        "Autoroute dense boards (FreeRouting)": "freerouting" in have,
        "Fetch parts from the EasyEDA / LCSC library": "easyeda" in have,
        "Simulate Verilog": "icarus" in have, "Simulate VHDL": "ghdl" in have,
        "Verilog to gates, with proof": "yosys" in have,
        "Simulate transistors and analog circuits": "ngspice" in have,
        "Chip layout with rule checks": "klayout" in have,
        "Full Verilog-to-chip build": {"icarus", "yosys", "ngspice", "klayout"} <= have}
    if args.json:
        print(json.dumps({"tools": rows, "jobs": jobs}, indent=2))
        return EXIT_OK
    print("Tools")
    for row in rows:
        where = "  [%s]" % row["source"] if row.get("source") else ""
        print("  %-8s %-12s %s%s" % (row["status"], row["tool"], row["detail"], where))
    print("What works now")
    for job, ready in jobs.items():
        print("  %-4s %s" % ("yes" if ready else "no", job))
    return EXIT_OK


def setup(args, settings):
    if args.remove:
        print("Removed %s" % setup_tools.remove_all())
        return EXIT_OK
    results = setup_tools.install(args.tools, settings)
    if not results:
        print("Nothing to install: every tool this command can install is present or turned off.")
    for name, outcome in results.items():
        if outcome.startswith("not available"):
            print("  %s: %s" % (name, outcome))
    return EXIT_ERROR if any(r.startswith("FAILED") for r in results.values()) else EXIT_OK


def configure(args, settings):
    if args.action == "show":
        print(json.dumps(settings, indent=2))
    elif args.action == "path":
        print("user settings:    %s" % config.user_file())
        print("project settings: %s" % (config.project_file() or "none (would be %s)" % os.path.abspath(config.PROJECT_FILE)))
    elif args.action == "get":
        node = settings
        for key in (args.key or "").split("."):
            if not isinstance(node, dict) or key not in node:
                raise ForgeError("Unknown setting %s" % args.key, "See all settings with: config show")
            node = node[key]
        print(json.dumps(node, indent=2))
    else:
        if args.key is None or args.value is None:
            raise ForgeError("Give a setting and a value", "Example: config set pcb.router builtin")
        path, value = config.set_value(args.key, args.value, args.user)
        print("%s = %s   (saved in %s)" % (args.key, json.dumps(value), path))
    return EXIT_OK


def new(args, _settings):
    if not args.name.replace("_", "a").isalnum() or not args.name[0].isalpha():
        raise ForgeError("Names use letters, digits and _ and start with a letter")
    source = os.path.join(TEMPLATES, args.kind)
    made = []
    os.makedirs(args.dir, exist_ok=True)
    for entry in sorted(os.listdir(source)):
        target = os.path.join(args.dir, entry.replace("NAME", args.name))
        if os.path.exists(target):
            raise ForgeError("%s already exists" % target, "Choose another name or --dir.")
        made.append(write_text(target, read_text(os.path.join(source, entry)).replace("NAME", args.name)))
    show_files(made)
    return EXIT_OK


# --- logic ----------------------------------------------------------------------------------------

def logic_command(args, settings):
    if args.action == "lint":
        result = logic.lint(args.files, settings)
        print("\n".join(result["messages"]) or "No warnings.")
        return EXIT_OK if result["ok"] else EXIT_CHECK_FAILED
    if args.action == "table":
        print(logic.format_table(logic.truth_table(args.files, settings, args.top, args.out)))
        return EXIT_OK
    if args.action == "synth":
        result = logic.synthesize(args.files, settings, args.top, args.out)
        print("%s: %s" % (result["top"], ", ".join("%s x%d" % kv for kv in result["gates"].items()) or "no gates"))
        print(logic.proof_line(result["equivalent"]))
        if not result["equivalent"]:
            print(result["detail"])
        show_files(result["files"])
        return EXIT_OK if result["equivalent"] else EXIT_CHECK_FAILED
    if args.action == "wave":
        vcd = waves.read_vcd(args.files[0])
        show_files([write_text(os.path.splitext(args.files[0])[0] + ".svg",
                               waves.vcd_svg(vcd, args.signals.split(",") if args.signals else None,
                                             os.path.basename(args.files[0])))])
        return EXIT_OK
    result = logic.digital_test(args.files[0], settings) if args.action == "digital" \
        else logic.simulate(args.files, settings, args.top, args.out)
    print(result["output"].rstrip())
    show_files(result.get("files", []))
    return verdict_code(result["verdict"])


def verdict_code(verdict):
    if verdict == "none":
        print("NO VERDICT: the run printed neither PASS nor FAIL, so nothing was proved. Make the testbench check its outputs.")
        return EXIT_NO_VERDICT
    print("RESULT: %s" % verdict.upper())
    return EXIT_OK if verdict == "pass" else EXIT_CHECK_FAILED


# --- chips ----------------------------------------------------------------------------------------

def chip_command(args, settings):
    if args.action == "spice":
        result = spice.run_deck(args.files[0], args.out, settings, settings["chip"]["timeout_s"])
        return spice_verdict(result)
    if args.action == "cell":
        code = EXIT_OK
        for name in args.files:
            result = chip.characterize(name, settings, args.out)
            print(name)
            for bits, expected, ok in result["truth"]:
                print("  %s %s -> %s" % ("PASS" if ok else "FAIL", " ".join(bits), expected))
            good = result["ok"]
            print("  falling %s, rising %s (generic models: estimates)" % tuple(
                spice.format_number(result["measures"][k], "s") if k in result["measures"] else "no result" for k in ("tphl", "tplh")))
            print("\n".join("  problem: " + p for p in result["problems"]) or "", end="\n" if result["problems"] else "")
            if not args.no_layout:
                drawn = chip.layout_cell(name, settings, args.out)
                print(chip.layout_report(drawn))
                show_files(drawn["files"])
                good = good and drawn["ok"]
            code = code if good else EXIT_CHECK_FAILED
        return code
    result = chip.build(args.files, settings, args.top, args.tb, args.tb_top, args.out, not args.no_spice, not args.no_layout)
    print(result["top"])
    print(chip.report(result))
    show_files([result["netlist"]] + (result["layout"]["files"] if result["layout"] else []))
    print("RESULT: %s" % ("PASS" if result["ok"] else "FAIL"))
    return EXIT_OK if result["ok"] else EXIT_CHECK_FAILED


def spice_verdict(result):
    print(spice.report(result))
    show_files(result["files"])
    if result["ok"] and not result["checks"]:
        print("NO VERDICT: the simulation ran, but no expectation was given, so nothing was proved.")
        return EXIT_NO_VERDICT
    print("RESULT: %s" % ("PASS" if result["ok"] else "FAIL"))
    return EXIT_OK if result["ok"] else EXIT_CHECK_FAILED


# --- boards ---------------------------------------------------------------------------------------

def pcb_command(args, settings):
    if args.action == "footprints":
        print(footprints.HELP)
        return EXIT_OK
    if args.action == "part":
        if not args.file:
            raise ForgeError("Give one or more LCSC part numbers", "Example: pcb part C15742 C7519")
        # Board files name parts relative to themselves, so keep the folder as it was typed.
        easyeda.fetch([args.file] + args.more, args.parts, settings)
        return EXIT_OK
    if not args.file:
        raise ForgeError("Give a board file")
    if args.more:
        raise ForgeError("Give one board file, not several")
    if args.action == "librepcb":
        result = pcb.check_librepcb(args.file, settings, args.out)
        print(result["output"])
        print("RESULT: %s" % ("PASS" if result["ok"] else "FAIL"))
        return EXIT_OK if result["ok"] else EXIT_CHECK_FAILED
    if args.action == "sim":
        return spice_verdict(pcb.simulate(args.file, settings, args.out))
    if args.action in ("route", "all"):
        routed = pcb.route(args.file, settings, args.out)
        print("Routed with %s: %d tracks, %d vias" % (routed.router, len(routed.tracks), len(routed.vias)))
    if args.action == "all" and board_model.load(args.file, settings).data.get("sim"):
        print("Circuit simulation")
        if spice_verdict(pcb.simulate(args.file, settings, args.out)) == EXIT_CHECK_FAILED:
            return EXIT_CHECK_FAILED
    files = []
    if args.action in ("route", "check"):
        _, results = pcb.check(args.file, settings, args.out)
    else:
        board, results = pcb.check(args.file, settings, args.out)
        if pcb.passed(results):
            files = pcb.export(board, results, args.out, settings)
    for name, issues in results.items():
        errors = sum(i["level"] == "error" for i in issues)
        label = {"circuit": "circuit rules", "layout": "board rules", "kicad": "KiCad's own checks"}[name]
        print("  %s %s: %d errors, %d warnings" % ("FAIL" if errors else "PASS", label, errors, len(issues) - errors))
        for issue in issues[:25]:
            where = "" if issue["x"] is None else " at (%.2f, %.2f)" % (issue["x"], issue["y"])
            print("    %s: %s%s" % (issue["level"], issue["text"], where))
    if "kicad" not in results:
        print("  (KiCad's second check was not run)")
    show_files(files)
    good = pcb.passed(results)
    print("RESULT: %s" % ("PASS" if good else "FAIL" + (" - no factory files were written" if args.action in ("export", "all") else "")))
    return EXIT_OK if good else EXIT_CHECK_FAILED


def parser():
    top = argparse.ArgumentParser(prog="cforge", description="Design, simulate and check boards, logic and chips.")
    groups = top.add_subparsers(dest="group", required=True)

    def add(name, handler, text):
        sub = groups.add_parser(name, help=text, description=text)
        sub.set_defaults(handler=handler)
        return sub
    sub = add("doctor", doctor, "Show which tools were found and what works")
    sub.add_argument("--json", action="store_true")
    sub = add("setup", setup, "Install missing tools into a private folder")
    sub.add_argument("tools", nargs="*", help="default: everything missing (%s)" % ", ".join(setup_tools.INSTALLABLE))
    sub.add_argument("--remove", action="store_true", help="delete the private tools folder")
    sub = add("config", configure, "Show or change settings")
    sub.add_argument("action", choices=("show", "get", "set", "path"))
    sub.add_argument("key", nargs="?")
    sub.add_argument("value", nargs="?")
    sub.add_argument("--user", action="store_true", help="save for every project instead of this one")
    sub = add("new", new, "Start from a working example")
    sub.add_argument("kind", choices=("logic", "chip", "spice", "pcb"))
    sub.add_argument("name")
    sub.add_argument("--dir", default=".")
    sub = add("logic", logic_command, "Digital logic")
    sub.add_argument("action", choices=("lint", "sim", "table", "synth", "wave", "digital"))
    sub.add_argument("files", nargs="+")
    sub.add_argument("--top")
    sub.add_argument("--signals", help="comma-separated names for wave")
    sub.add_argument("--out", default="build")
    sub = add("chip", chip_command, "Transistors and chip layout")
    sub.add_argument("action", choices=("spice", "cell", "build"))
    sub.add_argument("files", nargs="+", help="a deck, cell names (%s), or Verilog files" % " ".join(chip.CELLS))
    sub.add_argument("--top")
    sub.add_argument("--tb", nargs="+", help="Verilog testbench (needed for designs with memory or many inputs)")
    sub.add_argument("--tb-top")
    sub.add_argument("--no-spice", action="store_true")
    sub.add_argument("--no-layout", action="store_true")
    sub.add_argument("--out", default="build")
    sub = add("pcb", pcb_command, "Circuit boards")
    sub.add_argument("action", choices=("check", "route", "sim", "export", "all", "part", "footprints", "librepcb"))
    sub.add_argument("file", nargs="?", help="a board file, or an LCSC number such as C15742 for part")
    sub.add_argument("more", nargs="*", help="more LCSC numbers for part")
    sub.add_argument("--parts", default="parts", help="folder for fetched parts")
    sub.add_argument("--out", default="build")
    return top


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = parser().parse_args(argv)
    try:
        if getattr(args, "out", None):
            args.out = os.path.abspath(args.out)
        return args.handler(args, config.load()[0])
    except ForgeError as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        if exc.hint:
            print("  %s" % exc.hint, file=sys.stderr)
        return EXIT_ERROR
    except PermissionError as exc:
        print("ERROR: Not allowed to write %s" % (exc.filename or exc), file=sys.stderr)
        print("  If a sandbox blocks it, approve this command to run outside the sandbox, or set CIRCUITFORGE_HOME to a folder"
              " inside the project.", file=sys.stderr)
        return EXIT_ERROR
