"""EXI headers, options, grammar files and single-document convenience API."""

from dataclasses import replace

from . import exig
from .names import QName
from .bits import BitReader, BitWriter, ByteReader, ByteWriter
from .codec import Decoder, decode_body, encode_body
from .header import COOKIE, EXI, EXI_MASK, FINAL, OPTIONS, PREVIEW, STREAM, VERSION_MASK
from .options import Options, Unsupported

STRICT = Options(strict=True)
OPTIONS_URI = "http://www.w3.org/2009/exi"


def encode(events, grammars=None, options=Options()):
    """One document in an EXI 2 item stream. Grammar 0 is schema-less."""
    from .preview import StreamWriter

    data = bytearray()
    writer = StreamWriter(data.extend)
    number = writer.grammar(grammars) if grammars is not None else 0
    writer.document(events, number, options)
    return bytes(data)


def encode_1(events, grammars=None, options=Options(), *, bare=False):
    """An EXI 1.0 stream. A `bare` one does not carry its options."""
    if grammars is not None and grammars.has_union:
        raise Unsupported("union values require EXI 2")
    if options.xml11 or options.xsd11 or getattr(events, "xml11", False):
        raise Unsupported("version options require EXI 2")
    out = BitWriter()
    put_header(out, 1, None if bare else options)
    if options.byte_aligned:
        out.align()
        body = ByteWriter()
        encode_body(body, events, grammars, options)
        return bytes(out.octets + body.octets)
    encode_body(out, events, grammars, options)
    out.align()
    return bytes(out.octets)


def decode(octets, grammars=None, options=None):
    """The events of an EXI 1 or EXI 2 stream.

    An EXI 1 stream needs the grammars and options it was made with, where
    its header does not give them.
    """
    return open_stream(octets, grammars, options)


class _SingleDocument:
    """Expose the single-document iterator after checking the entire stream."""

    def __init__(self, doc, grammars):
        self.grammars = grammars
        self.options = doc.options
        self.xml11 = doc.options.xml11
        self._events = iter(doc.events)

    def __iter__(self):
        return self

    def __next__(self):
        return next(self._events)

    def events(self):
        return self


def open_stream(octets, grammars=None, options=None):
    """Read exactly one document. Use StreamReader for a sequence."""
    version, sent, inp = get_header(octets)
    if version == 2:
        from .preview import StreamReader

        if grammars is not None or options is not None:
            raise ValueError("EXI 2 takes grammars and options from its items")
        reader = StreamReader()
        docs = reader.feed(octets)
        reader.finish()
        if not docs:
            raise EOFError("expected one document")
        if len(docs) != 1:
            raise ValueError("multiple documents, use StreamReader")
        doc = docs[0]
        return _SingleDocument(doc, reader.grammars[doc.grammar])
    options = sent or options or Options()
    if grammars is not None and grammars.has_union:
        raise Unsupported("union values require EXI 2")
    if options.xml11 or options.xsd11:
        raise Unsupported("version options require EXI 2")
    if options.grammar_id == "" and grammars is None:
        grammars = exig.shipped("empty")
    if options.byte_aligned:
        inp.align()
        inp = ByteReader(octets, inp.position)
    return Decoder(inp, grammars, options)


def encode_exig(grammars):
    """A self-identifying EXIG 2 file, independent of document options."""
    if grammars.has_union:
        return encode_1(grammars.document, exig.shipped("exig-2-union"),
                        Options(strict=True, grammar_id=exig.UNION_ID))
    return encode_1(grammars.document, exig.shipped("exig-2"),
                    Options(strict=True, grammar_id=exig.DRAFT_2))


def read_exig(octets):
    """An EXI 1 envelope carrying either EXIG 1 or EXIG 2."""
    version, options, _ = get_header(octets)
    if version != 1:
        raise ValueError("expected an EXI 1 grammar file")
    schema_id = options.grammar_id if options else None
    name = {exig.DRAFT_2: "exig-2", exig.UNION_ID: "exig-2-union"}.get(
        schema_id, "exig-1")
    if name == "exig-1" and schema_id and schema_id.startswith("urn:exig:") \
            and schema_id != exig.DRAFT_1:
        raise Unsupported(f"unsupported EXIG schema ID: {schema_id}")
    decoder = open_stream(octets, exig.shipped(name))
    grammar = exig.grammars(decoder)
    if grammar.has_union != (schema_id == exig.UNION_ID):
        raise ValueError("union declaration and grammar ID disagree")
    inp = decoder.inp
    if inp.bits(-inp.position & 7) or inp.position != len(octets) * 8:
        raise ValueError("trailing data in grammar file")
    return grammar


# The header

# Where each option is in the options document, in document order.
_PLACES = {
    "byte_aligned": ("lesscommon", "uncommon", "alignment", "byte"),
    "self_contained": ("lesscommon", "uncommon", "selfContained"),
    "value_max_length": ("lesscommon", "uncommon", "valueMaxLength"),
    "value_partition_capacity": ("lesscommon", "uncommon",
                                 "valuePartitionCapacity"),
    "dtd": ("lesscommon", "preserve", "dtd"),
    "prefixes": ("lesscommon", "preserve", "prefixes"),
    "lexical_values": ("lesscommon", "preserve", "lexicalValues"),
    "comments": ("lesscommon", "preserve", "comments"),
    "pis": ("lesscommon", "preserve", "pis"),
    "fragment": ("common", "fragment"),
    "grammar_id": ("common", "schemaId"),
    "strict": ("strict",),
}
_UNSUPPORTED = [
    ("lesscommon", "uncommon", "alignment", "pre-compress"),
    ("lesscommon", "uncommon", "datatypeRepresentationMap"),
    ("common", "compression"),
]


def put_header(out, version, options=None):
    """The header, with an options document when `options` is given."""
    if version == 2:
        if options is not None:
            raise ValueError("EXI 2 options belong to document items")
        out.bits(STREAM, 8)
        return
    if version != 1:
        raise Unsupported(f"EXI version {version}")
    out.bits(EXI | (OPTIONS if options is not None else 0) | (version - 1), 8)
    if options is not None:
        encode_body(out, exig.tree_events(_document(options), OPTIONS_URI),
                    exig.shipped("options"), STRICT)


def get_header(octets):
    """The version, the options or None, and where the body starts."""
    inp = BitReader(octets)
    cookie = octets[:len(COOKIE)] == COOKIE
    if cookie:
        inp.position = 8 * len(COOKIE)
    octet = inp.bits(8)
    if octet & EXI_MASK != EXI:
        raise ValueError("not an EXI stream")
    has_options = octet & OPTIONS
    preview = bool(octet & PREVIEW)
    version = (octet & VERSION_MASK) + 1
    if version == 2:
        if cookie:
            raise ValueError("EXI 2 forbids the $EXI cookie")
        if octet not in (STREAM, FINAL):
            raise Unsupported("EXI 2 options belong to document items")
        return 2, None, inp
    if preview or version > 2:
        raise Unsupported(f"EXI version {version}, preview {int(preview)}")
    if not has_options:
        return version, None, inp
    events = decode_body(inp, exig.shipped("options"), STRICT)
    return version, _options(option_tree(events)), inp


def document_options(events, options):
    return replace(options, xml11=True) if getattr(events, "xml11", False) else options


# XSD 1.1 uses the metadata wildcard. XML 1.1 has a preserve option.
_VERSION_URI = "urn:exi-ng:kilo:versions"


def option_events(header):
    for e in exig.tree_events(header, OPTIONS_URI):
        if e.kind == "SE" and e.name.local == "xsd11":
            e = e._replace(name=QName(_VERSION_URI, e.name.local))
        yield e


def option_tree(events):
    return exig.tree(e._replace(name=QName("", "?"))
                     if e.kind == "SE" and e.name.uri not in (OPTIONS_URI, _VERSION_URI)
                     else e for e in events)


def _document(options, places=_PLACES):
    """The options document, with what is not a default."""
    header = exig.Node("header")
    for field, place in places.items():
        value = getattr(options, field)
        if value is None or value is False:
            continue
        node = header
        for tag in place:
            if not node.children or node.children[-1].tag != tag:
                node.children.append(exig.Node(tag))
            node = node.children[-1]
        if value is not True:
            node.text = str(value)
    return header


def _options(header, places=_PLACES):
    for place in _UNSUPPORTED:
        if _find(header, place):
            raise Unsupported(place[-1])
    values = {}
    for field, place in places.items():
        node = _find(header, place)
        # A nil schemaId says that there is none, as leaving it out does.
        if node is None or node.true("nil"):
            continue
        if field == "grammar_id":
            values[field] = node.text
        elif field.startswith("value_"):
            values[field] = int(node.text)
        else:
            values[field] = True
    return Options(**values)


def _find(node, place):
    for tag in place:
        node = next((child for child in node if child.tag == tag), None)
        if node is None:
            return None
    return node
