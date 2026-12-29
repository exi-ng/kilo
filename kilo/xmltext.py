"""XML text to events, and back."""

import re
from xml.parsers import expat
from xml.sax.saxutils import escape, quoteattr

from .options import Unsupported
from .names import SPACE, XML, XSD, XSI, XSI_TYPE, Event, QName, QValue

# Prefixes for names that arrive without one.
KNOWN = {
    XML: "xml", XSI: "xsi", XSD: "xs", "http://www.w3.org/1999/xlink": "xlink",
    "http://www.inkscape.org/namespaces/inkscape": "inkscape",
    "http://sodipodi.sourceforge.net/DTD/sodipodi-0.dtd": "sodipodi",
}


class Events(list):
    """An XML event list that remembers its XML declaration."""

    def __init__(self, events, xml11):
        super().__init__(events)
        self.xml11 = xml11


_RESTRICTED = re.compile(r"[\x01-\x08\x0b\x0c\x0e-\x1f\x7f-\x84\x86-\x9f]")
_REFERENCE = re.compile(r"&#(x[0-9a-fA-F]+|[0-9]+);")
_VERSION = re.compile(r"""<\?xml\s+version\s*=\s*(['"])([^'"]+)\1""")
_MARKUP = re.compile(r"""<!--.*?-->|<!\[CDATA\[.*?\]\]>|<\?.*?\?>|<!DOCTYPE|"""
                     r"""<(?:[^<>"']|"[^"]*"|'[^']*')*>|&#(?:x[\da-fA-F]+|\d+);""", re.S)
_ATTRIBUTE = re.compile(r"""([^\x20\t\r\n=]+)([ \t\r\n]*=[ \t\r\n]*)(['"])(.*?)\3""", re.S)


# XML 1.1 §2.3. Expat's name tables predate supplementary name characters.
_START = (r"A-Z_a-z\xc0-\xd6\xd8-\xf6\xf8-\u02ff\u0370-\u037d\u037f-\u1fff"
          r"\u200c-\u200d\u2070-\u218f\u2c00-\u2fef\u3001-\ud7ff"
          r"\uf900-\ufdcf\ufdf0-\ufffd\U00010000-\U000effff")
_NAME = re.compile(fr"[{_START}][{_START}0-9.\-\xb7\u0300-\u036f\u203f-\u2040]*")


def _number(m):
    raw = m[1]
    value = int(raw.lstrip("x").lstrip("0") or "0", 16 if raw.startswith("x") else 10)
    if value > 0x10ffff:
        raise ValueError("XML character reference out of range")
    return value


def _version(octets):
    if isinstance(octets, str):
        text = octets.removeprefix("\ufeff")
    elif octets.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = octets.decode("utf-16")
    elif octets.startswith((b"\x00<", b"<\x00")):
        text = octets.decode("utf-16-be" if octets[0] == 0 else "utf-16-le")
    else:
        raw = octets.removeprefix(b"\xef\xbb\xbf")
        if not raw.startswith(b"<?xml"):
            return None
        decl = raw.partition(b"?>")[0].decode("ascii", "replace")
        match = _VERSION.match(decl)
        if not match or match[2] == "1.0":
            return None
        if match[2] != "1.1":
            raise ValueError("unsupported XML version")
        encoding = re.search(r"""encoding\s*=\s*['"]([\w.-]+)""", decl)
        try:
            text = raw.decode(encoding[1] if encoding else "utf-8")
        except LookupError as error:
            raise ValueError("unknown XML encoding") from error
    match = _VERSION.match(text)
    if match and match[2] not in ("1.0", "1.1"):
        raise ValueError("unsupported XML version")
    return text if match and match[2] == "1.1" else None


def _xml11(text):
    """Adapt 1.1 literals to Expat. References in CDATA, comments and PIs stay literal."""
    if _RESTRICTED.search(text):
        raise ValueError("literal restricted XML 1.1 character")
    text = re.sub(r"\r[\n\x85]?|[\x85\u2028]", "\n", text)
    # Use temporary characters absent both literally and by reference.
    used = set(text)
    used.update(chr(_number(m)) for m in _REFERENCE.finditer(text))
    free = (chr(i) for i in range(0xe000, 0x110000)
            if i not in (0xfffe, 0xffff) and chr(i) not in used)
    undeclared = next(free)
    controls = {}
    names = {}
    marker = "_q"
    while marker in text:
        marker += "_"

    def rename(name):
        parts = name.split(":")
        for i, part in enumerate(parts):
            if not part.isascii():
                if not _NAME.fullmatch(part):
                    raise ValueError("invalid XML name")
                key = marker + part.encode().hex()
                names[key] = part
                parts[i] = key
        return ":".join(parts)

    def reference(m):
        n = _number(m)
        if 0 < n < 32 and n not in (9, 10, 13):
            if n not in controls:
                controls[n] = next(free)
            return controls[n]
        return m[0]

    def attribute(m):
        name, equals, quote, value = m.groups()
        if name.startswith("xmlns:") and not value:
            value = undeclared
        return rename(name) + equals + quote + _REFERENCE.sub(reference, value) + quote

    def token(m):
        part = m[0]
        if part == "<!DOCTYPE":
            raise Unsupported("XML 1.1 DTDs")
        if part.startswith("<!"):
            return part
        if part.startswith("<?"):
            return re.sub(r"^<\?([^ \t\r\n?]+)", lambda m: "<?" + rename(m[1]), part)
        if part.startswith("&#"):
            return _REFERENCE.sub(reference, part)
        part = re.sub(r"^(</?)([^ \t\r\n/>]+)", lambda m: m[1] + rename(m[2]), part)
        return _ATTRIBUTE.sub(attribute, part)

    adapted = _MARKUP.sub(token, text)
    return adapted, {ord(v): chr(k) for k, v in controls.items()}, undeclared, names


def read_xml(octets, *, trim=False, comments=False, pis=False):
    """The events of an XML document.

    `trim` leaves out white space beside elements. Document type
    declarations are read and not reported.
    """
    reader = _Reader(comments, pis)
    source = _version(octets)
    if source is not None:
        octets, reader.controls, reader.undeclared, reader.names = _xml11(source)
    reader.parser.Parse(octets, True)
    events = trimmed(reader.events) if trim else reader.events
    return Events(events, source is not None)


def trimmed(events):
    """`events` without the white space beside elements."""
    kept = []
    for i, e in enumerate(events):
        if (e.kind == "CH" and not e.value.strip(SPACE)
                and not (_starts(events, i) and events[i + 1].kind == "EE")):
            continue
        kept.append(e)
    return kept


def _starts(events, i):
    """Whether event `i` is the first in its element's content."""
    i -= 1
    while events[i].kind in ("AT", "NS"):
        i -= 1
    return events[i].kind == "SE"


class _Reader:
    def __init__(self, comments, pis):
        self.names = {}
        self.controls = {}
        self.undeclared = None
        self.events = []
        self.text = []
        self.declared = []  # of the start tag to come
        self.scopes = [{"xml": XML, "": ""}]
        p = self.parser = expat.ParserCreate(namespace_separator=" ")
        p.namespace_prefixes = True
        p.ordered_attributes = True
        p.StartNamespaceDeclHandler = self.declare
        p.StartElementHandler = self.start
        p.EndElementHandler = self.end
        p.CharacterDataHandler = self.text.append
        if comments:
            p.CommentHandler = lambda text: self.add("CM", value=text)
        if pis:
            p.ProcessingInstructionHandler = (
                lambda target, data: self.add("PI", QName("", self.names.get(target, target)), data))

    def add(self, *fields, **more):
        if self.text:
            text = "".join(self.text).translate(self.controls)
            self.text.clear()
            if len(self.scopes) > 1:
                self.events.append(Event("CH", value=text))
        self.events.append(Event(*fields, **more))

    def declare(self, prefix, uri):
        if uri and uri.translate(self.controls) != uri:
            raise ValueError("control character in namespace URI")
        if uri and uri == self.undeclared:
            uri = ""
        self.declared.append((self.names.get(prefix, prefix) or "", uri or ""))

    def start(self, tag, attributes):
        name, prefix = _split(tag, self.names)
        if name.uri == self.undeclared:
            raise ValueError("undeclared element prefix")
        self.add("SE", name, prefix=prefix)
        for p, uri in self.declared:
            self.add("NS", QName(uri, ""), p == prefix, p)
        self.scopes.append({**self.scopes[-1], **dict(self.declared)})
        self.declared = []
        for tag, value in zip(attributes[::2], attributes[1::2]):
            name, prefix = _split(tag, self.names)
            if name.uri == self.undeclared:
                raise ValueError("undeclared attribute prefix")
            value = value.translate(self.controls)
            if name == XSI_TYPE:
                text = value.strip(SPACE)
                p, _, local = text.rpartition(":")
                uri = self.scopes[-1].get(p)
                # With an undeclared prefix, all of it is the local name (§8.4.3).
                value = QValue(QName("", text), "") if uri is None else \
                    QValue(QName(uri, local), p)
            self.add("AT", name, value, prefix)

    def end(self, tag):
        self.add("EE")
        self.scopes.pop()


def _split(tag, names):
    """expat's `uri local prefix`, `uri local` or `local`."""
    parts = tag.split(" ")
    if len(parts) == 1:
        return QName("", names.get(tag, tag)), ""
    prefix = parts[2] if len(parts) > 2 else ""
    return QName(parts[0], names.get(parts[1], parts[1])), names.get(prefix, prefix)


def write_xml(events, *, xml11=None):
    """XML text. Names whose prefix the stream left out get one."""
    if xml11 is None:
        xml11 = getattr(events, "xml11", False)
    events = list(events)
    for e in events:
        if not xml11 and e.kind == "NS" and e.prefix and not e.name.uri:
            raise ValueError("prefix undeclaration requires XML 1.1")
        if xml11 and e.kind in ("PI", "CM") and (
                _RESTRICTED.search(e.value) or "\x85" in e.value or "\u2028" in e.value):
            raise ValueError("character cannot be escaped in comment or PI")
    text = "".join(_Writer(events).write())
    if re.search(r"[\x00\ud800-\udfff\ufffe\uffff]", text):
        raise ValueError("invalid XML character")
    if xml11:
        text = re.sub(r"[\x01-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u2028]",
                      lambda m: f"&#x{ord(m[0]):X};", text)
        return '<?xml version="1.1"?>\n' + text + "\n"
    if re.search(r"[\x01-\x08\x0b\x0c\x0e-\x1f]", text):
        raise ValueError("character requires XML 1.1")
    return text + "\n"


class _Writer:
    def __init__(self, events):
        self.events = events
        self.scopes = []  # prefix -> URI
        self.tags = []

    def write(self):
        events, i = self.events, 0
        while i < len(events):
            e = events[i]
            i += 1
            match e.kind:
                case "SE":
                    end = i
                    while events[end].kind in ("AT", "NS"):
                        end += 1
                    empty = events[end].kind == "EE"
                    yield self.start(e, events[i:end], empty)
                    i = end + empty
                case "EE":
                    yield f"</{self.tags.pop()}>"
                    self.scopes.pop()
                case "CH":
                    yield escape(e.value, {"\r": "&#13;"})
                case "CM":
                    yield f"<!--{e.value}-->"
                case "PI":
                    yield f"<?{e.name.local} {e.value}?>"

    def start(self, element, rest, empty):
        outer = self.scopes[-1] if self.scopes else {"xml": XML, "": ""}
        scope = dict(outer)
        attributes = [e for e in rest if e.kind == "AT"]
        for e in rest:
            if e.kind == "NS":
                scope[e.prefix] = e.name.uri
                if e.value:
                    element = element._replace(prefix=e.prefix)
        if not self.scopes:
            # Once at the top is shorter than on each element.
            for e in self.events:
                if e.kind == "AT" and e.prefix is None and e.name.uri:
                    self.prefix(scope, e.name.uri)
        uri, local = element.name
        prefix = element.prefix
        if prefix is None or scope.get(prefix) != uri:
            prefix = prefix or ""
            scope[prefix] = uri
        tag = f"{prefix}:{local}" if prefix else local
        out = []
        for e in attributes:
            value = e.value
            if isinstance(value, QValue):
                p = self.prefix(scope, value.name.uri, value.prefix)
                value = f"{p}:{value.name.local}" if p else value.name.local
            p = self.prefix(scope, e.name.uri, e.prefix) if e.name.uri else ""
            out.append(f" {p}:{e.name.local}=" if p else f" {e.name.local}=")
            out.append(quoteattr(
                value, {"\n": "&#10;", "\r": "&#13;", "\t": "&#9;"}))
        new = [f" xmlns:{p}={quoteattr(u)}" if p else f" xmlns={quoteattr(u)}"
               for p, u in scope.items() if outer.get(p) != u]
        if not empty:
            self.scopes.append(scope)
            self.tags.append(tag)
        return f"<{tag}{''.join(new + out)}{'/' * empty}>"

    def prefix(self, scope, uri, wanted=None):
        """A prefix for `uri`, declared in `scope` when it is not yet."""
        if wanted and scope.get(wanted) == uri:
            return wanted
        if not uri:
            return ""
        for p, u in scope.items():
            if p and u == uri:
                return p
        p = wanted or KNOWN.get(uri)
        n = 1
        while not p or p in scope:
            p = f"ns{n}"
            n += 1
        scope[p] = uri
        return p
