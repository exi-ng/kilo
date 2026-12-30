"""Events to EXI bodies, and back."""

from collections import ChainMap
from dataclasses import replace

from .bits import width
from .exig import for_xsd11
from .datatypes import BOOLEAN, NAME, STRING, String
from .grammar import (BuiltinElement, Place, Production, SE, document, document_end,
                      fragment, walk)
from .names import SPACE, XSI_NIL, XSI_TYPE, Event, QName, QValue, resolve
from .options import Unsupported
from .tables import Tables


class MissingGrammar(Unsupported):
    """A digest was declared but the grammar is unavailable."""


class EncodeError(ValueError):
    """An event the grammars have no way to code."""


def with_fragment(codes):
    """Add FR at the shortest wildcard depth without changing a learned tree."""
    if any(isinstance(p, Production) and p.event == "SE" and
           (p.name is None or p.name.local is None) for p in codes):
        return [*codes, Production("FR")]
    return [with_fragment(p) if isinstance(p, list) else p for p in codes]


class Frame:
    """An open element: `place` in a schema-informed grammar, or the
    built-in grammar of its name."""

    def __init__(self, name, scope, *, place=None, builtin=None):
        self.name = name
        self.place = place
        self.builtin = builtin
        self.in_content = False  # built-in grammars only
        self.scope = scope.new_child()  # prefix -> URI, from NS events


class State:
    """What reading and writing share: the grammars and the open elements.

    `grammars` is None for an EXI 1 stream without a schema.
    """

    def __init__(self, grammars, options):
        if options.self_contained:
            raise Unsupported("self-contained elements")
        self.registry = None
        self.options = options
        if grammars and grammars.requires_xsd11 and not options.xsd11:
            raise EncodeError("grammar requires XSD 1.1")
        if options.xsd11 and grammars:
            grammars = for_xsd11(grammars)
        self.grammars = grammars
        self.tables = Tables(
            grammars and grammars.names, prefixes=options.prefixes,
            max_length=options.value_max_length,
            capacity=options.value_partition_capacity)
        self.elements = {e.name: e for e in grammars.globals} \
            if grammars else {}
        self.top = (fragment(options, grammars) if options.fragment else
                    document(options, grammars.globals if grammars else ()))
        self.frames = []
        self.builtins = {}
        self.no_scope = ChainMap()

    def codes(self):
        """The event codes at this point, as a tree."""
        if not self.frames:
            return self.top
        frame = self.frames[-1]
        if frame.place is None:
            grammar = frame.builtin
            codes = grammar.content if frame.in_content else grammar.start
        else:
            codes = frame.place.codes(self.options)
        if self.registry is not None:
            return with_fragment(codes)
        return codes

    def inner(self, number, io):
        if not 0 <= number < len(self.registry):
            raise ValueError("undeclared fragment grammar")
        grammar = self.registry[number]
        if number and grammar is None:
            raise MissingGrammar(f"missing fragment grammar {number}")
        child = type(self)(io, grammar, replace(self.options, fragment=True))
        child.registry = self.registry
        child.no_scope = self.frames[-1].scope
        child.tables.values = self.tables.values
        child.tables.numbers = self.tables.numbers
        child.tables.local_values = self.tables.local_values
        child.tables.next = self.tables.next
        return child

    def enter_fragment(self, name):
        for p, _ in walk(self.codes()):
            if p.event == "SE" and p.name in (None, QName(name.uri, None)):
                self.follow(replace(p, learned=True), name)
                return
        raise EncodeError(f"no wildcard for {name}")

    def value_type(self, p, name):
        """The datatype of a value, by its production and its name."""
        type = p.type
        if type is None:
            if self.frames[-1].place is None:
                type = NAME if name == XSI_TYPE else STRING
            else:
                type = BOOLEAN if name == XSI_NIL else \
                    self.grammars.attributes.get(name, STRING)
        if self.options.lexical_values:
            return String(type.charset)
        return type

    def move(self, p, name=None, value=None, prefix=None):
        """The state after an event of production `p`."""
        match p.event:
            case "SE":
                self.start(p, name)
            case "EE":
                frame = self.frames.pop()
                if not (frame.place or frame.in_content or p.learned):
                    frame.builtin.learn(frame.builtin.start, "EE")
            case "ED":
                self.top = []
            case "NS":
                self.frames[-1].scope[prefix] = name.uri
            case _ if self.frames:
                self.follow(p, name, value)

    def start(self, p, name):
        """Enters an element, by its declaration if there is one."""
        if self.frames:
            self.follow(p, name)
        elif self.options.fragment:
            if not self.grammars and p.name is None:
                self.top.insert(0, SE(name))
        else:
            self.top = document_end(self.options)
        element = p.element or self.elements.get(name)
        scope = self.frames[-1].scope if self.frames else self.no_scope
        if element:
            type = element.type
            frame = Frame(name, scope,
                          place=Place(type, type.start, element.nillable))
        else:
            if name not in self.builtins:
                self.builtins[name] = BuiltinElement(self.options)
            frame = Frame(name, scope, builtin=self.builtins[name])
        self.frames.append(frame)

    def follow(self, p, name, value=None):
        frame = self.frames[-1]
        if frame.place is None:
            if not p.learned and p.event in ("SE", "AT", "CH"):
                grammar = frame.builtin
                codes = grammar.content if frame.in_content else grammar.start
                grammar.learn(codes, p.event, name)
            if p.event != "AT":
                frame.in_content = True
        else:
            frame.place.follow(p)
        if p.event == "AT" and self.grammars:
            if name == XSI_TYPE:
                self.cast(frame, value)
            elif name == XSI_NIL and frame.place and p.type is not STRING:
                frame.place.empty |= value.strip(SPACE) in ("true", "1")

    def cast(self, frame, value):
        """After xsi:type the element has the grammar of that type."""
        if not isinstance(value, QValue):
            value = resolve(value, frame.scope)
        type = self.grammars.types.get(value.name)
        if type:
            frame.place = Place(
                type, type.start, bool(frame.place and frame.place.nillable),
                fresh=not self.options.strict)


class Decoder(State):
    def __init__(self, inp, grammars, options, *, typed=False):
        self.typed = typed
        super().__init__(grammars, options)
        self.inp = inp
        self.xml11 = options.xml11
        self._events = self.events()

    def __iter__(self):
        return self

    def __next__(self):
        return next(self._events)

    def events(self, embedded=False):
        while self.top:
            if embedded and not self.frames:
                return
            event = self.event()
            if event.kind == "FR":
                child = self.inner(self.inp.uint(), self.inp)
                child.typed = self.typed
                first = child.event()
                if first.kind != "SE":
                    raise ValueError("expected fragment element")
                self.enter_fragment(first.name)
                yield first
                yield from child.events(embedded=True)
                self.tables.next = child.tables.next
            elif event.kind != "ED":
                yield event

    def event(self):
        p = self.codes()
        while isinstance(p, list):
            index = self.inp.bits(width(len(p)))
            if index >= len(p):
                raise ValueError("invalid event code")
            p = p[index]
        name = value = prefix = None
        inp, tables = self.inp, self.tables
        match p.event:
            case "SE" | "AT":
                if p.name is None:
                    name, prefix = tables.get_name(inp)
                else:
                    name = p.name
                    if name.local is None:
                        name = QName(name.uri,
                                     tables.get_local(inp, name.uri))
                    prefix = tables.get_prefix(inp, name.uri)
                if p.event == "AT":
                    value = self.value_type(p, name).get(inp, tables, name, typed=self.typed)
            case "CH":
                element = self.frames[-1].name
                value = self.value_type(p, element).get(inp, tables, element, typed=self.typed)
            case "NS":
                name = QName(tables.get_uri(inp), "")
                prefix = tables.get_ns_prefix(inp, name.uri)
                value = bool(inp.bits(1))
            case "CM":
                value = inp.chars(inp.uint())
            case "PI":
                name = QName("", inp.chars(inp.uint()))
                value = inp.chars(inp.uint())
            case "DT" | "ER" | "SC":
                raise Unsupported(f"{p.event} events")
        if p.event != "FR":
            self.move(p, name, value, prefix)
        return Event(p.event, name, value, prefix)


class Composition:
    """Writer-local routes from global element names to fragment grammars."""

    def __init__(self, registry, numbers):
        self.registry = registry
        self.routes = {}
        for number in numbers:
            if not 0 < number < len(registry):
                raise ValueError("expected a declared extension grammar")
            for element in registry[number].globals:
                previous = self.routes.setdefault(element.name, number)
                if previous != number:
                    raise ValueError(f"ambiguous extension {element.name} in grammars "
                                     f"{previous} and {number}")

    def __bool__(self):
        return bool(self.routes)


class Encoder(State):
    def __init__(self, out, grammars, options):
        super().__init__(grammars, options)
        self.out = out
        self.extensions = {}
        self.number = 0
        self.tag = []  # the NS and AT events of an open start tag

    def extension(self, event):
        if isinstance(self.extensions, Composition):
            number = self.extensions.routes.get(event.name)
            if number is None or number == self.number:
                return None
            # A declared child wins even if the state also offers a wildcard.
            found = self.find(event)
            if found and found[0].name != event.name:
                return number
        elif event.name in self.extensions and self.find(Event("FR")):
            return self.extensions[event.name]
        return None

    def write(self, events, embedded=False):
        events = iter(events)
        for event in events:
            if event.kind in ("AT", "NS"):
                self.tag.append(event)
            else:
                self.end_tag()
                number = (self.extension(event) if self.extensions and self.frames
                          and event.kind == "SE" else None)
                if number is not None:
                    self.event(Event("FR"))
                    self.out.uint(number)
                    child = self.inner(number, self.out)
                    child.number = number
                    child.extensions = self.extensions
                    self.enter_fragment(event.name)
                    child.event(event)
                    child.write(events, embedded=True)
                    self.tables.next = child.tables.next
                else:
                    self.event(event)
                if embedded and not self.frames:
                    return
        if embedded:
            raise EncodeError("unfinished embedded element")
        self.end_tag()
        self.event(Event("ED"))

    def end_tag(self):
        """The start tag in EXI's order: NS, xsi:type, xsi:nil, and the
        rest; sorted by local name and URI when there is a schema."""
        def order(event):
            if event.kind == "NS":
                return 0,
            if event.name in (XSI_TYPE, XSI_NIL):
                return 1 + (event.name == XSI_NIL),
            return (3, *event.name[::-1]) if self.grammars else (3,)

        tag, self.tag = sorted(self.tag, key=order), []
        for event in tag:
            self.event(event)

    def event(self, event):
        kind, name, value, prefix = event
        kept = {"CM": "comments", "PI": "pis", "NS": "prefixes"}
        if kind in kept and not getattr(self.options, kept[kind]):
            return
        found = self.find(event)
        if found is None:
            if kind == "EE":
                # <name/> where the content is a string: an empty string.
                self.event(Event("CH", value=""))
                found = self.find(event)
            elif kind == "CH" and self.grammars and not value.strip(SPACE):
                return  # white space between elements
        if found is None:
            where = "/".join(f.name.local for f in self.frames)
            raise EncodeError(f"no place for {event} in /{where}")

        p, code, type, parsed = found
        out, tables = self.out, self.tables
        for number, count in code:
            out.bits(number, width(count))
        if kind in ("SE", "AT"):
            if p.name is None:
                tables.put_name(out, name, prefix)
            else:
                if p.name.local is None:
                    tables.put_local(out, *name)
                tables.put_prefix(out, name.uri, prefix)
        if type:
            type.put(out, parsed, tables, name or self.frames[-1].name)
        if kind == "NS":
            tables.put_uri(out, name.uri)
            tables.put_ns_prefix(out, name.uri, prefix)
            out.bits(value, 1)
        if kind == "PI":
            out.uint(len(name.local))
            out.chars(name.local)
        if kind in ("CM", "PI"):
            out.uint(len(value))
            out.chars(value)
        if kind != "FR":
            if isinstance(value, QValue) and isinstance(type, String):
                # A reader has only the text and the prefixes in the stream.
                value = parsed
            self.move(p, name, value, prefix)

    def find(self, event):
        """The production for `event`: its code, datatype and value.

        One with the name is best, then its URI, then any name. The first
        that can hold the value is taken.
        """
        kind, name, value, _ = event
        names = [None]
        if kind in ("SE", "AT"):
            names = [name, QName(name.uri, None), None]
        codes = [(p, code) for p, code in walk(self.codes())
                 if p.event == kind]
        for wanted in names:
            for p, code in codes:
                if p.name != wanted:
                    continue
                if kind not in ("AT", "CH"):
                    return p, code, None, None
                type = self.value_type(p, name)
                try:
                    return p, code, type, type.parse(value)
                except ValueError:
                    pass
        return None


def encode_body(out, events, grammars, options):
    Encoder(out, grammars, options).write(events)


def decode_body(inp, grammars, options):
    return list(Decoder(inp, grammars, options).events())
