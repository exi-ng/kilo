"""A grammar made from one document, to travel with it.

This is a writer's choice and no part of the format: any grammar that fits
the document will do. This one has a declaration for each element name. For
each attribute and text it tries a few types, and takes the one that costs
the fewest bits, counting the type itself.
"""

from collections import Counter, defaultdict
from math import gcd, inf

from .bits import BitWriter
from .datatypes import STRING
from .exig import DRAFT_2, Node, grammars, tree_events
from .names import XSD_TYPES, XSI_NIL, XSI_TYPE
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


def learn(events, *, typed=True):
    """Grammars for a document. Without `typed`, every value is a string."""
    return grammars(tree_events(_Document(events, typed).node, DRAFT_2))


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

    def __init__(self, events, typed):
        self.typed = typed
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
            exact = name[1] == TEXT or name.local not in NUMERIC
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
        """A datatype as EXIG has it: a node, or the number of a built-in."""
        if type is STRING:
            return XSD_TYPES.index("string")
        if isinstance(type, Number):
            signed = {"signed": "true"} if type.signed else {}
            return Node("number", {"places": str(type.places), **signed})
        return Node("pieces", {"exact": "true"} if type.exact else {}, [
            Node("state", children=[self.piece(type.states, state, what, to)
                                    for what, to in state.productions])
            for state in type.states])

    def piece(self, states, state, what, to):
        if what is None:
            return Node("end")
        following = {} if to is state else {"next": str(states.index(to))}
        if isinstance(what, str):
            return Node("text", following, text=what)
        return Node("piece", {"type": self.description(what), **following})


def candidates(values, exact):
    """Datatypes that may hold all of `values`."""
    yield STRING
    token_lists = [tokenize(v, exact) for v in values]
    if all(len(ts) == 1 and isinstance(ts[0], tuple) for ts in token_lists):
        yield _number(token_lists)
    elif any(isinstance(t, tuple) for ts in token_lists for t in ts):
        for states in machines(token_lists):
            yield Pieces(states, exact)


def _number(token_lists):
    """The narrowest type for the numbers in `token_lists`."""
    numbers = [t for ts in token_lists for t in ts if isinstance(t, tuple)]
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
    runs = [[_NUMBER if isinstance(t, tuple) else
             t if count[t] > 2 else _OTHER
             for i, t in enumerate(ts) if not _goes_without_saying(ts, i)]
            for ts in token_lists]
    yield _states(runs, number, lambda state, piece: 0, 0)

    # A text takes `period` numbers, or that many again: 2 after " M ".
    counts = defaultdict(set)
    for run in runs:
        text, n = None, 0
        for piece in run:
            if piece is _NUMBER:
                n += 1
            else:
                counts[text].add(n)
                text, n = piece, 0
        counts[text].add(n)
    period = {text: gcd(*ns) for text, ns in counts.items()}

    def after(state, piece):
        text, n = state
        if piece is _NUMBER:
            return text, n % period[text] + 1
        return piece, 0

    yield _states(runs, number, after, (None, 0))


def _goes_without_saying(tokens, i):
    """Whether token `i` is one space between two numbers."""
    return tokens[i] == " " and 0 < i < len(tokens) - 1


def _states(runs, number, after, first):
    """The states that `after` leads through."""
    states = {first: PieceState()}
    productions = {first: {}}
    for run in runs:
        state = first
        for piece in run:
            to = after(state, piece)
            states.setdefault(to, PieceState())
            productions.setdefault(to, {})
            productions[state][piece] = states[to]
            state = to
        productions[state][None] = None

    # Texts first, as the first that fits is taken.
    kinds = {_NUMBER: number, _OTHER: STRING}
    order = {_NUMBER: 1, _OTHER: 2, None: 3}
    for key, state in states.items():
        found = sorted(productions[key], key=lambda p: order.get(p, 0))
        state.productions = [(kinds.get(p, p), productions[key][p])
                             for p in found]
    return list(states.values())


def _list(tag, numbers):
    return Node(tag, text=" ".join(map(str, numbers)))
