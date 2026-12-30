"""Opt-in access to the representations carried by existing EXI streams."""

from decimal import Decimal
from hashlib import sha256
from pathlib import Path
import unittest

from kilo import (Options, StreamReader, StreamWriter, TypedText, decode, encode,
                  encode_exig, exig, open_stream, read_xml, write_xml)
from kilo.names import QName

HERE = Path(__file__).parent / "exi2"


def attribute(events, name):
    return next(e.value for e in events if e.kind == "AT" and e.name.local == name)


class TypedValues(unittest.TestCase):
    def test_existing_vectors(self):
        for file in HERE.glob("*.exi"):
            with self.subTest(file=file.name):
                data = file.read_bytes()
                plain = list(decode(data))
                reader = open_stream(data, typed=True)
                typed = list(reader)
                self.assertEqual(typed, plain)
                self.assertEqual(write_xml(typed), write_xml(plain))
                self.assertEqual(encode(typed, reader.grammars, reader.options), data)
                for original, event in zip(plain, typed):
                    if event.kind in ("AT", "CH"):
                        self.assertIs(type(original.value), str)
                        self.assertIsInstance(event.value, TypedText)

    def test_logo_palette_and_coordinates(self):
        events = list(decode((HERE / "exi-ng.exi").read_bytes(), typed=True))
        points = attribute(events, "points")
        self.assertEqual(points.kind, "tokens")
        self.assertEqual(points.index(","), 1)
        self.assertEqual([p.native for p in points.atoms() if p.kind == "boundedInteger"],
                         [0, 30, 54, 0, 54, 30, 0, 60])
        prefix, color = attribute(events, "fill").parts
        self.assertEqual((prefix.kind, prefix.native), ("literal", "#"))
        self.assertEqual((color.kind, color.selector), ("union", 0))
        entry, = color.parts
        self.assertEqual((entry.kind, entry.selector, entry.native),
                         ("enumeration", 0, "1E293B"))

    def test_shared_svg(self):
        data = encode_exig(exig.shipped("svg"))
        chunks = []
        writer = StreamWriter(chunks.append)
        n = writer.grammar(data, by_digest=True)
        for aligned in (False, True):
            writer.document(read_xml((HERE / "exi-ng.svg").read_bytes()), n,
                            Options(strict=True, byte_aligned=aligned))
        reader = StreamReader({sha256(data).digest(): data}, typed=True)
        docs = [doc for chunk in chunks for doc in reader.feed(chunk)]
        reader.finish()
        self.assertEqual(len(docs), 2)
        for doc in docs:
            colors = [e.value for e in doc.events if e.kind == "AT" and e.name.local == "fill"]
            self.assertEqual({p.native for c in colors for p in c.atoms() if p.kind == "hexBinary"},
                             {bytes.fromhex(x) for x in ("1E293B", "0D9488", "0284C7")})
            transform = attribute(doc.events, "transform")
            self.assertEqual([p.native for p in transform.atoms() if p.kind == "number"], [24, 25])
            points = attribute(doc.events, "points")
            self.assertEqual((points.kind, points.selector, points.parts[0].kind),
                             ("union", 0, "pieces"))
            self.assertEqual(points, "0,30 54,0 54,30 0,60")

    def test_selector_survives_normalization(self):
        # +1 selects integer. Re-parsing the decoded "1" would select boolean.
        grammar = exig.grammars(read_xml('''
            <grammars xmlns="urn:exig:draft-2" builtinTypes="true">
              <strings><uri value=""><local>v</local></uri></strings>
              <simpleTypes>
                <union><member type="15"/><member type="30"/></union>
                <list itemType="46"/>
              </simpleTypes>
              <elementSets/><attributes/>
              <types><type><scalar type="47"/></type></types>
              <elements><element uri="0" local="0" type="46"/></elements>
              <global>0</global>
            </grammars>''', trim=True))
        for lexical in (False, True):
            data = encode(read_xml("<v>+1 true</v>"), grammar,
                          Options(strict=True, lexical_values=lexical))
            text = next(e.value for e in decode(data, typed=True) if e.kind == "CH")
            if lexical:
                self.assertEqual((text.kind, text.native, text.parts), ("string", "+1 true", ()))
            else:
                self.assertEqual((text.kind, str(text)), ("list", "1 true"))
                self.assertEqual([p.selector for p in text.parts], [1, 0])
                integer, boolean = text.atoms()
                self.assertIs(type(integer.native), int)
                self.assertIs(boolean.native, True)

    def test_embedded_fragment(self):
        wire = bytearray()
        writer = StreamWriter(wire.extend)
        n = writer.grammar(exig.shipped("svg"))
        xml = '<outer><path xmlns="http://www.w3.org/2000/svg" d="M0.1-2"/></outer>'
        writer.document(read_xml(xml), extensions={QName("http://www.w3.org/2000/svg", "path"): n})
        path = attribute(decode(wire, typed=True), "d")
        self.assertEqual([a.native for a in path.atoms() if a.kind == "number"],
                         [Decimal("0.1"), -2])
