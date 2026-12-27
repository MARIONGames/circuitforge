"""Transistor level: CMOS cells, gates-to-transistors, SPICE verification against RTL, and layout."""
import json
import os
import re
import sys

from . import logic, spice, tools
from .common import ForgeError, format_number, read_text, run, write_text
from .waves import read_raw, read_vcd, value_at

# Simple level-1 models in the range of a 0.18 um process. Good for comparing designs and catching
# logic errors. They are not foundry models, so delays and power are estimates.
GENERIC_MODELS = """.model nch nmos level=1 vto=0.45 kp=300u gamma=0.4 phi=0.8 lambda=0.08 tox=4.1n
+ cgso=0.3n cgdo=0.3n cj=1m cjsw=0.2n mj=0.5 mjsw=0.33
.model pch pmos level=1 vto=-0.45 kp=80u gamma=0.4 phi=0.8 lambda=0.1 tox=4.1n
+ cgso=0.3n cgdo=0.3n cj=1.1m cjsw=0.2n mj=0.5 mjsw=0.33
"""
CELLS = {"inv": 1, "nand2": 2, "nand3": 3, "nand4": 4, "nor2": 2, "nor3": 3, "nor4": 4}
PINS = "abcd"


def cell_function(name, bits):
    if name.startswith("nor"):
        return "0" if "1" in bits else "1"
    return "0" if "0" not in bits else "1"


def cell_widths(name, chip):
    """Series transistors are widened so every cell drives about as hard as the inverter."""
    count = CELLS[name]
    wn, wp = chip["nmos_width_um"], chip["pmos_width_um"]
    return (wn * count, wp) if name.startswith("nand") else (wn, wp * count) if name.startswith("nor") else (wn, wp)


def cell_subckt(name, chip):
    """SPICE subcircuit for a static CMOS gate. Pins: inputs, y, vdd, vss."""
    count, (wn, wp) = CELLS[name], cell_widths(name, chip)
    pins = PINS[:count]
    series_n, series_p = name.startswith("nand"), name.startswith("nor")

    def device(kind, index, gate, series, rail, width):
        low = rail if not series or index == 0 else "%s%d" % (kind, index)
        high = "y" if not series or index == count - 1 else "%s%d" % (kind, index + 1)
        model = chip["nmos_model"] if kind == "n" else chip["pmos_model"]
        edge = 0.48
        return "m%s%d %s %s %s %s %s w=%.4gu l=%.4gu ad=%.4gp as=%.4gp pd=%.4gu ps=%.4gu" % (
            kind, index, high, gate, low, rail, model, width, chip["length_um"],
            width * edge, width * edge, 2 * (width + edge), 2 * (width + edge))
    lines = [".subckt %s %s y vdd vss" % (name, " ".join(pins))]
    lines += [device("n", i, g, series_n, "vss", wn) for i, g in enumerate(pins)]
    lines += [device("p", i, g, series_p, "vdd", wp) for i, g in enumerate(pins)]
    return "\n".join(lines + [".ends"])


# Flip-flops and latches are assembled from the same gates, so layout needs no extra cells.
# Each entry: (cell, inputs, output). {d} {c} {rn} {sn} {q} are ports; other names are internal.
_DFF = [("nand3", ("{sn}", "s4", "s2"), "s1"), ("nand3", ("s1", "{rn}", "{c}"), "s2"),
        ("nand3", ("s2", "{c}", "s4"), "s3"), ("nand3", ("s3", "{rn}", "{d}"), "s4"),
        ("nand3", ("{sn}", "s2", "qn"), "{q}"), ("nand3", ("{q}", "{rn}", "s3"), "qn")]
_LATCH = [("inv", ("{d}",), "dn"), ("nand2", ("{d}", "{c}"), "s"), ("nand2", ("dn", "{c}"), "r"),
          ("nand2", ("s", "qn"), "{q}"), ("nand2", ("r", "{q}"), "qn")]


def flatten_gates(module):
    """Turn a Yosys gate netlist into [(instance, cell, [input nets], output net)] plus the port map."""
    names = {"0": "vss", "1": "vdd", "x": "vss"}
    port_map = {}
    for port, info in module["ports"].items():
        for index, bit in enumerate(info["bits"]):
            net = port if len(info["bits"]) == 1 else "%s_%d_" % (port, index)
            port_map.setdefault(port, []).append((net.lower(), bit))
            if not isinstance(bit, str):
                names.setdefault(bit, net.lower())

    def net(bit):
        return names.setdefault(bit, "n%s" % bit)
    instances = []
    for index, cell in enumerate(module["cells"].values()):
        pin = {k: net(v[0]) for k, v in cell["connections"].items()}
        kind, tag = cell["type"], "u%d" % index
        if kind == "$_NOT_":
            instances.append((tag, "inv", [pin["A"]], pin["Y"]))
        elif kind in ("$_NAND_", "$_NOR_"):
            instances.append((tag, "nand2" if kind == "$_NAND_" else "nor2", [pin["A"], pin["B"]], pin["Y"]))
        elif kind in ("$_DFF_P_", "$_DFF_PN0_", "$_DFF_PN1_", "$_DLATCH_P_"):
            latch = kind == "$_DLATCH_P_"
            ports = {"d": pin["D"], "q": pin["Q"], "c": pin["E"] if latch else pin["C"],
                     "rn": pin["R"] if kind == "$_DFF_PN0_" else "vdd",
                     "sn": pin["R"] if kind == "$_DFF_PN1_" else "vdd"}
            for step, (gate, inputs, output) in enumerate(_LATCH if latch else _DFF):
                def local(text, tag=tag, ports=ports):
                    return text.format(**ports) if text[0] == "{" else "%s_%s" % (tag, text)
                instances.append(("%s_%d" % (tag, step), gate, [local(i) for i in inputs], local(output)))
        else:
            raise ForgeError("No transistor circuit for gate type %s" % kind)
    # An output wired straight to an input or a constant still needs a driver of its own.
    for port, info in module["ports"].items():
        if info["direction"] == "output":
            for order, (name, bit) in enumerate(port_map[port]):
                if names.get(bit) != name:
                    middle = "%s_n" % name
                    instances.append(("b_%s_a" % name, "inv", [names[bit]], middle))
                    instances.append(("b_%s_b" % name, "inv", [middle], name))
    return instances, port_map


def transistor_count(instances):
    return sum(2 * CELLS[cell] for _, cell, _, _ in instances)


def models(chip):
    if not chip["model_file"]:
        return GENERIC_MODELS
    path = os.path.abspath(os.path.expanduser(chip["model_file"]))
    if not os.path.isfile(path):
        raise ForgeError("chip.model_file does not exist: %s" % path)
    return '.include "%s"\n' % path.replace("\\", "/")


def block_netlist(top, instances, port_map, chip):
    used = sorted({cell for _, cell, _, _ in instances})
    pins = [net for nets in port_map.values() for net, _ in nets]
    lines = [cell_subckt(name, chip) for name in used]
    lines.append(".subckt %s %s vdd vss" % (top, " ".join(pins)))
    lines += ["x%s %s %s vdd vss %s" % (tag, " ".join(inputs), output, cell)
              for tag, cell, inputs, output in instances]
    return "\n".join(lines + [".ends", ""])


def characterize(name, settings, out_dir="build"):
    """Simulate one cell: full truth table plus rise and fall delay."""
    if name not in CELLS:
        raise ForgeError("Unknown cell %s" % name, "Cells: %s" % ", ".join(CELLS))
    chip, count = settings["chip"], CELLS[name]
    vdd, step = chip["vdd"], chip["step_ns"]
    quiet = "0" if name.startswith("nor") else "1"
    # Walk through every input combination, then toggle input a alone for the delays.
    vectors = [format(i, "0%db" % count) for i in range(1 << count)]
    vectors += ["0" + quiet * (count - 1), "1" + quiet * (count - 1), "0" + quiet * (count - 1)]
    expected = [cell_function(name, v) for v in vectors]
    base = len(vectors) - 2
    lines = ["%s cell check" % name, models(chip), cell_subckt(name, chip), "vdd vdd 0 %g" % vdd]
    lines += [_pwl(p, [v[i] for v in vectors], step, vdd) for i, p in enumerate(PINS[:count])]
    lines += ["xdut %s y vdd 0 %s" % (" ".join(PINS[:count]), name), "cl y 0 %gf" % chip["load_ff"],
              ".tran %gp %gn" % (step * 2, step * len(vectors)),
              ".meas tran tphl trig v(a) val=%g rise=1 td=%gn targ v(y) val=%g fall=1 td=%gn"
              % (vdd / 2, step * base - step / 2, vdd / 2, step * base - step / 2),
              ".meas tran tplh trig v(a) val=%g fall=1 td=%gn targ v(y) val=%g rise=1 td=%gn"
              % (vdd / 2, step * (base + 1) - step / 2, vdd / 2, step * (base + 1) - step / 2)]
    lines += [".meas tran level%d find v(y) at=%gn" % (i, step * (i + 0.95)) for i in range(len(vectors))]
    lines += ["*@expect level%d %s" % (i, "> %g" % (0.9 * vdd) if e == "1" else "< %g" % (0.1 * vdd))
              for i, e in enumerate(expected)]
    lines += ["*@plot %s v(y)" % " ".join("v(%s)" % p for p in PINS[:count]), ".end", ""]
    deck = write_text(os.path.join(out_dir, name + "_cell.cir"), "\n".join(lines))
    result = spice.run_deck(deck, out_dir, settings, chip["timeout_s"])
    result["deck"] = deck
    result["truth"] = [(v, e, c["ok"]) for v, e, c in zip(vectors, expected, result["checks"])][:1 << count]
    return result


def _pwl(name, bits, step, vdd):
    """Voltage source stepping through logic values, with 5% edges centred on each step."""
    edge, points, previous = step * 0.025, ["0 %g" % (vdd * int(bits[0]))], bits[0]
    for index, bit in enumerate(bits[1:], 1):
        if bit != previous:
            points += ["%gn %g" % (index * step - edge, vdd * int(previous)),
                       "%gn %g" % (index * step + edge, vdd * int(bit))]
        previous = bit
    return "v%s %s 0 pwl(%s)" % (name, name, " ".join(points))


def build(files, settings, top=None, bench=None, bench_top=None, out_dir="build", do_spice=True, do_layout=True):
    """Verilog -> proved gates -> transistors -> SPICE compared with the RTL -> checked layout."""
    out_dir = os.path.abspath(out_dir)
    synth = logic.synthesize(files, settings, top, out_dir)
    top, chip = synth["top"], settings["chip"]
    instances, port_map = flatten_gates(logic.load_netlist(synth["netlist"], top))
    netlist = write_text(os.path.join(out_dir, top + "_transistors.sp"),
                         "* %s: transistor netlist\n" % top + block_netlist(top, instances, port_map, chip))
    result = {"top": top, "gates": synth["gates"], "equivalent": synth["equivalent"],
              "transistors": transistor_count(instances), "netlist": netlist, "spice": None, "layout": None}
    if do_spice:
        result["spice"] = _verify(files, settings, top, instances, port_map, bench, bench_top, out_dir)
    if do_layout:
        result["layout"] = layout(top, instances, port_map, settings, out_dir)
    result["ok"] = bool(result["equivalent"] and (not do_spice or result["spice"]["ok"])
                        and (not do_layout or result["layout"]["ok"]))
    return result


def _verify(files, settings, top, instances, port_map, bench, bench_top, out_dir):
    """Replay the RTL simulation's inputs into the transistor netlist and compare every output bit."""
    chip = settings["chip"]
    count = transistor_count(instances)
    if count > chip["max_spice_transistors"]:
        raise ForgeError("%s has %d transistors; the SPICE limit is %d" % (top, count, chip["max_spice_transistors"]),
                         "Use --no-spice, simulate a smaller block, or raise chip.max_spice_transistors.")
    if bench:
        outcome = logic.simulate(list(files) + bench, settings, bench_top, out_dir)
        if outcome["verdict"] != "pass":
            raise ForgeError("The Verilog testbench did not pass (verdict: %s), so there is nothing to compare "
                             "against:\n%s" % (outcome["verdict"], outcome["output"].strip()))
        waves = [f for f in outcome["files"] if f.endswith(".vcd")]
        if not waves:
            raise ForgeError("The testbench wrote no waveform",
                             'Add: initial begin $dumpfile("tb.vcd"); $dumpvars; end')
        vcd = read_vcd(waves[0])
    else:
        logic.truth_table(files, settings, top, out_dir)
        vcd = read_vcd(os.path.join(out_dir, "table.vcd"))
    signals = _match_ports(vcd, port_map, top)
    directions = {p: i["direction"] for p, i in
                  logic.load_netlist(os.path.join(out_dir, top + "_gates.json"), top)["ports"].items()}
    times = sorted({t for p in port_map for t, _ in signals[p] if directions[p] == "input"})
    vdd, step = chip["vdd"], chip["step_ns"]
    lines = ["%s: transistors compared with RTL" % top, models(chip), block_netlist(top, instances, port_map, chip),
             "vdd vdd 0 %g" % vdd]
    checks = []
    for port, nets in port_map.items():
        width = len(nets)
        samples = [value_at(signals[port], t) for t in times]
        for index, (net, _) in enumerate(nets):
            bits = [s if s == "x" else s[width - 1 - index] for s in samples]
            if directions[port] == "input":
                known = next((b for b in bits if b in "01"), "0")
                filled = []
                for bit in bits:
                    known = bit if bit in "01" else known
                    filled.append(known)
                lines.append(_pwl(net, filled, step, vdd))
            else:
                checks.append((net, bits))
                lines.append("cl_%s %s 0 %gf" % (net, net, chip["load_ff"]))
    pins = " ".join(net for nets in port_map.values() for net, _ in nets)
    lines += ["xdut %s vdd 0 %s" % (pins, top),
              ".save %s i(vdd)" % " ".join("v(%s)" % net for net in pins.split()),
              ".options reltol=0.003 method=gear",
              ".tran %gp %gn" % (step * 10, step * len(times)),
              "*@plot %s" % " ".join("v(%s)" % net for net in pins.split()[:8]), ".end", ""]
    deck = write_text(os.path.join(out_dir, top + "_verify.cir"), "\n".join(lines))
    outcome = spice.run_deck(deck, out_dir, settings, chip["timeout_s"])
    if outcome["problems"]:
        return {"ok": False, "problems": outcome["problems"], "compared": 0, "mismatches": [], "deck": deck,
                "files": outcome["files"]}
    data = read_raw(outcome["raw"])[0]["data"]
    clock = data["time"]
    mismatches, compared, settle = [], 0, 0.0
    for net, bits in checks:
        trace = data["v(%s)" % net]
        for index, bit in enumerate(bits):
            if bit not in "01":
                continue
            compared += 1
            level = _sample(clock, trace, (index + 0.95) * step * 1e-9) / vdd
            if (level < 0.8) if bit == "1" else (level > 0.2):
                mismatches.append({"output": net, "step": index, "expected": bit, "volts": round(level * vdd, 3)})
        settle = max(settle, _slowest(clock, trace, step * 1e-9, len(bits), vdd))
    current = data["i(vdd)"]
    energy = -vdd * sum((current[i] + current[i + 1]) / 2 * (clock[i + 1] - clock[i]) for i in range(len(clock) - 1))
    return {"ok": compared > 0 and not mismatches, "problems": [] if compared else ["no output was ever known"],
            "compared": compared, "mismatches": mismatches[:20], "worst_delay_s": settle,
            "average_power_w": energy / clock[-1], "deck": deck, "files": outcome["files"]}


def _match_ports(vcd, port_map, top):
    """Find the signals of the design under test. Prefers a scope that holds every port."""
    scopes = {}
    for name, signal in vcd["signals"].items():
        scope, _, leaf = name.rpartition(".")
        scopes.setdefault(scope, {})[leaf] = signal
    matching = [s for s, leaves in scopes.items()
                if all(p in leaves and leaves[p]["width"] == len(n) for p, n in port_map.items())]
    if not matching:
        raise ForgeError("The waveform has no scope with all the ports of %s" % top,
                         "Use plain $dumpvars; in the testbench so the design's own ports are recorded.")
    best = max(matching, key=lambda s: s.count("."))
    return {p: scopes[best][p]["changes"] for p in port_map}


def _sample(clock, trace, moment):
    from bisect import bisect_left
    index = min(max(bisect_left(clock, moment), 1), len(clock) - 1)
    t0, t1 = clock[index - 1], clock[index]
    if t1 == t0:
        return trace[index]
    return trace[index - 1] + (trace[index] - trace[index - 1]) * (moment - t0) / (t1 - t0)


def _slowest(clock, trace, step, count, vdd):
    """Longest time from the start of a step to the output's last half-supply crossing in it."""
    worst = 0.0
    for a, b, t in zip(trace, trace[1:], clock[1:]):
        if (a - vdd / 2) * (b - vdd / 2) < 0:
            offset = t - round(t / step) * step if t / step % 1 > 0.97 else t % step
            if step < t < step * count:
                worst = max(worst, offset)
    return worst


def layout(top, instances, port_map, settings, out_dir="build"):
    """Draw the block, then check design rules and compare the drawing with the transistor netlist."""
    out_dir = os.path.abspath(out_dir)
    chip = settings["chip"]
    pins = [net for nets in port_map.values() for net, _ in nets]
    job = {"top": top, "instances": instances, "pins": pins, "chip": chip, "out": out_dir,
           "widths": {c: cell_widths(c, chip) for c in CELLS}, "inputs": CELLS}
    spec = write_text(os.path.join(out_dir, top + "_layout_job.json"), json.dumps(job))
    write_text(os.path.join(out_dir, top + "_lvs.sp"),
               "* reference for layout comparison\n" + _lvs_reference(top, instances, pins, chip))
    tool = tools.find("klayout", settings=settings)
    worker = os.path.join(os.path.dirname(os.path.abspath(__file__)), "layout_worker.py")
    code, out, err = run(tool.cmd + [worker, spec], timeout=chip["timeout_s"])
    if code != 0:
        raise ForgeError("Layout failed:\n" + (out + err).strip()[-1500:])
    return json.loads(read_text(os.path.join(out_dir, top + "_layout.json")))


def _lvs_reference(top, instances, pins, chip):
    """Flat MOS netlist in micrometres, built from the same subcircuits that SPICE simulated."""
    lines = [".subckt %s %s vdd vss" % (top, " ".join(pins))]
    for tag, cell, inputs, output in instances:
        mapping = dict(zip(PINS, inputs))
        mapping.update({"y": output, "vdd": "vdd", "vss": "vss"})
        for line in cell_subckt(cell, chip).splitlines()[1:-1]:
            fields = line.split()
            nodes = [mapping.get(n, "%s_%s" % (tag, n)) for n in fields[1:5]]
            size = [f for f in fields[6:] if re.match(r"[wl]=", f)]
            model = "nch" if fields[0][1] == "n" else "pch"
            lines.append("m%s_%s %s %s %s" % (tag, fields[0], " ".join(nodes), model, " ".join(size)))
    return "\n".join(lines + [".ends", ""])


def layout_cell(name, settings, out_dir="build"):
    if name not in CELLS:
        raise ForgeError("Unknown cell %s" % name, "Cells: %s" % ", ".join(CELLS))
    pins = list(PINS[:CELLS[name]])
    ports = {p: [(p, i)] for i, p in enumerate(pins + ["y"])}
    return layout(name, [("u0", name, pins, "y")], ports, settings, out_dir)


def report(result):
    lines = ["  gates: " + (", ".join("%s x%d" % (k, v) for k, v in result["gates"].items()) or "none"),
             "  transistors: %d" % result["transistors"],
             "  " + logic.proof_line(result["equivalent"], "Verilog")]
    sim = result["spice"]
    if sim:
        lines.append("  %s transistors match the Verilog on %d of %d output samples" % (
            "PASS" if sim["ok"] else "FAIL", sim["compared"] - len(sim["mismatches"]), sim["compared"]))
        lines += ["    %(output)s at step %(step)d: expected %(expected)s, got %(volts)s V" % m
                  for m in sim["mismatches"]] + ["    problem: " + p for p in sim["problems"]]
        if sim["ok"]:
            lines.append("  slowest output %s, average power %s (generic models: estimates)" % (
                format_number(sim["worst_delay_s"], "s"), format_number(sim["average_power_w"], "W")))
    return "\n".join(lines + ([layout_report(result["layout"])] if result["layout"] else []))


def layout_report(drawn):
    lines = ["  %s design rules (%d violations)" % ("PASS" if not drawn["drc"] else "FAIL", len(drawn["drc"]))]
    lines += ["    %(rule)s near (%(x).2f, %(y).2f) um" % v for v in drawn["drc"][:10]]
    lines.append("  %s layout matches the transistor netlist (%d transistors drawn)" % (
        "PASS" if drawn["lvs"] else "FAIL", drawn["devices"]))
    lines += ["    " + m for m in drawn["lvs_messages"][:10]]
    lines.append("  size: %.1f x %.1f um" % (drawn["width_um"], drawn["height_um"]))
    return "\n".join(lines)


if __name__ == "__main__":
    sys.exit("Use cforge.py chip")
