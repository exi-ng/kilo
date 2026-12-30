"""EXIG documents: grammars as XML, and so as EXI.

The format is described in EXIG.md of https://github.com/cor-dance/exi.
Kilo uses schemas/exig-2.xsd for EXIG 2. The file ID versions the bootstrap.

Every grammar Kilo has starts here, its own ones too: grammars/*.xml are
EXIG documents. grammars/exig-2.xml describes EXIG documents themselves.
This bootstrap grammar takes no stream number.
"""

from dataclasses import dataclass, field
from functools import cache
from importlib import resources

from . import datatypes as dt
from .grammar import AT, SE, Element, Grammars, Production, State, Type
from .names import XSD, XSD_TYPES, Event, QName
from .pieces import Number, Pieces, PieceState, Tokens
from .tables import SCHEMA
from .xmltext import read_xml

DRAFT_1 = "urn:exig:draft-1"
DRAFT_2 = "urn:exig:draft-2"  # XML namespace
SCHEMA_ID = "urn:exig:draft-3"  # binary grammar file

# Local resource limits, independent of the wire format.
MAX_TYPE_DEPTH = 64
MAX_UNION_MEMBERS = 4096

# The built-in types others derive from, which xsi:type can replace.
_CASTABLE = set("""
    anyType anySimpleType string normalizedString token Name NCName decimal
    integer nonPositiveInteger nonNegativeInteger long int short unsignedLong
    unsignedInt unsignedShort
""".split())


@dataclass
class Node:
    tag: str
    attributes: dict = field(default_factory=dict)
    children: list = field(default_factory=list)
    text: str = ""

    def __iter__(self):
        return iter(self.children)

    def number(self, name, default=None):
        value = self.attributes.get(name)
        return default if value is None else int(value)

    def true(self, name):
        return self.attributes.get(name) in ("true", "1")

    def numbers(self):
        return [int(n) for n in self.text.split()]


def tree(events):
    """The document element of `events`."""
    top = Node("")
    open_nodes = [top]
    for e in events:
        node = open_nodes[-1]
        if e.kind == "SE":
            node.children.append(Node(e.name.local))
            open_nodes.append(node.children[-1])
        elif e.kind == "AT":
            node.attributes[e.name.local] = e.value
        elif e.kind == "CH":
            node.text += e.value
        elif e.kind == "EE":
            open_nodes.pop()
    return top.children[0]


def tree_events(node, uri):
    """The events of an element, whose names are all in `uri`."""
    yield Event("SE", QName(uri, node.tag))
    for name, value in node.attributes.items():
        yield Event("AT", QName("", name), value)
    if node.text:
        yield Event("CH", value=node.text)
    for child in node:
        yield from tree_events(child, uri)
    yield Event("EE")


def grammars(events):
    """The grammars an EXIG document gives.

    Draft 2 only adds to draft 1, so a document of either is kept as draft 2,
    ready to go into an EXI 2 stream.
    """
    document = []
    for e in events:
        if e.kind == "SE":
            if e.name.uri not in (DRAFT_1, DRAFT_2):
                raise ValueError(f"{e.name.local} is not part of EXIG")
            if e.name.local == "union" and e.name.uri != DRAFT_2:
                raise ValueError("union requires EXIG 2")
            e = Event("SE", QName(DRAFT_2, e.name.local))
        if e.kind in ("SE", "AT", "CH", "EE"):
            document.append(e)
    return _Builder(tree(document)).grammars(document)


@cache
def shipped(name):
    """A built-in bootstrap grammar."""
    file = resources.files(__package__) / "grammars" / f"{name}.xml"
    return grammars(read_xml(file.read_bytes(), trim=True))


def for_xsd11(grammar):
    """Bind the same EXIG numbers to XSD 1.1 without changing the original."""
    if grammar.xsd11 is None:
        builder = _Builder(tree(grammar.document), xsd11=True)
        grammar.xsd11 = builder.grammars(grammar.document)
    return grammar.xsd11


class _Builder:
    def __init__(self, document, xsd11=False):
        self.xsd11 = xsd11
        self.document = document
        self.part = {node.tag: node for node in document}
        self.builtin = document.true("builtinTypes")
        self.all_global = document.true("allGlobal")
        self.names = [(uri, list(local)) for uri, local in SCHEMA]
        known = dict(self.names)
        for uri in self.part["strings"]:
            name = uri.attributes["value"]
            if name not in known:
                known[name] = []
                self.names.append((name, known[name]))
            known[name] += [local.text for local in uri]
            known[name].sort()

    def name(self, node):
        uri, local_names = self.names[node.number("uri")]
        return QName(uri, local_names[node.number("local")])

    def grammars(self, events):
        self.simple = [dt.builtin(n, xsd11=self.xsd11) for n in XSD_TYPES] \
            if self.builtin else []
        nodes = self.part["simpleTypes"].children
        first = len(self.simple)
        self.simple += [None] * len(nodes)
        self.visiting = set()
        self.depth = [0] * len(self.simple)
        self.union_members = [0] * len(self.simple)
        for i in range(first, len(self.simple)):
            self.simple_type(i, nodes, first)

        self.types = [Type() for _ in XSD_TYPES] if self.builtin else []
        if self.builtin:
            self.builtin_types()
        type_nodes = self.part["types"].children
        first = len(self.types)
        self.types += [Type() for _ in type_nodes]

        element_nodes = self.part["elements"].children
        self.elements = [
            Element(self.name(n), self.types[n.number("type")],
                    n.true("nillable")) for n in element_nodes]
        self.sets = [n.numbers() for n in self.part["elementSets"]]
        self.pool = [(self.name(n), self.simple[n.number("type")],
                      n.true("required")) for n in self.part["attributes"]]
        for t, node in zip(self.types[first:], type_nodes):
            self.type(t, node)

        attributes = self.part.get("globalAttributes", ())
        if self.all_global:
            top = sorted(self.elements, key=lambda e: e.name[::-1])
        else:
            top = [self.elements[int(n.text)]
                   for n in self.document if n.tag == "global"]
        # Additional named types are available to xsi:type without shifting
        # any EXIG indices, including those of user-defined types.
        if self.xsd11 and self.builtin:
            for name in dt.XSD11_EXTRA:
                end = State([Production("EE")])
                simple = dt.builtin(name, xsd11=True)
                start = State([Production("CH", type=simple, next=end)])
                self.types.append(Type(QName(XSD, name), start, start))
        return Grammars(
            names=self.names,
            types={t.name: t for t in self.types if t.name},
            globals=top,
            attributes={self.name(n): self.simple[n.number("type")]
                        for n in attributes},
            document=events, elements=self.elements,
            requires_exi2=any(n.tag == "union" or n.true("tokens") for n in nodes),
            requires_xsd11=any(n.tag in dt.XSD11_EXTRA for n in nodes))

    def builtin_types(self):
        for t, name, simple in zip(self.types, XSD_TYPES, self.simple):
            t.name = QName(XSD, name)
            t.castable = name in _CASTABLE
            end = State([Production("EE")])
            t.start = t.content = State(
                [Production("CH", type=simple, next=end)])
            if name == "anyType":
                text = Production("CH", type=dt.STRING, next=end)
                end.productions = [SE(next=end), Production("EE"), text]
                t.start.productions = [AT(next=t.start), *end.productions]
                t.content = end

    def simple_type(self, i, nodes, first):
        """Makes simple type `i`, after the one it refers to."""
        if i is None or not 0 <= i < len(self.simple):
            raise ValueError("invalid simple type reference")
        if i in self.visiting:
            raise ValueError("cyclic simple type reference")
        if self.simple[i] is not None:
            return
        if len(self.visiting) >= MAX_TYPE_DEPTH:
            raise ValueError("simple type depth limit exceeded")
        self.visiting.add(i)
        node = nodes[i - first]
        refs = []
        if node.tag == "union":
            for member in node:
                if member.tag != "member" or "type" not in member.attributes:
                    raise ValueError("expected a typed union member")
                refs.append(member.number("type"))
            self.union_members[i] = len(refs)
        elif node.tag == "pieces":
            refs.extend(p.number("type") for state in node for p in state
                        if p.tag == "piece")
        elif node.tag == "list":
            refs.append(node.number("itemType"))
        elif node.tag == "enumeration":
            refs.append(node.number("base"))

        # Count every occurrence, including repeated references to a shared
        # subtree. Cache both costs so declaration order cannot bypass limits.
        self.depth[i] = 1
        for ref in refs:
            self.simple_type(ref, nodes, first)
            self.depth[i] = max(self.depth[i], 1 + self.depth[ref])
            self.union_members[i] += self.union_members[ref]
            if self.depth[i] > MAX_TYPE_DEPTH:
                raise ValueError("simple type depth limit exceeded")
            if self.union_members[i] > MAX_UNION_MEMBERS:
                raise ValueError("expanded union member limit exceeded")
        self.simple[i] = self.datatype(node)
        self.visiting.remove(i)

    def datatype(self, node):
        match node.tag:
            case "string":
                return dt.String(node.children[0].text if node.children
                                 else None)
            case "booleanPattern":
                return dt.Boolean(pattern=True)
            case "unsignedInteger":
                return dt.builtin("nonNegativeInteger")
            case "boundedInteger":
                return dt.BoundedInteger(node.number("minInclusive"),
                                         node.number("maxInclusive"))
            case "union":
                return dt.Union(self.simple[m.number("type")] for m in node)
            case "list":
                return dt.List(self.simple[node.number("itemType")])
            case "dateTimeStamp" | "dayTimeDuration" | "yearMonthDuration":
                return dt.builtin(node.tag, xsd11=True)
            case "number":
                return Number(node.number("places"), node.true("signed"))
            case "pieces":
                if "tokens" in node.attributes and not node.true("tokens"):
                    raise ValueError("omit tokens for ordinary pieces")
                states = [PieceState() for _ in node]
                for state, n in zip(states, node):
                    for p in n:
                        to = state
                        if "next" in p.attributes:
                            index = p.number("next")
                            if not 0 <= index < len(states):
                                raise ValueError("invalid piece state reference")
                            to = states[index]
                        state.productions.append(self.piece(p, to))
                cls = Tokens if node.true("tokens") else Pieces
                return cls(states, node.true("exact"))
            case "enumeration":
                return dt.Enumeration([v.text for v in node],
                                      self.simple[node.number("base")])
            case kind:
                return dt.builtin(kind, xsd11=self.xsd11)

    def piece(self, p, to):
        match p.tag:
            case "text":
                return p.text, to
            case "piece":
                return self.simple[p.number("type")], to
            case "end":
                return None, None

    def type(self, t, node):
        if "local" in node.attributes:
            t.name = self.name(node)
        if "base" in node.attributes:
            self.types[node.number("base")].castable = True
        t.castable |= node.true("castable")
        uses, wildcards = [], []
        for child in node:
            match child.tag:
                case "attributes":
                    numbers = child.numbers()
                    if "set" in child.attributes:
                        numbers += self.part["attributeSet"].numbers()
                    uses = [self.pool[n] for n in sorted(numbers)]
                case "anyAttribute":
                    wildcards.append(self.uri(child))
                case "empty":
                    t.content = State([Production("EE")])
                case "scalar":
                    end = State([Production("EE")])
                    t.content = State([Production(
                        "CH", type=self.simple[child.number("type")],
                        next=end)])
                case "content":
                    states = self.content(child.children)
                    # With the attributes written out, the content starts
                    # at the first state without any.
                    t.content = next(
                        (s for s in states
                         if all(p.event != "AT" for p in s.productions)),
                        states[0])
                    t.start = states[0]
        if uses or wildcards or t.start is None:
            t.start = attribute_states(uses, wildcards, t.content)

    def uri(self, node):
        n = node.number("uri")
        return None if n is None else QName(self.names[n][0], None)

    def content(self, nodes):
        states = [State() for _ in nodes]
        for state, node in zip(states, nodes):
            for p in node:
                to = states[p.number("next")] if "next" in p.attributes \
                    else state
                state.productions += self.productions(p, to)
        return states

    def productions(self, p, to):
        def element(n):
            e = self.elements[n]
            return SE(e.name, element=e, next=to)

        match p.tag:
            case "se":
                return [element(p.number("element"))]
            case "seSet":
                return map(element, self.sets[p.number("set")])
            case "seUri" | "seAny":
                return [SE(self.uri(p), next=to)]
            case "ee":
                return [Production("EE")]
            case "ch":
                return [Production("CH", type=self.simple[p.number("type")],
                                   next=to)]
            case "at":
                return [AT(self.name(p), self.simple[p.number("type")],
                           next=to)]
            case "atUri" | "atAny":
                return [AT(self.uri(p), next=to)]


def attribute_states(uses, wildcards, content):
    """The states before the content (§8.5.4.1.3.1), and the first of them.

    A state offers its own attribute and each later one, up to the first
    that is required; then the wildcards; then, when nothing required is
    left, the content.
    """
    def finish(state, required):
        state.productions += [AT(name, next=state) for name in wildcards]
        if not required:
            state.productions += content.productions
        return state

    after = finish(State(), False) if wildcards else content
    states = [State() for _ in uses] + [after]
    for i in range(len(uses)):
        for j in range(i, len(uses)):
            name, type, required = uses[j]
            states[i].productions.append(AT(name, type, next=states[j + 1]))
            if required:
                break
        finish(states[i], any(use[2] for use in uses[i:]))
    return states[0]
