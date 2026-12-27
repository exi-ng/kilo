"""Names and events."""

from typing import NamedTuple

SPACE = " \t\n\r"
XML = "http://www.w3.org/XML/1998/namespace"
XSI = "http://www.w3.org/2001/XMLSchema-instance"
XSD = "http://www.w3.org/2001/XMLSchema"


class QName(NamedTuple):
    uri: str
    local: str


class QValue(NamedTuple):
    """The value of xsi:type: a name, and the prefix it was written with."""

    name: QName
    prefix: str | None = None


class Event(NamedTuple):
    """One EXI event.

    ==== ================== ===================================== ==========
    kind name               value                                 prefix
    ==== ================== ===================================== ==========
    SE   element                                                  prefix
    AT   attribute          text; `QValue` for xsi:type           prefix
    NS   ``QName(uri, "")`` whether it is the element's own       prefix
    CH                      text
    CM                      text
    PI   ``QName("", t)``   text
    ==== ================== ===================================== ==========

    EE, SD and ED have no fields.
    """

    kind: str
    name: QName | None = None
    value: object = None
    prefix: str | None = None


XSI_TYPE = QName(XSI, "type")
XSI_NIL = QName(XSI, "nil")

# In number order: the numbers of the built-in types too.
XSD_TYPES = """
    ENTITIES ENTITY ID IDREF IDREFS NCName NMTOKEN NMTOKENS NOTATION Name
    QName anySimpleType anyType anyURI base64Binary boolean byte date dateTime
    decimal double duration float gDay gMonth gMonthDay gYear gYearMonth
    hexBinary int integer language long negativeInteger nonNegativeInteger
    nonPositiveInteger normalizedString positiveInteger short string time
    token unsignedByte unsignedInt unsignedLong unsignedShort
""".split()
