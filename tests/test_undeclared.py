"""Content the schema does not have, and values a datatype cannot hold.

The octets are the ones libexi writes.
"""

import unittest

from kilo import Options, Unsupported, exig, read_xml, write_xml
from kilo.bits import BitReader, BitWriter
from kilo.codec import EncodeError, decode_body, encode_body
from kilo.datatypes import Float
from kilo.names import XSD, XSI_NIL, XSI_TYPE, Event, QName
from kilo.preview import StreamReader
from kilo.stream import OPTIONS_URI, STRICT, get_header

XS = ('xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
      'xmlns:xsd="http://www.w3.org/2001/XMLSchema"')


# T is an integer type in no namespace, f a float, and t an empty element that
# takes any attribute.
TYPED = exig.grammars(read_xml(b"""
<grammars xmlns="urn:exig:draft-2" builtinTypes="true">
  <strings><uri value=""><local>T</local><local>f</local><local>t</local></uri></strings>
  <simpleTypes/><elementSets/><attributes/>
  <types>
    <type uri="0" local="0" base="30"><scalar type="30"/></type>
    <type><anyAttribute/><empty/></type>
  </types>
  <elements>
    <element uri="0" local="1" type="22"/><element uri="0" local="2" type="47"/>
  </elements>
  <global>0</global><global>1</global>
</grammars>""", trim=True))


def body(xml, grammar, options=Options()):
    out = BitWriter()
    encode_body(out, read_xml(xml.encode(), comments=options.comments, pis=options.pis),
                grammar, options)
    out.align()
    return bytes(out.octets)


def back(xml, grammar, options=Options()):
    return decode_body(BitReader(body(xml, grammar, options)), grammar, options)


def type_of(events):
    value, = (e.value for e in events if e.name == XSI_TYPE)
    return value


class Undeclared(unittest.TestCase):
    def test_after_a_comment_in_any_type(self):
        grammar = exig.shipped("empty")
        options = Options(comments=True)
        xml = f'<e {XS} xsi:type="xsd:anyType"><!--c--><x/></e>'
        data = body(xml, grammar, options)
        self.assertEqual(data.hex(), "102652c03000c98058c204f010")
        events = decode_body(BitReader(data), grammar, options)
        self.assertEqual([e.kind for e in events], ["SE", "AT", "CM", "SE", "EE", "EE"])

    def test_after_an_instruction_in_any_type(self):
        options = Options(pis=True)
        xml = f'<e {XS} xsi:type="xsd:anyType"><?p q?><x/></e>'
        data = body(xml, exig.shipped("empty"), options)
        self.assertEqual(data.hex(), "102652c03000c9805c005c4204f010")
        events = decode_body(BitReader(data), exig.shipped("empty"), options)
        self.assertEqual([e.kind for e in events], ["SE", "AT", "PI", "SE", "EE", "EE"])

    def test_type_with_an_undeclared_prefix(self):
        for text, name in [("none:any", QName("", "none:any")),
                           ("any", QName("", "any")),
                           ("xsd:any", QName("http://www.w3.org/2001/XMLSchema", "any"))]:
            events = read_xml(f'<e {XS} xsi:type="{text}"/>'.encode())
            value, = (e.value for e in events if e.name == XSI_TYPE)
            self.assertEqual(value.name, name)
            self.assertIn(f'type="{text}"', write_xml(events))

    def test_lexical_type(self):
        """The text and the prefixes in the stream choose the grammar, so
        both sides choose the same one."""
        xmlns = f'{XS} xmlns:x="urn:x"'
        for prefixes in (True, False):
            options = Options(lexical_values=True, prefixes=prefixes)
            for text in ("missing:T", "T", "x:T", "xsd:int", "xsd:none"):
                with self.subTest(text, prefixes=prefixes):
                    events = back(f'<e {xmlns} xsi:type="{text}">123</e>', TYPED, options)
                    self.assertEqual(type_of(events), text)
                    self.assertEqual([e.value for e in events if e.kind == "CH"], ["123"])

    def test_type_that_is_a_string_to_the_schema(self):
        # A strict AT(*) gives the text of xsi:type, and there are no
        # prefixes: only a type in no namespace can be found.
        for text, content in [("missing:T", ""), ("xsd:int", ""), ("T", "5")]:
            with self.subTest(text):
                events = back(f'<t {XS} xsi:type="{text}">{content}</t>', TYPED, STRICT)
                self.assertEqual(type_of(events), text)
                self.assertEqual("".join(e.value for e in events if e.kind == "CH"), content)

    def test_type_with_a_prefix_xml11_undeclares(self):
        for undeclared, name in [('xmlns:p=""', QName("", "p:T")),
                                 ("", QName("urn:test", "T"))]:
            xml = (f'<?xml version="1.1"?><r {XS} xmlns:p="urn:test">'
                   f'<e {undeclared} xsi:type="p:T"/></r>')
            for prefixes in (False, True):
                with self.subTest(undeclared, prefixes=prefixes):
                    events = back(xml, exig.shipped("empty"),
                                  Options(xml11=True, prefixes=prefixes))
                    self.assertEqual(type_of(events).name, name)
                    text = write_xml(events, xml11=True)
                    self.assertEqual(type_of(read_xml(text.encode())).name, name)

    def test_nil_that_is_not_a_boolean(self):
        # The last AT, which takes any value: not AT(*), which has the
        # attribute's own type.
        grammar = exig.shipped("options")
        events = [Event("SE", QName(OPTIONS_URI, "header")),
                  Event("AT", XSI_NIL, "whichever"), Event("EE")]
        out = BitWriter()
        encode_body(out, events, grammar, Options())
        out.align()
        self.assertEqual(out.octets.hex(), "46c0016eed0d2c6d0caeccae4c")
        self.assertEqual(decode_body(BitReader(out.octets), grammar, Options())[1].value,
                         "whichever")

    def test_mantissa_has_64_bits(self):
        parse = Float().parse
        self.assertEqual(parse("9223372036854775807"), (2 ** 63 - 1, 0))
        self.assertEqual(parse("-9223372036854775808"), (-2 ** 63, 0))
        self.assertEqual(parse("92233720368547758070000"), (2 ** 63 - 1, 4))
        for text in ("9223372036854775808", "-9223372036854775809",
                     "0.9223372036854775808"):
            with self.subTest(text), self.assertRaises(ValueError):
                parse(text)

    def test_mantissa_in_a_document(self):
        xml = "<f>9223372036854775808</f>"
        self.assertEqual(back(xml, TYPED)[1].value, "9223372036854775808")
        with self.assertRaises(EncodeError):
            body(xml, TYPED, STRICT)
        self.assertEqual(back("<f>9223372036854775807</f>", TYPED, STRICT)[1].value,
                         "9.223372036854775807E18")

    def test_datatype_representation_map_is_refused(self):
        # The header of a stream from EXIficient.
        with self.assertRaisesRegex(Unsupported, "datatypeRepresentationMap"):
            get_header(bytes.fromhex("a00480099402210014280166414340"))
        names = ["header", "lesscommon", "uncommon", "datatypeRepresentationMap"]
        events = [Event("SE", QName(OPTIONS_URI, n)) for n in names]
        for name in QName(XSD, "decimal"), QName(OPTIONS_URI, "string"):
            events += [Event("SE", name), Event("EE")]
        out = BitWriter()
        encode_body(out, events + [Event("EE")] * 4, exig.shipped("options-2"), STRICT)
        out.align()
        with self.assertRaisesRegex(Unsupported, "datatypeRepresentationMap"):
            StreamReader().feed(b"\x91\x11" + bytes(out.octets) + bytes(8))

    def test_datatype_names_have_numbers(self):
        # 34 and 24 are the numbers EXIficient writes for them.
        names = dict(exig.shipped("options").names)[OPTIONS_URI]
        self.assertEqual((names[34], names[24]), ("string", "integer"))
        self.assertIn("string", dict(exig.shipped("options-2").names)[OPTIONS_URI])


if __name__ == "__main__":
    unittest.main()
