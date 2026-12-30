"""Grammar composition uses exactly the existing explicit FR encoding."""

from hashlib import sha256
from pathlib import Path
import unittest

from kilo import Options, StreamReader, StreamWriter, exig, read_xml, write_xml
from kilo.names import QName

HERE = Path(__file__).parent
SVG = "http://www.w3.org/2000/svg"
RECEIPTS = "urn:xmpp:receipts"
STATES = "http://jabber.org/protocol/chatstates"

# A small XHTML host with named children and a wildcard in the same state.
XHTML = """<grammars xmlns="urn:exig:draft-2" builtinTypes="true" allGlobal="true">
  <strings><uri value="http://www.w3.org/1999/xhtml">
    <local>body</local><local>html</local><local>p</local>
  </uri></strings>
  <simpleTypes/><elementSets><set>0 1 2</set></elementSets><attributes/>
  <types><type><content><state>
    <seSet set="0"/><seAny/><ee/><ch type="39"/>
  </state></content></type></types>
  <elements>
    <element uri="4" local="0" type="46"/>
    <element uri="4" local="1" type="46"/>
    <element uri="4" local="2" type="46"/>
  </elements>
</grammars>"""


class CompositionTests(unittest.TestCase):
    def setUp(self):
        self.chunks = []
        self.writer = StreamWriter(self.chunks.append)

    def test_svg_in_xhtml(self):
        w = self.writer
        host = w.grammar(exig.grammars(read_xml(XHTML, trim=True)))
        svg = w.grammar(exig.shipped("svg"))
        logo = (HERE / "exi2/exi-ng.svg").read_text().split("?>", 1)[1].strip()
        xml = ('<html xmlns="http://www.w3.org/1999/xhtml"><body><p>before</p>'
               + logo + '<p>after</p></body></html>')
        routes = w.compose(svg)
        for aligned in (False, True):
            options = Options(strict=True, byte_aligned=aligned)
            w.document(read_xml(xml), host, options, extensions=routes)
            w.document(read_xml(xml), host, options, extensions={QName(SVG, "svg"): svg})
            self.assertEqual(self.chunks[-2], self.chunks[-1])
        reader = StreamReader(typed=True)
        docs = reader.feed(b"".join(self.chunks))
        reader.finish()
        self.assertEqual(len(docs), 4)
        for doc in docs:
            self.assertTrue(doc.embed)
            self.assertIn("<p>after</p>", write_xml(doc.events))
            points = next(e.value for e in doc.events if e.kind == "AT" and e.name.local == "points")
            self.assertEqual([a.native for a in points.atoms() if a.kind == "number"],
                             [0, 30, 54, 0, 54, 30, 0, 60])

    def test_stacked_xmpp(self):
        w = self.writer
        fixtures = HERE / "preview"
        client = w.grammar((fixtures / "client.exig").read_bytes())
        data = (fixtures / "receipts.exig").read_bytes()
        receipts = w.grammar(data, by_digest=True)
        states = w.grammar((fixtures / "states.exig").read_bytes())
        routes = w.compose(states, receipts)
        for name, attr in (("request", ""), ("received", ' id="m42"')):
            xml = (f'<message xmlns="jabber:client"><body>Hello</body>'
                   f'<{name} xmlns="{RECEIPTS}"{attr}/><active xmlns="{STATES}"/></message>')
            w.document(read_xml(xml), client, Options(strict=True), extensions=routes)
            manual = {QName(RECEIPTS, name): receipts, QName(STATES, "active"): states}
            w.document(read_xml(xml), client, Options(strict=True), extensions=manual)
            self.assertEqual(self.chunks[-2], self.chunks[-1])
        reader = StreamReader({sha256(data).digest(): data})
        docs = [doc for chunk in self.chunks for doc in reader.feed(chunk)]
        reader.finish()
        self.assertEqual(len(docs), 4)
        self.assertEqual(write_xml(docs[2].events).strip(), xml)

    def test_named_children_and_nested_switches(self):
        w = self.writer
        grammar = exig.grammars(read_xml(XHTML, trim=True))
        host = w.grammar(grammar)
        svg = w.grammar(exig.shipped("svg"))
        # A separate declaration can serve XHTML children inside SVG, but
        # must not take over the named body production of the outer host.
        inner = w.grammar(grammar)
        ns = "http://www.w3.org/1999/xhtml"
        xml = (f'<html xmlns="{ns}"><body><svg xmlns="{SVG}">'
               f'<p xmlns="{ns}">inside</p></svg>after</body></html>')
        w.document(read_xml(xml), host, Options(strict=True), extensions=w.compose(svg, inner))
        expected = self.chunks[-1]
        # Use a distinct nested element so the explicit map only switches
        # at actual wildcard positions.
        manual = {QName(SVG, "svg"): svg, QName(ns, "p"): inner}
        w.document(read_xml(xml), host,
                   Options(strict=True), extensions=manual)
        self.assertEqual(expected, self.chunks[-1])
        docs = StreamReader().feed(b"".join(self.chunks))
        self.assertEqual(write_xml(docs[0].events).strip(), xml)

    def test_scope_and_conflicts(self):
        w = self.writer
        svg = w.grammar(exig.shipped("svg"))
        routes = w.compose(svg, svg)
        for number in (-1, 0, svg + 1):
            with self.assertRaisesRegex(ValueError, "declared"):
                w.compose(number)
        other = StreamWriter(self.chunks.append)
        with self.assertRaisesRegex(ValueError, "another writer"):
            other.document([], extensions=routes)
        duplicate = w.grammar(exig.shipped("svg"))
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            w.compose(svg, duplicate)
