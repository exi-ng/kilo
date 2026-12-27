"""Encoding and decoding EXI bodies and whole streams."""

from collections import ChainMap

from . import exig
from .bits import BitWriter, ByteReader, width
from .datatypes import NAME, SPACE, STRING, String
from .grammar import BuiltinElement, Place, document, document_end, walk
from .names import XSI_NIL, XSI_TYPE, Event, QName, QValue
from .options import Options, Unsupported, get_header, put_header
from .tables import Tables


class EncodeError(ValueError):
    """An event the grammars have no way to code."""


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
        if options.fragment or options.self_contained:
            raise Unsupported("fragments and self-contained elements")
        self.options = options
        self.grammars = grammars
        self.tables = Tables(
            grammars and grammars.names, prefixes=options.prefixes,
            max_length=options.value_max_length,
            capacity=options.value_partition_capacity)
        self.elements = {e.name: e for e in grammars.globals} \
            if grammars else {}
        self.top = document(options, grammars.globals if grammars else ())
        self.frames = []
        self.builtins = {}
        self.no_scope = ChainMap()
        self.cache = {}

    def codes(self):
        """The event codes at this point, as a tree."""
        if not self.frames:
            return self.top
        frame = self.frames[-1]
        if frame.place is None:
            grammar = frame.builtin
            return grammar.content if frame.in_content else grammar.start
        p = frame.place
        key = p.type, p.state, p.nillable, p.tag, p.fresh, p.empty
        if key not in self.cache:
            self.cache[key] = p.codes(self.options)
        return self.cache[key]

    def value_type(self, p, name):
        """The datatype of a value, by its production and its name."""
        type = p.type
        if type is None:
            if self.frames[-1].place is None:
                type = NAME if name == XSI_TYPE else STRING
            else:
                type = self.grammars.attributes.get(name, STRING)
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
        if isinstance(value, QValue):
            name = value.name
        else:
            prefix, _, local = value.strip(SPACE).rpartition(":")
            name = QName(frame.scope.get(prefix, ""), local)
        type = self.grammars.types.get(name)
        if type:
            frame.place = Place(
                type, type.start, bool(frame.place and frame.place.nillable),
                fresh=not self.options.strict)


class Decoder(State):
    def __init__(self, inp, grammars, options):
        super().__init__(grammars, options)
        self.inp = inp

    def events(self):
        while self.top:
            event = self.event()
            if event.kind != "ED":
                yield event

    def event(self):
        p = self.codes()
        while isinstance(p, list):
            p = p[self.inp.bits(width(len(p)))]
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
                    value = self.value_type(p, name).get(inp, tables, name)
            case "CH":
                element = self.frames[-1].name
                value = self.value_type(p, element).get(inp, tables, element)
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
        self.move(p, name, value, prefix)
        return Event(p.event, name, value, prefix)


class Encoder(State):
    def __init__(self, out, grammars, options):
        super().__init__(grammars, options)
        self.out = out
        self.tag = []  # the NS and AT events of an open start tag

    def write(self, events):
        for event in events:
            if event.kind in ("AT", "NS"):
                self.tag.append(event)
            else:
                self.end_tag()
                self.event(event)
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


def encode(events, grammars, options=Options()):
    """An EXI 2 stream: a header, the grammar, and the document.

    The grammar is an EXIG document, strict, in grammar 0. It starts and
    ends at an octet, so that it can be hashed, cut out or kept.
    """
    out = BitWriter()
    put_header(out, 2, None if options == Options() else options)
    out.align()
    encode_body(out, grammars.document, exig.shipped("exig-2"),
                Options(strict=True))
    out.align()
    encode_body(out, events, grammars, options)
    out.align()
    return bytes(out.octets)


def encode_1(events, grammars=None, options=Options(), *, bare=False):
    """An EXI 1.0 stream. A `bare` one does not carry its options."""
    out = BitWriter()
    put_header(out, 1, None if bare else options)
    encode_body(out, events, grammars, options)
    out.align()
    return bytes(out.octets)


def decode(octets, grammars=None, options=None):
    """The events of an EXI 1 or EXI 2 stream.

    An EXI 1 stream needs the grammars and options it was made with, where
    its header does not give them.
    """
    return open_stream(octets, grammars, options).events()


def open_stream(octets, grammars=None, options=None):
    """The `Decoder` of a stream, at the start of its document."""
    version, sent, inp = get_header(octets)
    options = sent or options or Options()
    if version == 2:
        if options.grammar_id is not None:
            raise Unsupported("an EXI 2 stream that names its grammar")
        inp.align()
        grammars = exig.grammars(decode_body(
            inp, exig.shipped("exig-2"), Options(strict=True)))
        inp.align()
    elif options.grammar_id == "" and grammars is None:
        grammars = exig.shipped("empty")
    if options.byte_aligned:
        if version == 2:
            raise Unsupported("byte-aligned EXI 2")
        inp.align()
        inp = ByteReader(octets, inp.position)
    return Decoder(inp, grammars, options)


def read_exig(octets):
    """The grammars of an `.exig` file."""
    return exig.grammars(decode(octets, exig.shipped("exig-1")))
