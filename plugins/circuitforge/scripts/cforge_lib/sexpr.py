"""Read and write the s-expression text used by KiCad and Specctra files."""
import re

_TOKEN = re.compile(r'\s*(?:(\()|(\))|"((?:[^"\\]|\\.)*)"|([^\s()"]+))')


class Quoted(str):
    """A string that must keep its quotes when written back."""


def parse(text):
    stack, position = [[]], 0
    # Specctra files declare the quote character itself, which would unbalance the quotes.
    text = re.sub(r'\(string_quote\s+"\s*\)', "", text)
    while True:
        match = _TOKEN.match(text, position)
        if not match:
            break
        position = match.end()
        if match.group(1):
            stack.append([])
        elif match.group(2):
            done = stack.pop()
            stack[-1].append(done)
        elif match.group(3) is not None:
            stack[-1].append(Quoted(re.sub(r"\\(.)", r"\1", match.group(3))))
        else:
            stack[-1].append(match.group(4))
    if len(stack) != 1 or not stack[0]:
        raise ValueError("Unbalanced brackets in file")
    return stack[0][0]


def dump(node, depth=0):
    if not isinstance(node, list):
        if isinstance(node, Quoted):
            return '"%s"' % node.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
        return ("%.6f" % node).rstrip("0").rstrip(".") if isinstance(node, float) else str(node)
    if not any(isinstance(item, list) for item in node):
        return "(" + " ".join(dump(item) for item in node) + ")"
    pad = "\n" + "  " * (depth + 1)
    out = "("
    for index, item in enumerate(node):
        if isinstance(item, list):
            out += pad + dump(item, depth + 1)
        else:
            out += (" " if index else "") + dump(item)
    return out + "\n" + "  " * depth + ")"


def child(node, name):
    return next((n for n in node if isinstance(n, list) and n and n[0] == name), None)


def children(node, name):
    return [n for n in node if isinstance(n, list) and n and n[0] == name]


def walk(node, name):
    for item in node:
        if isinstance(item, list):
            if item and item[0] == name:
                yield item
            yield from walk(item, name)


def numbers(node):
    found = []
    for item in (node or [])[1:]:
        if not isinstance(item, list):
            try:
                found.append(float(item))
            except ValueError:
                pass
    return found
