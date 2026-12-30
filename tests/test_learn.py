"""Learned EXIG types must preserve the spelling of untyped XML values."""

import unittest

from kilo import Options, decode, encode, read_xml
from kilo.datatypes import BoundedInteger, Enumeration, List
from kilo.learn import candidates, learn
from kilo.stream import encode_exig


class LearnedValues(unittest.TestCase):
    def round_trip(self, xml, *, typed=True):
        events = read_xml(xml.encode())
        grammar = learn(events, typed=typed)

        def values(events):
            return [(e.kind, e.name, e.value) for e in events
                    if e.kind in ("CH", "AT")]

        for aligned in (False, True):
            with self.subTest(byte_aligned=aligned):
                data = encode(events, grammar, Options(strict=True, byte_aligned=aligned))
                self.assertEqual(values(decode(data)), values(events))
        return [e.name.local for e in grammar.document if e.kind == "SE"]

    def test_attributes_with_svg_names(self):
        for namespace in ("", ' xmlns="http://www.w3.org/2000/svg"'):
            for name, value in (("width", "007"), ("d", "M.5 1.50 L+2 -0"),
                                ("x", "1e2"), ("transform", "scale(01.0)")):
                with self.subTest(name=name, namespace=namespace):
                    self.round_trip(f'<svg{namespace}><path {name}="{value}"/></svg>')
        self.round_trip('<p xmlns:s="urn:test" s:width="007">007</p>')

    def test_numeric_list(self):
        for values, item in ((" ".join(map(str, range(-8, 24))), "boundedInteger"),
                             ("0.1 0.2 0.3 0.4 0.5 0.6 0.7 0.8", "number")):
            tags = self.round_trip(f"<a>{values}</a>")
            self.assertIn(item, tags)
            self.assertIn("list", tags)

    def test_noncanonical_lists(self):
        for value in ("01 2", "1  2", " 1 2", "1 2 ", "1\t2", "1\n2",
                      "1,2", "1\u00a02", "1 -0", "1 +2", "1 2.0"):
            with self.subTest(value=value):
                self.assertFalse(any(isinstance(t, List) for t in candidates([value])))
                self.round_trip(f"<a>{value}</a>")

    def test_integer_bounds(self):
        def bounded(*values):
            return any(isinstance(t, BoundedInteger)
                       for t in candidates([str(v) for v in values]))
        self.assertTrue(bounded(-2048, 2047))
        self.assertFalse(bounded(-2048, 2048))
        self.assertFalse(bounded(2**63 - 1, 2**63))
        self.assertFalse(bounded(-2**63 - 1, -2**63))
        self.assertFalse(bounded(200))
        xml = "<a>" + "".join(f"<b>{i}</b>" for i in range(-10, 20)) + "</a>"
        self.assertIn("boundedInteger", self.round_trip(xml))

    def test_palette(self):
        colors = ["#1E293B", "#0D9488", "#0284C7"] * 5
        xml = "<svg>" + "".join(f'<polygon fill="{c}"/>' for c in colors) + "</svg>"
        self.assertIn("enumeration", self.round_trip(xml))
        self.assertNotIn("enumeration", self.round_trip(xml, typed=False))
        events = read_xml(xml.encode())
        self.assertEqual(encode_exig(learn(events)), encode_exig(learn(events)))
        self.assertFalse(any(isinstance(t, Enumeration)
                             for t in candidates(colors[:3])))

    def test_mixed_text_and_repeated_exact_strings(self):
        self.round_trip("<p>007<b>1.00</b>+2.0</p>")
        self.round_trip("<p>" + "<b> 007 </b><b>007</b>" * 12 + "</p>")
