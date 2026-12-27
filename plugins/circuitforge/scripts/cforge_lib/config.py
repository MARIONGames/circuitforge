"""Settings: built-in defaults, then the user file, then the project file."""
import copy
import json
import os

from .common import ForgeError, read_text, write_text

PROJECT_FILE = "circuitforge.json"
TOOLS = ("icarus", "ghdl", "yosys", "ngspice", "klayout", "java", "freerouting", "digital",
         "kicad", "librepcb", "gtkwave", "easyeda")

DEFAULTS = {
    # Everything is on. An empty path means "find it automatically".
    "tools": {name: {"enabled": True, "path": ""} for name in TOOLS},
    "logic": {
        "verilog_standard": "2012",
        "vhdl_standard": "08",
        "timeout_s": 60,
        "max_table_inputs": 10,
    },
    "chip": {
        "vdd": 1.8,
        "length_um": 0.18,
        "nmos_width_um": 0.6,
        "pmos_width_um": 1.2,
        "model_file": "",
        "nmos_model": "nch",
        "pmos_model": "pch",
        "load_ff": 5.0,
        "step_ns": 2.0,
        "timeout_s": 300,
        "max_spice_transistors": 1500,
    },
    "pcb": {
        "check_with": "auto",
        "router": "auto",
        "router_passes": 20,
        "timeout_s": 300,
        "track_mm": 0.25,
        "power_track_mm": 0.5,
        "clearance_mm": 0.2,
        "via_mm": 0.8,
        "via_drill_mm": 0.4,
        "edge_clearance_mm": 0.5,
        "annular_mm": 0.13,
        "grid_mm": 0.25,
        "pour_net": "GND",
        "text_mm": 1.0,
    },
}

CHOICES = {
    ("pcb", "check_with"): ("auto", "builtin", "kicad"),
    ("pcb", "router"): ("auto", "builtin", "freerouting"),
}


def home_dir():
    """Private folder for downloaded tools and the user-wide settings."""
    return os.environ.get("CIRCUITFORGE_HOME") or os.path.join(os.path.expanduser("~"), ".circuitforge")


def user_file():
    return os.path.join(home_dir(), "config.json")


def project_file(start=None):
    """Nearest circuitforge.json at or above `start`, or None."""
    folder = os.path.abspath(start or os.getcwd())
    while True:
        candidate = os.path.join(folder, PROJECT_FILE)
        if os.path.isfile(candidate):
            return candidate
        parent = os.path.dirname(folder)
        if parent == folder:
            return None
        folder = parent


def _merge(base, extra, source, trail=()):
    for key, value in extra.items():
        where = ".".join(trail + (key,))
        if key not in base:
            raise ForgeError("Unknown setting %s in %s" % (where, source),
                             "Known settings here: %s" % ", ".join(sorted(base)))
        if isinstance(base[key], dict):
            if not isinstance(value, dict):
                raise ForgeError("Setting %s in %s must be a group of settings" % (where, source))
            _merge(base[key], value, source, trail + (key,))
        else:
            base[key] = _checked(base[key], value, trail + (key,), source)


def _checked(default, value, trail, source):
    where = ".".join(trail)
    if isinstance(default, bool):
        valid = isinstance(value, bool)
    elif isinstance(default, (int, float)):
        valid = isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0
    else:
        valid = isinstance(value, str)
    if not valid:
        raise ForgeError("Setting %s in %s has an invalid value: %r" % (where, source, value),
                         "The default is %r." % (default,))
    allowed = CHOICES.get(trail)
    if allowed and value not in allowed:
        raise ForgeError("Setting %s in %s must be one of: %s" % (where, source, ", ".join(allowed)))
    return value


def _load_json(path):
    try:
        data = json.loads(read_text(path))
    except ValueError as exc:
        raise ForgeError("%s is not valid JSON: %s" % (path, exc))
    if not isinstance(data, dict):
        raise ForgeError("%s must contain a JSON object" % path)
    return data


def load(start=None):
    """Return (settings, list of files that contributed)."""
    settings, used = copy.deepcopy(DEFAULTS), []
    for path in (user_file(), project_file(start)):
        if path and os.path.isfile(path):
            _merge(settings, _load_json(path), path)
            used.append(path)
    return settings, used


def set_value(dotted, raw, user=False):
    """Store one setting. `raw` is JSON when it parses as JSON, otherwise plain text."""
    try:
        value = json.loads(raw)
    except ValueError:
        value = raw
    path = user_file() if user else (project_file() or os.path.join(os.getcwd(), PROJECT_FILE))
    data = _load_json(path) if os.path.isfile(path) else {}
    node, keys = data, dotted.split(".")
    for key in keys[:-1]:
        node = node.setdefault(key, {})
        if not isinstance(node, dict):
            raise ForgeError("%s is not a group of settings" % key)
    node[keys[-1]] = value
    _merge(copy.deepcopy(DEFAULTS), data, path)  # refuse to save anything invalid
    write_text(path, json.dumps(data, indent=2) + "\n")
    return path, value
