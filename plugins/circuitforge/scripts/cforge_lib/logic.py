"""Digital logic: lint, simulate, truth tables, synthesis to gates, and equivalence proofs."""
import json
import os
import re

from . import tools
from .common import ForgeError, read_text, run, write_text
from .waves import read_vcd, vcd_svg

VHDL = (".vhd", ".vhdl")
_FAILED = re.compile(r"\b(fail(s|ed|ures?)?|errors?|fatal|mismatch(es)?)\b", re.I)
_NO_FAILURES = re.compile(r"\b(0|no|zero|without)\s+(fail(ed|ures?)?|errors?|mismatch(es)?)\b"
                          r"|\b(fail(ed|ures?)?|errors?|mismatch(es)?)\s*[:=]\s*0\b", re.I)
_PASSED = re.compile(r"\bpass(ed)?\b", re.I)


def _is_vhdl(files):
    kinds = {os.path.splitext(f)[1].lower() in VHDL for f in files}
    if len(kinds) > 1:
        raise ForgeError("Verilog and VHDL files cannot be simulated together here")
    return kinds.pop()


def _require(files):
    if not files:
        raise ForgeError("No source files given")
    for path in files:
        if not os.path.isfile(path):
            raise ForgeError("No such file: %s" % path)
    return [os.path.abspath(f) for f in files]


def lint(files, settings):
    files = _require(files)
    if _is_vhdl(files):
        tool = tools.find("ghdl", settings=settings)
        code, out, err = run(tool.cmd + ["-s", "--std=" + settings["logic"]["vhdl_standard"]] + files)
    else:
        tool = tools.find("icarus", settings=settings)
        code, out, err = run(tool.cmd + ["-Wall", "-Wno-timescale", "-t", "null",
                                         "-g" + settings["logic"]["verilog_standard"]] + files)
    messages = [l for l in (out + err).splitlines() if l.strip()]
    return {"ok": code == 0, "messages": messages, "tool": tool.name}


def verdict(output, exit_code):
    """pass / fail / none. A testbench that never says PASS has proved nothing."""
    lines = output.splitlines()
    if exit_code != 0 or any(_FAILED.search(_NO_FAILURES.sub("", l)) for l in lines):
        return "fail"
    return "pass" if any(_PASSED.search(l) for l in lines) else "none"


def simulate(files, settings, top=None, out_dir="build"):
    """Compile and run a testbench. Returns the verdict, output and any waveform files."""
    files, out_dir = _require(files), os.path.abspath(out_dir)
    os.makedirs(out_dir, exist_ok=True)
    before = {n: os.path.getmtime(os.path.join(out_dir, n)) for n in os.listdir(out_dir)}
    runner = _simulate_vhdl if _is_vhdl(files) else _simulate_verilog
    code, output = runner(files, settings, top, out_dir)
    waves = []
    for name in sorted(os.listdir(out_dir)):
        path = os.path.join(out_dir, name)
        if name.endswith(".vcd") and before.get(name) != os.path.getmtime(path):
            waves.append(path)
            waves.append(write_text(path[:-4] + ".svg", vcd_svg(read_vcd(path), title=name)))
    return {"verdict": verdict(output, code), "output": output, "files": waves}


def _simulate_verilog(files, settings, top, out_dir):
    iverilog = tools.find("icarus", settings=settings)
    program = os.path.join(out_dir, "sim.vvp")
    include = sorted({os.path.dirname(f) for f in files})
    cmd = iverilog.cmd + ["-g" + settings["logic"]["verilog_standard"], "-o", program]
    cmd += [arg for folder in include for arg in ("-I", folder)]
    code, out, err = run(cmd + (["-s", top] if top else []) + files)
    if code != 0:
        raise ForgeError("The Verilog did not compile:\n" + (out + err).strip())
    vvp = os.path.join(os.path.dirname(iverilog.path), "vvp" + tools.EXE)
    code, out, err = run([vvp if os.path.isfile(vvp) else "vvp", "-n", program],
                         timeout=settings["logic"]["timeout_s"], cwd=out_dir)
    return code, out + err


def _simulate_vhdl(files, settings, top, out_dir):
    ghdl = tools.find("ghdl", settings=settings)
    if not top:
        entities = re.findall(r"^\s*entity\s+(\w+)\s+is", read_text(files[-1]), re.I | re.M)
        if not entities:
            raise ForgeError("No entity found in %s" % files[-1], "Name the testbench with --top.")
        top = entities[-1]
    options = ["--std=" + settings["logic"]["vhdl_standard"], "--workdir=" + out_dir]
    code, out, err = run(ghdl.cmd + ["-a"] + options + files)
    if code != 0:
        raise ForgeError("The VHDL did not compile:\n" + (out + err).strip())
    code, out, err = run(ghdl.cmd + ["--elab-run"] + options + [top, "--vcd=" + top + ".vcd",
                                                               "--assert-level=error"],
                         timeout=settings["logic"]["timeout_s"], cwd=out_dir)
    return code, out + err


def yosys(script, settings, cwd, timeout=300):
    tool = tools.find("yosys", settings=settings)
    path = write_text(os.path.join(cwd, "yosys.ys"), script)
    code, out, err = run(tool.cmd + ["-q", "-s", os.path.basename(path)], timeout=timeout, cwd=cwd)
    return code, "\n".join(l for l in (out + err).splitlines()
                           if l.strip() and not l.startswith("Preparing to run"))


def _sources(files, cwd):
    """Yosys in WebAssembly only sees the working folder, so give it copies there."""
    names = []
    for index, path in enumerate(files):
        name = "src%d_%s" % (index, os.path.basename(path).replace(" ", "_"))
        write_text(os.path.join(cwd, name), read_text(path))
        names.append(name)
    return " ".join(names)


def _top_name(files, top):
    if top:
        return top
    found = [m for f in files for m in re.findall(r"^\s*module\s+(\w+)", read_text(f), re.M)]
    used = {m for f in files for m in re.findall(r"^\s*(\w+)\s+(?:#\s*\(.*?\)\s*)?\w+\s*\(", read_text(f), re.M)}
    roots = [m for m in found if m not in used] or found
    if len(roots) != 1:
        raise ForgeError("Cannot tell which module is the top: %s" % ", ".join(roots or ["none found"]),
                         "Name it with --top.")
    return roots[0]


def synthesize(files, settings, top=None, out_dir="build"):
    """Map a design to NOT/NAND/NOR gates plus flip-flops, then prove the gates match the source."""
    files, out_dir = _require(files), os.path.abspath(out_dir)
    if _is_vhdl(files):
        raise ForgeError("Synthesis takes Verilog only",
                         "Convert first with: ghdl --synth --out=verilog <entity>")
    os.makedirs(out_dir, exist_ok=True)
    top = _top_name(files, top)
    sources = _sources(files, out_dir)
    # -nofsm: renumbered states would leave the proof below no matching registers to compare.
    script = """read_verilog -sv {src}
hierarchy -check -top {top}
synth -nofsm -flatten -top {top}
dfflegalize -cell $_DFF_P_ x -cell $_DFF_PN0_ x -cell $_DFF_PN1_ x -cell $_DLATCH_P_ x
abc -g NAND,NOR
opt_clean -purge
check -assert
write_json {top}_gates.json
write_verilog -noattr {top}_gates.v
""".format(src=sources, top=top)
    code, output = yosys(script, settings, out_dir)
    if code != 0:
        raise ForgeError("Synthesis failed:\n" + output)
    netlist = os.path.join(out_dir, top + "_gates.json")
    gates = count_gates(netlist, top)
    proved, detail = prove_equal(sources, top, settings, out_dir)
    return {"top": top, "gates": gates, "equivalent": proved, "detail": detail,
            "netlist": netlist, "files": [netlist, os.path.join(out_dir, top + "_gates.v")]}


def prove_equal(sources, top, settings, out_dir):
    """Formal proof, not a simulation: every input and state is covered. False means "not shown equal"."""
    script = """read_verilog -sv {src}
prep -flatten -top {top}
memory_map
async2sync
dffunmap
opt_clean
design -stash gold
read_verilog -sv {top}_gates.v
prep -flatten -top {top}
async2sync
dffunmap
opt_clean
design -stash gate
design -copy-from gold -as gold {top}
design -copy-from gate -as gate {top}
equiv_make gold gate equiv
prep -flatten -top equiv
equiv_simple -undef
equiv_induct -undef
equiv_status -assert
""".format(src=sources, top=top)
    code, output = yosys(script, settings, out_dir)
    return code == 0, output


def proof_line(equal, source="source"):
    if equal:
        return "PASS gates proved equal to the %s" % source
    return ("FAIL gates could not be proved equal to the %s\n"
            "       They may differ, or the proof may be too hard. Simulate the _gates.v file with your testbench to tell."
            % source)


def load_netlist(path, top):
    try:
        return json.loads(read_text(path))["modules"][top]
    except KeyError:
        raise ForgeError("No module %s in %s" % (top, path))


def count_gates(path, top):
    counts = {}
    for cell in load_netlist(path, top)["cells"].values():
        kind = cell["type"].strip("$_")
        counts[kind] = counts.get(kind, 0) + 1
    return dict(sorted(counts.items()))


def ports(files, settings, top=None, out_dir="build"):
    """Return (top, [(name, direction, width)])."""
    files, out_dir = _require(files), os.path.abspath(out_dir)
    os.makedirs(out_dir, exist_ok=True)
    top = _top_name(files, top)
    code, output = yosys("read_verilog -sv %s\nhierarchy -top %s\nproc\nwrite_json ports.json\n"
                         % (_sources(files, out_dir), top), settings, out_dir)
    if code != 0:
        raise ForgeError("Could not read the design:\n" + output)
    module = load_netlist(os.path.join(out_dir, "ports.json"), top)
    return top, [(n, p["direction"], len(p["bits"])) for n, p in module["ports"].items()]


def exhaustive_bench(top, port_list, limit):
    """Write a testbench that applies every input combination once and prints a table."""
    inputs = [(n, w) for n, d, w in port_list if d == "input"]
    outputs = [(n, w) for n, d, w in port_list if d == "output"]
    bits = sum(w for _, w in inputs)
    if len(inputs) + len(outputs) != len(port_list):
        raise ForgeError("Bidirectional ports are not supported in a truth table")
    if not bits or bits > limit:
        raise ForgeError("%s has %d input bits; the limit is %d" % (top, bits, limit),
                         "Write a testbench, or raise logic.max_table_inputs.")
    names = [n for n, _ in inputs + outputs]
    lines = ["`timescale 1ns/1ps", "module cforge_table;"]
    lines += ["  reg [%d:0] %s;" % (w - 1, n) for n, w in inputs]
    lines += ["  wire [%d:0] %s;" % (w - 1, n) for n, w in outputs]
    lines += ["  %s dut (%s);" % (top, ", ".join(".%s(%s)" % (n, n) for n in names)),
              "  integer i;", "  initial begin",
              '    $dumpfile("table.vcd"); $dumpvars(1, cforge_table);',
              "    for (i = 0; i < %d; i = i + 1) begin" % (1 << bits),
              "      {%s} = i; #10;" % ", ".join(n for n, _ in inputs),
              '      $display("ROW %s", %s);' % (" ".join(["%b"] * len(names)), ", ".join(names)),
              "    end", "    $finish;", "  end", "endmodule", ""]
    return "\n".join(lines)


def truth_table(files, settings, top=None, out_dir="build"):
    top, port_list = ports(files, settings, top, out_dir)
    bench = write_text(os.path.join(os.path.abspath(out_dir), "cforge_table.v"),
                       exhaustive_bench(top, port_list, settings["logic"]["max_table_inputs"]))
    code, output = _simulate_verilog(_require(files) + [bench], settings, "cforge_table",
                                     os.path.abspath(out_dir))
    if code != 0:
        raise ForgeError("The truth table simulation failed:\n" + output)
    names = [n for n, d, _ in port_list if d == "input"], [n for n, d, _ in port_list if d == "output"]
    rows = [l.split()[1:] for l in output.splitlines() if l.startswith("ROW ")]
    return {"top": top, "inputs": names[0], "outputs": names[1], "rows": rows, "bench": bench}


def format_table(table):
    names = table["inputs"] + table["outputs"]
    widths = [max(len(n), *(len(r[i]) for r in table["rows"])) for i, n in enumerate(names)]
    split = len(table["inputs"])

    def line(cells):
        padded = [c.rjust(w) for c, w in zip(cells, widths)]
        return " ".join(padded[:split]) + " | " + " ".join(padded[split:])
    return "\n".join([line(names), "-" * len(line(names))] + [line(r) for r in table["rows"]])


def digital_test(path, settings):
    """Run the test cases stored inside a Digital (.dig) circuit."""
    path = _require([path])[0]
    tool = tools.find("digital", settings=settings)
    java, jar = tool.cmd[:-2], tool.path
    code, out, err = run(java + ["-cp", jar, "CLI", "test", "-circ", path, "-verbose"],
                         timeout=settings["logic"]["timeout_s"])
    output = (out + err).strip()
    if "no test" in output.lower() or "missing" in output.lower():
        return {"verdict": "none", "output": output}
    return {"verdict": "pass" if code == 0 and "passed" in output else "fail", "output": output}
