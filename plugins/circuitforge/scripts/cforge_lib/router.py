"""Two built-in ways to route a board: a pure-Python grid router, and FreeRouting through its open
Specctra format. Neither needs KiCad."""
import heapq
import math
import os
import re

from . import sexpr, tools
from .board import INNER, LAYERS, _point_segment, connections, copper, in_polygon, inset, open_nets, pad_shape, point_gap
from .common import ForgeError, read_text, run, write_text

DIAGONAL = math.sqrt(2)
VIA_COST, CROSS_COST = 8.0, 30.0


def route(board, settings, out_dir):
    """Route every net, fill board.tracks and board.vias, and return the router's name."""
    choice = board.rules["router"]
    if choice == "auto":
        choice = "freerouting" if tools.find("freerouting", required=False, settings=settings) else "builtin"
    board.tracks, board.vias = list(board.fixed_tracks), list(board.fixed_vias)
    if choice == "freerouting":
        _freerouting(board, settings, out_dir)
        finish(board)
    else:
        GridRouter(board).run()
    board.router = choice
    return choice


def finish(board):
    """Join what another router left open. Signal tracks may be pushed aside and are then routed again.

    Hand-placed copper, supplies, planes and nets with a width of their own stay where they are. The old layout
    is kept unless the new one has fewer open nets. Returns the nets that are still open.
    """
    left = list(open_nets(board))
    if not left:
        return left
    before = board.tracks, board.vias
    firm = set(board.net_widths) | set(board.power_nets) | {plane["net"] for plane in board.planes}

    def split(laid, given):
        stays = [c for c in laid if c["net"] in firm or c in given]
        return stays, [c for c in laid if c not in stays and c["net"] not in left]
    (board.tracks, loose_tracks), (board.vias, loose_vias) = split(before[0], board.fixed_tracks), split(before[1], board.fixed_vias)
    grid = GridRouter(board, left + [c["net"] for c in loose_tracks + loose_vias])
    grid.adopt(loose_tracks, loose_vias)
    try:
        grid.run(left)
    except ForgeError:
        pass  # what it could not join is counted below
    still = list(open_nets(board))
    if len(still) >= len(left):
        board.tracks, board.vias = before
        return left
    return still


class GridRouter:
    """A* on a two-layer grid. A blocked net may push others aside, and they are routed again."""

    def __init__(self, board, nets=None):
        """`nets` names the nets that may be routed, when that is not all of them."""
        self.board, self.rules = board, board.rules
        self.step = self.rules["grid_mm"]
        self.columns = int(board.width / self.step) + 1
        self.rows = int(board.height / self.step) + 1
        self.margin = self.step * 0.2  # covers diagonal moves between two legal grid points
        # One map per track width in use, named by its width, plus one for vias.
        self.radii = {w: w / 2 for w in {self.rules["track_mm"]} | {board.net_width(n) for n in nets or board.nets}}
        self.radii["via"] = self.rules["via_mm"] / 2
        self.legal = {kind: self._legal_cells(half) for kind, half in self.radii.items()} if board.shaped else None
        self.fixed = {kind: [{}, {}] for kind in self.radii}   # cell -> nets with copper nearby that never moves
        self.laid = {kind: [{}, {}] for kind in self.radii}    # cell -> {net: count} from routed copper
        self.mixes = {}
        self.no_via = set()  # points on or right beside any pad: never drill there
        self.history = {}
        self.sore = {}  # spot -> extra cost of drilling where a via has evicted another net before
        self.routes = {}
        for pad in board.pads:
            net = pad["net"] or "(%s)" % pad["pin"]
            for layer in pad["layers"]:
                shape = pad_shape(pad if pad["plated"] else board.bare_hole(pad))
                self._fix(shape, LAYERS.index(layer), net)
            self.no_via.update(self._within(pad_shape(pad), self.radii["via"] + 0.05))
        for item in copper(board):
            if "pad" not in item:
                for layer in item["layers"]:
                    self._fix(item["shape"], LAYERS.index(layer), item["net"])
                self.no_via.update(self._within(item["shape"], self.radii["via"] + 0.05))
        self.given = {c["net"] for c in board.tracks + board.vias}  # nets that already have copper
        self.plane_areas = {}
        for plane in board.planes:
            self.plane_areas.setdefault(plane["net"], []).append(plane["area"])

    def _fix(self, shape, layer, net):
        """Mark the surroundings of copper that never moves. Points share one set per mix of nets to save memory."""
        for kind, half in self.radii.items():
            target = self.fixed[kind][layer]
            for cell in self._within(shape, half + self.rules["clearance_mm"] + self.margin):
                key = target.get(cell), net
                if key not in self.mixes:
                    mix = (key[0] or frozenset()) | {net}
                    self.mixes[key] = self.mixes.setdefault(mix, mix)
                target[cell] = self.mixes[key]

    def _stamp(self, maps, shape, layer, net, sign):
        """Mark every grid point where another net's copper of each size would come too close."""
        for kind, half in self.radii.items():
            target = maps[kind][layer]
            for cell in self._within(shape, half + self.rules["clearance_mm"] + self.margin):
                owners = target.setdefault(cell, {})
                owners[net] = owners.get(net, 0) + sign
                if owners[net] <= 0:
                    del owners[net]

    def _within(self, shape, reach):
        """Grid points closer than `reach` to a shape."""
        points, radius = shape
        step, grow = self.step, radius + reach
        i0 = max(0, int((min(p[0] for p in points) - grow) / step))
        i1 = min(self.columns - 1, int((max(p[0] for p in points) + grow) / step) + 1)
        j0 = max(0, int((min(p[1] for p in points) - grow) / step))
        j1 = min(self.rows - 1, int((max(p[1] for p in points) + grow) / step) + 1)
        return [(i, j) for i in range(i0, i1 + 1) for j in range(j0, j1 + 1)
                if point_gap(shape, i * step, j * step) < reach]

    def _legal_cells(self, half):
        """Grid points inside a shaped outline and far enough from its edge."""
        outline, step = self.board.outline, self.step
        near = set()
        for a, b in zip(outline, outline[1:] + outline[:1]):
            near.update(self._within(([a, b], 0.0), self.rules["edge_clearance_mm"] + half))
        cells = set()
        for j in range(self.rows):
            y = j * step + 1e-7
            cuts = sorted(ax + (bx - ax) * (y - ay) / (by - ay) for (ax, ay), (bx, by)
                          in zip(outline, outline[1:] + outline[:1]) if (ay > y) != (by > y))
            for x0, x1 in zip(cuts[::2], cuts[1::2]):
                cells.update((i, j) for i in range(math.ceil(x0 / step), int(x1 / step) + 1))
        return cells - near

    def _legal(self, cell, kind):
        if self.legal:
            return cell[:2] in self.legal[kind]
        inset = self.rules["edge_clearance_mm"] + self.radii[kind]
        x, y = cell[0] * self.step, cell[1] * self.step
        return inset <= x <= self.board.width - inset and inset <= y <= self.board.height - inset

    def adopt(self, tracks, vias):
        """Take over another router's copper as if it were our own, so that it can be pushed aside."""
        for kind, laid in (("tracks", tracks), ("vias", vias)):
            for piece in laid:
                route = self.routes.setdefault(piece["net"], {"tracks": [], "vias": [], "shapes": []})
                route[kind].append(piece)
                if kind == "tracks":
                    shape = [(piece["x1"], piece["y1"]), (piece["x2"], piece["y2"])], piece["w"] / 2
                    route["shapes"].append((shape, LAYERS.index(piece["layer"])))
                else:
                    route["shapes"] += [(([(piece["x"], piece["y"])], piece["d"] / 2), layer) for layer in (0, 1)]
        for net, route in self.routes.items():
            for shape, layer in route["shapes"]:
                self._stamp(self.laid, shape, layer, net, +1)

    def run(self, nets=None):
        nets = nets or [n for n in self.board.nets if sum(p["net"] == n for p in self.board.pads) > 1]

        def span(net):
            pads = [p for p in self.board.pads if p["net"] == net]
            return (max(p["x"] for p in pads) - min(p["x"] for p in pads)
                    + max(p["y"] for p in pads) - min(p["y"] for p in pads))
        queue = sorted(nets, key=span)
        budget = self.rules["router_passes"] * max(1, len(queue))
        failed = []
        while queue:
            net = queue.pop(0)
            budget -= 1
            if budget < 0:
                failed += [net] + queue
                break
            pushed = self._route_net(net)
            if pushed is None:
                failed.append(net)
                continue
            for other in pushed:
                self._remove(other)
                if other not in queue:
                    queue.append(other)
        for routed in self.routes.values():
            self.board.tracks += routed["tracks"]
            self.board.vias += routed["vias"]
        if failed:
            raise ForgeError("The built-in router could not finish: %s" % ", ".join(sorted(set(failed))),
                             "Spread the parts out, shrink grid_mm, or set pcb.router to freerouting.")

    def _remove(self, net):
        for shape, layer in self.routes.pop(net, {"shapes": []})["shapes"]:
            self._stamp(self.laid, shape, layer, net, -1)

    def _route_net(self, net):
        """Join all pads of a net. Returns the nets it pushed aside, or None when stuck."""
        kind = self.board.net_width(net)
        groups = self._merge_joined(net, self._pad_groups(net, kind))
        if any(not group[1] for group in groups) and net not in self.board.net_widths:
            kind = self.rules["track_mm"]  # a wide track cannot reach a fine pad, so narrow the whole net
            groups = self._merge_joined(net, self._pad_groups(net, kind))
        if any(not group[1] for group in groups):
            return None
        width = 2 * self.radii[kind]
        pushed, tracks, vias, shapes = set(), [], [], []
        if net in self.plane_areas:
            groups = self._drop_to_plane(net, kind, groups, pushed, tracks, vias, shapes)
        if not groups:
            groups = [[None, []]]
        tree = {cell: self._pad_at(groups[0], cell) for cell in groups[0][1]}
        waiting = groups[1:]
        while waiting:
            path = self._search(net, kind, tree, {c: g for g in waiting for c in g[1]})
            if path is None:
                return None
            reached = next(g for g in waiting if path[-1] in g[1])
            waiting.remove(reached)
            stop = self._pad_at(reached, path[-1])
            self._lay(net, kind, path, tree.get(path[0]), stop, pushed, tracks, vias, shapes)
            tree.update(dict.fromkeys(path))
            tree.update({cell: self._pad_at(reached, cell) for cell in reached[1]})
        for track in tracks:
            shapes.append((([(track["x1"], track["y1"]), (track["x2"], track["y2"])], width / 2),
                           LAYERS.index(track["layer"])))
        for shape, layer in shapes:
            self._stamp(self.laid, shape, layer, net, +1)
        self.routes[net] = {"tracks": tracks, "vias": vias, "shapes": shapes}
        for other in pushed:
            for cell in tree:
                if other in self.laid[kind][cell[2]].get(cell[:2], {}):
                    self.history[cell] = self.history.get(cell, 0) + 4.0
        return pushed

    @staticmethod
    def _pad_at(group, cell):
        return group[2][cell] if len(group) > 2 else group[0]

    def _lay(self, net, kind, path, start, stop, pushed, tracks, vias, shapes):
        """Turn a path of grid cells into tracks and vias, noting which other nets it pushes aside."""
        for cell in path:
            pushed |= set(self.laid[kind][cell[2]].get(cell[:2], {})) - {net}
        points = [(c[0] * self.step, c[1] * self.step, c[2]) for c in path]
        if start:
            points.insert(0, (start["x"], start["y"], path[0][2]))
        if stop:
            points.append((stop["x"], stop["y"], path[-1][2]))
        for a, b in zip(points, points[1:]):
            if a[2] != b[2]:
                self._drill(net, a, pushed, vias, shapes)
            elif a[:2] != b[:2]:
                self._append(tracks, net, a, b, 2 * self.radii[kind])

    def _drill(self, net, point, pushed, vias, shapes):
        vias.append({"net": net, "x": point[0], "y": point[1], "d": self.rules["via_mm"], "drill": self.rules["via_drill_mm"]})
        spot = self._cell(point)
        evicted = {n for layer in (0, 1) for n in self.laid["via"][layer].get(spot, ())} - {net}
        if evicted:
            self.sore[spot] = self.sore.get(spot, 0) + CROSS_COST / 4
        pushed |= evicted
        shapes += [(([point[:2]], self.radii["via"]), layer) for layer in (0, 1)]

    def _merge_joined(self, net, groups):
        """Pads that copper already on the board joins count as one."""
        if net not in self.given and net not in self.plane_areas:
            return groups
        if not hasattr(self, "joined"):
            items = copper(self.board)
            whole = connections(self.board, items)
            self.joined = {id(item["pad"]): whole.root(i) for i, item in enumerate(items) if "pad" in item}
            self.sunk = {whole.root(i) for i, item in enumerate(items) if item["what"] == "via" and any(
                in_polygon(item["shape"][0][0], area) for area in self.plane_areas.get(item["net"], ()))}
        merged = {}
        for pad, cells in groups:
            slot = merged.setdefault(self.joined.get(id(pad), id(pad)), [pad, [], {}])
            slot[1] += cells
            slot[2].update(dict.fromkeys(cells, pad))
        return list(merged.values())

    def _drop_to_plane(self, net, kind, groups, pushed, tracks, vias, shapes):
        """Give each pad group its own via down to the inner plane.

        Returns what is still to be joined by tracks: everything on the plane as one group, and each group
        the plane cannot serve. Nothing is left when the plane serves them all.
        """
        left, on_plane = [], {}
        areas = self.plane_areas[net]

        def served(x, y):
            return any(in_polygon((x, y), area) for area in areas)
        for group in groups:
            pads = list({id(p): p for p in group[2].values()}.values()) or [group[0]]
            if any(p["drill"] and served(p["x"], p["y"]) or self.joined.get(id(p)) in self.sunk for p in pads):
                on_plane.update(group[2])
                continue
            targets = {}  # cell -> cost of drilling there
            for reach in (1.5, 4.0):  # look further only when the near spots are taken
                for pad in pads:
                    for spot in self._within(pad_shape(pad), reach):
                        if spot + (0,) not in targets and self._via_ok(spot, net) and served(spot[0] * self.step, spot[1] * self.step):
                            targets[spot + (0,)] = targets[spot + (1,)] = self._toll(spot, net)
                path = self._search(net, kind, dict.fromkeys(group[1]), targets, targets) if targets else None
                if path and not targets[path[-1]] and not any(set(self.laid[kind][c[2]].get(c[:2], ())) - {net} for c in path):
                    break
            if not path:
                left.append(group)
                continue
            self._lay(net, kind, path, group[2].get(path[0]), None, pushed, tracks, vias, shapes)
            self._drill(net, (path[-1][0] * self.step, path[-1][1] * self.step), pushed, vias, shapes)
            on_plane.update(group[2])
            on_plane.update({path[-1][:2] + (layer,): None for layer in (0, 1)})
        return left + ([[None, list(on_plane), on_plane]] if left and on_plane else [])

    def _cell(self, point):
        return round(point[0] / self.step), round(point[1] / self.step)

    @staticmethod
    def _append(tracks, net, a, b, width):
        """Add a segment, merging it with the previous one when they are in line."""
        layer = LAYERS[a[2]]
        if tracks:
            last = tracks[-1]
            along = (last["x2"] - last["x1"], last["y2"] - last["y1"])
            turn = along[0] * (b[1] - a[1]) - along[1] * (b[0] - a[0])
            ahead = along[0] * (b[0] - a[0]) + along[1] * (b[1] - a[1])
            if (last["layer"] == layer and (last["x2"], last["y2"]) == a[:2] and abs(turn) < 1e-9 and ahead > 0):
                last["x2"], last["y2"] = b[:2]
                return
        tracks.append({"net": net, "layer": layer, "x1": a[0], "y1": a[1], "x2": b[0], "y2": b[1], "w": width})

    def _pad_groups(self, net, kind):
        """For each pad, the grid points inside it where a track may start."""
        groups = []
        for pad in (p for p in self.board.pads if p["net"] == net):
            shape, cells = pad_shape(pad), []
            i0, i1 = int((pad["x"] - pad["w"] / 2) / self.step), int((pad["x"] + pad["w"] / 2) / self.step) + 1
            j0, j1 = int((pad["y"] - pad["h"] / 2) / self.step), int((pad["y"] + pad["h"] / 2) / self.step) + 1
            for i in range(i0, i1 + 1):
                for j in range(j0, j1 + 1):
                    if point_gap(shape, i * self.step, j * self.step) > 1e-9:
                        continue
                    for layer in pad["layers"]:
                        cell = (i, j, LAYERS.index(layer))
                        if self._free(cell, net, kind):
                            cells.append(cell)
            groups.append((pad, cells))
        return groups

    def _free(self, cell, net, kind):
        owners = self.fixed[kind][cell[2]].get(cell[:2])
        return (owners is None or net in owners and len(owners) == 1) and self._legal(cell, kind)

    def _toll(self, spot, net):
        """Extra cost of a via that evicts other nets."""
        crossing = sum(len(set(self.laid["via"][layer].get(spot, ())) - {net}) for layer in (0, 1))
        return crossing and CROSS_COST * crossing + self.sore.get(spot, 0)

    def _search(self, net, kind, sources, targets, tolls=None):
        """Cheapest path from any source cell to any target cell. `tolls` adds a cost for ending on a cell."""
        goal = [(c[0], c[1]) for c in targets]
        gx0, gx1 = min(c[0] for c in goal), max(c[0] for c in goal)
        gy0, gy1 = min(c[1] for c in goal), max(c[1] for c in goal)

        def ahead(i, j):
            dx, dy = max(gx0 - i, 0, i - gx1), max(gy0 - j, 0, j - gy1)
            return max(dx, dy) + (DIAGONAL - 1) * min(dx, dy)
        best = {cell: 0.0 for cell in sources}
        came, heap = {}, [(ahead(c[0], c[1]), c) for c in sources]
        heapq.heapify(heap)
        done = set()
        while heap:
            _, cell = heapq.heappop(heap)
            if cell in done:
                continue
            if cell in targets and tolls and tolls[cell]:
                heapq.heappush(heap, (best[cell] + tolls[cell], cell + ("paid",)))
            elif cell in targets or len(cell) == 4:
                cell = cell[:3]
                path = [cell]
                while path[-1] in came:
                    path.append(came[path[-1]])
                return path[::-1]
            done.add(cell)
            i, j, layer = cell
            moves = [((i + a, j + b, layer), DIAGONAL if a and b else 1.0)
                     for a in (-1, 0, 1) for b in (-1, 0, 1) if a or b]
            if self._via_ok(cell, net):
                moves.append(((i, j, 1 - layer), VIA_COST + self._toll((i, j), net)))
            for spot, cost in moves:
                if spot in done or not self._free(spot, net, kind):
                    continue
                others = self.laid[kind][spot[2]].get(spot[:2])
                if others:
                    cost += CROSS_COST * len(set(others) - {net})
                total = best[cell] + cost + self.history.get(spot, 0.0)
                if total < best.get(spot, float("inf")):
                    best[spot], came[spot] = total, cell
                    heapq.heappush(heap, (total + ahead(spot[0], spot[1]), spot))
        return None

    def _via_ok(self, cell, net):
        spot = cell[:2]
        if spot in self.no_via or not self._legal(cell, "via"):
            return False
        return self._free(spot + (0,), net, "via") and self._free(spot + (1,), net, "via")


# --- FreeRouting ----------------------------------------------------------------------------------

LAYER_NAMES = {"top": "F.Cu", "in1": "In1.Cu", "in2": "In2.Cu", "bottom": "B.Cu"}


def _q(text):
    return '"%s"' % text


def write_dsn(board, path):
    """Write a Specctra design. Units are micrometres with y pointing up."""
    def um(value):
        return "%d" % round(value * 1000)
    rules = board.rules
    corners = inset(board.outline, rules["edge_clearance_mm"] - rules["clearance_mm"])
    layers = ["top"] + list(INNER if board.layers == 4 else ()) + ["bottom"]

    def trail(points):
        return " ".join("%s %s" % (um(x), um(-y)) for x, y in points)
    via = _via_name(rules["via_mm"], rules["via_drill_mm"], um)
    out = ["(pcb %s" % _q(board.name), '  (parser (string_quote ") (space_in_quoted_tokens on)'
           ' (host_cad "circuitforge") (host_version "1"))', "  (resolution um 10)", "  (unit um)", "  (structure",
           ]
    out += ["    (layer %s (type %s) (property (index %d)))" % (LAYER_NAMES[l], "power" if l in INNER else "signal", i)
            for i, l in enumerate(layers)]
    out.append("    (boundary (path pcb 0 %s))" % trail(corners + corners[:1]))
    for plane in board.planes:
        area = corners if plane["whole"] else plane["area"]
        out.append("    (plane %s (polygon %s 0 %s))" % (_q(plane["net"]), LAYER_NAMES[plane["layer"]], trail(area + area[:1])))
    for pad in (p for p in board.pads if not p["plated"]):
        for layer in LAYERS:
            points, radius = pad_shape(board.bare_hole(pad))
            out.append("    (keepout (circle %s %s %s))" % (LAYER_NAMES[layer], um(2 * radius), trail(points)) if len(points) == 1
                       else "    (keepout (path %s %s %s))" % (LAYER_NAMES[layer], um(2 * radius), trail(points)))
    out += ["    (via %s)" % _q(via), "    (rule (width %s) (clearance %s))" % (um(rules["track_mm"]), um(rules["clearance_mm"])),
            "  )", "  (placement"]
    stacks, images = {}, []
    for part in board.parts:
        pads = [p for p in board.pads if p["ref"] == part["ref"] and p["plated"]]
        if not pads:
            continue
        out.append("    (component %s (place %s %s %s front 0))" % (_q("i_" + part["ref"]), part["ref"], um(part["x"]), um(-part["y"])))
        images.append("    (image %s" % _q("i_" + part["ref"]))
        for index, pad in enumerate(pads):
            stack = _padstack(pad)
            stacks[stack] = pad
            images.append("      (pin %s %d %s %s)" % (_q(stack), index + 1, um(pad["x"] - part["x"]), um(part["y"] - pad["y"])))
        images.append("    )")
    out += ["  )", "  (library"] + images
    for name, pad in stacks.items():
        out.append("    (padstack %s" % _q(name))
        out += ["      (shape %s)" % _shape(pad, LAYER_NAMES[l], um) for l in (layers if pad["drill"] else pad["layers"])]
        out.append("      (attach off))")
    for size, drill in sorted({(rules["via_mm"], rules["via_drill_mm"])} | {(v["d"], v["drill"]) for v in board.fixed_vias}):
        out.append("    (padstack %s %s (attach off))" % (_q(_via_name(size, drill, um)), " ".join(
            "(shape (circle %s %s))" % (LAYER_NAMES[l], um(size)) for l in layers)))
    out += ["  )", "  (network"]
    index_of = {}
    for part in board.parts:
        for index, pad in enumerate(p for p in board.pads if p["ref"] == part["ref"] and p["plated"]):
            index_of.setdefault(pad["pin"], []).append("%s-%d" % (part["ref"], index + 1))
    for net, pins in board.nets.items():
        out.append("    (net %s (pins %s))" % (_q(net), " ".join(i for p in pins for i in index_of[p])))
    widths = {}
    for net in board.nets:
        widths.setdefault(board.net_width(net), []).append(net)
    for width, members in sorted(widths.items()):
        out.append("    (class width_%s %s (circuit (use_via %s)) (rule (width %s) (clearance %s)))" % (
            um(width), " ".join(_q(n) for n in members), _q(via), um(width), um(rules["clearance_mm"])))
    out += ["  )", "  (wiring"]
    for t in board.fixed_tracks:
        out.append("    (wire (path %s %s %s) (net %s) (type protect))" % (
            LAYER_NAMES[t["layer"]], um(t["w"]), trail([(t["x1"], t["y1"]), (t["x2"], t["y2"])]), _q(t["net"])))
    for v in board.fixed_vias:
        out.append("    (via %s %s (net %s) (type protect))" % (_q(_via_name(v["d"], v["drill"], um)), trail([(v["x"], v["y"])]), _q(v["net"])))
    out += ["  )", ")", ""]
    return write_text(path, "\n".join(out))


def _via_name(size, drill, um):
    return "Via_%s_%s" % (um(size), um(drill))


def _padstack(pad):
    return "%s_%s_%dx%d" % (pad["shape"], "".join(l[0] for l in pad["layers"]), round(pad["w"] * 1000), round(pad["h"] * 1000))


def _shape(pad, layer, um):
    w, h = pad["w"], pad["h"]
    if pad["shape"] == "rect":
        return "(rect %s %s %s %s %s)" % (layer, um(-w / 2), um(-h / 2), um(w / 2), um(h / 2))
    if abs(w - h) < 1e-9:
        return "(circle %s %s)" % (layer, um(w))
    dx, dy = max(0, (w - h) / 2), max(0, (h - w) / 2)
    return "(path %s %s %s %s %s %s)" % (layer, um(min(w, h)), um(-dx), um(-dy), um(dx), um(dy))


def read_ses(board, path):
    """Read routed wires and vias back from a Specctra session. Hand-placed copper is kept exactly as designed."""
    tree = sexpr.parse(read_text(path))
    routes = sexpr.child(tree, "routes")
    if routes is None:
        raise ForgeError("The router wrote no routes")
    resolution = sexpr.numbers(sexpr.child(routes, "resolution"))[0]
    unit = str(sexpr.child(routes, "resolution")[1])
    scale = {"um": 0.001, "mm": 1.0, "mil": 0.0254}[unit] / resolution
    tracks, vias = [], []
    for net in sexpr.walk(routes, "net"):
        name = str(net[1])
        for wire in sexpr.children(net, "wire"):
            line = sexpr.child(wire, "path")
            if line is None:
                continue
            values = [float(v) * scale for v in line[2:] if not isinstance(v, list)]
            points = list(zip(values[1::2], values[2::2]))
            for (x1, y1), (x2, y2) in zip(points, points[1:]):
                track = {"net": name, "layer": "top" if line[1] == "F.Cu" else "bottom", "x1": x1, "y1": -y1,
                         "x2": x2, "y2": -y2, "w": values[0]}
                if not any(_covers(fixed, track) for fixed in board.fixed_tracks):
                    tracks.append(track)
        for via in sexpr.children(net, "via"):
            x, y = [float(v) * scale for v in via[2:4]]
            if not any(math.hypot(v["x"] - x, v["y"] + y) < 0.01 for v in board.fixed_vias):
                vias.append({"net": name, "x": x, "y": -y, "d": board.rules["via_mm"], "drill": board.rules["via_drill_mm"]})
    return board.fixed_tracks + tracks, board.fixed_vias + vias


def _covers(fixed, track):
    """True when a routed piece only repeats hand-placed copper."""
    a, b = (fixed["x1"], fixed["y1"]), (fixed["x2"], fixed["y2"])
    return (fixed["net"] == track["net"] and fixed["layer"] == track["layer"] and track["w"] <= fixed["w"] + 0.002
            and all(_point_segment(p, a, b) < 0.01 for p in ((track["x1"], track["y1"]), (track["x2"], track["y2"]))))


def _freerouting(board, settings, out_dir):
    tool = tools.find("freerouting", settings=settings)
    design = write_dsn(board, os.path.join(out_dir, board.name + ".dsn"))
    session = design[:-4] + ".ses"
    if os.path.exists(session):
        os.remove(session)
    java, jar = tool.cmd[:-2], tool.cmd[-1]
    # Its own deadline comes first, so a router that goes in circles still saves the best it has.
    limit = int(board.rules["timeout_s"] * 0.8)
    code, out, err = run(java + ["-Djava.awt.headless=true", "-jar", jar, "-de", os.path.basename(design),
                                 "-do", os.path.basename(session), "--gui.enabled=false",
                                 "--router.autorouter.max_passes=%d" % board.rules["router_passes"],
                                 "--router.job_timeout=%02d:%02d:%02d" % (limit // 3600, limit // 60 % 60, limit % 60),
                                 "--router.automatic_neckdown=false",  # it would thin tracks below track_mm
                                 "--usage_and_diagnostic_data.disable_analytics=true"],
                         timeout=board.rules["timeout_s"], cwd=out_dir)
    write_text(os.path.join(out_dir, board.name + ".router.log"), out + err)
    if not os.path.isfile(session):
        reasons = [l for l in (out + err).splitlines() if re.search(r"error|exception", l, re.I)]
        raise ForgeError("FreeRouting produced no result: %s" % "; ".join(reasons[:3] or ["see the router log"]))
    board.tracks, board.vias = read_ses(board, session)
