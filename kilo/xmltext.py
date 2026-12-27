"""XML text to events, and back."""

from xml.parsers import expat
from xml.sax.saxutils import escape, quoteattr

from .names import XML, XSD, XSI, XSI_TYPE, Event, QName, QValue

SPACE = " \t\n\r"
# Prefixes for names that arrive without one.
KNOWN = {
    XML: "xml", XSI: "xsi", XSD: "xs", "http://www.w3.org/1999/xlink": "xlink",
    "http://www.inkscape.org/namespaces/inkscape": "inkscape",
    "http://sodipodi.sourceforge.net/DTD/sodipodi-0.dtd": "sodipodi",
}


def read_xml(octets, *, trim=False, comments=False, pis=False):
    """The events of an XML document.

    `trim` leaves out white space beside elements. Document type
    declarations are read and not reported.
    """
    reader = _Reader(comments, pis)
    reader.parser.Parse(octets, True)
    return trimmed(reader.events) if trim else reader.events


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
                lambda target, data: self.add("PI", QName("", target), data))

    def add(self, *fields, **more):
        if self.text:
            text = "".join(self.text)
            self.text.clear()
            if len(self.scopes) > 1:
                self.events.append(Event("CH", value=text))
        self.events.append(Event(*fields, **more))

    def declare(self, prefix, uri):
        self.declared.append((prefix or "", uri or ""))

    def start(self, tag, attributes):
        name, prefix = _split(tag)
        self.add("SE", name, prefix=prefix)
        for p, uri in self.declared:
            self.add("NS", QName(uri, ""), p == prefix, p)
        self.scopes.append({**self.scopes[-1], **dict(self.declared)})
        self.declared = []
        for tag, value in zip(attributes[::2], attributes[1::2]):
            name, prefix = _split(tag)
            if name == XSI_TYPE:
                p, _, local = value.strip(SPACE).rpartition(":")
                value = QValue(QName(self.scopes[-1].get(p, ""), local), p)
            self.add("AT", name, value, prefix)

    def end(self, tag):
        self.add("EE")
        self.scopes.pop()


def _split(tag):
    """expat's `uri local prefix`, `uri local` or `local`."""
    parts = tag.split(" ")
    if len(parts) == 1:
        return QName("", tag), ""
    return QName(*parts[:2]), parts[2] if len(parts) > 2 else ""


def write_xml(events):
    """XML text. Names whose prefix the stream left out get one."""
    events = list(events)
    return "".join(_Writer(events).write()) + "\n"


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
