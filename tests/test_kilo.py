"""python3 -m unittest discover tests

The cases are data, for any implementation: cases.tsv names an input, a
grammar and options, and NAME.exi holds the octets to expect. KILO_WRITE=1
writes the EXI 2 ones again, after a change to the format.
"""

import os
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent))

from kilo import (Options, decode, encode, encode_1, exig, read_exig,
                  read_xml, write_xml)
from kilo.codec import EncodeError
from kilo.datatypes import BOOLEAN, STRING
from kilo.learn import learn, uses_xsi
from kilo.names import QValue
from kilo.pieces import Number, Pieces, PieceState, tokenize


# Explicit fixture grammars can normalize these numeric attributes.
NUMERIC = frozenset("""
    cx cy d dx dy fx fy gradientTransform height offset opacity
    patternTransform points r rx ry stroke-width transform viewBox width
    x x1 x2 y y1 y2
""".split())


def cases(directory):
    for line in (HERE / directory / "cases.tsv").read_text().splitlines():
        if line and line[0] != "#":
            name, options, source, grammar = line.split("\t")
            yield name, set(options.split(",")), source, grammar


def options(words):
    limits = dict(w.split("=") for w in words if "=" in w)
    return Options(
        strict="strict" in words, comments="comments" in words,
        pis="pis" in words, prefixes="prefixes" in words,
        lexical_values="lexical" in words,
        value_max_length=int(limits["vml"]) if "vml" in limits else None,
        value_partition_capacity=int(limits["vpc"]) if "vpc" in limits
        else None,
        grammar_id="" if "schemaid" in words else None)


def grammar(directory, name):
    if name == "-":
        return None
    if name == "builtin":
        return exig.shipped("empty")
    octets = (HERE / directory / name).read_bytes()
    if name.endswith(".exig"):
        return read_exig(octets)
    return exig.grammars(read_xml(octets, trim=True))


def content(events, *, exact=False):
    """Events as far as every stream keeps them: no prefixes, attributes in
    any order, and numbers by value where that is all that is promised."""
    kept, tag = [], []
    for e in events:
        if e.kind == "AT":
            value = e.value
            if isinstance(value, QValue):
                value = value.name
            elif not exact and e.name.local in NUMERIC:
                value = tokenize(value, False)
            tag.append((e.name, value))
        elif e.kind != "NS" and (e.kind, e.value) != ("CH", ""):
            kept += [sorted(tag, key=str), (e.kind, e.name, e.value)]
            tag = []
    return kept


class Exi1(unittest.TestCase):
    def test_exificient_octets(self):
        for name, words, source, schema in cases("exi1"):
            with self.subTest(name):
                chosen = options(words)
                bare = "options" not in words
                grammars = grammar("exi1", schema)
                expected = (HERE / f"exi1/{name}.exi").read_bytes()
                events = list(decode(expected, grammars, chosen))
                expected = expected.removeprefix(b"$EXI")
                self.assertEqual(
                    encode_1(events, grammars, chosen, bare=bare), expected)
                if "departs" in words:
                    continue
                events = read_xml((HERE / "exi1" / source).read_bytes(),
                                  comments=chosen.comments, pis=chosen.pis)
                self.assertEqual(
                    encode_1(events, grammars, chosen, bare=bare), expected)


class Exi2(unittest.TestCase):
    def test_octets(self):
        for name, words, source, schema in cases("exi2"):
            with self.subTest(name):
                chosen = options(words)
                events = read_xml((HERE / "exi2" / source).read_bytes(),
                                  comments=chosen.comments)
                octets = encode(events, grammar("exi2", schema), chosen)
                file = HERE / f"exi2/{name}.exi"
                if os.environ.get("KILO_WRITE"):
                    file.write_bytes(octets)
                self.assertEqual(octets, file.read_bytes())
                back = list(decode(octets))
                self.assertEqual(content(back), content(events))
                again = read_xml(write_xml(back).encode(),
                                 comments=chosen.comments)
                self.assertEqual(content(again), content(events))

    def test_learned_grammars(self):
        inputs = {source for _, _, source, _ in cases("exi1")}
        # It says itself that 1.50 is an xs:decimal, so 1.5 comes back.
        inputs.remove("builtin-types.xml")
        for source in sorted(inputs):
            for typed in (False, True):
                with self.subTest(source, typed=typed):
                    events = read_xml((HERE / "exi1" / source).read_bytes())
                    octets = encode(events, learn(events, typed=typed),
                                    Options(strict=not uses_xsi(events)))
                    self.assertEqual(content(decode(octets), exact=True),
                                     content(events, exact=True))

    def test_exig_bootstrap_describes_itself(self):
        zero = exig.shipped("exig-2")
        octets = encode(zero.document, zero, Options(strict=True))
        self.assertEqual(list(decode(octets)), [
            e._replace(prefix=None) for e in zero.document
            if e.kind != "NS"])

    def test_a_stream_cut_short_is_refused(self):
        octets = (HERE / "exi2/path.exi").read_bytes()
        for end in range(len(octets)):
            with self.subTest(end), self.assertRaises(EOFError):
                list(decode(octets[:end]))

    def test_strict_refuses_what_the_grammar_lacks(self):
        events = read_xml(b'<reading xmlns="urn:s" unit="C"/>')
        with self.assertRaises(EncodeError):
            encode(events, grammar("exi2", "reading.grammar.xml"),
                   Options(strict=True))


class TypedText(unittest.TestCase):
    def pieces(self, exact):
        state = PieceState()
        state.productions = [(t, state) for t in ("M ", " L ", ",", "")]
        state.productions += [(Number(3, True), state), (None, None)]
        return Pieces([state], exact)

    def back(self, text, exact=False):
        from kilo.bits import BitReader, BitWriter
        type, out = self.pieces(exact), BitWriter()
        type.put(out, type.parse(text), None, None)
        out.align()
        return type.get(BitReader(out.octets), None, None)

    def test_text_is_exact_and_numbers_keep_their_value(self):
        for text, expected in (
                ("M 10.5 20 L 30,40", None), ("10-5", None), ("", None),
                (".5 1.50 +2 1e2 -0", "0.5 1.5 2 100 0"),
                ("1.5.5", "1.50.5")):
            with self.subTest(text):
                self.assertEqual(self.back(text), expected or text)

    def test_numbers_that_would_run_together_are_refused(self):
        # As 1 and 0.5 this would come back as 10.5.
        with self.assertRaises(ValueError):
            self.back("1.0.5")

    def test_a_state_with_two_ways_is_refused(self):
        state = PieceState()
        for two in ([Number(1, True), Number(3, True)], ["M", "M"],
                    [STRING, BOOLEAN], [None, None]):
            state.productions = [(what, state) for what in two]
            with self.subTest(two), self.assertRaises(ValueError):
                Pieces([state], exact=False)

    def test_a_fixed_text_goes_before_a_type(self):
        state = PieceState()
        state.productions = [(STRING, state), ("M", state), (None, None)]
        places = [n for n, *_ in Pieces([state], exact=False).parse("M")]
        self.assertEqual(places, [1, 2])

    def test_exact(self):
        self.assertEqual(self.back("0.5 7", exact=True), "0.5 7")
        for text in (".5", "007", "1.50", "-0"):
            with self.subTest(text), self.assertRaises(ValueError):
                self.back(text, exact=True)


if __name__ == "__main__":
    unittest.main()
