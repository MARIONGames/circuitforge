"""Find design tools: configured path, then the private folder, then PATH, then usual install folders."""
import glob
import os
import re
import shutil
import sys

from . import config
from .common import ForgeError, run

WINDOWS = os.name == "nt"
EXE = ".exe" if WINDOWS else ""

PURPOSE = {
    "icarus": "simulate Verilog",
    "ghdl": "simulate VHDL",
    "yosys": "turn Verilog into logic gates and prove they match",
    "ngspice": "simulate transistors and analog circuits",
    "klayout": "draw and check chip layout",
    "java": "run FreeRouting and Digital",
    "freerouting": "autoroute boards (Java)",
    "digital": "run tests inside Digital .dig logic circuits (Java)",
    "kicad": "write KiCad projects and check boards a second time",
    "librepcb": "check and export LibrePCB projects",
    "gtkwave": "view waveforms by hand",
    "easyeda": "fetch parts from the EasyEDA / LCSC library",
}

INSTALL = {
    "icarus": {"nt": "winget install Icarus.Verilog", "darwin": "brew install icarus-verilog",
               "linux": "sudo apt install iverilog"},
    "java": {"nt": "winget install Microsoft.OpenJDK.25", "darwin": "brew install openjdk",
             "linux": "sudo apt install default-jre"},
    "kicad": {"nt": "winget install KiCad.KiCad", "darwin": "brew install --cask kicad",
              "linux": "sudo apt install kicad"},
    "librepcb": {"nt": "winget install LibrePCB.LibrePCB", "darwin": "brew install --cask librepcb",
                 "linux": "flatpak install org.librepcb.LibrePCB"},
    "ngspice": {"nt": "", "darwin": "brew install ngspice", "linux": "sudo apt install ngspice"},
    "ghdl": {"nt": "", "darwin": "brew install --cask ghdl", "linux": "sudo apt install ghdl"},
    "gtkwave": {"nt": "", "darwin": "brew install --cask gtkwave", "linux": "sudo apt install gtkwave"},
}


class Tool:
    """A located tool. `cmd` is the command prefix; `kind` distinguishes variants."""

    def __init__(self, name, cmd, source, kind="exe"):
        self.name, self.cmd, self.source, self.kind = name, list(cmd), source, kind

    @property
    def path(self):
        return self.cmd[-1]


def private(*parts):
    return os.path.join(config.home_dir(), "tools", *parts)


def private_python():
    return private("venv", "Scripts" if WINDOWS else "bin", "python" + EXE)


def _newest(patterns):
    found = []
    for pattern in patterns:
        found += glob.glob(os.path.expandvars(os.path.expanduser(pattern)))

    def version_key(path):
        return [int(n) for n in re.findall(r"\d+", path)]
    return sorted((p for p in found if os.path.isfile(p)), key=version_key, reverse=True)


def _first_exe(names, patterns, private_patterns=()):
    for path in _newest(private_patterns):
        return path, "private folder"
    for name in names:
        path = shutil.which(name)
        if path:
            return path, "PATH"
    for path in _newest(patterns):
        return path, "usual install folder"
    return None, None


def _kicad_dirs():
    if WINDOWS:
        return [r"%ProgramFiles%\KiCad\*\bin", r"%LOCALAPPDATA%\Programs\KiCad\*\bin"]
    if sys.platform == "darwin":
        return ["/Applications/KiCad/KiCad.app/Contents/MacOS"]
    return ["/usr/bin", "/usr/local/bin"]


def _spice_libraries():
    if WINDOWS:
        return [d + r"\ngspice.dll" for d in _kicad_dirs()]
    if sys.platform == "darwin":
        return ["/opt/homebrew/lib/libngspice.dylib", "/usr/local/lib/libngspice.dylib",
                "/Applications/KiCad/KiCad.app/Contents/PlugIns/sim/libngspice*.dylib"]
    return ["/usr/lib/*/libngspice.so*", "/usr/lib/libngspice.so*", "/usr/local/lib/libngspice.so*"]


def _newest_java(program_files):
    """FreeRouting needs a recent Java, so prefer the newest one found over whichever comes first."""
    home, on_path = os.environ.get("JAVA_HOME"), shutil.which("java")
    found = [(os.path.join(home, "bin", "java" + EXE), "JAVA_HOME")] if home else []
    found += [(on_path, "PATH")] if on_path else []
    found += [(p, "usual install folder") for p in _newest(
        [d + r"\*\*\bin\java.exe" for d in program_files] + ["/usr/lib/jvm/*/bin/java", "/opt/homebrew/opt/openjdk/bin/java"])]

    def major(item):
        release = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(item[0]))), "release")
        try:
            with open(release, encoding="utf-8", errors="replace") as handle:
                match = re.search(r'JAVA_VERSION="(?:1\.)?(\d+)', handle.read())
        except OSError:
            match = None
        return int(match.group(1)) if match else 0
    found = [f for f in found if os.path.isfile(f[0])]
    return max(found, key=major) if found else (None, None)


def _discover(name):
    program_files = [r"%ProgramFiles%", r"%ProgramFiles(x86)%", r"%LOCALAPPDATA%\Programs"]
    if name == "icarus":
        path, source = _first_exe(["iverilog"], [r"C:\iverilog\bin\iverilog.exe",
                                                 r"C:\oss-cad-suite\bin\iverilog.exe",
                                                 "/opt/homebrew/bin/iverilog"])
    elif name == "ghdl":
        path, source = _first_exe(["ghdl"], [r"C:\ghdl\bin\ghdl.exe"],
                                  [private("ghdl", "**", "bin", "ghdl" + EXE), private("ghdl", "bin", "ghdl" + EXE),
                                   private("ghdl", "*", "bin", "ghdl" + EXE)])
    elif name == "yosys":
        path, source = _first_exe(["yosys", "yowasp-yosys"], [r"C:\oss-cad-suite\bin\yosys.exe"])
        packaged = os.path.join(os.path.dirname(private_python()), "yowasp-yosys" + EXE)
        if not path and os.path.isfile(packaged):
            path, source = packaged, "private folder"
    elif name == "ngspice":
        names = ["ngspice_con", "ngspice"] if WINDOWS else ["ngspice"]
        path, source = _first_exe(names, [r"C:\Spice64\bin\ngspice_con.exe",
                                          r"%ProgramFiles%\Spice64\bin\ngspice_con.exe",
                                          "/opt/homebrew/bin/ngspice"],
                                  [private("ngspice", "*", "bin", "ngspice_con" + EXE)])
        if not path:
            for library in _newest(_spice_libraries()):
                return Tool(name, [library], "library found on this computer", "library")
    elif name == "klayout":
        if os.path.isfile(private_python()) and glob.glob(
                private("venv", "Lib" if WINDOWS else "lib/python*", "site-packages", "klayout")):
            return Tool(name, [private_python()], "private folder", "python")
        return None
    elif name == "easyeda":
        if os.path.isfile(private_python()) and glob.glob(
                private("venv", "Lib" if WINDOWS else "lib/python*", "site-packages", "easyeda2kicad")):
            return Tool(name, [private_python()], "private folder", "python")
        return None
    elif name == "java":
        path, source = _newest_java(program_files)
    elif name in ("freerouting", "digital"):
        java = find("java", required=False)
        jars = _newest([private("freerouting*.jar") if name == "freerouting"
                        else private("digital", "**", "Digital.jar"),
                        private("digital", "Digital", "Digital.jar")] if name == "digital"
                       else [private("freerouting*.jar")])
        if java and jars:
            return Tool(name, java.cmd + ["-jar", jars[0]], "private folder", "jar")
        return None
    elif name == "kicad":
        path, source = _first_exe(["kicad-cli"], [os.path.join(d, "kicad-cli" + EXE) for d in _kicad_dirs()])
    elif name == "librepcb":
        path, source = _first_exe(["librepcb-cli"], [d + r"\LibrePCB*\**\librepcb-cli.exe" for d in program_files]
                                  + [d + r"\LibrePCB\*\bin\librepcb-cli.exe" for d in program_files],
                                  [private("librepcb", "**", "librepcb-cli" + EXE),
                                   private("librepcb", "*", "bin", "librepcb-cli" + EXE)])
    elif name == "gtkwave":
        path, source = _first_exe(["gtkwave"], [r"C:\iverilog\gtkwave\bin\gtkwave.exe"])
    else:
        raise ForgeError("Unknown tool %s" % name)
    return Tool(name, [path], source) if path else None


def _configured(name, path):
    """Turn a configured path into a Tool, inferring the variant from the file name."""
    path = os.path.expandvars(os.path.expanduser(path))
    if not os.path.isfile(path):
        raise ForgeError("tools.%s.path points to a missing file: %s" % (name, path),
                         "Correct it, or set it to an empty string to search automatically.")
    base = os.path.basename(path).lower()
    if name in ("freerouting", "digital"):
        return Tool(name, find("java").cmd + ["-jar", path], "configured", "jar")
    if name == "ngspice" and re.search(r"\.(dll|so|dylib)(\.|$)", base):
        return Tool(name, [path], "configured", "library")
    if name in ("klayout", "easyeda"):
        return Tool(name, [path], "configured", "python")
    return Tool(name, [path], "configured")


def find(name, required=True, settings=None):
    """Locate a tool, or raise with instructions when `required`."""
    entry = (settings or config.load()[0])["tools"][name]
    if not entry["enabled"]:
        if required:
            raise ForgeError("%s is turned off in the settings" % name,
                             "Turn it on with: config set tools.%s.enabled true" % name)
        return None
    tool = _configured(name, entry["path"]) if entry["path"] else _discover(name)
    if tool is None and required:
        raise ForgeError("%s was not found (needed to %s)" % (name, PURPOSE[name]), how_to_get(name))
    return tool


def how_to_get(name):
    from .setup_tools import INSTALLABLE
    if name in INSTALLABLE and INSTALLABLE[name]():
        return "Run: setup %s   (installs into a private folder, nothing system-wide)" % name
    platform = "nt" if WINDOWS else ("darwin" if sys.platform == "darwin" else "linux")
    command = INSTALL.get(name, {}).get(platform)
    return "Install it with: %s" % command if command else "Install it, then set tools.%s.path" % name


_VERSION_ARGS = {"icarus": ["-V"], "ghdl": ["--version"], "yosys": ["-V"], "java": ["-version"],
                 "kicad": ["version"], "librepcb": ["--version"], "gtkwave": ["--version"]}


def version(tool):
    """Best-effort version text. An unreadable version is reported, never hidden."""
    if tool.kind == "library":
        return "shared library"
    if tool.kind == "jar":
        return os.path.basename(tool.path)
    if tool.name == "klayout":
        code, out, err = run(tool.cmd + ["-c", "import klayout.db as d; print(d.__version__)"], timeout=60)
    elif tool.name == "easyeda":
        code, out, err = run(tool.cmd + ["-c", "from importlib.metadata import version as v; print('easyeda2kicad', v('easyeda2kicad'))"], timeout=60)
    elif tool.name in _VERSION_ARGS:
        code, out, err = run(tool.cmd + _VERSION_ARGS[tool.name], timeout=120)
    else:
        code, out, err = run(tool.cmd + ["--version"], timeout=60)
    lines = [l.strip() for l in (out + "\n" + err).splitlines() if re.search(r"\d+\.\d+|ngspice-\d+", l)]
    if code != 0 and not lines:
        return "found, but it failed to start (exit code %s)" % code
    return lines[0][:70] if lines else "version unknown"
