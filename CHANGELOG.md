# EXI 2 parser changelog

This tracks experimental Kilo wire decisions for other implementations.
Entries describe Kilo's proposals, which may change before standardization.

## Unreleased — XMPP shared dictionaries

MIX offers [`xmpp-exi2-shared-v1`](XMPP.md#shared-dictionaries) before
`xmpp-exi2`. Only the new subprotocol changes post-SASL string table
initialization. Shared sessions now require SCRAM-SHA-256 with a verified
server signature. Legacy sessions prefer SCRAM and allow PLAIN only when
SCRAM-SHA-256 is absent. EXI item framing and standalone documents are unchanged.

## Unreleased — grammar composition

`StreamWriter.compose(*numbers)` routes wildcard children to previously
declared grammars by global QName. The writer emits the same embed option,
FR events and grammar numbers as explicit routes. No new wire fields,
grammar declarations or reader changes are required. Regression tests
compare both encodings for SVG inside XHTML and XMPP receipts alongside
chat states.

## Unreleased — typed text API

Kilo readers accept `typed=True` to expose scalar values, nested parts and
wire selectors through `TypedText`. This is a local decoder setting.
The wire format, EXIG bootstrap, grammar digests and test vectors are
unchanged. Other implementations need no changes.

Copies and pickle round trips preserve nested `TypedText` metadata.
Plain and typed readers now reject malformed EXI floats with `ValueError`
when the mantissa exceeds signed 64-bit limits or the wire exponent falls
outside −16384 through 16383. The lower endpoint still encodes special values.

## Unreleased — reusable SVG grammar

[svg.xml](kilo/grammars/svg.xml) uses the existing draft 3 bootstrap, exact
pieces, delimited tokens and ordered unions. No codec or framing changes.
The grammar is an ordinary stream item with a stream-local number. Readers
need no SVG-specific dispatch. For digest references cache the 635-byte
result of `encode_exig(exig.shipped("svg"))`, whose SHA-256 is
`af660aeffb53c5b3345271d401187d9931a94b7c65e788a0b95e96392a8a131c`.

[Regression tests](tests/test_svg.py) reuse that grammar inline and by
digest across the logo, path fixture and a mixed drawing, with both
alignments. The earlier logo-specific vector remains unchanged.

## Unreleased — one EXIG 2 bootstrap (breaking draft change)

Every EXIG 2 file now uses the [same schema](schemas/exig-2.xsd) and
[bootstrap grammar](kilo/grammars/exig-2.xml). The grammar file remains
a strict bit-packed EXI 1 document. Its binary schema ID is now
`urn:exig:draft-3`. The XML namespace stays `urn:exig:draft-2`.

Reject the old binary IDs `urn:exig:draft-2`, `urn:exig:draft-2:union-1`
and `urn:exig:draft-2:tokens-1` before decoding the body. The old base
draft and the consolidated grammar use different event codes. Changing
only the header of an old file is unsafe.

**Regenerate EXIG 2 files, inline grammar items, digests and caches from
source.** All six [EXI 2 vectors](tests/exi2/cases.tsv) were regenerated.
EXIG 1 and EXI 2 stream framing are unchanged.

### Delimited typed tokens

Omit `tokens` for ordinary pieces. Explicit false (including `0`) is invalid.
Every state in either mode must have a path to an end. This rejects
nonterminating zero-bit loops before decoding.

For `tokens="true"` start at state zero and follow these rules.

1. A field state contains one `piece` and nothing else. It leads to a
   delimiter state. Delimiter states contain distinct nonempty `text`
   literals and at most one `end`. Every state must have a path to an end.
2. Consume the nonempty field up to, but excluding, the earliest occurrence
   of any following literal. If none occurs, consume the remaining input.
   Parse the whole field with the referenced simple type. With `exact="true"`
   reject a field whose selected representation decodes to a different
   spelling. In both modes reject a field whose decoded value is empty
   or contains any literal from its following state. No retries with a
   later union member.
3. At a delimiter state take the longest matching literal.
   End only at input exhaustion with an end production. There is no escaping
   or backtracking. A missing transition fails the typed production.
4. Concatenate the decoded fields and literals. If the resulting text
   differs from the input, apply steps 1–3 once more to that complete text.
   Reject the original value if the second pass fails or produces different
   text. For example, decimal `5` followed by delimiter `00` and string `x`
   renders as `5.000x`. The next pass would render `5.0000x`, so reject
   `500x`. The check must leave the stream string tables untouched.
5. Write the ordinary zero-based piece selector in declaration order, then
   the existing datatype payload for a field. A field selector costs zero
   bits. Literals and end have no payload. Reject unused selector codes.
   Concatenate decoded values and literals directly, without implicit spaces.
   Lexical preservation still encodes the whole value as a string.

The [EXI-NG logo](tests/exi2/exi-ng.svg) comes from `exi/assets/exi-ng.svg`.
The [example grammar](tests/exi2/exi-ng.grammar.xml) and
[strict stream](tests/exi2/exi-ng.exi) retain indentation and omit comments.
The complete 756-byte stream has SHA-256
`55db22ef6a65670025ea74976821502b25b2b694182c5815c7e164cf435a13b3`.

### Ordered unions

- In `simpleTypes`, a `union` contains one or more `member` children. Each
  required `type` attribute is a zero-based simple type reference in this
  grammar, including built-ins when enabled. Preserve order and nesting.
  Forward references are allowed. Reject cycles and out-of-range references.

### Kilo reader limits

Kilo rejects paths deeper than 64 declared simple types (built-ins count
as zero) and more than 4096 expanded union member references per simple
type. Repeated references count separately, including through lists,
enumerations and pieces. These local limits do not change the wire format.
Unknown `urn:exig:` schema IDs raise `Unsupported` before body decoding.

### Value encoding

1. In typed mode try member parsers in declaration order against the original
   whole value under the document's XSD version. Select the first success.
   Do not sort, deduplicate, choose the cheapest encoding or mutate string
   tables during selection. No match fails the typed production. Existing
   non-strict alternative productions remain available.
2. Write the zero-based index as an EXI n-bit unsigned integer with
   `n = (member_count - 1).bit_length()`. A single member needs zero bits.
   Bit-packed mode uses most significant bit first. Byte alignment uses
   the usual whole-octet little-endian representation.
3. Write only the selected member's normal payload using the same name and
   tables. A nested union writes its own selector. Lists of unions select
   per item. No additional length or type ID is sent.
4. Reject unused selector values before reading the payload. Decode using
   the indicated member. The resulting spelling may differ from the original,
   so trying to infer the selector again from decoded text is unreliable.
5. With lexical value preservation, use an unrestricted EXI string for a
   union value, with no selector or typed payload. This follows Kilo's
   existing lexical mode and skips typed validation.

### Interoperability vector

[Input](tests/exi2/union.xml) · [Grammar](tests/exi2/union.grammar.xml) ·
[Complete strict stream](tests/exi2/union.exi)

The ordered members are integer, boolean and string. In `<v x="1">true</v>`
the attribute uses selector `00` followed by integer 1. The text uses
selector `01` followed by boolean bit `1`. Selector `10` identifies string
and `11` is invalid. The stream is 52 bytes. Its SHA-256 is
`a438ebced5b87b56712b8ddb1cfbd81c373c57a6bec34b62e381a6e5cc4399da`.

Run `python3 -m unittest discover tests -p test_union.py` for selection,
alignment, lexical mode, nested types and invalid cases. The existing
[octet suite](tests/exi2/cases.tsv) includes this vector alongside the
other updated vectors.
