"""EXIG 2 union wire choices and bootstrap compatibility."""

from pathlib import Path
import unittest

from kilo import (Options, StreamReader, StreamWriter, Unsupported, decode,
                  encode, encode_1, encode_exig, exig, read_exig, read_xml,
                  write_xml)
from kilo.bits import BitReader, BitWriter, ByteReader
from kilo.codec import EncodeError
from kilo.datatypes import BOOLEAN, STRING, Integer, Union
from kilo.stream import get_header

FIXTURES = Path(__file__).parent / "exi2"


def grammar(types):
    return exig.grammars(read_xml(f'''
        <grammars xmlns="urn:exig:draft-2" builtinTypes="true">
          <strings><uri value=""><local>v</local></uri></strings>
          <simpleTypes>{types}</simpleTypes>
          <elementSets/><attributes/>
          <types><type><scalar type="46"/></type></types>
          <elements><element uri="0" local="0" type="46"/></elements>
          <global>0</global>
        </grammars>''', trim=True))


def union(*members):
    refs = "".join(f'<member type="{i}"/>' for i in members)
    return f"<union>{refs}</union>"


class UnionTests(unittest.TestCase):
    def test_first_match_and_selector_bits(self):
        choice = Union([Integer(), BOOLEAN, STRING])
        self.assertEqual(choice.parse("1"), (0, 1))
        self.assertEqual(choice.parse("true")[0], 1)
        self.assertEqual(choice.parse("blue"), (2, "blue"))
        self.assertEqual(Union([BOOLEAN, Integer()]).parse("1")[0], 0)
        self.assertEqual(Union([STRING, Integer()]).parse("007"), (0, "007"))
        out = BitWriter()
        choice.put(out, choice.parse("true"), None, None)
        self.assertEqual(len(out), 3)
        out.align()
        self.assertEqual(out.octets, b"\x60")  # 01 + true + padding
        self.assertEqual(Union([BOOLEAN]).width, 0)
        self.assertEqual(Union([BOOLEAN, STRING]).width, 1)

    def test_invalid_selectors(self):
        choice = Union([Integer(), BOOLEAN, STRING])
        for inp in (BitReader(b"\xc0"), ByteReader(b"\x03"), ByteReader(b"\xff")):
            with self.assertRaisesRegex(ValueError, "unused union"):
                choice.get(inp, None, None)
        with self.assertRaises(EOFError):
            choice.get(BitReader(b""), None, None)

    def test_invalid_declarations(self):
        for types in ("<union/>", "<union><member/></union>", union(-1),
                      union(99), union(46), union(47) + '<list itemType="46"/>'):
            with self.subTest(types=types), self.assertRaises(ValueError):
                grammar(types)

    def test_shared_union_expansion(self):
        types = union(30, 15)
        for ref in range(46, 56):
            types += union(ref, ref)
        grammar(types)  # 4094 member occurrences
        with self.assertRaisesRegex(ValueError, "expanded union"):
            grammar(types + union(56, 56))
        with self.assertRaisesRegex(ValueError, "expanded union"):
            grammar(types + '<list itemType="56"/>' + union(57, 57))

    def test_type_depth_in_both_declaration_orders(self):
        def lists(refs):
            return "".join(f'<list itemType="{ref}"/>' for ref in refs)
        grammar(lists([30, *range(46, 109)]))
        for refs in ([30, *range(46, 110)], [*range(47, 2046), 30]):
            with self.assertRaisesRegex(ValueError, "depth limit"):
                grammar(lists(refs))

    def test_unknown_schema_id(self):
        g = grammar("<integer/>")
        for suffix in ("future", "draft-2", "draft-2:union-1", "draft-2:tokens-1"):
            data = encode_1(g.document, exig.shipped("exig-2"),
                            Options(strict=True, grammar_id="urn:exig:" + suffix))
            with self.assertRaisesRegex(Unsupported, "urn:exig:" + suffix):
                read_exig(data)

    def test_bootstraps(self):
        for file in ("path", "union", "exi-ng"):
            raw = (FIXTURES / f"{file}.grammar.xml").read_bytes()
            data = encode_exig(exig.grammars(read_xml(raw, trim=True)))
            self.assertEqual(get_header(data)[1].grammar_id, "urn:exig:draft-3")
            self.assertEqual(encode_exig(read_exig(data)), data)
        with self.assertRaises(Unsupported):
            encode_1(read_xml("<v>1</v>"), grammar(union(30, 15)))

    def test_declaration_order_and_lexical_values(self):
        for aligned in (False, True):
            for members, value, expected, lexical in (
                    ((15, 30), "1", "true", False),
                    ((30, 15), "1", "1", False),
                    ((30, 39), "007", "7", False),
                    ((30, 39), "007", "007", True),
                    ((30, 39), "blue", "blue", False)):
                with self.subTest(members=members, aligned=aligned, lexical=lexical):
                    opts = Options(strict=True, byte_aligned=aligned, lexical_values=lexical)
                    data = encode(read_xml(f"<v>{value}</v>"), grammar(union(*members)), opts)
                    self.assertEqual(write_xml(decode(data)).strip(), f"<v>{expected}</v>")

    def test_no_implicit_string_member(self):
        with self.assertRaises(EncodeError):
            encode(read_xml("<v>blue</v>"), grammar(union(30, 15)), Options(strict=True))

    def test_nested_types_and_forward_refs(self):
        for types, value, expected in (
                (union(47, 39) + union(15, 30), "1", "true"),
                ('<list itemType="47"/>' + union(15, 30), "1 7", "true 7"),
                (union(47, 39) + '<list itemType="30"/>', "01 02", "1 2"),
                (union(47, 39) + '<number places="2"/>', ".50", "0.5")):
            with self.subTest(types=types):
                data = encode(read_xml(f"<v>{value}</v>"), grammar(types), Options(strict=True))
                self.assertEqual(write_xml(decode(data)).strip(), f"<v>{expected}</v>")

    def test_shared_grammar_per_document_xsd(self):
        data = bytearray()
        writer = StreamWriter(data.extend)
        # XSD 1.1 accepts +INF as a float. In 1.0 the string member wins.
        number = writer.grammar(grammar(union(22, 39)))
        for xsd11 in (False, True, False):
            writer.document(read_xml("<v>+INF</v>"), number,
                            Options(strict=True, xsd11=xsd11))
        reader = StreamReader()
        docs = reader.feed(data)
        reader.finish()
        self.assertEqual([write_xml(d.events).strip() for d in docs],
                         ["<v>+INF</v>", "<v>INF</v>", "<v>+INF</v>"])
