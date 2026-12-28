# Kilo

An EXI 2 encoder and decoder in pure Python, for the exi-ng team to try ideas with. It
is an experiment, not a product: the format changes whenever we learn something, and
speed is measured elsewhere.

The codec needs only Python 3.11 or later and is tested on 3.14.
The optional [XMPP connection client](XMPP.md) uses aiohttp to try the
experimental binary WebSocket subprotocol `xmpp-exi2`.

```sh
python3 -m kilo encode drawing.svg -o drawing.exi    # learns a grammar and sends it
python3 -m kilo decode drawing.exi                   # needs only the file
python3 -m kilo info drawing.exi                     # what the octets went to
python3 -m kilo grammar drawing.exi                  # the grammar in it, as XML
python3 -m unittest discover tests
```

`encode --help` lists the rest. `--trim` leaves out indentation, and `-g` takes a
grammar from an `.exig` file or an EXIG document in place of learning one.

## XML and XSD versions

The two versions are independent per document and default to 1.0. Kilo reads
the XML declaration. Select XSD 1.1 with `--xsd11` or `Options(xsd11=True)`.

```sh
python3 -m kilo encode --xsd11 input.xml -o output.exi
python3 -m kilo decode output.exi
```

```python
from kilo import Options, decode, encode, read_xml, write_xml
from kilo.learn import learn

events = read_xml(b'<?xml version="1.1"?><v>&#8;</v>')
data = encode(events, learn(events), Options(xsd11=True))
print(write_xml(decode(data)))
```

`read_xml`, `decode` and the preview reader's `doc.events` carry the XML version.
When building events by hand or copying them to a plain list, pass
`Options(xml11=True)` when encoding and `xml11=True` to `write_xml` when
serializing. XML 1.1 handles restricted character references, line endings,
supplementary names and prefix undeclarations. Use `prefixes=True` to retain
namespace declarations. XML 1.1 DTDs are unsupported.

XSD 1.1 changes the handling of year zero, signed floating-point zero and
`+INF`. The built-in types available through `xsi:type` include
`dateTimeStamp`, `yearMonthDuration` and `dayTimeDuration`. A single-document
EXIG 2 grammar can declare these directly in `simpleTypes`. The timestamp
requires a timezone and durations use the EXI string representation.
Use strict schema-informed encoding to reject values outside the declared
datatype. Loose encoding can fall back to strings. Schema-less grammar 0 in
the connection preview has no XSD type declarations.

These are experimental Kilo wire choices. The preview uses its `preserve/xml11`
option. Other version flags use the options metadata wildcard with namespace
`urn:exi-ng:kilo:versions`. The XSD 1.1 flag selects the extended EXIG 2
grammar and reserves mantissa 0 with exponent -1 for negative zero.
Existing EXI 1 files and the default EXI 2 event codes are unchanged.

## Header and item bits

Octets below are hexadecimal. Bit 7 goes first. [kilo/header.py](kilo/header.py)
defines the fields shared by the codec and the XMPP client.

```text
              EXI header                     Preview document item
bit    7  6  5  4  3  2  1  0              7  6  5  4  3  2  1  0
     +--+--+--+--+-----------+           +--+--+--+--+--+--+--+--+
     | 1  0| O| P| version−1 |           | 0  0  0  1  0  0| L| O|
     +--+--+--+--+-----------+           +--+--+--+--+--+--+--+--+
```

The first two bits mark EXI. Header O announces stream options and P marks
a preview. The low four bits suffice for versions 1 and 2. In EXI 1 a field
of four ones signals a continuation. Kilo rejects unsupported versions.

| Header | Fields | What follows in Kilo today |
|---|---|---|
| `80` | `EXI` | EXI 1 body |
| `A0` | `EXI \| OPTIONS` | Options, EXI 1 body |
| `81` | `EXI \| VERSION_2` | Grammar, one document |
| `A1` | `EXI \| OPTIONS \| VERSION_2` | Options, grammar, one document |
| `91` | `EXI \| PREVIEW \| VERSION_2` | Zero or more preview items |

In a preview document item, L announces a length and O announces options
for this document alone. The length counts all following octets of the
item, including any options and padding.

| Item | Fields | What follows |
|---|---|---|
| `10` | `DOCUMENT` | Body |
| `11` | `DOCUMENT \| ITEM_OPTIONS` | Options, body |
| `12` | `DOCUMENT \| LENGTH` | Length, body |
| `13` | `DOCUMENT \| LENGTH \| ITEM_OPTIONS` | Length, options, body |

Other preview items are padding (`00`), grammar by digest (`01`), inline
grammar (`02`) and skippable items with a length (`80`–`FF`). Readers
reject all remaining item tags.

## EXI 2 connection preview (91)

Use one writer and one reader per direction. Each grammar takes the next number
starting at 1. Number 0 means schema-less. A document can switch grammars at an
element wildcard and resume the enclosing grammar after that element. Only the
grammar registry survives between documents.

This example uses the small XMPP schemas in `tests/preview`.

```python
from pathlib import Path
from kilo import Options, read_xml, write_xml
from kilo.names import QName
from kilo.preview import StreamReader, StreamWriter

wire = bytearray()
writer = StreamWriter(wire.extend)
fixtures = Path("tests/preview")
client = writer.grammar((fixtures / "client.exig").read_bytes())
receipts = writer.grammar((fixtures / "receipts.exig").read_bytes())
extensions = {QName("urn:xmpp:receipts", "request"): receipts}
for text in ("Hello", "Goodbye"):
    stanza = (f'<message xmlns="jabber:client"><body>{text}</body>'
              '<request xmlns="urn:xmpp:receipts"/></message>')
    writer.document(read_xml(stanza.encode()), client, Options(strict=True),
                    extensions=extensions)

reader = StreamReader()
for doc in reader.feed(wire):
    print(write_xml(doc.events))
reader.finish()
```

The writer calls its sink once for the version and once per item. The reader accepts
arbitrary chunks. Call `finish()` at EOF to detect truncation. Each document is
buffered in memory. Use `length=False` to omit its length or `Options(fragment=True)`
for a sequence of elements. Fragment declarations with conflicting types or
nillability for one name are unsupported.

Use `writer.grammar(data, by_digest=True)` with a reader cache mapping raw SHA-256
digests to EXIG file bytes. A missing grammar raises `Unsupported` on use. With
`StreamReader(cache, skip_missing=True)` a length-delimited document using a
missing grammar is skipped. No grammars are fetched over the network.

The preview uses EXI 1 .exig files and supports bit-packed and byte-aligned bodies.
It doesn't negotiate a WebSocket subprotocol. The CLI and the original single-document
API still use the format below.

## Single-document EXI 2 (81 or A1)

| Part | What it is |
|---|---|
| Header | As in EXI 1.0, with version 2: `81`, or `A1` and the options document |
| Grammar | An EXIG document, strict, in grammar 0 |
| Document | As in EXI 1.0, schema-informed, with that grammar |

Everything is bit-packed. Grammar 0 is the grammar of EXIG documents, and every reader has
it: [exig-2.xml](kilo/grammars/exig-2.xml), from [exig-2.xsd](schemas/exig-2.xsd).
A document without a grammar of its own sends an empty one, which takes 3 octets.

## Typed text

EXIG 2 adds two simple types to EXIG 1:

- **`number`**: a sign, how many decimal places, and all the digits as one Unsigned
  Integer. `2105.42` is 210542 with 2 places.
- **`pieces`**: a value as a run of pieces. It has states, as an element does, and each
  says what may come next: a fixed text, a value of a simple type, or the end. Only the
  choice that is left is written.

After `M` a path needs two numbers. A grammar that says so spends no bits on it:

```xml
<state><text next="1">M </text></state>
<state><piece type="46" next="2"/></state>
<state><piece type="46" next="3"/></state>
```

Text is exact. A number keeps its value and not its spelling, so `.5` comes back as
`0.5`. One space between two numbers is never written. The writer refuses a value whose
numbers would run together: `1.0.5` would come back as `10.5`.

There is never a choice of how to take a text to pieces. A state has each fixed text
once at most, one number type, one other type and one end, and a fixed text goes before
a type that would take it too. A grammar that breaks this is refused.

The learner takes numbers this freely only in the SVG attributes listed in
[learn.py](kilo/learn.py). Everywhere else a number has to come back as it was spelled,
so an id such as `p007` is safe.

### Sizes

180 SVG files from the icons and drawings of one desktop, picked at random within each
size, none over 250 KB, 2.8 MB in all. Each has its own learned grammar in it, and no compression.
Indentation is left out of the EXI files and counted in the text. All figures are shares
of the text.

| Files | Strings only | Typed text | of which grammar | gzip, to compare |
|---|---|---|---|---|
| Under 3 KB (100) | 87% | 67% | 23% | 48% |
| 3 to 40 KB (60) | 63% | 41% | 13% | 28% |
| Over 40 KB (20) | 56% | 37% | 2% | 23% |
| All | 58% | 39% | 4% | 25% |

## Single-document format decisions

Settled: EXI 2 readers read EXI 1; the grammar comes first in the stream; grammar 0 is
built in; `schemaId` becomes `grammarId`; no `$EXI` cookie; text may be typed.

Kilo had to choose something for these, and each is open:

- The grammar and the document each start at an octet, at a cost of up to 7 bits each.
  The grammar can then be hashed, kept or cut out without decoding it.
- Typed text is one value with states of its own, not several CH events. The same type
  then does for text and for attributes.
- A number is a sign, places and an Unsigned Integer: 16 to 25 bits for the numbers in
  these paths. A length and just the digits' bits took about 5% less.
- A stream with a `grammarId` is refused, as whether a file may name a grammar in place
  of carrying it is not decided.

## What it leaves out

Self-contained elements, DTDs and entity references, datatype representation
maps, compression and full XSD validation (including assertions and type
alternatives). It has no limits against hostile
input, so do not give it files from strangers.

It has no XSD compiler either. `exi compile` in
[cor-dance/exi](https://github.com/cor-dance/exi) makes `.exig` files, which Kilo reads,
and [tools/grammars.sh](tools/grammars.sh) uses it for Kilo's own grammars.

## The code

| File | What it holds |
|---|---|
| `bits.py` | Bits and Unsigned Integers |
| `tables.py` | String tables |
| `datatypes.py` | EXI 1.0's datatypes |
| `pieces.py` | Typed text |
| `grammar.py` | Grammars and event codes |
| `exig.py` | EXIG documents to grammars |
| `options.py` | The options of a stream |
| `codec.py` | Events to EXI bodies and back |
| `stream.py` | Single-document streams |
| `preview.py` | Connection streams and numbered grammars |
| `xmltext.py` | XML text to events and back |
| `learn.py` | A grammar from one document |

Every grammar is data, the options document's too: XML files in `kilo/grammars`.

## The tests

The cases are files, so any implementation can use them. `tests/exi1` has 54 streams
from EXIficient 1.0.7: Kilo reads them all and writes 52 with the same octets. The other
two are where EXIficient departs from EXI 1.0. `tests/exi2` records what Kilo writes
today. It has nothing to check it against yet; a second implementation would change that.

## License

`MIT OR Apache-2.0`, at your option: see [LICENSE-MIT](LICENSE-MIT) and
[LICENSE-APACHE](LICENSE-APACHE).
