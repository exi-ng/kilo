"""Content the schema does not have, and values a datatype cannot hold.

The octets are the ones libexi writes.
"""

import unittest

from kilo import Options, exig, read_xml, write_xml
from kilo.bits import BitReader, BitWriter
from kilo.codec import decode_body, encode_body
from kilo.datatypes import Float
from kilo.names import XSI_NIL, XSI_TYPE, Event, QName
from kilo.stream import OPTIONS_URI

XS = ('xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
      'xmlns:xsd="http://www.w3.org/2001/XMLSchema"')


def body(xml, grammar, options=Options()):
    out = BitWriter()
    encode_body(out, read_xml(xml.encode(), comments=options.comments), grammar, options)
    out.align()
    return bytes(out.octets)


class Undeclared(unittest.TestCase):
    def test_after_a_comment_in_any_type(self):
        grammar = exig.shipped("empty")
        options = Options(comments=True)
        xml = f'<e {XS} xsi:type="xsd:anyType"><!--c--><x/></e>'
        data = body(xml, grammar, options)
        self.assertEqual(data.hex(), "102652c03000c98058c204f010")
        events = decode_body(BitReader(data), grammar, options)
        self.assertEqual([e.kind for e in events], ["SE", "AT", "CM", "SE", "EE", "EE"])

    def test_type_with_an_undeclared_prefix(self):
        for text, name in [("none:any", QName("", "none:any")),
                           ("any", QName("", "any")),
                           ("xsd:any", QName("http://www.w3.org/2001/XMLSchema", "any"))]:
            events = read_xml(f'<e {XS} xsi:type="{text}"/>'.encode())
            value, = (e.value for e in events if e.name == XSI_TYPE)
            self.assertEqual(value.name, name)
            self.assertIn(f'type="{text}"', write_xml(events))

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

    def test_datatype_names_have_numbers(self):
        # 34 and 24 are the numbers EXIficient writes for them.
        names = dict(exig.shipped("options").names)[OPTIONS_URI]
        self.assertEqual((names[34], names[24]), ("string", "integer"))
        self.assertIn("string", dict(exig.shipped("options-2").names)[OPTIONS_URI])


if __name__ == "__main__":
    unittest.main()
