"""EXI 2 preview 1. One writer or reader per direction of a connection."""

from dataclasses import replace
from hashlib import sha256
from typing import NamedTuple

from . import exig
from .bits import BitReader, BitWriter, ByteReader, ByteWriter
from .codec import Composition, Decoder, Encoder, MissingGrammar, decode_body, encode_body
from .grammar import Grammars
from .header import (DOCUMENT, DOCUMENT_MASK, FINAL, GRAMMAR_DIGEST,
                     GRAMMAR_INLINE, ITEM_OPTIONS, LENGTH, PADDING, SKIPPABLE,
                     STREAM)
from .options import Options, Unsupported
from .xmltext import Events
from .stream import (STRICT, _PLACES, _document, _find, _options,
                     document_options, encode_exig, option_events, option_tree, read_exig)

_PLACES_2 = {"xsd11": ("lesscommon", "uncommon", "xsd11")}
for field, path in _PLACES.items():
    _PLACES_2[field] = ("common", "grammar") if field == "grammar_id" else path
    if field == "pis":
        _PLACES_2["xml11"] = ("lesscommon", "preserve", "xml11")


class Document(NamedTuple):
    grammar: int
    options: Options
    events: list
    embed: bool = False


def _check(options):
    if options.grammar_id is not None:
        raise Unsupported("use the document grammar number instead of schemaId")


def _item(tag, data):
    out = BitWriter()
    out.uint(len(data))
    return bytes([tag]) + out.octets + data


class StreamWriter:
    _seed = None  # Optional negotiated XMPP dictionary, copied into each body.

    def __init__(self, send):
        self.send = send
        self.grammars = [None]
        send(bytes([STREAM]))

    def grammar(self, data, *, by_digest=False):
        if isinstance(data, Grammars):
            grammar = data
            data = encode_exig(grammar)
        else:
            grammar = read_exig(data)
        if by_digest:
            self.send(bytes([GRAMMAR_DIGEST]) + sha256(data).digest())
        else:
            self.send(_item(GRAMMAR_INLINE, data))
        self.grammars.append(grammar)
        return len(self.grammars) - 1

    def compose(self, *numbers):
        """Route wildcard children by global QName in the selected grammars."""
        return Composition(self.grammars, numbers)

    def document(self, events, grammar=0, options=Options(), *, length=True,
                 extensions=None):
        """Accept a composition or a map of extension QNames to grammar numbers."""
        if isinstance(extensions, Composition) and extensions.registry is not self.grammars:
            raise ValueError("composition belongs to another writer")
        options = document_options(events, options)
        _check(options)
        if not 0 <= grammar < len(self.grammars):
            raise ValueError("undeclared grammar")
        out = BitWriter()
        tag = DOCUMENT
        if grammar or options != Options() or extensions:
            header = _document(replace(options, grammar_id=str(grammar) if grammar else None),
                               _PLACES_2)
            if extensions:
                _embed(header)
            encode_body(out, option_events(header),
                        exig.shipped("options-2"), STRICT)
            out.align()
            tag |= ITEM_OPTIONS
        body = ByteWriter() if options.byte_aligned else out
        encoder = Encoder(body, self.grammars[grammar], options)
        if self._seed is not None:
            self._seed.populate(encoder.tables)
        if extensions:
            encoder.registry = self.grammars
            encoder.number = grammar
            encoder.extensions = extensions
        encoder.write(events)
        body.align()
        if body is not out:
            out.octets.extend(body.octets)
        self.send(_item(tag | LENGTH, out.octets) if length
                  else bytes([tag]) + out.octets)


def _embed(header):
    node = header
    for tag in ("lesscommon", "uncommon"):
        if not node.children or node.children[0].tag != tag:
            node.children.insert(0, exig.Node(tag))
        node = node.children[0]
    node.children.append(exig.Node("embed"))


def _align(inp):
    if inp.bits(-inp.position & 7):
        raise ValueError("nonzero padding")


def _take(inp, size):
    start = inp.position // 8
    if size > len(inp.octets) - start:
        raise EOFError("incomplete item")
    inp.position += size * 8
    return bytes(inp.octets[start:start + size])


class StreamReader:
    _seed = None  # Optional negotiated XMPP dictionary, copied into each body.

    def __init__(self, cache=None, *, skip_missing=False, typed=False):
        self.typed = typed
        self.skip_missing = skip_missing
        self.cache = {} if cache is None else cache
        self.grammars = [None]
        self.pending = bytearray()
        self.started = False
        self.grammar_octets = 0

    def feed(self, data):
        """Return complete documents, retaining any unfinished item."""
        self.pending.extend(data)
        inp = BitReader(self.pending)
        documents = []
        consumed = 0
        while inp.position < len(self.pending) * 8:
            try:
                tag = inp.bits(8)
                if not self.started:
                    if tag not in (STREAM, FINAL):
                        raise ValueError("expected an EXI 2 item stream")
                    self.started = True
                else:
                    doc = self._read(inp, tag)
                    if tag in (GRAMMAR_DIGEST, GRAMMAR_INLINE):
                        self.grammar_octets += inp.position // 8 - consumed
                    if doc is not None:
                        documents.append(doc)
            except EOFError:
                break
            consumed = inp.position // 8
        del self.pending[:consumed]
        return documents

    def finish(self):
        if self.pending or not self.started:
            raise EOFError("incomplete EXI 2 stream")

    def _read(self, inp, tag):
        if tag == PADDING:
            return
        if tag & SKIPPABLE:
            _take(inp, inp.uint())
            return
        if tag in (GRAMMAR_DIGEST, GRAMMAR_INLINE):
            if tag == GRAMMAR_DIGEST:
                digest = _take(inp, 32)
                data = self.cache.get(digest)
                if data is not None and sha256(data).digest() != digest:
                    raise ValueError("wrong grammar digest")
            else:
                data = _take(inp, inp.uint())
            try:
                self.grammars.append(read_exig(data) if data is not None else None)
            except EOFError as error:
                raise ValueError("truncated grammar") from error
            return
        if tag & DOCUMENT_MASK != DOCUMENT:
            raise ValueError("unknown item")
        if tag & LENGTH:
            body = BitReader(_take(inp, inp.uint()))
            try:
                doc = self._document(body, tag)
            except MissingGrammar:
                if self.skip_missing:
                    return
                raise
            except EOFError as error:
                raise ValueError("document exceeds length") from error
            if body.position != len(body.octets) * 8:
                raise ValueError("document shorter than length")
            return doc
        return self._document(inp, tag)

    def _document(self, inp, tag):
        options = Options()
        number = 0
        embed = False
        if tag & ITEM_OPTIONS:
            header = option_tree(decode_body(inp, exig.shipped("options-2"), STRICT))
            _align(inp)
            options = _options(header, _PLACES_2)
            number = int(options.grammar_id or 0)
            options = replace(options, grammar_id=None)
            embed = _find(header, ("lesscommon", "uncommon", "embed")) is not None
        if number >= len(self.grammars):
            raise ValueError("undeclared grammar")
        grammar = self.grammars[number]
        if number and grammar is None:
            raise MissingGrammar(f"missing grammar {number}")
        body = ByteReader(inp.octets, inp.position) if options.byte_aligned else inp
        decoder = Decoder(body, grammar, options, typed=self.typed)
        if self._seed is not None:
            self._seed.populate(decoder.tables)
        if embed:
            decoder.registry = self.grammars
        events = Events(decoder, options.xml11)
        inp.position = body.position
        _align(inp)
        return Document(number, options, events, embed)
