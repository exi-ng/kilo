"""Wire literals here deliberately do not depend on kilo.header."""

import unittest
from pathlib import Path

from kilo import Options, Unsupported, read_xml, write_xml
from kilo.bits import BitWriter
from kilo.preview import StreamReader, StreamWriter
from kilo.stream import get_header, put_header


class Headers(unittest.TestCase):
    def test_single_document(self):
        for octet in range(256):
            with self.subTest(octet=hex(octet)):
                data = bytes([octet])
                if octet in (0x80, 0xa0):
                    version = 1
                    options = None
                    if octet == 0xa0:
                        data += b"\x60"  # empty options document, padded
                        options = Options()
                    out = BitWriter()
                    put_header(out, version, options)
                    out.align()
                    self.assertEqual(out.octets, data)
                    self.assertEqual(get_header(data)[:2], (version, options))
                elif octet in (0x81, 0x91):
                    self.assertEqual(get_header(data)[:2], (2, None))
                elif 0x80 <= octet <= 0xbf:
                    with self.assertRaises(Unsupported):
                        get_header(data)
                else:
                    with self.assertRaises(ValueError):
                        get_header(data)

    def test_preview(self):
        for octet in range(256):
            with self.subTest(octet=hex(octet)):
                reader = StreamReader()
                if octet in (0x81, 0x91):
                    reader.feed(bytes([octet]))
                    reader.finish()
                else:
                    with self.assertRaises(ValueError):
                        reader.feed(bytes([octet]))

    def test_cookie_and_options(self):
        out = BitWriter()
        put_header(out, 2)
        self.assertEqual(out.octets, b"\x91")
        with self.assertRaises(ValueError):
            put_header(BitWriter(), 2, Options())
        for tag in (0x81, 0x91, 0xa1, 0xb1):
            data = b"$EXI" + bytes([tag])
            with self.assertRaises(ValueError):
                get_header(data)
            with self.assertRaises(ValueError):
                StreamReader().feed(data)
        self.assertEqual(get_header(b"$EXI\x80")[:2], (1, None))

    def test_items(self):
        grammar = (Path(__file__).parent / "preview/states.exig").read_bytes()
        documents = {
            0x10: ("409840", False, False),
            0x11: ("0bb0204c20", False, True),
            0x12: ("03409840", True, False),
            0x13: ("050bb0204c20", True, True),
        }
        for tag in range(256):
            with self.subTest(tag=hex(tag)):
                reader = StreamReader()
                data = bytes([0x91, tag])
                if tag == 0:
                    self.assertEqual(reader.feed(data), [])
                elif tag in (1, 2):
                    payload = bytes(32) if tag == 1 else bytes([len(grammar)]) + grammar
                    self.assertEqual(reader.feed(data + payload), [])
                    self.assertEqual(len(reader.grammars), 2)
                    self.assertEqual(reader.grammars[1] is None, tag == 1)
                elif tag in documents:
                    payload, length, comments = documents[tag]
                    data += bytes.fromhex(payload)
                    options = Options(comments=comments)
                    wire = bytearray()
                    StreamWriter(wire.extend).document(read_xml("<a/>"), options=options,
                                                       length=length)
                    self.assertEqual(wire, data)
                    doc, = reader.feed(data)
                    self.assertEqual(doc.options, options)
                    self.assertEqual(write_xml(doc.events).strip(), "<a/>")
                elif tag >= 0x80:
                    self.assertEqual(reader.feed(data + b"\x01\x7f"), [])
                else:
                    with self.assertRaises(ValueError):
                        reader.feed(data)
                    continue
                reader.finish()
