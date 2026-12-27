"""String tables (EXI 1.0 §7.3)."""

from .bits import width
from .names import XML, XSD, XSD_TYPES, XSI, QName


class Tables:
    """The string tables of one stream.

    `names` lists the initial URIs, each with its local names. A stream
    without a schema has the first three; a schema adds XSD and its own.
    """

    def __init__(self, names=None, *, prefixes=False, max_length=None,
                 capacity=None):
        self.locals = {}
        for uri, local_names in names or NO_SCHEMA:
            self.locals[uri] = list(local_names)
        self.uris = list(self.locals)
        self.prefixes = {uri: [] for uri in self.uris}
        self.prefixes.update({"": [""], XML: ["xml"], XSI: ["xsi"]})
        self.keep_prefixes = prefixes
        self.max_length = max_length
        self.capacity = capacity
        self.values = []  # the global partition: (name, text)
        self.numbers = {}  # text -> number in `values`
        self.next = 0  # the number the next value takes
        self.local_values = {}  # name -> its texts; None once dropped

    # Names (§7.1.7, §7.3.2)

    def put_uri(self, out, uri):
        n = width(len(self.uris) + 1)
        if uri in self.locals:
            out.bits(self.uris.index(uri) + 1, n)
            return
        out.bits(0, n)
        out.uint(len(uri))
        out.chars(uri)
        self.add_uri(uri)

    def get_uri(self, inp):
        number = inp.bits(width(len(self.uris) + 1))
        if number:
            return self.uris[number - 1]
        uri = inp.chars(inp.uint())
        self.add_uri(uri)
        return uri

    def add_uri(self, uri):
        self.uris.append(uri)
        self.locals[uri] = []
        self.prefixes[uri] = []

    def put_local(self, out, uri, local):
        known = self.locals[uri]
        if local in known:
            out.uint(0)
            out.bits(known.index(local), width(len(known)))
        else:
            out.uint(len(local) + 1)
            out.chars(local)
            known.append(local)

    def get_local(self, inp, uri):
        known = self.locals[uri]
        length = inp.uint()
        if length == 0:
            return known[inp.bits(width(len(known)))]
        local = inp.chars(length - 1)
        known.append(local)
        return local

    def put_name(self, out, name, prefix):
        self.put_uri(out, name.uri)
        self.put_local(out, *name)
        self.put_prefix(out, name.uri, prefix)

    def get_name(self, inp):
        uri = self.get_uri(inp)
        name = QName(uri, self.get_local(inp, uri))
        return name, self.get_prefix(inp, uri)

    def put_prefix(self, out, uri, prefix):
        """A name's prefix: a number, or nothing when none is known yet and
        an NS event is to follow."""
        known = self.prefixes[uri]
        if self.keep_prefixes and known:
            number = known.index(prefix) if prefix in known else 0
            out.bits(number, width(len(known)))

    def get_prefix(self, inp, uri):
        known = self.prefixes[uri]
        if self.keep_prefixes and known:
            return known[inp.bits(width(len(known)))]
        return None

    def put_ns_prefix(self, out, uri, prefix):
        """The prefix of an NS event."""
        known = self.prefixes[uri]
        n = width(len(known) + 1)
        if prefix in known:
            out.bits(known.index(prefix) + 1, n)
            return
        out.bits(0, n)
        out.uint(len(prefix))
        out.chars(prefix)
        known.append(prefix)

    def get_ns_prefix(self, inp, uri):
        known = self.prefixes[uri]
        number = inp.bits(width(len(known) + 1))
        if number:
            return known[number - 1]
        prefix = inp.chars(inp.uint())
        known.append(prefix)
        return prefix

    # Values (§7.3.3)

    def put_value(self, out, name, text, charset=None):
        """A value of `name`: a number when it was seen before."""
        mine = self.local_values.get(name, [])
        if text in mine:
            out.uint(0)
            out.bits(mine.index(text), width(len(mine)))
        elif text in self.numbers:
            out.uint(1)
            out.bits(self.numbers[text], width(len(self.values)))
        else:
            out.uint(len(text) + 2)
            if charset is None:
                out.chars(text)
            else:
                put_restricted(out, text, charset)
            self.add_value(name, text)

    def get_value(self, inp, name, charset=None):
        length = inp.uint()
        if length == 0:
            mine = self.local_values[name]
            return mine[inp.bits(width(len(mine)))]
        if length == 1:
            return self.values[inp.bits(width(len(self.values)))][1]
        if charset is None:
            text = inp.chars(length - 2)
        else:
            text = get_restricted(inp, length - 2, charset)
        self.add_value(name, text)
        return text

    def add_value(self, name, text):
        if not text or self.capacity == 0:
            return
        if self.max_length is not None and len(text) > self.max_length:
            return
        mine = self.local_values.setdefault(name, [])
        if self.next == self.capacity:
            self.next = 0
        if self.next < len(self.values):
            # Full: the oldest value goes, and its local number stays unused.
            old_name, old = self.values[self.next]
            old_values = self.local_values[old_name]
            old_values[old_values.index(old)] = None
            del self.numbers[old]
            self.values[self.next] = (name, text)
        else:
            self.values.append((name, text))
        self.numbers[text] = self.next
        self.next += 1
        mine.append(text)


# Appendix D
NO_SCHEMA = [
    ("", []),
    (XML, ["base", "id", "lang", "space"]),
    (XSI, ["nil", "type"]),
]
SCHEMA = [*NO_SCHEMA, (XSD, XSD_TYPES)]


def put_restricted(out, text, charset):
    """Characters as numbers in a restricted character set (§7.1.10.1)."""
    n = width(len(charset) + 1)
    for c in text:
        if c in charset:
            out.bits(charset.index(c), n)
        else:
            out.bits(len(charset), n)
            out.uint(ord(c))


def get_restricted(inp, count, charset):
    n = width(len(charset) + 1)
    text = []
    for _ in range(count):
        number = inp.bits(n)
        text.append(charset[number] if number < len(charset)
                    else chr(inp.uint()))
    return "".join(text)
