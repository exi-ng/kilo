"""The EXI header and its options (EXI 1.0 §5)."""

from dataclasses import dataclass, replace

from . import exig
from .bits import BitReader
from .names import QName, Event

URI = "http://www.w3.org/2009/exi"


class Unsupported(Exception):
    """Something EXI has and Kilo does not."""


@dataclass(frozen=True, slots=True)
class Options:
    strict: bool = False
    comments: bool = False
    pis: bool = False
    dtd: bool = False
    prefixes: bool = False
    lexical_values: bool = False
    fragment: bool = False
    self_contained: bool = False
    value_max_length: int | None = None
    value_partition_capacity: int | None = None
    # EXI 1's schemaId: "" means the built-in types alone.
    grammar_id: str | None = None
    byte_aligned: bool = False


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
_UNSUPPORTED = {"pre-compress", "compression", "datatypeRepresentationMap"}


def put_header(out, version, options=None):
    """The header, with an options document when `options` is given."""
    out.bits(0b10, 2)
    out.bits(options is not None, 1)
    out.bits(0, 1)  # a final version, not a preview
    out.bits(version - 1, 4)
    if options is not None:
        _document_codec().encode_body(
            out, _events(options), exig.shipped("options"),
            Options(strict=True))


def get_header(octets):
    """The version, the options or None, and where the body starts."""
    inp = BitReader(octets)
    if octets[:4] == b"$EXI":
        inp.position = 32
    if inp.bits(2) != 0b10:
        raise ValueError("not an EXI stream")
    has_options = inp.bits(1)
    preview = inp.bits(1)
    version = inp.bits(4) + 1
    if preview or version > 2:
        raise Unsupported(f"EXI version {version}, preview {preview}")
    if not has_options:
        return version, None, inp
    events = _document_codec().decode_body(
        inp, exig.shipped("options"), Options(strict=True))
    return version, _options(exig.tree(events)), inp


def _document_codec():
    from . import codec  # which imports this module
    return codec


def _events(options):
    open_tags = []

    def close(depth):
        while len(open_tags) > depth:
            open_tags.pop()
            yield Event("EE")

    yield Event("SE", QName(URI, "header"))
    for field, place in _PLACES.items():
        value = getattr(options, field)
        if value is None or value is False:
            continue
        shared = 0
        while open_tags[shared:shared + 1] == [place[shared]]:
            shared += 1
        yield from close(shared)
        for tag in place[shared:]:
            open_tags.append(tag)
            yield Event("SE", QName(URI, tag))
        if value is not True:
            yield Event("CH", value=str(value))
    yield from close(0)
    yield Event("EE")


def _options(document):
    options = Options()
    fields = {place[-1]: field for field, place in _PLACES.items()}

    def read(node):
        nonlocal options
        for child in node:
            if child.tag in _UNSUPPORTED:
                raise Unsupported(child.tag)
            if child.tag in fields:
                field = fields[child.tag]
                # Nil: no schema, the same as saying nothing.
                nil = child.attributes.get("nil") == "true"
                value = True if type(getattr(options, field)) is bool else \
                    None if nil else child.text
                if field.startswith("value_"):
                    value = int(value)
                options = replace(options, **{field: value})
            read(child)

    read(document)
    return options
