"""XML and XSD versions are independent, including within one connection."""

import unittest
from pathlib import Path
from xml.parsers.expat import ExpatError

from kilo import (Options, Unsupported, decode, encode, encode_1, exig,
                  open_stream, read_xml, write_xml)
from kilo.codec import EncodeError
from kilo.datatypes import builtin
from kilo.learn import learn
from kilo.preview import StreamReader, StreamWriter

DECL = '<?xml version="1.1"?>'


class XMLVersions(unittest.TestCase):
    def test_characters(self):
        # QT4 fn/codepoints-to-string.xml includes code point 8.
        for n in [*range(1, 32), *range(127, 160), 0x2028, 0xe000, 0x10ffff]:
            with self.subTest(n):
                events = read_xml(f'{DECL}<a b="&#{n};">&#x{n:x};</a>')
                self.assertEqual([e.value for e in events[1:3]], [chr(n)] * 2)
                self.assertEqual(read_xml(write_xml(events)), events)
        for bad in ["&#0;", "&#xFFFF;", "\x01", "\x7f", "\x86"]:
            with self.assertRaises((ValueError, ExpatError)):
                read_xml(f"{DECL}<a>{bad}</a>")
        with self.assertRaises(ExpatError):
            read_xml("<a>&#8;</a>")
        with self.assertRaises(ValueError):
            write_xml(read_xml(DECL + "<a>&#8;</a>"), xml11=False)

    def test_normalization(self):
        text = "<a>A\r\x85B\x85C\u2028D\r\nE&#x85;F&#x2028;</a>"
        self.assertEqual(read_xml(text)[1].value, "A\n\x85B\x85C\u2028D\nE\x85F\u2028")
        for encoding in ("utf-8", "utf-16", "utf-8-sig"):
            events = read_xml((DECL + text).encode(encoding))
            self.assertEqual(events[1].value, "A\nB\nC\nD\nE\x85F\u2028")

    def test_literal_references(self):
        xml = DECL + '<a z="&#8;"><![CDATA[&#8;]]><!--&#8;--><?pi &#8;?></a>'
        events = read_xml(xml, comments=True, pis=True)
        self.assertEqual([e.value for e in events[1:-1]], ["\x08"] + ["&#8;"] * 3)
        with self.assertRaises(Unsupported):
            read_xml(DECL + "<!DOCTYPE a><a/>")

    def test_names(self):
        xml = DECL + '<𐀀 xmlns:p="u"><b xmlns:p=""/><p:名 p:字="&#1;"/></𐀀>'
        events = read_xml(xml)
        data = encode(events, learn(events), Options(prefixes=True))
        self.assertEqual(read_xml(write_xml(decode(data))), events)
        with self.assertRaises(ValueError):
            read_xml(DECL + '<a xmlns:p="u"><b xmlns:p=""><p:c/></b></a>')
        with self.assertRaises(ExpatError):
            read_xml('<a xmlns:p="u"><b xmlns:p=""/></a>')

    def test_matrix(self):
        data = bytearray()
        writer = StreamWriter(data.extend)
        expected = []
        for xml11 in (True, False):
            for xsd11 in (True, False):
                options = Options(xsd11=xsd11, xml11=xml11, comments=True)
                events = read_xml(DECL + "<a>&#8;</a>" if xml11 else "<a/>")
                writer.document(events, options=options)
                expected.append(options)
                single = encode(events, learn(events), options)
                self.assertEqual(open_stream(single).options, options)
                self.assertEqual(read_xml(write_xml(decode(single))), events)
        reader = StreamReader()
        docs = reader.feed(data)
        reader.finish()
        self.assertEqual([d.options for d in docs], expected)
        for d in docs:
            self.assertEqual(write_xml(d.events).startswith(DECL), d.options.xml11)
        with self.assertRaises(Unsupported):
            encode_1(read_xml(DECL + "<a/>"))


class XSDVersions(unittest.TestCase):
    def test_dates(self):
        date = builtin("date", xsd11=True)
        date.parse("0000-02-29")
        with self.assertRaises(ValueError):
            builtin("date").parse("0000-02-29")
        for bad in ("2025-02-29", "2024-04-31", "2024-04-01+14:01"):
            with self.assertRaises(ValueError):
                date.parse(bad)
        # QT4 xs/dateTimeStamp.xml
        stamp = builtin("dateTimeStamp", xsd11=True)
        stamp.parse("2011-07-28T12:34:56-08:00")
        stamp.parse("2011-07-28T24:00:00.000Z")
        for bad in ("2011-07-28T12:34:56", "2011-07-28T24:00:01Z",
                    "2011-07-28T12:34:56+10:60"):
            with self.assertRaises(ValueError):
                stamp.parse(bad)

    def test_durations(self):
        for kind, good, bad in [
                ("dayTimeDuration", "-P2DT4H3M0.25S", ("P1M", "PT", "P1DT")),
                ("yearMonthDuration", "P5Y11M", ("P1D", "PT1M", "P"))]:
            t = builtin(kind, xsd11=True)
            self.assertEqual(t.parse(good), good)
            for value in bad:
                with self.assertRaises(ValueError):
                    t.parse(value)

    def test_connection_switches_versions(self):
        data = bytearray()
        writer = StreamWriter(data.extend)
        grammar = writer.grammar((Path(__file__).parent / "preview/client.exig").read_bytes())
        for newer in (False, True, False):
            xml = (DECL if newer else "") + (
                '<v xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
                'xmlns:xs="http://www.w3.org/2001/XMLSchema" xsi:type="xs:double">-0</v>')
            writer.document(read_xml(xml), grammar, Options(xsd11=newer, byte_aligned=True))
        docs = StreamReader().feed(data)
        self.assertEqual([d.events[-2].value for d in docs], ["0.0E0", "-0.0E0", "0.0E0"])
        self.assertEqual([d.options.xml11 for d in docs], [False, True, False])

    def test_scalar_declarations(self):
        for kind, good, bad in [
                ("dateTimeStamp", "0000-02-29T12:00:00Z", "2011-07-28T12:34:56"),
                ("yearMonthDuration", "P1Y", "P1D"),
                ("dayTimeDuration", "P1D", "P1Y")]:
            grammar = exig.grammars(read_xml(f"""
                <grammars xmlns="urn:exig:draft-2" builtinTypes="true">
                  <strings><uri value=""><local>v</local></uri></strings>
                  <simpleTypes><{kind}/></simpleTypes><elementSets/><attributes/>
                  <types><type><scalar type="46"/></type></types>
                  <elements><element uri="0" local="0" type="46"/></elements>
                  <global>0</global>
                </grammars>""", trim=True))
            options = Options(strict=True, xsd11=True)
            data = encode(read_xml(f"<v>{good}</v>"), grammar, options)
            self.assertEqual(write_xml(decode(data)).strip(), f"<v>{good}</v>")
            with self.assertRaises(EncodeError):
                encode(read_xml(f"<v>{bad}</v>"), grammar, options)
            with self.assertRaises(EncodeError):
                encode(read_xml(f"<v>{good}</v>"), grammar)

    def test_typed_values(self):
        # QT4 xs-double-001 through xs-double-004.
        with self.assertRaises(ValueError):
            builtin("double").parse("+INF")
        for kind, value, expected in [
                ("double", "-0", "-0.0E0"), ("float", "+INF", "INF"),
                ("dateTimeStamp", "0000-01-01T00:00:00+00:00", "0000-01-01T00:00:00Z"),
                ("yearMonthDuration", "P2M", "P2M"),
                ("dayTimeDuration", "PT2M", "PT2M")]:
            events = read_xml('<r xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
                              'xmlns:xs="http://www.w3.org/2001/XMLSchema" '
                              f'xsi:type="xs:{kind}">{value}</r>')
            grammar = exig.shipped("empty")
            data = encode(events, grammar, Options(xsd11=True))
            self.assertEqual(list(decode(data))[-2].value, expected)
            if kind == "double":
                self.assertEqual(list(decode(encode(events, grammar)))[-2].value, "0.0E0")
