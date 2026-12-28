"""Whole EXI streams: the header (EXI 1.0 §5), a grammar and a document."""

from dataclasses import replace

from . import exig
from .names import QName
from .bits import BitReader, BitWriter, ByteReader, ByteWriter
from .codec import Decoder, decode_body, encode_body
from .header import COOKIE, EXI, EXI_MASK, OPTIONS, PREVIEW, VERSION_MASK
from .options import Options, Unsupported

STRICT = Options(strict=True)
OPTIONS_URI = "http://www.w3.org/2009/exi"


def encode(events, grammars, options=Options()):
    """An EXI 2 stream: a header, the grammar, and the document.

    The grammar is an EXIG document, strict, in grammar 0. It starts and
    ends at an octet, so that it can be hashed, cut out or kept.
    """
    options = document_options(events, options)
    if options.grammar_id is not None or options.byte_aligned:
        raise Unsupported("named grammar or byte alignment in single-document EXI 2")
    out = BitWriter()
    put_header(out, 2, None if options == Options() else options)
    out.align()
    zero = exig.shipped("exig-2", xsd11=options.xsd11)
    encode_body(out, grammars.document, zero, STRICT)
    out.align()
    encode_body(out, events, grammars, options)
    out.align()
    return bytes(out.octets)


def encode_1(events, grammars=None, options=Options(), *, bare=False):
    """An EXI 1.0 stream. A `bare` one does not carry its options."""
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


def open_stream(octets, grammars=None, options=None):
    """The `Decoder` of a stream, at the start of its document."""
    version, sent, inp = get_header(octets)
    options = sent or options or Options()
    if version == 1 and (options.xml11 or options.xsd11):
        raise Unsupported("version options require EXI 2")
    if version == 2:
        if options.grammar_id is not None:
            raise Unsupported("an EXI 2 stream that names its grammar")
        inp.align()
        zero = exig.shipped("exig-2", xsd11=options.xsd11)
        grammars = exig.grammars(decode_body(inp, zero, STRICT))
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


# The header

# Where each option is in the options document, in document order.
_PLACES = {
    "xml11": ("lesscommon", "uncommon", "xml11"),
    "xsd11": ("lesscommon", "uncommon", "xsd11"),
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
    if not 0 <= version - 1 <= VERSION_MASK:
        raise ValueError("version does not fit the header")
    out.bits(EXI | (OPTIONS if options is not None else 0) | (version - 1), 8)
    if options is not None:
        encode_body(out, option_events(_document(options)),
                    exig.shipped("options"), STRICT)


def get_header(octets):
    """The version, the options or None, and where the body starts."""
    inp = BitReader(octets)
    if octets[:len(COOKIE)] == COOKIE:
        inp.position = 8 * len(COOKIE)
    octet = inp.bits(8)
    if octet & EXI_MASK != EXI:
        raise ValueError("not an EXI stream")
    has_options = octet & OPTIONS
    preview = bool(octet & PREVIEW)
    version = (octet & VERSION_MASK) + 1
    if preview or version > 2:
        raise Unsupported(f"EXI version {version}, preview {int(preview)}")
    if not has_options:
        return version, None, inp
    events = decode_body(inp, exig.shipped("options"), STRICT)
    return version, _options(option_tree(events)), inp


def document_options(events, options):
    return replace(options, xml11=True) if getattr(events, "xml11", False) else options


# Private options use the EXI metadata wildcard. Preview XML 1.1 has its
# own production under preserve instead.
_VERSION_URI = "urn:exi-ng:kilo:versions"


def option_events(header, *, preview=False):
    for e in exig.tree_events(header, OPTIONS_URI):
        if e.kind == "SE" and (e.name.local == "xsd11" or
                               e.name.local == "xml11" and not preview):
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
