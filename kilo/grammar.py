"""Grammars and event codes (EXI 1.0 §6.2, §8).

The event codes of a state are a tree: a list of productions, whose last
items may be lists of their own. A production's code is its place in each
list on the way to it, and each place takes the bits that list needs::

    [EE, [SE(*), CH]]     EE is 0, SE(*) is 1.0 and CH is 1.1

Leaving out what the options do not keep renumbers the rest by itself, and
learning is an insert at the front.
"""

from dataclasses import dataclass, field

from .datatypes import BOOLEAN, NAME, STRING, Datatype
from .names import XSI_NIL, XSI_TYPE, QName


@dataclass(slots=True, eq=False)
class Production:
    """`name` is None for any name, and ``QName(uri, None)`` for any in a
    URI. `next` is None when the state stays as it is."""

    event: str
    name: QName | None = None
    type: Datatype | None = None
    next: "State | None" = None
    element: "Element | None" = None
    learned: bool = False
    added: bool = False  # not from the schema (§8.5.4.4.1)


@dataclass(slots=True, eq=False)
class State:
    productions: list = field(default_factory=list)


@dataclass(slots=True, eq=False)
class Type:
    name: QName | None = None
    start: State = None
    content: State = None  # the first state after the attributes
    castable: bool = False


@dataclass(slots=True, eq=False)
class Element:
    name: QName
    type: Type
    nillable: bool = False


@dataclass(slots=True, eq=False)
class Grammars:
    """The schema-informed grammars an EXIG document gives."""

    names: list  # the initial URIs and their local names
    types: dict  # by name
    globals: list
    attributes: dict  # the types of the global attributes
    document: list  # the events of the EXIG document
    elements: list  # including local declarations
    extension_id: str | None = None
    requires_xsd11: bool = False
    xsd11: "Grammars | None" = None


def SE(name=None, **more):
    return Production("SE", name, **more)


def AT(name=None, type=None, **more):
    return Production("AT", name, type, **more)


def keep(tree, options):
    """The codes that the options keep (§8.3)."""
    dropped = {
        "NS": not options.prefixes, "SC": not options.self_contained,
        "DT": not options.dtd, "ER": not options.dtd,
        "CM": not options.comments, "PI": not options.pis,
    }
    kept = []
    for x in tree:
        if isinstance(x, list):
            x = keep(x, options)
            if x:
                kept.append(x)
        elif not dropped.get(x.event):
            kept.append(x)
    return kept


def walk(tree, code=()):
    """Every production with its code: pairs of a place and its count."""
    for i, x in enumerate(tree):
        here = *code, (i, len(tree))
        if isinstance(x, list):
            yield from walk(x, here)
        else:
            yield x, here


# Built-in grammars (§8.4)


def document(options, elements=()):
    return keep([*(SE(e.name, element=e) for e in elements), SE(),
                 [Production("DT"), [Production("CM"), Production("PI")]]],
                options)


def fragment(options, grammars):
    elements = {}
    if grammars:
        for e in grammars.elements:
            other = elements.setdefault(e.name, e)
            if other.type is not e.type or other.nillable != e.nillable:
                from .options import Unsupported
                raise Unsupported(f"ambiguous fragment declaration for {e.name}")
    return [*(SE(n, element=elements[n]) for n in sorted(elements, key=lambda n: n[::-1])),
            SE(), *document_end(options)]


def document_end(options):
    return keep([Production("ED"), [Production("CM"), Production("PI")]],
                options)


class BuiltinElement:
    """The grammar of all elements of one name, which learns."""

    def __init__(self, options):
        self.start = keep(
            [[Production("EE"), AT(), Production("NS"), Production("SC"),
              SE(), Production("CH", type=STRING), Production("ER"),
              [Production("CM"), Production("PI")]]], options)
        self.content = keep(
            [Production("EE"),
             [SE(), Production("CH", type=STRING), Production("ER"),
              [Production("CM"), Production("PI")]]], options)

    def learn(self, tree, event, name=None):
        """SE and AT are learned each time; EE, CH and xsi:type once."""
        once = event in ("EE", "CH") or name == XSI_TYPE
        if once and any(not isinstance(p, list)
                        and (p.event, p.name) == (event, name)
                        for p in tree):
            return
        type = NAME if name == XSI_TYPE else STRING
        tree.insert(0, Production(event, name, type, learned=True))


# Schema-informed grammars (§8.5)


@dataclass(slots=True)
class Place:
    """Where a schema-informed element is in its grammar."""

    type: Type
    state: State
    nillable: bool
    tag: bool = True  # still in the start tag
    fresh: bool = True  # nothing but xsi attributes so far
    empty: bool = False  # after xsi:nil="true"

    def follow(self, p):
        if p.added and p.next is None:
            if p.event in ("AT", "NS"):
                return
            if self.tag:
                self.state = self.type.content
            self.tag = self.fresh = False
            return
        start = self.type.start
        attribute = p.event == "AT"
        self.fresh &= attribute and self.state is start and p.next is start
        self.tag &= attribute
        self.state = p.next

    def codes(self, options):
        productions = self.state.productions
        if self.empty:
            # TypeEmpty (§8.5.4.1.3.2): the attributes, then EE.
            attributes = [p for p in productions if p.event == "AT"]
            ends = not self.tag or len(attributes) < len(productions)
            productions = attributes + [Production("EE")] * ends
        if options.strict:
            return self.strict(productions)
        return keep(self.loose(productions), options)

    def strict(self, productions):
        more = []
        if self.fresh and not self.empty:
            if self.type.castable:
                more.append(AT(XSI_TYPE, NAME, added=True))
            if self.nillable:
                more.append(AT(XSI_NIL, BOOLEAN, added=True))
        return [*productions, more] if more else productions

    def loose(self, productions):
        """What §8.5.4.4.1 adds, so that any content can be coded."""
        more = []
        if not any(p.event == "EE" for p in productions):
            more.append(Production("EE", added=True))
        if self.fresh:
            more += [AT(XSI_TYPE, NAME, added=True),
                     AT(XSI_NIL, BOOLEAN, added=True)]
        if self.tag:
            untyped = [AT(p.name, STRING, next=p.next, added=True)
                       for p in productions
                       if p.event == "AT" and p.name and p.name.local]
            more += [AT(added=True), [*untyped, AT(type=STRING, added=True)]]
        if self.fresh:
            more += [Production("NS", added=True),
                     Production("SC", added=True)]
        more += [SE(added=True), Production("CH", type=STRING, added=True),
                 Production("ER", added=True),
                 [Production("CM", added=True), Production("PI", added=True)]]
        return [*productions, more]
