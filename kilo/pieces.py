"""Typed text: a value as a run of pieces, each with its own type.

This is what EXI 2 would add, and all of it is a proposal. The grammar has
states, as elements do. Each says what may come next: a fixed text, a value
of a simple type, or the end. Only the choice that is left is written, so
where a path must have a number, nothing but the number is.

Text is exact, spaces included. A number keeps its value and not its
spelling: `.5` comes back as `0.5`. One space between two numbers is never
written. Any other text between them is a piece, and the empty text is one:
`10-5` is 10, "" and -5.

A state has each fixed text once at most, and one number type, one other
type and one end. A fixed text goes before a type that would take it too. So
there is one way at most to take a text to pieces, and no need to search.
"""

import decimal
import re
from dataclasses import dataclass, field

from .bits import BitReader, BitWriter, width
from .datatypes import Datatype, Decimal
from .names import SPACE, TypedText
from .tables import Tables

NUMBER = re.compile(r"[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def read_number(text):
    """The digits as an integer, and how many are decimal places."""
    digits, _, exponent = text.lower().partition("e")
    whole, _, fraction = digits.partition(".")
    value = int(whole + fraction) if whole.strip("+-") + fraction else 0
    if whole.startswith("-"):
        value = -abs(value)
    places = len(fraction) - int(exponent or 0)
    if not value:
        return 0, 0
    if abs(places) > 100:
        raise ValueError("not a number of ordinary size")
    while places > 0 and value % 10 == 0:
        value //= 10
        places -= 1
    if places < 0:
        value, places = value * 10 ** -places, 0
    return value, places


def write_number(value, places):
    digits = str(abs(value))
    if places:
        digits = digits.zfill(places + 1)
        digits = f"{digits[:-places]}.{digits[-places:]}"
    return "-" * (value < 0) + digits


class Number(Datatype):
    """A sign where there can be one, the decimal places in as few bits as
    the most of them take, and all the digits as one Unsigned Integer."""

    charset = Decimal.charset

    def __init__(self, places, signed):
        self.places = places
        self.signed = signed
        self.width = width(places + 1)

    def parse(self, text):
        text = text.strip(SPACE)
        if not NUMBER.fullmatch(text):
            raise ValueError("not a number")
        value, places = read_number(text)
        if places > self.places or value < 0 and not self.signed:
            raise ValueError("a number this type has no room for")
        return value, places

    def put(self, out, number, tables, name):
        value, places = number
        if self.signed:
            out.bits(value < 0, 1)
        out.bits(places, self.width)
        out.uint(abs(value))

    def get(self, inp, tables, name, *, typed=False):
        sign = -1 if self.signed and inp.bits(1) else 1
        places = inp.bits(self.width)
        value = sign * inp.uint()
        text = write_number(value, places)
        if typed:
            return TypedText(text, "number", decimal.Decimal(text) if places else value)
        return text


@dataclass(eq=False)
class PieceState:
    """Productions are pairs of what comes and the state after it: a string,
    a `Datatype`, or None for the end."""

    productions: list = field(default_factory=list)

    def check(self):
        kinds = [_kind(what) for what, _ in self.productions]
        if len(set(kinds)) < len(kinds):
            raise ValueError("a state with two ways to take one text")

    def place(self, token):
        """The place of the production for a token of `tokenize`, or for
        None, the end. A fixed text goes before a type."""
        kinds = [_kind(what) for what, _ in self.productions]
        for kind in (token, {tuple: Number, str: Datatype}.get(type(token))):
            if kind in kinds:
                return kinds.index(kind)
        raise ValueError(f"no place for {token!r}")


def _kind(what):
    """What a state may have one of: each text, a number, another type and
    the end."""
    if isinstance(what, Number):
        return Number
    return Datatype if isinstance(what, Datatype) else what


class Pieces(Datatype):
    def __init__(self, states, exact):
        self.states = states
        self.exact = exact
        # Every path through a cycle needs a choice to leave it. Otherwise
        # even a zero-bit production could keep a decoder busy forever.
        incoming = {state: [] for state in states}
        ends = set()
        for state in states:
            state.check()
            for what, to in state.productions:
                if what is None:
                    ends.add(state)
                    continue
                incoming[to].append(state)
        while ends:
            for previous in incoming.pop(ends.pop()):
                if previous in incoming:
                    ends.add(previous)
        if incoming or not states:
            raise ValueError("piece state without a path to end")

    def parse(self, text):
        """The pieces of `text`: for each, its place in its state, how many
        places there are, its type and its value."""
        tokens = tokenize(text, self.exact)
        if tokenize("".join(map(spelled, tokens)), self.exact) != tokens:
            raise ValueError("numbers that would run together")
        state = self.states[0]
        pieces = []
        for i, token in enumerate([*tokens, None]):
            if goes_without_saying(tokens, i):
                continue
            n = state.place(token)
            count = len(state.productions)
            what, state = state.productions[n]
            if isinstance(what, Datatype):
                pieces.append((n, count, what, what.parse(spelled(token))))
            else:
                pieces.append((n, count, None, token))
        return pieces

    def put(self, out, pieces, tables, name):
        for n, count, type, value in pieces:
            out.bits(n, width(count))
            if type:
                type.put(out, value, tables, name)

    def get(self, inp, tables, name, *, typed=False):
        items = self.read(inp, tables, name, typed=typed)
        if not typed:
            return join(items)
        parts = tuple(value for value, _ in items)
        text = join((part, part.kind == "number") for part in parts)
        return TypedText(text, "pieces", parts=parts)

    def read(self, inp, tables, name, *, typed=False):
        """The pieces one by one: text, and whether it is a number."""
        state = self.states[0]
        while True:
            productions = state.productions
            index = inp.bits(width(len(productions)))
            if index >= len(productions):
                raise ValueError("unused piece selector")
            what, state = productions[index]
            if what is None:
                return
            if isinstance(what, str):
                yield (TypedText(what, "literal", what) if typed else what), False
            else:
                yield what.get(inp, tables, name, typed=typed), isinstance(what, Number)


class Tokens(Pieces):
    """Explicit literals delimit whole values of any EXIG simple type."""

    def __init__(self, states, exact):
        super().__init__(states, exact)
        for state in states:
            for what, to in state.productions:
                if what == "":
                    raise ValueError("empty token delimiter")
                if isinstance(what, Datatype):
                    if len(state.productions) != 1 or any(
                            isinstance(t, Datatype) for t, _ in to.productions):
                        raise ValueError("typed fields need separate delimiter states")

    def parse(self, text):
        pieces, decoded = self._split(text)
        # Normalization can form a delimiter across a field boundary.
        if decoded != text and self._split(decoded)[1] != decoded:
            raise ValueError("unstable token spelling")
        return pieces

    def _split(self, text):
        state = self.states[0]
        pieces = []
        rendered = []
        pos = 0
        while True:
            choices = state.productions
            field, following = choices[0]
            if isinstance(field, Datatype):
                # Consume a nonempty field up to the earliest delimiter.
                stops = (text.find(t, pos) for t, _ in following.productions
                         if t is not None)
                stop = min((i for i in stops if i >= 0), default=len(text))
                if stop == pos:
                    raise ValueError("empty typed field")
                raw = text[pos:stop]
                parsed = field.parse(raw)
                # Normalization must not erase a field or introduce a separator.
                out = BitWriter()
                field.put(out, parsed, Tables(), None)
                out.align()
                decoded = field.get(BitReader(out.octets), Tables(), None)
                if self.exact and decoded != raw:
                    raise ValueError("typed field changes spelling")
                if not decoded or any(t in decoded for t, _ in following.productions
                                      if t is not None):
                    raise ValueError("typed field changes token boundaries")
                rendered.append(decoded)
                pieces.append((0, 1, field, parsed))
                pos, state = stop, following
                continue

            # Keep wire indices in declaration order even for shared prefixes.
            matches = ((len(t), i) for i, (t, _) in enumerate(choices)
                       if t is not None and text.startswith(t, pos))
            if pos == len(text):
                index = state.place(None)
                pieces.append((index, len(choices), None, None))
                return pieces, "".join(rendered)
            _, index = max(matches, default=(0, None))
            if index is None:
                raise ValueError("expected a token delimiter or end")
            literal, state = choices[index]
            rendered.append(literal)
            pieces.append((index, len(choices), None, literal))
            pos += len(literal)

    def get(self, inp, tables, name, *, typed=False):
        values = (v for v, _ in self.read(inp, tables, name, typed=typed))
        if not typed:
            return "".join(values)
        parts = tuple(values)
        return TypedText("".join(parts), "tokens", parts=parts)


def goes_without_saying(tokens, i):
    """Whether token `i` is one space between two numbers."""
    return 0 < i < len(tokens) - 1 and tokens[i] == " "


def spelled(token):
    return token if isinstance(token, str) else write_number(*token)


def tokenize(text, exact):
    """`text` as strings, and numbers as pairs of digits and places.

    Two numbers always have a string between them, if an empty one. With
    `exact`, a number spelled in another way than ours is text.
    """
    tokens = []
    end = 0
    for match in NUMBER.finditer(text):
        try:
            number = read_number(match[0])
        except ValueError:
            continue
        if exact and write_number(*number) != match[0]:
            continue
        before = text[end:match.start()]
        if before or tokens:
            tokens.append(before)
        tokens.append(number)
        end = match.end()
    if text[end:]:
        tokens.append(text[end:])
    return tokens


def join(pieces):
    """The text of `pieces`, with the spaces that go without saying."""
    text = []
    after_number = False
    for piece, number in pieces:
        if number and after_number:
            text.append(" ")
        text.append(piece)
        after_number = number
    return "".join(text)
