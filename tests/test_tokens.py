"""EXIG typed fields in attributes and character content."""

import unittest
from xml.etree.ElementTree import canonicalize
from pathlib import Path

from kilo import (Options, decode, encode, encode_exig, exig, read_exig,
                  read_xml, write_xml)
from kilo.bits import BitReader
from kilo.codec import EncodeError
from kilo.stream import get_header

FIXTURES = Path(__file__).parent / "exi2"


def grammar(states, exact=True, mode='tokens="true"'):
    return exig.grammars(read_xml(f'''
        <grammars xmlns="urn:exig:draft-2" builtinTypes="true">
          <strings><uri value=""><local>v</local></uri></strings>
          <simpleTypes>
            <pieces {mode} exact="{str(exact).lower()}">{states}</pieces>
            <list itemType="30"/>
          </simpleTypes>
          <elementSets/><attributes/>
          <types><type><scalar type="46"/></type></types>
          <elements><element uri="0" local="0" type="46"/></elements>
          <global>0</global>
        </grammars>''', trim=True))


FIELDS = """
    <state><piece type="15" next="1"/></state>
    <state><text next="2">:</text></state>
    <state><piece type="47" next="3"/></state>
    <state><end/></state>"""


class Tokens(unittest.TestCase):
    def test_logo(self):
        raw = (FIXTURES / "exi-ng.grammar.xml").read_bytes()
        g = exig.grammars(read_xml(raw, trim=True))
        data = encode_exig(g)
        self.assertEqual(get_header(data)[1].grammar_id, "urn:exig:draft-3")
        self.assertEqual(encode_exig(read_exig(data)), data)
        svg = (FIXTURES / "exi-ng.svg").read_bytes()
        for aligned in (False, True):
            opts = Options(strict=True, byte_aligned=aligned)
            for color in (b"#1E293B", b"#ABCDEF"):  # palette and hexBinary
                events = read_xml(svg.replace(b"#1E293B", color))
                back = decode(encode(events, g, opts))
                self.assertEqual(canonicalize(write_xml(back)),
                                 canonicalize(write_xml(events)))

    def test_exact_fields(self):
        g = grammar(FIELDS)
        opts = Options(strict=True)
        xml = "<v>true:1 2 3</v>"
        self.assertEqual(write_xml(decode(encode(read_xml(xml), g, opts))).strip(), xml)
        for text in ("1:2", "true:01", "true:1  2", "true:", ":1", "true", "true:x"):
            with self.subTest(text=text), self.assertRaises(EncodeError):
                encode(read_xml(f"<v>{text}</v>"), g, opts)
        data = encode(read_xml("<v>1:01  2</v>"), grammar(FIELDS, False), opts)
        self.assertEqual(write_xml(decode(data)).strip(), "<v>true:1 2</v>")

    def test_repeated_strings_and_delimiters(self):
        g = grammar('''<state><piece type="39" next="1"/></state>
                       <state><text next="0">, </text><text next="0">;</text><end/></state>''')
        xml = "<v>red;blue, red;blue</v>"
        data = encode(read_xml(xml), g, Options(strict=True))
        self.assertEqual(write_xml(decode(data)).strip(), xml)

    def test_unstable_fields(self):
        decimal = '''<state><piece type="19" next="1"/></state>
            <state><text next="2">.</text></state>
            <state><piece type="39" next="3"/></state>
            <state><end/></state>'''
        numbers = '''<state><piece type="47" next="1"/></state>
            <state><text next="0">,</text><end/></state>'''
        for states, text in ((decimal, "5.x"), (numbers, "1, ,2")):
            g = grammar(states, exact=False)
            with self.subTest(text=text), self.assertRaises(EncodeError):
                encode(read_xml(f"<v>{text}</v>"), g, Options(strict=True))

    def test_delimiter_across_normalized_boundary(self):
        g = grammar('''<state><piece type="19" next="1"/></state>
            <state><text next="2">00</text></state>
            <state><piece type="39" next="3"/></state>
            <state><end/></state>''', exact=False)
        for aligned in (False, True):
            opts = Options(strict=True, byte_aligned=aligned)
            with self.assertRaises(EncodeError):
                encode(read_xml("<v>500x</v>"), g, opts)
            # A changed spelling is fine when the second pass is stable.
            data = encode(read_xml("<v>05.100x</v>"), g, opts)
            xml = write_xml(decode(data)).strip()
            self.assertEqual(xml, "<v>5.100x</v>")
            self.assertEqual(encode(read_xml(xml), g, opts), data)

    def test_longest_literal_keeps_wire_index(self):
        for words in (("a", "ab"), ("ab", "a")):
            choices = "".join(f'<text next="1">{word}</text>' for word in words)
            g = grammar(f"<state>{choices}</state><state><end/></state>")
            field = g.elements[0].type.content.productions[0].type
            self.assertEqual(field.parse("ab")[0][0], words.index("ab"))
            data = encode(read_xml("<v>ab</v>"), g, Options(strict=True))
            self.assertEqual(write_xml(decode(data)).strip(), "<v>ab</v>")

    def test_ordinary_pieces_require_reachable_end(self):
        for states in ('<state><text>x</text></state>',
                       '<state><text next="1">x</text><end/></state>'
                       '<state><text>y</text></state>'):
            with self.assertRaisesRegex(ValueError, "path to end"):
                grammar(states, mode="")

    def test_false_tokens_must_be_omitted(self):
        for value in ("false", "0"):
            with self.assertRaisesRegex(ValueError, "omit tokens"):
                grammar("<state><end/></state>", mode=f'tokens="{value}"')

    def test_invalid_states(self):
        for states in ('<state><text>x</text></state>',
                       '<state><text/><end/></state>',
                       '<state><text next="-1">x</text><end/></state>',
                       '<state><piece type="39"/><end/></state>',
                       '<state><piece type="30" next="1"/></state>'
                       '<state><piece type="30" next="2"/></state><state><end/></state>'):
            with self.subTest(states=states), self.assertRaises(ValueError):
                grammar(states)

    def test_unused_selector(self):
        g = grammar('<state><text>a</text><text>b</text><end/></state>')
        field = g.elements[0].type.content.productions[0].type
        with self.assertRaisesRegex(ValueError, "unused piece selector"):
            field.get(BitReader(b"\xc0"), None, None)
