"""Connection tests for the item-based EXI 2 preview."""

import unittest
from hashlib import sha256
from pathlib import Path

from kilo import Options, Unsupported, decode, encode_1, exig, read_xml, write_xml
from kilo.names import QName
from kilo.preview import StreamReader, StreamWriter

HERE = Path(__file__).parent / "preview"
CLIENT, RECEIPTS, STATES = [(HERE / (name + ".exig")).read_bytes()
                            for name in ("client", "receipts", "states")]
STRICT = Options(strict=True)
OPEN = b'<open xmlns="urn:ietf:params:xml:ns:xmpp-framing" to="example.org" version="1.0"/>'
CLOSE = b'<close xmlns="urn:ietf:params:xml:ns:xmpp-framing"/>'
MESSAGE = (b'<message xmlns="jabber:client" id="m42"><body>Hello</body>'
           b'<request xmlns="urn:xmpp:receipts"/>'
           b'<active xmlns="http://jabber.org/protocol/chatstates"/></message>')


class Preview(unittest.TestCase):
    def setUp(self):
        self.chunks = []
        self.writer = StreamWriter(self.chunks.append)

    def test_wire_draft(self):
        grammar = (HERE / "reading.exig").read_bytes()
        options = Options(strict=True, byte_aligned=True)
        events = read_xml(b'<reading xmlns="urn:s" unit="C"><temp>21</temp></reading>')
        number = self.writer.grammar(grammar, by_digest=True)
        self.writer.document(events, number, options, length=False)
        wire = bytes.fromhex("""
            91 01 83 71 13 20 42 91 43 6c d0 56 7d d2 b4 91 c3 af
            e3 c5 2e b8 df 18 9b b9 e1 ad 4c cd ee 0f b9 bd
            11 00 58 80 40 00 01 00 00 00 15 01
        """)
        self.assertEqual(b"".join(self.chunks), wire)
        doc, = StreamReader({wire[2:34]: grammar}).feed(wire)
        self.assertEqual(write_xml(doc.events), write_xml(events))
        self.assertEqual(doc.options, options)
        schema = exig.shipped("exig-1")
        self.assertEqual(encode_1(decode(grammar, schema), schema, options), grammar)

    def test_connection(self):
        w = self.writer
        w.document(read_xml(OPEN), length=False)
        client = w.grammar(CLIENT)
        receipts = w.grammar(RECEIPTS, by_digest=True)
        states = w.grammar(STATES)
        extensions = {QName("urn:xmpp:receipts", "request"): receipts,
                      QName("http://jabber.org/protocol/chatstates", "active"): states}
        w.document(read_xml(MESSAGE), client, STRICT, extensions=extensions)
        first = self.chunks[-1]
        self.assertNotIn(b"receipts", first)
        self.assertNotIn(b"chatstates", first)
        w.document(read_xml(b'<request xmlns="urn:xmpp:receipts"/>'), receipts, STRICT)
        w.document(read_xml(MESSAGE), client, STRICT, extensions=extensions)
        self.assertEqual(first, self.chunks[-1])
        w.document(read_xml(CLOSE))
        data = b"".join(self.chunks)
        for size in (1, 7, len(data)):
            reader = StreamReader({sha256(RECEIPTS).digest(): RECEIPTS})
            docs = []
            for pos in range(0, len(data), size):
                docs.extend(reader.feed(data[pos:pos + size]))
            reader.finish()
            self.assertEqual([d.grammar for d in docs], [0, 1, 2, 1, 0])
            self.assertTrue(docs[1].embed)
            for doc, xml in zip(docs, [OPEN, MESSAGE, None, MESSAGE, CLOSE]):
                if xml:
                    self.assertEqual(write_xml(doc.events).strip().encode(), xml)

    def test_nested_extensions(self):
        xml = (b'<outer id="hello"><inner><received xmlns="urn:xmpp:receipts" '
               b'id="hello"/></inner><tail>hello</tail></outer>')
        receipts = self.writer.grammar(RECEIPTS, by_digest=True)
        extensions = {QName("", "inner"): 0,
                      QName("urn:xmpp:receipts", "received"): receipts}
        for aligned in (False, True):
            self.writer.document(read_xml(xml), extensions=extensions,
                                 options=Options(byte_aligned=aligned,
                                                 value_partition_capacity=2))
        self.writer.document(read_xml(CLOSE))
        data = b"".join(self.chunks)
        docs = StreamReader({sha256(RECEIPTS).digest(): RECEIPTS}).feed(data)
        self.assertEqual(len(docs), 3)
        for doc in docs[:2]:
            self.assertEqual(write_xml(doc.events).strip().encode(), xml)
        skipped = StreamReader(skip_missing=True).feed(data)
        self.assertEqual(skipped, docs[2:])

    def test_fragments(self):
        w = self.writer
        number = w.grammar(RECEIPTS)
        events = read_xml(b'<request xmlns="urn:xmpp:receipts"/>') * 2
        for grammar in (0, number):
            w.document(events, grammar, Options(fragment=True), length=False)
        w.document([], options=Options(fragment=True))
        reader = StreamReader()
        a, b, empty = reader.feed(b"".join(self.chunks))
        reader.finish()
        self.assertEqual(a.events, b.events)
        self.assertEqual([e.kind for e in a.events], ["SE", "EE"] * 2)
        self.assertEqual(empty.events, [])

    def test_digest(self):
        w = self.writer
        number = w.grammar(RECEIPTS, by_digest=True)
        w.document(read_xml(b'<request xmlns="urn:xmpp:receipts"/>'), number)
        w.grammar(CLIENT)
        w.document(read_xml(b'<message xmlns="jabber:client"/>'), 2)
        data = b"".join(self.chunks)
        with self.assertRaises(Unsupported):
            StreamReader().feed(data)
        reader = StreamReader(skip_missing=True)
        self.assertEqual([d.grammar for d in reader.feed(data)], [2])
        with self.assertRaises(ValueError):
            StreamReader({sha256(RECEIPTS).digest(): CLIENT}).feed(data)
        w.document(read_xml(CLOSE), number, length=False)
        with self.assertRaises(Unsupported):
            StreamReader().feed(b"".join(self.chunks))

    def test_framing(self):
        self.writer.document(read_xml(b"<a/>"))
        item = self.chunks[-1]
        for i in range(1, len(item)):
            reader = StreamReader()
            self.assertEqual(reader.feed(b"\x91" + item[:i]), [])
            with self.assertRaises(EOFError):
                reader.finish()
        doc, = StreamReader().feed(b"$EXI\x91\x00\x80\x02ab" + item)
        self.assertEqual(write_xml(doc.events).strip(), "<a/>")
        for delta in (-1, 1):
            malformed = bytes([item[0], item[1] + delta]) + item[2:] + b"\x00"
            with self.assertRaises(ValueError):
                StreamReader().feed(b"\x91" + malformed)
        with self.assertRaises(ValueError):
            StreamReader().feed(b"\x91\x03")
        with self.assertRaises(ValueError):
            self.writer.document([], 1)
