"""A grammar made from one document, to travel with it.

This is a writer's choice and no part of the format: any grammar that fits
the document will do. This one has a declaration for each element name. For
each attribute and text it tries a few types, and takes the one that costs
the fewest bits, counting the type itself.
"""

import re
from collections import Counter, defaultdict
from math import gcd, inf

from .bits import BitWriter
from .datatypes import STRING, BoundedInteger, Enumeration, builtin
from .exig import DRAFT_2, Node, grammars
from .names import XSD_TYPES, XSI_NIL, XSI_TYPE, Event, QName
from .pieces import Number, Pieces, PieceState, tokenize
from .tables import SCHEMA, Tables

# SVG attributes that hold numbers, where the spelling does not matter. In
# any other, a number is taken as one only if it comes back as it was.
NUMERIC = frozenset("""
    cx cy d dx dy fx fy gradientTransform height offset opacity
    patternTransform points r rx ry stroke-width transform viewBox width
    x x1 x2 y y1 y2
""".split())
TEXT = ""  # stands for text among an element's children


def learn(events, *, typed=True, numeric=NUMERIC):
    """Grammars for a document. Without `typed`, every value is a string."""
    return grammars(_events(_Document(events, typed, numeric).node))


def uses_xsi(events):
    """Whether a learned grammar needs a stream that is not strict, because
    `learn` leaves xsi:type and xsi:nil out."""
    return any(e.name in (XSI_TYPE, XSI_NIL) for e in events)


class _Element:
    def __init__(self):
        self.attributes = Counter()
        self.contents = []  # for each element: its children's names


class _Document:
    """The EXIG document. Things are numbered as a walk from the document
    element first meets them, which is EXIG's canonical order."""

    def __init__(self, events, typed, numeric):
        self.typed = typed
        self.numeric = numeric
        self.seen = defaultdict(_Element)
        self.values = defaultdict(list)
        root = self.observe(events)
        names = {uri: set() for uri, _ in SCHEMA}
        for name, element in self.seen.items():
            for uri, local in (name, *element.attributes):
                names.setdefault(uri, set()).add(local)
        fixed = dict(SCHEMA)
        self.uris = [*fixed, *sorted(names.keys() - fixed)]
        self.locals = {u: sorted(names[u].union(fixed.get(u, ())))
                       for u in self.uris}

        self.simple = []
        self.elements = {}  # name -> its number
        self.sets = []
        self.pool = sorted(
            ((name, count == len(element.contents))
             for element in self.seen.values()
             for name, count in element.attributes.items()),
            key=lambda use: (use[0][::-1], use[1]))
        self.pool = list(dict.fromkeys(self.pool))
        self.types = []
        self.value_types = {}
        self.element_nodes = []
        self.element(root)
        self.node = Node("grammars", {"builtinTypes": "true"}, [
            Node("strings", children=[
                Node("uri", {"value": u}, [Node("local", text=x) for x in
                     sorted(names[u].difference(fixed.get(u, ())))])
                for u in self.uris if names[u].difference(fixed.get(u, ()))]),
            Node("simpleTypes", children=self.simple),
            Node("elementSets", children=[_list("set", s) for s in self.sets]),
            Node("attributes", children=[
                self.named("attribute", name, type=self.value_type(name),
                           **{"required": "true"} if required else {})
                for name, required in self.pool]),
            Node("types", children=self.types),
            Node("elements", children=self.element_nodes),
            Node("global", text="0")])

    def observe(self, events):
        """Notes what the document has; returns its element's name."""
        root = None
        open_elements = []
        for e in events:
            if e.kind == "SE":
                root = root or e.name
                if open_elements:
                    open_elements[-1][1].append(e.name)
                open_elements.append((e.name, []))
                self.seen[e.name].contents.append(open_elements[-1][1])
            elif e.kind == "EE":
                open_elements.pop()
            elif e.kind == "AT" and e.name not in (XSI_TYPE, XSI_NIL):
                self.seen[open_elements[-1][0]].attributes[e.name] += 1
                self.values[e.name].append(e.value)
            elif e.kind == "CH":
                name, children = open_elements[-1]
                children.append(TEXT)
                self.values[name, TEXT].append(e.value)
        return root

    def named(self, tag, name, **attributes):
        uri, local = name
        numbers = {"uri": self.uris.index(uri),
                   "local": self.locals[uri].index(local), **attributes}
        return Node(tag, {k: str(v) for k, v in numbers.items()})

    def element(self, name):
        """The number of an element, declared at its first use."""
        if name not in self.elements:
            self.elements[name] = len(self.element_nodes)
            node = self.named("element", name)
            self.element_nodes.append(node)
            type = Node("type")
            self.types.append(type)
            node.attributes["type"] = str(
                len(XSD_TYPES) + len(self.types) - 1)
            type.children = self.type(name, self.seen[name])
        return self.elements[name]

    def type(self, name, element):
        parts = []
        uses = sorted(
            self.pool.index((n, count == len(element.contents)))
            for n, count in element.attributes.items())
        for n in uses:
            self.value_type(self.pool[n][0])
        if uses:
            parts.append(_list("attributes", uses))
        contents = element.contents
        if not any(contents):
            return [*parts, Node("empty")]
        if all(c in ([], [TEXT]) for c in contents):
            # An element without text is coded as one with empty text.
            self.values[name, TEXT] += [""] * contents.count([])
            type = self.value_type((name, TEXT))
            return [*parts, Node("scalar", {"type": str(type)})]
        if len(contents[0]) <= 8 and all(c == contents[0] for c in contents):
            states = [Node("state", children=[self.production(
                          name, child, {"next": str(i + 1)})])
                      for i, child in enumerate(contents[0])]
            states.append(Node("state", children=[Node("ee")]))
        else:
            states = [Node("state", children=[
                *self.any_order(name, contents)])]
        return [*parts, Node("content", children=states)]

    def any_order(self, name, contents):
        found = {child for c in contents for child in c}
        children = sorted(found - {TEXT}, key=lambda n: n[::-1])
        numbers = [self.element(child) for child in children]
        if len(numbers) >= 3:
            if numbers not in self.sets:
                self.sets.append(numbers)
            yield Node("seSet", {"set": str(self.sets.index(numbers))})
        else:
            for n in numbers:
                yield Node("se", {"element": str(n)})
        yield Node("ee")
        if TEXT in found:
            yield self.production(name, TEXT, {})

    def production(self, name, child, following):
        if child == TEXT:
            type = self.value_type((name, TEXT))
            return Node("ch", {"type": str(type), **following})
        return Node("se", {"element": str(self.element(child)), **following})

    # Types of values

    def value_type(self, name):
        """The number of the simple type of an attribute, or of the text of
        an element: ``(element, TEXT)``."""
        if name not in self.value_types:
            values = self.values[name]
            exact = name[1] == TEXT or name.local not in self.numeric
            best = STRING
            if self.typed:
                best = min(candidates(values, exact),
                           key=lambda t: _cost(self.description(t), t, values))
            self.value_types[name] = self.declare(self.description(best))
        return self.value_types[name]

    def declare(self, node):
        """The number of a simple type, added to the list if it is new."""
        if isinstance(node, int):
            return node
        for p in (p for state in node for p in state):
            if "type" in p.attributes:
                p.attributes["type"] = str(self.declare(p.attributes["type"]))
        if node not in self.simple:
            self.simple.append(node)
        return len(XSD_TYPES) + self.simple.index(node)

    def description(self, type):
        """A datatype as EXIG has it: a number if built in, else a node."""
        match type:
            case Number():
                signed = {"signed": "true"} if type.signed else {}
                return Node("number", {"places": str(type.places), **signed})
            case Enumeration():
                return Node("enumeration", {"base": str(_STRING)},
                            [Node("value", text=v) for v in type.values])
            case BoundedInteger():
                return Node("boundedInteger", {"minInclusive": str(type.low),
                                               "maxInclusive": str(type.high)})
            case Pieces():
                exact = {"exact": "true"} if type.exact else {}
                return Node("pieces", exact, [
                    Node("state", children=[
                        self.piece(type.states, i, what, to)
                        for what, to in state.productions])
                    for i, state in enumerate(type.states)])
        return next(i for i, n in enumerate(XSD_TYPES)
                    if builtin(n) is type and n in _PLAIN)

    def piece(self, states, i, what, to):
        if what is None:
            return Node("end")
        n = states.index(to)
        following = {} if n == i else {"next": str(n)}
        if isinstance(what, str):
            return Node("text", following, text=what)
        return Node("piece", {"type": self.description(what), **following})


_STRING = XSD_TYPES.index("string")
_PLAIN = ("string", "integer", "nonNegativeInteger", "boolean")


def candidates(values, exact):
    """Datatypes that hold all of `values`."""
    yield STRING
    different = sorted(set(values))
    if len(different) <= 256:
        yield Enumeration(different, STRING)
    if not exact:
        if all(re.fullmatch(r"\S+", v) for v in values):
            numbers = [tokenize(v, False) for v in values]
            if all(len(t) == 1 and isinstance(t[0], tuple) for t in numbers):
                yield _number(numbers)
    elif all(re.fullmatch(r"0|-?[1-9][0-9]*", v) for v in different):
        whole = [int(v) for v in different]
        yield builtin("integer" if min(whole) < 0 else "nonNegativeInteger")
        if max(whole) - min(whole) < 4096:
            yield BoundedInteger(min(whole), max(whole))
    if set(different) <= {"true", "false"}:
        yield builtin("boolean")
    tokens = [tokenize(v, exact) for v in values]
    if any(isinstance(t, tuple) for ts in tokens for t in ts):
        for states in machines(tokens):
            yield Pieces(states, exact)
        if exact and all(len(t) == 1 and isinstance(t[0], tuple)
                         for t in tokens):
            yield _number(tokens)


def _number(tokens):
    numbers = [t for ts in tokens for t in ts if isinstance(t, tuple)]
    return Number(max(places for _, places in numbers),
                  any(value < 0 for value, _ in numbers))


def _cost(node, type, values):
    """The bits of the type's description, roughly, and of the values."""
    def description(node):
        if isinstance(node, int):
            return 0
        bits = 5 + 9 * (len(node.text) + 1) * bool(node.text)
        for value in node.attributes.values():
            bits += 9 if isinstance(value, str) else 9 + description(value)
        return bits + sum(map(description, node))

    out = BitWriter()
    tables = Tables(SCHEMA)
    try:
        for value in values:
            type.put(out, type.parse(value), tables, None)
    except ValueError:
        return inf
    return description(node) + len(out)


# Typed text

_NUMBER = object()
_OTHER = object()  # a text too rare to be in the grammar


def machines(token_lists):
    """Two ways to see `token_lists` as states: one state for everything,
    and one for each place after each text."""
    number = _number(token_lists)
    count = Counter(t for ts in token_lists for t in ts if isinstance(t, str))
    runs = [_spaces_out([t if isinstance(t, str) and count[t] > 2 else
                         _OTHER if isinstance(t, str) else _NUMBER
                         for t in ts]) for ts in token_lists]
    yield _states(runs, number, lambda state, run, i: 0, 0)

    # A text with a letter in it is a command, and so is any before the
    # first number. It takes `period` numbers, or that many again.
    total = defaultdict(set)
    for run in runs:
        command = n = 0
        for i, piece in enumerate(run):
            if piece is _NUMBER:
                n += 1
            elif not _separates(run, i):
                total[command].add(n)
                command, n = piece, 0
        total[command].add(n)
    period = {command: gcd(*ns) for command, ns in total.items()}

    def after(state, run, i):
        command, n, _ = state
        if run[i] is _NUMBER:
            return command, n % period[command] + 1, False
        if _separates(run, i):
            return command, n, True
        return run[i], 0, False

    yield _states(runs, number, after, (0, 0, False))


def _spaces_out(run):
    """`run` without the spaces between numbers, which go without saying."""
    return [p for i, p in enumerate(run)
            if not (p == " " and _separates(run, i))]


def _separates(run, i):
    """Whether piece `i` stands between two numbers and has no letters."""
    return (0 < i < len(run) - 1 and run[i - 1] is run[i + 1] is _NUMBER
            and (run[i] is _OTHER or not re.search("[A-Za-z]", run[i])))


def _states(runs, number, after, first):
    """The states `after` leads through, as few as do the same."""
    found = {first: {}}
    for run in runs:
        state = first
        for i, piece in enumerate(run):
            to = after(state, run, i)
            found[state][piece] = to
            found.setdefault(to, {})
            state = to
        found[state][None] = None

    # States are the same until something tells them apart.
    group = dict.fromkeys(found, 0) | {None: None}
    while True:
        looks = {
            s: (group[s], frozenset((p, group[to]) for p, to in ps.items()))
            for s, ps in found.items()}
        different = dict.fromkeys(looks.values())
        numbers = {look: i for i, look in enumerate(different)}
        new = {s: numbers[look] for s, look in looks.items()} | {None: None}
        if len(numbers) == len(set(group.values())) - 1:
            break
        group = new

    states = [PieceState() for _ in numbers]
    kinds = {_NUMBER: number, _OTHER: STRING}
    order = {_NUMBER: 1, _OTHER: 2, None: 3}
    for s, ps in reversed(found.items()):
        states[group[s]].productions = [
            (kinds.get(p, p), states[group[to]] if to is not None else None)
            for p, to in sorted(ps.items(), key=lambda x: (
                order.get(x[0], 0), str(x[0])))]
    return states


def _list(tag, numbers):
    return Node(tag, text=" ".join(map(str, numbers)))


def _events(node):
    yield Event("SE", QName(DRAFT_2, node.tag))
    for name, value in node.attributes.items():
        yield Event("AT", QName("", name), value)
    if node.text:
        yield Event("CH", value=node.text)
    for child in node:
        yield from _events(child)
    yield Event("EE")
