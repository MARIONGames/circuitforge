"""Read waveforms (VCD and SPICE raw) and draw them as SVG or text."""
import re
from html import escape

from .common import ForgeError, format_number, read_text

COLORS = ("#2563eb", "#dc2626", "#059669", "#d97706", "#7c3aed", "#0891b2", "#be185d", "#4d7c0f")


def read_vcd(path):
    """Return {'timescale': text, 'end': int, 'signals': {name: {'width': n, 'changes': [(t, bits)]}}}."""
    text = read_text(path)
    head, _, body = text.partition("$enddefinitions")
    if not body:
        raise ForgeError("%s is not a VCD waveform file" % path)
    match = re.search(r"\$timescale\s*(.*?)\s*\$end", head, re.S)
    timescale = re.sub(r"\s+", "", match.group(1)) if match else "1s"
    signals, by_code, scope = {}, {}, []
    for token in re.finditer(r"\$(scope|upscope|var)\b(.*?)\$end", head, re.S):
        fields = token.group(2).split()
        if token.group(1) == "scope":
            scope.append(fields[1])
        elif token.group(1) == "upscope":
            scope.pop()
        else:
            name = ".".join(scope + [fields[3]])
            changes = by_code.setdefault(fields[2], [])
            signals[name] = {"width": int(fields[1]), "changes": changes, "kind": fields[0]}
    now = 0
    for line in body.partition("$end")[2].splitlines():
        line = line.strip()
        if not line or line[0] == "$":
            continue
        if line[0] == "#":
            now = int(line[1:])
        elif line[0] in "bB":
            bits, code = line[1:].split()
            by_code[code].append((now, bits.lower()))
        elif line[0] in "rR":
            continue
        else:
            by_code[line[1:]].append((now, line[0].lower()))
    for signal in signals.values():
        width = signal["width"]
        signal["changes"] = [(t, _extend(b, width)) for t, b in signal["changes"]]
    return {"timescale": timescale, "end": now, "signals": signals}


def _extend(bits, width):
    if len(bits) >= width:
        return bits
    return (bits[0] if bits[0] in "xz" else "0") * (width - len(bits)) + bits


def value_at(changes, time):
    """Value of a signal just after all changes at `time`."""
    current = "x"
    for moment, bits in changes:
        if moment > time:
            break
        current = bits
    return current


def label(bits):
    if "x" in bits or "z" in bits:
        return "x" if "x" in bits else "z"
    return bits if len(bits) == 1 else "%x" % int(bits, 2)


def vcd_svg(vcd, names=None, title="Waveform"):
    names = names or [n for n, s in vcd["signals"].items() if s["kind"] != "parameter"]
    missing = [n for n in names if n not in vcd["signals"]]
    if missing:
        raise ForgeError("No signal named %s" % ", ".join(missing),
                         "Signals: %s" % ", ".join(list(vcd["signals"])[:40]))
    left, width, row, end = 210, 900, 34, max(vcd["end"], 1)
    height = 60 + row * len(names)

    def x(moment):
        return left + width * moment / end
    parts = [_svg_open(left + width + 20, height, title)]
    for index, name in enumerate(names):
        signal = vcd["signals"][name]
        top = 42 + index * row
        low, high = top + 22, top + 4
        parts.append('<text x="%d" y="%d" text-anchor="end">%s</text>' % (left - 10, top + 18, escape(name)))
        changes = signal["changes"] + [(end, None)]
        for (start, bits), (stop, _) in zip(changes, changes[1:]):
            if stop <= start:
                continue
            x0, x1 = x(start), x(stop)
            if "x" in bits or "z" in bits:
                parts.append('<rect x="%.1f" y="%d" width="%.1f" height="%d" fill="#fecaca"/>'
                             % (x0, high, x1 - x0, low - high))
            elif signal["width"] == 1:
                level = high if bits == "1" else low
                parts.append('<path d="M%.1f %dV%d M%.1f %dH%.1f" stroke="%s" fill="none" stroke-width="1.6"/>'
                             % (x0, low, high, x0, level, x1, COLORS[0]))
            else:
                parts.append('<rect x="%.1f" y="%d" width="%.1f" height="%d" fill="#eff6ff" stroke="%s"/>'
                             % (x0, high, x1 - x0, low - high, COLORS[0]))
                if x1 - x0 > 9 * len(label(bits)):
                    parts.append('<text x="%.1f" y="%d" text-anchor="middle">%s</text>'
                                 % ((x0 + x1) / 2, top + 18, label(bits)))
    parts.append('<text x="%d" y="%d">0</text><text x="%d" y="%d" text-anchor="end">%d x %s</text></svg>'
                 % (left, height - 4, left + width, height - 4, end, escape(vcd["timescale"])))
    return "\n".join(parts)


def _svg_open(width, height, title):
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" font-family="sans-serif" font-size="12">'
            '<rect width="100%%" height="100%%" fill="#ffffff"/><text x="12" y="22" font-size="15" '
            'font-weight="600">%s</text>' % (width, height, escape(title)))


def read_raw(path):
    """Read an ngspice ASCII raw file: a list of {'name', 'vars': [(name, type)], 'data': {name: [..]}}."""
    plots, plot, lines = [], None, read_text(path).splitlines()
    index = 0
    while index < len(lines):
        line = lines[index]
        if line.startswith("Title:"):
            plot = {"name": "", "vars": [], "data": {}, "complex": False}
            plots.append(plot)
        elif line.startswith("Plotname:"):
            plot["name"] = line.split(":", 1)[1].strip()
        elif line.startswith("Flags:"):
            plot["complex"] = "complex" in line
        elif line.startswith("No. Variables:"):
            count = int(line.split(":")[1])
        elif line.startswith("No. Points:"):
            points = int(line.split(":")[1])
        elif line.startswith("Variables:"):
            rest = line.split(":", 1)[1].split()
            rows = [rest] if rest else []
            while len(rows) < count:
                index += 1
                rows.append(lines[index].split())
            plot["vars"] = [(r[1].lower(), r[2]) for r in rows]
        elif line.startswith("Values:"):
            tokens, needed = [], points * (count + 1)
            while len(tokens) < needed and index + 1 < len(lines):
                index += 1
                tokens += lines[index].split()
            columns = [[] for _ in range(count)]
            for p in range(points):
                record = tokens[p * (count + 1) + 1:(p + 1) * (count + 1)]
                for column, item in zip(columns, record):
                    column.append(_raw_value(item))
            plot["data"] = {name: column for (name, _), column in zip(plot["vars"], columns)}
        index += 1
    if not plots:
        raise ForgeError("%s holds no simulation results" % path)
    return plots


def _raw_value(item):
    if "," not in item:
        return float(item)
    real, imaginary = item.split(",")
    return (float(real) ** 2 + float(imaginary) ** 2) ** 0.5


def plot_svg(plot, names, title):
    """Draw analog traces against the plot's first variable."""
    axis, axis_type = plot["vars"][0]
    xs = plot["data"][axis]
    missing = [n for n in names if n not in plot["data"]]
    if missing:
        raise ForgeError("No trace named %s in %s" % (", ".join(missing), plot["name"]),
                         "Traces: %s" % ", ".join(n for n, _ in plot["vars"][1:41]))
    left, top, width, height = 70, 44, 860, 340
    everything = [v for n in names for v in plot["data"][n]]
    low, high = min(everything), max(everything)
    if high - low < 1e-12:
        low, high = low - 0.5, high + 0.5
    margin = 0.05 * (high - low)
    low, high = low - margin, high + margin
    x0, x1 = xs[0], xs[-1]
    span = (x1 - x0) or 1.0
    logarithmic = axis_type == "frequency" and x0 > 0 and x1 / x0 > 50
    if logarithmic:
        from math import log10

        def sx(value):
            return left + width * (log10(value) - log10(x0)) / (log10(x1) - log10(x0))
    else:
        def sx(value):
            return left + width * (value - x0) / span

    def sy(value):
        return top + height * (high - value) / (high - low)
    parts = [_svg_open(left + width + 20, top + height + 60, title)]
    for step in range(6):
        level = low + (high - low) * step / 5
        parts.append('<path d="M%d %.1fH%d" stroke="#e5e7eb"/><text x="%d" y="%.1f" text-anchor="end">%s</text>'
                     % (left, sy(level), left + width, left - 6, sy(level) + 4, format_number(round(level, 12))))
        if not logarithmic:
            moment = x0 + span * step / 5
            parts.append('<text x="%.1f" y="%d" text-anchor="middle">%s</text>'
                         % (sx(moment), top + height + 18, format_number(round(moment, 18))))
    stride = max(1, len(xs) // 4000)
    for index, name in enumerate(names):
        color, column = COLORS[index % len(COLORS)], plot["data"][name]
        points = " ".join("%.1f,%.1f" % (sx(a), sy(b)) for a, b in zip(xs[::stride], column[::stride]))
        parts.append('<polyline points="%s" fill="none" stroke="%s" stroke-width="1.6"/>' % (points, color))
        parts.append('<text x="%d" y="%d" fill="%s">%s</text>'
                     % (left + index * 110, top + height + 44, color, escape(name)))
    parts.append('<text x="%d" y="%d" text-anchor="end">%s</text></svg>'
                 % (left + width, top + height + 44, escape(axis)))
    return "\n".join(parts)
