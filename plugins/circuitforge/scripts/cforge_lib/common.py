"""Shared helpers: errors, subprocess handling and SPICE-style number parsing."""
import os
import re
import subprocess

EXIT_OK = 0
EXIT_CHECK_FAILED = 1
EXIT_ERROR = 2
EXIT_NO_VERDICT = 3


class ForgeError(Exception):
    """A problem the caller can act on. `hint` says what to do next."""

    def __init__(self, message, hint=""):
        super().__init__(message)
        self.hint = hint


def run(cmd, timeout=60, cwd=None, env=None, stdin=None):
    """Run a program and return (exit code, stdout, stderr). Never uses a shell."""
    full_env = dict(os.environ)
    full_env.update(env or {})
    try:
        done = subprocess.run(
            [str(c) for c in cmd], cwd=cwd, env=full_env, input=stdin,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
            text=True, encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        raise ForgeError(
            "%s did not finish within %s s" % (os.path.basename(str(cmd[0])), timeout),
            "Raise the matching timeout_s setting, or check for a design that never stops.")
    except OSError as exc:
        raise ForgeError("Could not start %s: %s" % (cmd[0], exc),
                         "Run the doctor command to check tool paths.")
    return done.returncode, done.stdout, done.stderr


_SCALE = {"t": 1e12, "g": 1e9, "meg": 1e6, "k": 1e3, "": 1.0, "m": 1e-3,
          "u": 1e-6, "n": 1e-9, "p": 1e-12, "f": 1e-15, "a": 1e-18}
_NUMBER = re.compile(r"^([+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?)(meg|[tgkmunpfa])?[a-z]*$", re.I)


def parse_number(text):
    """Parse a SPICE number such as 10k, 4.7u or 1e-9. SPICE rule: m is milli, meg is mega."""
    cleaned = str(text).strip().replace("\u00b5", "u").replace("\u03bc", "u").replace("\u03a9", "")
    match = _NUMBER.match(cleaned)
    if not match:
        raise ForgeError("Not a number: %r" % text, "Use SPICE notation, for example 4.7u, 10k or 1meg.")
    return float(match.group(1)) * _SCALE[(match.group(2) or "").lower()]


def format_number(value, unit=""):
    """Format with an engineering prefix: 2.5e-11 -> '25p'."""
    if value == 0:
        return "0" + unit
    for prefix, scale in (("G", 1e9), ("M", 1e6), ("k", 1e3), ("", 1.0), ("m", 1e-3),
                          ("u", 1e-6), ("n", 1e-9), ("p", 1e-12), ("f", 1e-15), ("a", 1e-18)):
        if abs(value) >= scale:
            return "%.4g%s%s" % (value / scale, prefix, unit)
    return "%.4g%s" % (value, unit)


def check_expectation(value, rule):
    """Return True when value satisfies '< 100p', '>= 1.7', '1.7..1.9' or '= 5 +- 1%'."""
    rule = rule.strip()
    if ".." in rule:
        low, high = rule.split("..", 1)
        return parse_number(low) <= value <= parse_number(high)
    match = re.match(r"^(<=|>=|<|>)\s*(.+)$", rule)
    if match:
        limit = parse_number(match.group(2))
        return {"<": value < limit, "<=": value <= limit,
                ">": value > limit, ">=": value >= limit}[match.group(1)]
    match = re.match(r"^=?\s*(\S+)\s*\+-\s*(\S+?)(%?)$", rule)
    if match:
        target, tolerance = parse_number(match.group(1)), parse_number(match.group(2))
        if match.group(3):
            tolerance = abs(target) * tolerance / 100.0
        return abs(value - target) <= tolerance
    raise ForgeError("Cannot read the expectation %r" % rule,
                     "Use one of: '< 100p', '>= 1.7', '1.7..1.9', '= 5 +- 1%'.")


def write_text(path, text):
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    return path


def read_text(path):
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as handle:
            return handle.read()
    except OSError as exc:
        raise ForgeError("Cannot read %s: %s" % (path, exc.strerror or exc))
