"""Run SPICE decks with ngspice and check the results against expectations in the deck.

Extra comment lines understood in a deck:
    *@expect tphl < 100p      check a .meas result
    *@plot v(in) v(out)       draw these traces
"""
import os
import re
import sys

from . import tools
from .common import ForgeError, check_expectation, format_number, read_text, run, write_text
from .waves import plot_svg, read_raw

ANALYSES = ("tran", "ac", "dc", "op", "noise", "tf", "sens", "pz", "disto")
_PROBLEM = re.compile(r"^\s*(fatal|error|singular matrix|.*\berror on line\b|.*unknown subckt|"
                      r".*unable to find definition of model|.*no such vector|.*timestep too small|"
                      r".*simulation\(s\) aborted|.*could not find|.*measure.*failed)", re.I)
_MEASURE = re.compile(r"^\s*([a-z_]\w*)\s*=\s*([+-]?[\d.]+(?:e[+-]?\d+)?)\b", re.I)


def run_deck(path, out_dir=None, settings=None, timeout=300):
    """Simulate a deck. Returns a dict with ok, measures, checks, problems and output files."""
    text = read_text(path)
    out_dir = out_dir or os.path.join(os.path.dirname(os.path.abspath(path)), "build")
    os.makedirs(out_dir, exist_ok=True)
    stem = os.path.splitext(os.path.basename(path))[0]
    raw = os.path.join(out_dir, stem + ".raw")
    if os.path.exists(raw):
        os.remove(raw)
    # The working copy sits beside the original so that relative .include lines still resolve.
    working = os.path.join(os.path.dirname(os.path.abspath(path)), "." + stem + ".run.cir")
    write_text(working, _with_control(text, os.path.relpath(raw, os.path.dirname(working))))
    try:
        code, out, err = _execute(working, settings, timeout)
    finally:
        os.remove(working)
    write_text(os.path.join(out_dir, stem + ".log"), out + "\n" + err)

    wanted = [m.lower() for m in re.findall(r"^\s*\.meas(?:ure)?\s+\w+\s+(\w+)", text, re.I | re.M)]
    measures = {}
    for line in out.splitlines():
        match = _MEASURE.match(line)
        if match and match.group(1).lower() in wanted:
            measures[match.group(1).lower()] = float(match.group(2))
    problems = [l.strip() for l in (out + "\n" + err).splitlines() if _PROBLEM.match(l)]
    problems += ["measurement %s gave no result" % m for m in wanted if m not in measures]
    if code != 0 and not problems:
        problems.append("ngspice stopped with exit code %s" % code)

    checks = []
    for name, rule in re.findall(r"^\*@expect\s+(\w+)\s+(.+?)\s*$", text, re.I | re.M):
        value = measures.get(name.lower())
        checks.append({"name": name.lower(), "rule": rule, "value": value,
                       "ok": value is not None and check_expectation(value, rule)})
    result = {"ok": not problems and all(c["ok"] for c in checks), "measures": measures, "checks": checks,
              "problems": list(dict.fromkeys(problems)), "files": []}
    if os.path.exists(raw):
        result["files"].append(raw)
        result["raw"] = raw
        result["files"] += _draw(text, raw, os.path.join(out_dir, stem), stem)
    elif not problems and ".control" not in text.lower():
        result["ok"] = False
        result["problems"].append("the simulation produced no waveform data")
    return result


def _draw(text, raw, prefix, stem):
    wanted = [n.lower() for line in re.findall(r"^\*@plot\s+(.+)$", text, re.I | re.M) for n in line.split()]
    if not wanted:
        return []
    files = []
    for index, plot in enumerate(read_raw(raw)):
        names = [n for n in wanted if n in plot["data"]]
        if names and len(plot["data"][names[0]]) > 1:
            path = "%s%s.svg" % (prefix, "" if index == 0 else "-%d" % (index + 1))
            files.append(write_text(path, plot_svg(plot, names, "%s: %s" % (stem, plot["name"]))))
    if not files:
        raise ForgeError("None of the *@plot traces exist: %s" % ", ".join(wanted))
    return files


def _with_control(text, raw):
    """Add a control block that runs every analysis and saves all traces, unless the deck has its own."""
    if re.search(r"^\s*\.control\b", text, re.I | re.M):
        return text
    first_line, _, rest = text.partition("\n")
    analyses = re.findall(r"^\s*\.(%s)\b" % "|".join(ANALYSES), rest, re.I | re.M)
    if not analyses:
        raise ForgeError("The deck asks for no analysis", "Add a line such as .tran 10p 20n")
    raw = raw.replace("\\", "/")
    control = [".control", "set filetype=ascii", "set appendwrite", "run"]
    for index in range(len(analyses)):
        control += ["write %s all" % raw] + (["setplot previous"] if index + 1 < len(analyses) else [])
    control += ["quit 0", ".endc"]
    body = re.sub(r"^\s*\.end\s*$", "", rest, flags=re.I | re.M)
    return "\n".join([first_line, body] + control + [".end", ""])


def _execute(deck, settings, timeout):
    tool = tools.find("ngspice", settings=settings)
    if tool.kind == "library":
        worker = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ngspice_worker.py")
        return run([sys.executable, worker, tool.path, deck], timeout=timeout)
    return run(tool.cmd + ["-b", os.path.basename(deck)], timeout=timeout, cwd=os.path.dirname(deck))


def report(result):
    lines = []
    for name, value in result["measures"].items():
        lines.append("  %-14s %s" % (name, format_number(value)))
    for check in result["checks"]:
        shown = "no result" if check["value"] is None else format_number(check["value"])
        lines.append("  %s %s: %s (expected %s)" % ("PASS" if check["ok"] else "FAIL", check["name"], shown,
                                                     check["rule"]))
    lines += ["  problem: " + p for p in result["problems"]]
    return "\n".join(lines)
