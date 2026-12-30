"""One EXIG grammar shared by independent SVG documents."""

from hashlib import sha256
from pathlib import Path
import unittest
from xml.etree.ElementTree import canonicalize

from kilo import (Options, StreamReader, StreamWriter, decode, encode, encode_exig,
                  exig, read_exig, read_xml, write_xml)
from kilo.pieces import Number

FIXTURES = Path(__file__).parent / "exi2"
DRAWING = b'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
  <defs><linearGradient id="p007" gradientTransform="rotate(15)">
    <stop stop-color="#aBcDEF"/></linearGradient></defs>
  <g transform="translate(-4.5, 2) scale(.5)rotate(90,1,2)">
    <polygon points="0,0 10,0 10,10" fill="#11223344"/>
    <polyline points="01 2,  3.00 4 5e-3 -6" stroke="url(#p007)"/>
    <path d="M0-1L.5 2h1v2C1 2 3 4 5 6s1 2 3 4Q0 0 2 3t4 5A3 4 0 0 1 8 9z"
          fill="none" stroke="currentColor"/>
    <path d="M0.12345678 0" fill="#abc"/>
    <text>007<tspan fill="red">x</tspan> 1.00</text>
    <custom xmlns="urn:other" d="007" width="01"/>
  </g>
</svg>'''


class SharedSVG(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.grammar = exig.shipped("svg")
        cls.data = encode_exig(cls.grammar)

    def test_sharing(self):
        inputs = [(FIXTURES / "exi-ng.svg").read_bytes(),
                  (FIXTURES / "path.xml").read_bytes(), DRAWING]
        digest = sha256(self.data).digest()
        self.assertEqual(encode_exig(read_exig(self.data)), self.data)
        for cached in (False, True):
            with self.subTest(cached=cached):
                wire = bytearray()
                writer = StreamWriter(wire.extend)
                number = writer.grammar(self.grammar, by_digest=cached)
                for i, xml in enumerate(inputs):
                    writer.document(read_xml(xml), number, Options(strict=True, byte_aligned=i == 1))
                reader = StreamReader({digest: self.data} if cached else {})
                docs = reader.feed(wire)
                reader.finish()
                self.assertEqual(len(reader.grammars), 2)
                self.assertEqual([doc.grammar for doc in docs], [number] * len(inputs))
                for xml, doc in zip(inputs, docs):
                    self.assertEqual(canonicalize(write_xml(doc.events)), canonicalize(xml))

    def test_representations(self):
        # A string wildcard alone could pass round trips. Check the typed choices too.
        attrs = {p.name.local: p.type for p in self.grammar.elements[0].type.start.productions
                 if p.event == "AT" and p.name}
        path = attrs["d"].parse("M10-5 L 2.5 20Z")[1]
        self.assertEqual(sum(isinstance(t, Number) for _, _, t, _ in path), 4)
        # Numbers with too many places go as text, not through the wildcard.
        for attr, typed, text in (("d", "M10-5 L 2.5 20Z", "M0.12345678 0"),
                                  ("viewBox", "0 0 64 64", "0 0 0.12345678 1")):
            self.assertEqual(attrs[attr].parse(typed)[0], 0)
            self.assertEqual(attrs[attr].parse(text)[0], 1)
        self.assertEqual(attrs["points"].parse("1,2 3,4")[0], 0)
        self.assertEqual(attrs["points"].parse("1 2 3 4")[0], 1)
        for attr in ("fill", "stroke", "color", "stop-color", "flood-color", "lighting-color"):
            self.assertEqual(attrs[attr].parse("#ABCDEF")[0], 0)
            for text in ("#abc", "#aBcDEF", "none", "url(#p007)", "rgb(1 2 3)"):
                self.assertEqual(attrs[attr].parse(text)[0], 1)
        chain = "matrix(1 0 0 1 2 3), translate(-1,0)scale(.5) rotate(45) skewX(1) skewY(2)"
        for attr in ("transform", "gradientTransform", "patternTransform"):
            self.assertEqual(attrs[attr].parse(chain)[0], 0)

    def test_lexical_mode(self):
        opts = Options(strict=True, lexical_values=True)
        back = decode(encode(read_xml(DRAWING), self.grammar, opts))
        self.assertEqual(canonicalize(write_xml(back)), canonicalize(DRAWING))
