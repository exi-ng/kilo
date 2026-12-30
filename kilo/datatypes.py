"""How typed values are coded (EXI 1.0 §7.1, §7.2).

Each datatype has three methods:

- ``parse(text)`` gives the value, or raises `ValueError`;
- ``put(out, value, tables, name)`` writes it;
- ``get(inp, tables, name)`` reads it, and gives its text.
"""

import base64
import decimal
from calendar import monthrange
import re

from .bits import width
from .names import SPACE, QValue, TypedText


class Datatype:
    # The characters of its text under Preserve.lexicalValues (Table 7-2).
    charset = None


class String(Datatype):
    def __init__(self, charset=None):
        self.restricted = charset

    def parse(self, text):
        if isinstance(text, QValue):
            name, prefix = text
            return f"{prefix}:{name.local}" if prefix else name.local
        return text

    def put(self, out, value, tables, name):
        tables.put_value(out, name, value, self.restricted)

    def get(self, inp, tables, name, *, typed=False):
        text = tables.get_value(inp, name, self.restricted)
        return TypedText(text, "string", text) if typed else text


class Name(Datatype):
    """The value of xsi:type (§7.1.7)."""

    def parse(self, value):
        if not isinstance(value, QValue):
            raise ValueError("not a name")
        return value

    def put(self, out, value, tables, name):
        tables.put_name(out, *value)

    def get(self, inp, tables, name, *, typed=False):
        return QValue(*tables.get_name(inp))


class Boolean(Datatype):
    charset = "\t\n\r 01aeflrstu"

    def __init__(self, pattern=False):
        # With a pattern, `true` and `1` are told apart (§7.1.2).
        self.pattern = pattern

    def parse(self, text):
        return ("false", "0", "true", "1").index(text.strip(SPACE))

    def put(self, out, value, tables, name):
        if self.pattern:
            out.bits(value, 2)
        else:
            out.bits(value >> 1, 1)

    def get(self, inp, tables, name, *, typed=False):
        if self.pattern:
            text = ("false", "0", "true", "1")[inp.bits(2)]
        else:
            text = ("false", "true")[inp.bits(1)]
        return TypedText(text, "boolean", text in ("true", "1")) if typed else text


class Integer(Datatype):
    charset = "\t\n\r +-0123456789"

    def parse(self, text):
        text = text.strip(SPACE)
        if not re.fullmatch(r"[+-]?[0-9]+", text):
            raise ValueError("not an integer")
        return int(text)

    def put(self, out, value, tables, name):
        put_int(out, value)

    def get(self, inp, tables, name, *, typed=False):
        value = get_int(inp)
        return TypedText(str(value), "integer", value) if typed else str(value)


class UnsignedInteger(Integer):
    def parse(self, text):
        value = super().parse(text)
        if value < 0:
            raise ValueError("below 0")
        return value

    def put(self, out, value, tables, name):
        out.uint(value)

    def get(self, inp, tables, name, *, typed=False):
        value = inp.uint()
        return TypedText(str(value), "unsignedInteger", value) if typed else str(value)


class BoundedInteger(Integer):
    """At most 4096 values: a number of fixed width."""

    def __init__(self, low, high):
        self.low = low
        self.high = high
        self.width = width(high - low + 1)

    def parse(self, text):
        value = super().parse(text)
        if not self.low <= value <= self.high:
            raise ValueError("out of range")
        return value

    def put(self, out, value, tables, name):
        out.bits(value - self.low, self.width)

    def get(self, inp, tables, name, *, typed=False):
        value = self.low + inp.bits(self.width)
        return TypedText(str(value), "boundedInteger", value) if typed else str(value)


class Decimal(Datatype):
    """A sign, the whole part, and the fraction's digits backwards."""

    charset = "\t\n\r +-.0123456789"

    def parse(self, text):
        match = re.fullmatch(r"([+-]?)([0-9]*)(?:\.([0-9]*))?",
                             text.strip(SPACE))
        if not match or not (match[2] or match[3]):
            raise ValueError("not a decimal")
        whole = int(match[2] or 0)
        fraction = int((match[3] or "0")[::-1])
        return match[1] == "-" and bool(whole or fraction), whole, fraction

    def put(self, out, value, tables, name):
        negative, whole, fraction = value
        out.bits(negative, 1)
        out.uint(whole)
        out.uint(fraction)

    def get(self, inp, tables, name, *, typed=False):
        sign = "-" if inp.bits(1) else ""
        whole = inp.uint()
        text = f"{sign}{whole}.{str(inp.uint())[::-1]}"
        return TypedText(text, "decimal", decimal.Decimal(text)) if typed else text


class Float(Datatype):
    charset = "\t\n\r +-.0123456789EFINae"
    def __init__(self, xsd11=False):
        self.xsd11 = xsd11

    # The exponent of INF, -INF and NaN. Other exponents are nearer to 0,
    # and a mantissa is a signed 64-bit integer (§7.1.4).
    SPECIAL = -(1 << 14)

    def parse(self, text):
        text = text.strip(SPACE)
        special = {"INF": 1, "+INF": 1, "-INF": -1, "NaN": 0}
        if text == "+INF" and not self.xsd11:
            raise ValueError("+INF requires XSD 1.1")
        if text in special:
            return special[text], self.SPECIAL
        match = re.fullmatch(
            r"([+-]?)([0-9]*)(?:\.([0-9]*))?(?:[eE]([+-]?[0-9]+))?", text)
        if not match or not (match[2] or match[3]):
            raise ValueError("not a float")
        fraction = match[3] or ""
        digits = (match[2] + fraction).rstrip("0")
        if not digits.strip("0"):
            # Kilo XSD 1.1 convention: distinguish negative zero by exponent.
            return 0, -1 if self.xsd11 and match[1] == "-" else 0
        zeros = len(match[2] + fraction) - len(digits)
        exponent = int(match[4] or 0) - len(fraction) + zeros
        if not self.SPECIAL < exponent < -self.SPECIAL:
            raise ValueError("exponent out of range")
        mantissa = int(match[1] + digits)
        if not -(1 << 63) <= mantissa < 1 << 63:
            raise ValueError("mantissa over 64 bits")
        return mantissa, exponent

    def put(self, out, value, tables, name):
        for part in value:
            put_int(out, part)

    def get(self, inp, tables, name, *, typed=False):
        mantissa, exponent = get_int(inp), get_int(inp)
        if not self.SPECIAL <= exponent < -self.SPECIAL:
            raise ValueError("exponent out of range")
        if not -(1 << 63) <= mantissa < 1 << 63:
            raise ValueError("mantissa over 64 bits")
        text = self._text(mantissa, exponent)
        return TypedText(text, "float", decimal.Decimal(text)) if typed else text

    def _text(self, mantissa, exponent):
        if exponent == self.SPECIAL:
            return {1: "INF", -1: "-INF"}.get(mantissa, "NaN")
        if mantissa == 0:
            return "-0.0E0" if self.xsd11 and exponent == -1 else "0.0E0"
        sign = "-" if mantissa < 0 else ""
        written = str(abs(mantissa))
        digits = written.rstrip("0")
        exponent += len(written) - 1
        return f"{sign}{digits[0]}.{digits[1:] or 0}E{exponent}"


class HexBinary(Datatype):
    kind = "hexBinary"
    charset = "\t\n\r 0123456789ABCDEFabcdef"

    def parse(self, text):
        return bytes.fromhex(text.strip(SPACE))

    def put(self, out, value, tables, name):
        out.uint(len(value))
        for octet in value:
            out.bits(octet, 8)

    def get(self, inp, tables, name, *, typed=False):
        value = bytes(inp.bits(8) for _ in range(inp.uint()))
        text = self.text(value)
        return TypedText(text, self.kind, value) if typed else text

    def text(self, value):
        return value.hex().upper()


class Base64Binary(HexBinary):
    kind = "base64Binary"
    charset = ("\t\n\r +/0123456789=ABCDEFGHIJKLMNOPQRSTUVWXYZ"
               "abcdefghijklmnopqrstuvwxyz")

    def parse(self, text):
        return base64.b64decode("".join(text.split()), validate=True)

    def text(self, value):
        return base64.b64encode(value).decode()


class Duration(String):
    """Duration subtypes retain the EXI string representation."""

    def __init__(self, kind):
        super().__init__()
        self.kind = kind
        months = r"(?:[0-9]+Y)?(?:[0-9]+M)?"
        days = (r"(?:[0-9]+D)?(?:T(?=[0-9.])(?:[0-9]+H)?(?:[0-9]+M)?"
                r"(?:(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)S)?)?")
        parts = {"yearMonthDuration": months, "dayTimeDuration": days,
                 "duration": months + days}
        self.pattern = re.compile(r"-?P(?=[0-9T])" + parts[kind])

    def parse(self, text):
        text = text.strip(SPACE)
        if not self.pattern.fullmatch(text):
            raise ValueError("invalid duration")
        return text

    def get(self, inp, tables, name, *, typed=False):
        text = self.parse(super().get(inp, tables, name))
        return TypedText(text, self.kind, text) if typed else text


class EmptyType(Datatype):
    def parse(self, text):
        raise ValueError("type has no constructible values")

    def get(self, inp, tables, name, *, typed=False):
        raise ValueError("type has no constructible values")


class DateTime(Datatype):
    """The eight date and time types (§7.1.8).

    `fields` is a pattern of the parts a type has: Y M D and T.
    """

    charset = "\t\n\r +-.0123456789:TZ"
    KINDS = {
        "dateTime": "Y-M-DTt", "date": "Y-M-D", "time": "t", "gYear": "Y",
        "gYearMonth": "Y-M", "gMonth": "--M", "gMonthDay": "--M-D",
        "gDay": "---D",
    }
    PARTS = {
        "Y": r"(?P<year>-?[0-9]{4,})", "M": r"(?P<month>[0-9]{2})",
        "D": r"(?P<day>[0-9]{2})",
        "t": r"(?P<hour>[0-9]{2}):(?P<minute>[0-9]{2}):(?P<second>[0-9]{2})"
             r"(?:\.(?P<fraction>[0-9]+))?",
    }

    def __init__(self, kind, xsd11=False):
        self.xsd11 = xsd11
        self.kind = kind
        self.timestamp = kind == "dateTimeStamp"
        self.form = self.KINDS["dateTime" if self.timestamp else kind]
        pattern = "".join(self.PARTS.get(c, c) for c in self.form)
        self.pattern = re.compile(
            pattern + r"(?P<zone>Z|[+-][0-9]{2}:[0-9]{2})?")

    def parse(self, text):
        match = self.pattern.fullmatch(text.strip(SPACE))
        if not match:
            raise ValueError("not a date or time of this kind")
        part = {"month": 0, "day": 0, "fraction": None, **match.groupdict()}
        year = part.get("year", "").lstrip("-")
        if len(year) > 4 and year.startswith("0"):
            raise ValueError("leading zero in expanded year")
        zone = part["zone"]
        if self.timestamp and not zone:
            raise ValueError("dateTimeStamp requires a timezone")
        if zone and zone != "Z":
            hours, minutes = int(zone[1:3]), int(zone[4:])
            if hours > 14 or minutes >= 60 or hours == 14 and minutes:
                raise ValueError("timezone out of range")
        for key in ("year", "month", "day", "hour", "minute", "second"):
            part[key] = int(part.get(key) or 0)
        if (part["month"] > 12 or part["day"] > 31 or part["hour"] > 24
                or part["minute"] > 59 or part["second"] > 59
                or "M" in self.form and not part["month"]
                or "D" in self.form and not part["day"]):
            raise ValueError("no such date or time")
        if year and part["year"] == 0 and (not self.xsd11 or match["year"][0] == "-"):
            raise ValueError("invalid zero year")
        if part["month"] and part["day"]:
            y = part["year"] if year else 2000
            if part["day"] > monthrange(y, part["month"])[1]:
                raise ValueError("day outside month")
        if part["hour"] == 24 and (part["minute"] or part["second"]
                                   or (part["fraction"] or "").strip("0")):
            raise ValueError("invalid end of day")
        return part

    def put(self, out, value, tables, name):
        if "Y" in self.form:
            put_int(out, value["year"] - 2000)
        if "M" in self.form or "D" in self.form:
            out.bits(value["month"] * 32 + value["day"], 9)
        if "t" in self.form:
            out.bits((value["hour"] * 64 + value["minute"]) * 64
                     + value["second"], 17)
            fraction = value["fraction"]
            out.bits(fraction is not None, 1)
            if fraction is not None:
                out.uint(int(fraction[::-1]))
        zone = value["zone"]
        out.bits(zone is not None, 1)
        if zone is not None:
            hours, minutes = (0, 0) if zone == "Z" else (
                int(zone[1:3]), int(zone[4:]))
            offset = hours * 64 + minutes
            out.bits(896 + (-offset if zone[0] == "-" else offset), 11)

    def get(self, inp, tables, name, *, typed=False):
        part = {}
        if "Y" in self.form:
            year = get_int(inp) + 2000
            part["Y"] = f"{year:05d}" if year < 0 else f"{year:04d}"
        if "M" in self.form or "D" in self.form:
            month, day = divmod(inp.bits(9), 32)
            part["M"], part["D"] = f"{month:02d}", f"{day:02d}"
        if "t" in self.form:
            minutes, second = divmod(inp.bits(17), 64)
            hour, minute = divmod(minutes, 64)
            part["t"] = f"{hour:02d}:{minute:02d}:{second:02d}"
            if inp.bits(1):
                part["t"] += "." + str(inp.uint())[::-1]
        text = "".join(part.get(c, c) for c in self.form)
        if inp.bits(1):
            offset = inp.bits(11) - 896
            hours, minutes = divmod(abs(offset), 64)
            sign = "-" if offset < 0 else "+"
            text += f"{sign}{hours:02d}:{minutes:02d}" if offset else "Z"
        self.parse(text)
        return TypedText(text, self.kind, text) if typed else text


class Union(Datatype):
    """EXIG 2 ordered choice. Only the selected member touches the tables."""

    def __init__(self, members):
        self.members = tuple(members)
        if not self.members:
            raise ValueError("empty union")
        self.width = width(len(self.members))

    def parse(self, text):
        for index, member in enumerate(self.members):
            try:
                return index, member.parse(text)
            except ValueError:
                continue
        raise ValueError("no union member accepts this value")

    def put(self, out, value, tables, name):
        index, parsed = value
        out.bits(index, self.width)
        self.members[index].put(out, parsed, tables, name)

    def get(self, inp, tables, name, *, typed=False):
        index = inp.bits(self.width)
        if index >= len(self.members):
            raise ValueError("unused union selector")
        # Keep the wire selector. Normalizing integer "+1" to "1" can make
        # the decoded text match an earlier boolean member on a second parse.
        member = self.members[index].get(inp, tables, name, typed=typed)
        return TypedText(member, "union", parts=(member,), selector=index) if typed else member


class List(Datatype):
    def __init__(self, item):
        self.item = item
        self.charset = item.charset

    def parse(self, text):
        return [self.item.parse(x) for x in text.split()]

    def put(self, out, value, tables, name):
        out.uint(len(value))
        for item in value:
            self.item.put(out, item, tables, name)

    def get(self, inp, tables, name, *, typed=False):
        items = (self.item.get(inp, tables, name, typed=typed)
                 for _ in range(inp.uint()))
        if not typed:
            return " ".join(items)
        parts = tuple(items)
        return TypedText(" ".join(parts), "list", parts=parts)


class Enumeration(Datatype):
    def __init__(self, values, base):
        self.values = values
        self.charset = base.charset
        self.width = width(len(values))
        self.numbers = {v: i for i, v in reversed([*enumerate(values)])}
        # Two spellings can be one value: 01 and 1.
        self.base = base
        self.parsed = [base.parse(v) for v in values]

    def parse(self, text):
        for form in (text, text.strip(SPACE)):
            if form in self.numbers:
                return self.numbers[form]
        return self.parsed.index(self.base.parse(text))

    def put(self, out, value, tables, name):
        out.bits(value, self.width)

    def get(self, inp, tables, name, *, typed=False):
        index = inp.bits(self.width)
        text = self.values[index]
        return TypedText(text, "enumeration", text, selector=index) if typed else text


def put_int(out, value):
    """An Integer (§7.1.5): -1 is coded as 0 below zero."""
    out.bits(value < 0, 1)
    out.uint(-value - 1 if value < 0 else value)


def get_int(inp):
    negative = inp.bits(1)
    value = inp.uint()
    return -value - 1 if negative else value


STRING = String()
NAME = Name()
BOOLEAN = Boolean()

_KINDS = {
    "boolean": BOOLEAN, "decimal": Decimal(), "float": Float(),
    "double": Float(), "hexBinary": HexBinary(),
    "base64Binary": Base64Binary(), "byte": BoundedInteger(-128, 127),
    "unsignedByte": BoundedInteger(0, 255),
    **dict.fromkeys(("integer", "long", "int", "short", "negativeInteger",
                     "nonPositiveInteger"), Integer()),
    **dict.fromkeys(("nonNegativeInteger", "positiveInteger", "unsignedLong",
                     "unsignedInt", "unsignedShort"), UnsignedInteger()),
    **dict.fromkeys(("IDREFS", "ENTITIES", "NMTOKENS"), List(STRING)),
    **{kind: DateTime(kind) for kind in DateTime.KINDS},
}


XSD11_EXTRA = ("dateTimeStamp", "yearMonthDuration", "dayTimeDuration",
               "anyAtomicType", "error")
_KINDS_11 = {
    **_KINDS, "float": Float(True), "double": Float(True),
    **{kind: DateTime(kind, True) for kind in (*DateTime.KINDS, "dateTimeStamp")},
    **{kind: Duration(kind) for kind in ("duration", "yearMonthDuration", "dayTimeDuration")},
    "error": EmptyType(), "anyAtomicType": EmptyType(),
}


def builtin(name, *, xsd11=False):
    """The datatype of an XML Schema built-in type; a string if no other."""
    return (_KINDS_11 if xsd11 else _KINDS).get(name, STRING)
