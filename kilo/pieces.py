"""Typed text: a value as a run of pieces, each with its own type.

This is what EXI 2 would add, and all of it is a proposal. The grammar has
states, as elements do. Each says what may come next: a fixed text, a value
of a simple type, or the end. Only the choice that is left is written, so
where a path must have a number, nothing but the number is.

Text is exact, spaces included. A number keeps its value and not its
spelling: `.5` comes back as `0.5`. A number straight after another has one
space before it, which costs nothing. Any other text between two numbers is
a piece, and the empty text is one: `10-5` is 10, "" and -5.
"""

import re
from dataclasses import dataclass, field

from .bits import width
from .datatypes import Datatype, Decimal
from .names import SPACE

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

    def get(self, inp, tables, name):
        sign = -1 if self.signed and inp.bits(1) else 1
        places = inp.bits(self.width)
        return write_number(sign * inp.uint(), places)


@dataclass(eq=False)
class PieceState:
    """Productions are pairs of what comes and the state after it: a string,
    a `Datatype`, or None for the end."""

    productions: list = field(default_factory=list)


class Pieces(Datatype):
    def __init__(self, states, exact):
        self.states = states
        self.exact = exact

    def parse(self, text):
        """The pieces of `text`: for each, its place in its state, how many
        places there are, its type and its value.

        The first way through the states that fits, trying the productions
        of a state in their order.
        """
        tokens = tokenize(text, self.exact)
        # A step: the state, the token to come, whether a number came last,
        # the piece that led here and the step before.
        steps = [(self.states[0], 0, False, None, None)]
        seen = set()
        while steps:
            step = state, i, after_number, _, _ = steps.pop()
            if (id(state), i, after_number) in seen:
                continue
            seen.add((id(state), i, after_number))
            more = []
            count = len(state.productions)
            for n, (what, to) in enumerate(state.productions):
                j = i
                number = isinstance(what, Number)
                if number and after_number:
                    if tokens[i:i + 1] != [" "]:
                        continue
                    j += 1  # the space that goes without saying
                token = tokens[j] if j < len(tokens) else None
                try:
                    type, value = fit(what, token)
                except ValueError:
                    continue
                piece = n, count, type, value
                if token is None:
                    return self.checked(text, tokens, step, piece)
                more.append((to, j + 1, number, piece, step))
            steps += reversed(more)
        raise ValueError("no way to take this text to pieces")

    def checked(self, text, tokens, step, end):
        """The pieces on the way to `step`, if they give the text back."""
        pieces = [end]
        while step[4]:
            pieces.append(step[3])
            step = step[4]
        pieces.reverse()
        back = join((write_number(*value), True) if isinstance(type, Number)
                    else (value, False) for _, _, type, value in pieces[:-1])
        if (back != text if self.exact
                else tokenize(back, False) != tokens):
            raise ValueError("numbers that would run together")
        return pieces

    def put(self, out, pieces, tables, name):
        for n, count, type, value in pieces:
            out.bits(n, width(count))
            if type:
                type.put(out, value, tables, name)

    def get(self, inp, tables, name):
        return join(self.read(inp, tables, name))

    def read(self, inp, tables, name):
        """The pieces one by one: text, and whether it is a number."""
        state = self.states[0]
        while True:
            productions = state.productions
            what, state = productions[inp.bits(width(len(productions)))]
            if what is None:
                return
            if isinstance(what, str):
                yield what, False
            else:
                yield what.get(inp, tables, name), isinstance(what, Number)


def fit(what, token):
    """The type and value of `token` as a piece, or `ValueError`."""
    if what is None or isinstance(what, str):
        if token != what:
            raise ValueError("another text")
        return None, token
    if isinstance(what, Number):
        if not isinstance(token, tuple):
            raise ValueError("not a number")
        return what, what.parse(write_number(*token))
    if not isinstance(token, str):
        raise ValueError("not text")
    return what, what.parse(token)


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
