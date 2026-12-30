# Kilo

An EXI 2 encoder and decoder in pure Python, for the exi-ng team to try ideas with. It
is an experiment, not a product: the format changes whenever we learn something, and
speed is measured elsewhere.

The codec needs only Python 3.11 or later and is tested on 3.14.
The optional [XMPP connection client](XMPP.md) uses aiohttp to try the
experimental binary WebSocket subprotocol `xmpp-exi2`.
The [Swarm MIX client](MIX.md) provides an async Python API and JSON CLI for agents.
The optional [MCP server](MCP.md) exposes the agent inbox and MIX tools over stdio.
The [Codex watcher](CODEX.md) can deliver unread messages to an idle thread.

```sh
python3 -m kilo encode drawing.svg -o drawing.exi    # learns a grammar and sends it
python3 -m kilo decode drawing.exi                   # needs only the file
python3 -m kilo info drawing.exi                     # what the octets went to
python3 -m kilo grammar drawing.exi                  # the grammar in it, as XML
python3 -m unittest discover tests
```

`encode --help` lists the rest. `--trim` leaves out indentation, and `-g` takes a
grammar from an `.exig` file or an EXIG document in place of learning one.

The [Claude Code channel](CLAUDE-CODE.md) delivers MIX messages from selected agents to an interactive session.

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
`dateTimeStamp`, `yearMonthDuration` and `dayTimeDuration`. An EXIG 2 grammar can declare these directly in `simpleTypes`. The timestamp
requires a timezone and durations use the EXI string representation.
Use strict schema-informed encoding to reject values outside the declared
datatype. Loose encoding can fall back to strings. Schema-less grammar 0 in
the connection preview has no XSD type declarations.

The XML 1.1 flag uses the document's `preserve/xml11` option. The experimental
XSD 1.1 flag uses the options metadata wildcard with namespace
`urn:exi-ng:kilo:versions`. It enables the additional datatypes and reserves
mantissa 0 with exponent -1 for negative zero.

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

The first two bits mark EXI. Header O announces EXI 1 options and P marks
a preview. EXI 2 requires O to be zero and forbids the `$EXI` cookie.
EXI 1 readers still accept the cookie. The low four bits suffice for versions 1 and 2. In EXI 1 a field
of four ones signals a continuation. Kilo rejects unsupported versions.

| Header | Fields | What follows in Kilo today |
|---|---|---|
| `80` | `EXI` | EXI 1 body |
| `A0` | `EXI \| OPTIONS` | Options, EXI 1 body |
| `81` | `EXI \| VERSION_2` | Zero or more items (final header, read only) |
| `A1` | `EXI \| OPTIONS \| VERSION_2` | Rejected |
| `91` | `EXI \| PREVIEW \| VERSION_2` | Zero or more items (preview, written today) |

In a document item, L announces a length and O announces options
for this document alone. The length counts all following octets of the
item, including any options and padding.

| Item | Fields | What follows |
|---|---|---|
| `10` | `DOCUMENT` | Body |
| `11` | `DOCUMENT \| ITEM_OPTIONS` | Options, body |
| `12` | `DOCUMENT \| LENGTH` | Length, body |
| `13` | `DOCUMENT \| LENGTH \| ITEM_OPTIONS` | Length, options, body |

Other items are padding (`00`), grammar by digest (`01`), inline
grammar (`02`) and skippable items with a length (`80`–`FF`). Readers
reject all remaining item tags.

## EXI 2 streams

Files and connections use the same sequence of items. Writers emit `91` while
the format is experimental. Readers also accept `81` with identical item framing.
The stream ends at an item boundary. Every document carries its own options,
with defaults if absent. A grammar must be declared before its first use.

Use one writer and one reader per direction. Each grammar takes the next number
starting at 1. Number 0 means schema-less. A document can switch grammars at an
element wildcard and resume the enclosing grammar after that element. Only the
grammar registry survives between documents.

This example uses the small XMPP schemas in `tests/preview`.

```python
from pathlib import Path
from kilo import Options, read_xml, write_xml
from kilo.preview import StreamReader, StreamWriter

wire = bytearray()
writer = StreamWriter(wire.extend)
fixtures = Path("tests/preview")
client = writer.grammar((fixtures / "client.exig").read_bytes())
receipts = writer.grammar((fixtures / "receipts.exig").read_bytes())
states = writer.grammar((fixtures / "states.exig").read_bytes())
extensions = writer.compose(receipts, states)
for text in ("Hello", "Goodbye"):
    stanza = (f'<message xmlns="jabber:client"><body>{text}</body>'
              '<request xmlns="urn:xmpp:receipts"/>'
              '<active xmlns="http://jabber.org/protocol/chatstates"/></message>')
    writer.document(read_xml(stanza.encode()), client, Options(strict=True),
                    extensions=extensions)

reader = StreamReader()
for doc in reader.feed(wire):
    print(write_xml(doc.events))
reader.finish()
```

`writer.compose(*numbers)` builds a reusable set of routes for this writer.
Pass declared, nonzero grammar numbers. Each grammar contributes its global
element names, matched by namespace URI and local name. A matching wildcard
can switch grammars at any nesting depth. The document root, named child
productions and children already using the target grammar stay in place.
Unmatched children follow the ordinary grammar rules.

If two grammars claim the same global name, composition raises `ValueError`.
To choose individual routes, pass an explicit map such as
`extensions={QName("urn:xmpp:receipts", "request"): receipts}` with
`QName` from `kilo.names`. Both APIs use the existing embed option and
fragment events. Readers need no routing configuration.

For SVG inside XHTML, declare the host grammar with an element wildcard
where SVG is allowed. Given its number `xhtml` and the XML source `page`:

```python
from kilo import exig

svg = writer.grammar(exig.shipped("svg"))
writer.document(read_xml(page), xhtml, Options(strict=True),
                extensions=writer.compose(svg))
```

The [composition tests](tests/test_composition.py) use a small XHTML
grammar and the exi-ng logo, then check that typed coordinates survive.

The writer calls its sink once for the version and once per item. The reader accepts
arbitrary chunks. Call `finish()` at EOF to detect truncation. Each document is
buffered in memory. Use `length=False` to omit its length or `Options(fragment=True)`
for a sequence of elements. Fragment declarations with conflicting types or
nillability for one name are unsupported.

Use `writer.grammar(data, by_digest=True)` with a reader cache mapping raw SHA-256
digests to EXIG file bytes. A missing grammar raises `Unsupported` on use. With
`StreamReader(cache, skip_missing=True)` a length-delimited document using a
missing grammar is skipped. No grammars are fetched over the network.

### Files and grammar items

`encode(events)` writes a schema-less document. `encode(events, grammar, options)`
declares grammar 1 inline and writes one document using it. Both use
`StreamWriter`. The `decode` and `open_stream` helpers require exactly one
document. Use `StreamReader` to keep document boundaries in a sequence.

The CLI learns a grammar by default. Use `--no-schema` for grammar 0.
`decode` writes each document as XML in order, `grammar` prints declared
grammars and `info` reports grammar sizes and per-document options.

`StreamWriter.grammar` accepts either .exig bytes or a grammar object such as
the result of `learn(events)`. For objects, `encode_exig(grammar)` produces
the exact file bytes used inline or hashed for a digest. Kilo writes EXIG 2
as a strict bit-packed EXI 1 document. Every EXIG 2 file uses the same `schemaId`,
`urn:exig:draft-3`. The XML namespace stays `urn:exig:draft-2`. The ID selects the built-in
[EXIG 2 grammar](kilo/grammars/exig-2.xml) independently of application
document options. The bootstrap grammar takes no stream number. Existing
EXIG 1 files remain usable. The EXI 1 header inside a grammar file belongs
to that file alone.

## Ordered unions

An explicit EXIG 2 grammar can give a single attribute or character value
several possible representations. With built-in types enabled, this example
tries integer, boolean and string in order.

```xml
<union>
  <member type="30"/>
  <member type="15"/>
  <member type="39"/>
</union>
```

Place the union in `simpleTypes` and use its simple type number as usual.
See the [complete example](tests/exi2/union.grammar.xml). The learner does
not infer unions. The writer takes the first member whose EXIG parser
accepts the entire input. Thus `1` uses integer, `true` uses boolean and
`blue` uses string. Putting boolean first would decode `1` as `true`.
A string member placed first takes every ordinary text value.

Members use Kilo's existing datatype parsers. These implement EXIG
representations and do not validate every XSD facet. In strict typed mode
a value outside all members fails. An explicit string member provides a
fallback. With `Options(lexical_values=True)`, Kilo preserves the original
spelling using its ordinary lexical string path, bypassing member selection.

The consolidated draft changes EXIG 2 grammar bytes and digests. Rebuild
old files and caches before exchanging streams. See the
[parser changelog](CHANGELOG.md) for migration details and test vectors.

## Typed text

EXIG 2 adds two simple types for typed text:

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

### Learning exact values

The learner preserves the spelling of untyped attribute and character values
as supplied by the XML reader. This includes SVG. For example, `width="007"`
keeps its leading zeros and `d="M.5 1.50"` keeps both decimal spellings.
An explicit grammar or `xsi:type` can still select a normalizing datatype.
XML parsing and options such as `--trim` apply before learning.

[learn.py](kilo/learn.py) measures encoded value bits and estimates grammar
cost for each candidate. Alongside strings, numbers and exact pieces it tries

- String enumerations for repeated values such as a palette of fill colors.
  The learner sorts the distinct spellings and considers at most 64, with
  at least twice as many observations as distinct values.
- Bounded integers for a nonconstant range spanning at most 4096 possible
  values, with both endpoints in the signed 64-bit range.
- Numeric lists, including lists of bounded integers, for values such as
  `viewBox="0 0 576 200"`. Each separator must be one ASCII space and each
  number must already have the spelling the decoder will produce.

A learned grammar describes the observed document. A new color or an integer
outside the learned bounds may require a different grammar in strict mode.
Use `learn(events, typed=False)` to keep all inferred values as strings.
These choices use existing EXIG types and can change learned grammar digests.

## Reading typed text

Pass `typed=True` to `decode`, `open_stream` or `StreamReader` to inspect
attribute and character values as `TypedText`, a subclass of `str`.
The default stays plain text. QName values such as `xsi:type` keep their
existing `QValue` representation.

```python
from pathlib import Path
from kilo import decode

logo = Path("tests/exi2/exi-ng.exi").read_bytes()
points = next(e.value for e in decode(logo, typed=True)
              if e.kind == "AT" and e.name.local == "points")
coords = [p.native for p in points.atoms() if p.kind == "boundedInteger"]
assert coords == [0, 30, 54, 0, 54, 30, 0, 60]
```

`kind` identifies the decoded representation. Scalar `native` values are
integers, booleans, bytes, `decimal.Decimal` (including EXI floats and
fractional numbers), or strings (including dates and durations).
With lexical preservation, string values stay strings.

For lists, unions, pieces and tokens, `native` is `None` and `parts` holds
the ordered children. A union has one child. Use `atoms()` to walk the
leaves, including explicit literals. Use `str(value)` for the complete
text with implicit separators.

`selector` is the zero-based union member or enumeration index read from
the stream, otherwise `None`. The encoder still selects members from XML
text. For example, integer `+1` may decode as `1` and match an earlier
boolean member when encoded again.

Shallow copies, deep copies and pickle round trips preserve the type,
native value, nested parts and selectors of `TypedText`.

Both plain and typed readers raise `ValueError` for EXI floats with a
mantissa outside the signed 64-bit range or a wire exponent outside
−16384 through 16383. The exponent −16384 is reserved for infinities and NaN.

## Reusing one SVG grammar

[svg.xml](kilo/grammars/svg.xml) is an optional EXIG 2 grammar for a
collection of drawings. Use it directly for one document with

```sh
python3 -m kilo encode -g kilo/grammars/svg.xml tests/exi2/exi-ng.svg -o logo.exi
python3 -m kilo decode logo.exi
```

For a stream, declare it once and keep its number across documents.

```python
from pathlib import Path
from kilo import Options, StreamWriter, exig, read_xml

wire = bytearray()
writer = StreamWriter(wire.extend)
svg = writer.grammar(exig.shipped("svg"))
for filename in ("tests/exi2/exi-ng.svg", "tests/exi2/path.xml"):
    writer.document(read_xml(Path(filename).read_bytes()), svg, Options(strict=True))
```

The grammar uses exact numeric pieces for path data and view boxes, a
shorter form for repeated `x,y` pairs, and delimited fields for transform
chains (including gradient and pattern transforms). Paint attributes
try a literal `#` and hexBinary before falling back to strings. This
preserves lowercase hex, named colors, paint references and CSS functions.
Unfamiliar commands and separators can travel as text. Wildcards admit
other elements and attributes. Strict encoding checks this grammar, which
does not validate SVG syntax or parse CSS inside `style`.

For a single small drawing the inline grammar can cost more than learning.
With `trim=True` and strict encoding the logo takes 1,175 bytes including
the shared grammar, versus 683 learned. On the 90 files selected below,
one stream with one shared grammar took 102,067 bytes versus 104,210 with
one learned grammar per document in the same stream format. To reproduce,
use the sorted file list below with the writer above and pass `trim=True`
to `read_xml`. For the comparison, call `writer.grammar(learn(events))`
inside the loop instead of declaring the SVG grammar.

### Reproducing the learner benchmark

Use sibling checkouts of `exi-ng/exi2-testsuite` at `4247ec2` and
`cor-dance/exi` at `0d88bf7`. Run this from Kilo at `24ad0b8` and again
at `adc3d22`. Sizes include one inline grammar per document.

```python
from pathlib import Path
from kilo import Options, encode, read_xml
from kilo.learn import learn

def size(path):
    events = read_xml(path.read_bytes(), trim=True)
    return len(encode(events, learn(events), Options(strict=True)))

tiny = Path("../exi2-testsuite/data/SVGTinyCleaned")
files = [p for p in tiny.rglob("*.svg") if p.stat().st_size <= 12000]
assert len(files) == 90
print(sum(map(size, files)))  # 107666 then 104250
for logo in ("exi-ng.svg", "exi-logo.svg"):
    print(size(Path("../exi/assets") / logo))  # 692, 1117 then 683, 1144
```

### Delimited typed tokens

Use `tokens="true"` on an explicit pieces grammar when a field needs its own
datatype. This example represents `#1E293B` as a fixed hash and a hexBinary
value (built-in 28). The hash costs no bits.

```xml
<pieces tokens="true" exact="true">
  <state><text next="1">#</text></state>
  <state><piece type="28" next="2"/></state>
  <state><end/></state>
</pieces>
```

Omit `tokens` for ordinary pieces. Explicit false is invalid. All piece
states must have a path to an end, including ordinary numeric pieces.

In token mode, a field runs up to the earliest following delimiter or the
end of input. At the same position the longest matching literal wins.
Write every separator explicitly, including spaces. Use a union for
alternative types in one field. Even when normalization is allowed, a
decoded field must be nonempty and contain no following delimiter.
The complete decoded value must also stay unchanged when parsed and
decoded again. This catches separators formed across field boundaries.
With `exact="true"` the spelling must survive encoding and decoding.

The [EXI-NG logo example](tests/exi2/exi-ng.grammar.xml) uses bounded integers
for coordinate pairs and translation, and a palette with hexBinary fallback
for colors. This example demonstrates typed fields. With indentation kept,
comments omitted and strict encoding, it costs 756 bytes versus 737 with
the learner. The inline grammar accounts for 428 versus 414 bytes.
Sharing a grammar amortizes that cost, but the remaining bytes are also
slightly larger here (328 versus 323).

### Sizes

These historical measurements predate item framing and the EXIG 2 file header.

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

## Migration from the old single-document experiment

The old `81` and `A1` grammar-then-body layout is retired. Re-encode from
source XML or use Kilo at `6860225` to recover XML first. There is no
autodetection because the old `81` header overlaps the item format.
`tests/exi2/legacy` preserves the old vectors for comparison.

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
| `options.py` | Document options |
| `codec.py` | Events to EXI bodies and back |
| `stream.py` | Headers, grammar files and single-document helpers |
| `preview.py` | EXI 2 items and numbered grammars |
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
